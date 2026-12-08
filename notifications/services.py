from decimal import Decimal
from datetime import timedelta
import logging
import uuid

import requests
from django.conf import settings

from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone

from accounts.permissions import OwnershipMode
from accounts.services import get_user_role_policy, user_has_permission
from pos.models import SaleItem, SaleReceipt
from .models import TelegramOutbox

ADMIN_NOTIFICATION_PERMISSION = "notifications.receive_all_sales"
logger = logging.getLogger(__name__)


def _serialize_money(value):
    if value is None:
        return "0"
    if isinstance(value, Decimal):
        return str(value)
    return str(value)


def _build_payload(receipt, items):
    total = sum((item.line_total for item in items), Decimal("0"))
    return {
        "receipt_id": receipt.id,
        "store": receipt.store.name,
        "cashier": getattr(receipt.cashier, "get_full_name", lambda: str(receipt.cashier))(),
        "total_amount": _serialize_money(total),
        "items": [
            {
                "product": item.variant.product.name,
                "color": item.variant.color_label,
                "print": item.variant.print_label,
                "size": item.variant.size.name,
                "qty": item.qty,
                "unit_price": _serialize_money(item.unit_price),
                "line_total": _serialize_money(item.line_total),
            }
            for item in items
        ],
    }


@transaction.atomic
def enqueue_sale_notifications(*, receipt_id):
    receipt = SaleReceipt.objects.select_for_update().select_related("store", "cashier", "store__business").get(pk=receipt_id)
    if TelegramOutbox.objects.filter(receipt=receipt).exists():
        return
    business = receipt.store.business
    items = list(
        SaleItem.objects.select_related(
            "variant__product",
            "variant__color",
            "variant__print_pattern",
            "variant__size",
        ).prefetch_related("variant__additional_colors").filter(receipt=receipt)
    )

    if not items:
        return

    owned_map = {}
    unowned_items = []
    for item in items:
        owner = item.variant.product.owner_admin
        if owner:
            owned_map.setdefault(owner.id, []).append(item)
        else:
            unowned_items.append(item)

    User = get_user_model()
    recipients = User.objects.filter(is_active=True).filter(
        Q(is_superuser=True)
        | Q(employee_profiles__business=business, employee_profiles__is_active=True)
    ).distinct()

    outbox_entries = []
    for recipient in recipients:
        if recipient.is_superuser:
            recipient_items = items
        elif user_has_permission(recipient, business, ADMIN_NOTIFICATION_PERMISSION):
            recipient_items = items
        else:
            policy = get_user_role_policy(recipient, business)
            mode = policy["ownership_mode"]
            if mode in (OwnershipMode.ALL_PRODUCTS, OwnershipMode.NO_OWNERSHIP_FILTER):
                recipient_items = items
            else:
                recipient_items = list(owned_map.get(recipient.id, []))
                if unowned_items and user_has_permission(recipient, business, "admin.access"):
                    recipient_items.extend(unowned_items)

        if not recipient_items:
            continue
        outbox_entries.append(
            TelegramOutbox(
                receipt=receipt,
                recipient_user=recipient,
                payload=_build_payload(receipt, recipient_items),
            )
        )

    if outbox_entries:
        TelegramOutbox.objects.bulk_create(outbox_entries)


def build_message(payload):
    lines = [f"Store: {payload.get('store')}", f"Cashier: {payload.get('cashier')}",
             f"Total: {payload.get('total_amount')}", "Items:"]
    for item in payload.get("items", []):
        lines.append(f"- {item.get('product')} | {item.get('color')} | {item.get('size')} "
                     f"x{item.get('qty')} = {item.get('line_total')}")
    return "\n".join(lines)


def claim_outbox(*, outbox_id=None):
    """CAS leases recover crashed workers without holding database locks over HTTP.

    Delivery is at-least-once; Telegram has no sendMessage idempotency key.
    """
    now = timezone.now()
    maximum = max(1, int(getattr(settings, "TELEGRAM_MAX_ATTEMPTS", 5)))
    eligible = (Q(status=TelegramOutbox.Status.PENDING) & (
        Q(next_attempt_at__isnull=True) | Q(next_attempt_at__lte=now)
    )) | Q(status=TelegramOutbox.Status.PROCESSING, claimed_until__lte=now)
    candidates = TelegramOutbox.objects.filter(eligible)
    if outbox_id is not None:
        candidates = candidates.filter(pk=outbox_id)
    candidates.filter(attempts__gte=maximum).update(
        status=TelegramOutbox.Status.FAILED, last_error="Retry budget exhausted",
        claim_token=None, claimed_until=None, updated_at=now)
    for pk in candidates.filter(attempts__lt=maximum).order_by("pk").values_list("pk", flat=True):
        token = uuid.uuid4()
        lease = max(60, int(getattr(settings, "TELEGRAM_CLAIM_SECONDS", 120)))
        changed = TelegramOutbox.objects.filter(eligible, pk=pk, attempts__lt=maximum).update(
            status=TelegramOutbox.Status.PROCESSING, claim_token=token,
            claimed_until=now + timedelta(seconds=lease), attempts=F("attempts") + 1, updated_at=now)
        if changed:
            return TelegramOutbox.objects.select_related("receipt__store__business", "recipient_user").get(pk=pk)
    return None


def _finish(outbox, *, error="", transient=False, retry_after=0):
    now = timezone.now()
    retry = transient and outbox.attempts < max(1, int(getattr(settings, "TELEGRAM_MAX_ATTEMPTS", 5)))
    delay = max(1, int(getattr(settings, "TELEGRAM_RETRY_SECONDS", 30))) * 2 ** min(outbox.attempts - 1, 16)
    delay = min(86400, max(delay, retry_after))
    TelegramOutbox.objects.filter(pk=outbox.pk, claim_token=outbox.claim_token,
                                  status=TelegramOutbox.Status.PROCESSING).update(
        status=TelegramOutbox.Status.PENDING if retry else (
            TelegramOutbox.Status.FAILED if error else TelegramOutbox.Status.SENT),
        sent_at=None if error else now, last_error=error[:1000],
        next_attempt_at=now + timedelta(seconds=delay) if retry else None,
        claim_token=None, claimed_until=None, updated_at=now)
    if error:
        logger.warning("Telegram outbox %s attempt %s: %s", outbox.pk, outbox.attempts, error)


def send_claimed_outbox(outbox, token):
    from accounts.models import EmployeeProfile
    profile = EmployeeProfile.objects.filter(
        user=outbox.recipient_user, business=outbox.receipt.store.business, is_active=True).first()
    chat_id = (profile.telegram_chat_id if profile else "") or settings.DEFAULT_TELEGRAM_CHAT_ID
    if not outbox.recipient_user.is_active or not chat_id:
        _finish(outbox, error="Inactive recipient or missing telegram chat id")
        return
    try:
        response = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                                 data={"chat_id": chat_id, "text": build_message(outbox.payload)}, timeout=10)
        try:
            result = response.json()
        except ValueError:
            _finish(outbox, error=f"Invalid Telegram response (HTTP {response.status_code})", transient=True)
            return
        if not isinstance(result, dict):
            _finish(outbox, error="Invalid Telegram response shape", transient=True)
            return
        if response.status_code == 200 and result.get("ok") is True:
            _finish(outbox)
            return
        try:
            code = int(result.get("error_code", response.status_code))
            retry_after = int((result.get("parameters") or {}).get("retry_after", 0))
        except (TypeError, ValueError, AttributeError):
            code, retry_after = response.status_code, 0
        _finish(outbox, error=f"Telegram rejected request (code {code})",
                transient=code == 429 or code >= 500, retry_after=retry_after)
    except requests.RequestException as exc:
        # Exception messages may contain the bot token in the request URL.
        _finish(outbox, error=f"Telegram transport error: {type(exc).__name__}", transient=True)


def process_telegram_outbox(*, limit=50, token=None, outbox_id=None):
    token = token or settings.TELEGRAM_BOT_TOKEN
    if not token:
        raise ValueError("TELEGRAM_BOT_TOKEN not configured")
    processed = 0
    for _ in range(max(0, limit)):
        outbox = claim_outbox(outbox_id=outbox_id)
        if outbox is None:
            break
        send_claimed_outbox(outbox, token)
        processed += 1
    return processed
