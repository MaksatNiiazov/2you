import json

import requests
from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from accounts.models import EmployeeProfile
from notifications.models import TelegramOutbox


def build_message(payload):
    lines = [
        f"Store: {payload.get('store')}",
        f"Cashier: {payload.get('cashier')}",
        f"Total: {payload.get('total_amount')}",
        "Items:",
    ]
    for item in payload.get("items", []):
        line = (
            f"- {item.get('product')} | {item.get('color')} | {item.get('size')} "
            f"x{item.get('qty')} = {item.get('line_total')}"
        )
        lines.append(line)
    return "\n".join(lines)


class Command(BaseCommand):
    help = "Send pending Telegram outbox messages"

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=50)

    def handle(self, *args, **options):
        token = settings.TELEGRAM_BOT_TOKEN
        if not token:
            self.stdout.write(self.style.ERROR("TELEGRAM_BOT_TOKEN not configured"))
            return

        limit = options["limit"]
        outbox_entries = TelegramOutbox.objects.select_related(
            "recipient_user",
            "receipt__store__business",
        ).filter(status=TelegramOutbox.Status.PENDING)[:limit]

        for outbox in outbox_entries:
            self._send_outbox(outbox, token)

    def _send_outbox(self, outbox, token):
        payload = outbox.payload
        business = outbox.receipt.store.business

        chat_id = None
        profile = EmployeeProfile.objects.filter(user=outbox.recipient_user, business=business).first()
        if profile and profile.telegram_chat_id:
            chat_id = profile.telegram_chat_id
        elif settings.DEFAULT_TELEGRAM_CHAT_ID:
            chat_id = settings.DEFAULT_TELEGRAM_CHAT_ID

        if not chat_id:
            self._mark_failed(outbox, "Missing telegram chat id")
            return

        message = build_message(payload)
        url = f"https://api.telegram.org/bot{token}/sendMessage"
        data = {"chat_id": chat_id, "text": message}

        try:
            response = requests.post(url, data=data, timeout=10)
            response.raise_for_status()
            result = response.json()
        except Exception as exc:
            self._mark_failed(outbox, str(exc))
            return

        if not result.get("ok"):
            self._mark_failed(outbox, json.dumps(result))
            return

        with transaction.atomic():
            outbox.status = TelegramOutbox.Status.SENT
            outbox.sent_at = timezone.now()
            outbox.attempts += 1
            outbox.last_error = ""
            outbox.save(update_fields=["status", "sent_at", "attempts", "last_error"])

    def _mark_failed(self, outbox, error):
        with transaction.atomic():
            outbox.status = TelegramOutbox.Status.FAILED
            outbox.attempts += 1
            outbox.last_error = error[:1000]
            outbox.save(update_fields=["status", "attempts", "last_error"])
