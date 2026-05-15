from decimal import Decimal

from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Q

from accounts.permissions import OwnershipMode
from accounts.services import get_user_role_policy, user_has_permission
from pos.models import SaleItem, SaleReceipt
from .models import TelegramOutbox

ADMIN_NOTIFICATION_PERMISSION = "notifications.receive_all_sales"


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
                "color": item.variant.color.name,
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
    receipt = SaleReceipt.objects.select_related("store", "cashier", "store__business").get(pk=receipt_id)
    business = receipt.store.business
    items = list(
        SaleItem.objects.select_related(
            "variant__product",
            "variant__color",
            "variant__size",
        ).filter(receipt=receipt)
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
