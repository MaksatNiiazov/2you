from datetime import timedelta
from unittest.mock import Mock, patch

import requests
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TransactionTestCase, override_settings
from django.utils import timezone

from core.models import Business, Store
from pos.models import CashDeskSession, SaleReceipt
from notifications.models import TelegramOutbox
from notifications.services import _finish, claim_outbox, process_telegram_outbox


@override_settings(TELEGRAM_BOT_TOKEN="secret", DEFAULT_TELEGRAM_CHAT_ID="123", TELEGRAM_MAX_ATTEMPTS=2)
class OutboxTests(TransactionTestCase):
    def setUp(self):
        user = get_user_model().objects.create_user(username="recipient")
        store = Store.objects.create(business=Business.objects.create(name="Biz"), name="Shop")
        desk = CashDeskSession.objects.create(store=store, opened_by=user)
        receipt = SaleReceipt.objects.create(store=store, cash_desk=desk, cashier=user, total_amount=10)
        self.outbox = TelegramOutbox.objects.create(receipt=receipt, recipient_user=user, payload={"items": []})

    def test_success_without_database_transaction_during_http(self):
        def send(*args, **kwargs):
            self.assertFalse(connection.in_atomic_block)
            self.assertIsNone(claim_outbox())
            return Mock(status_code=200, json=lambda: {"ok": True})
        with patch("notifications.services.requests.post", side_effect=send) as post:
            self.assertEqual(process_telegram_outbox(), 1)
            self.assertEqual(process_telegram_outbox(), 0)
        self.outbox.refresh_from_db()
        self.assertEqual(self.outbox.status, "sent")
        self.assertEqual(self.outbox.attempts, 1)
        self.assertEqual(post.call_count, 1)

    def test_transient_failure_backoff_and_retry_budget(self):
        with patch("notifications.services.requests.post", side_effect=requests.Timeout("secret URL")):
            process_telegram_outbox()
            self.outbox.refresh_from_db()
            self.assertEqual(self.outbox.status, "pending")
            self.assertNotIn("secret", self.outbox.last_error)
            self.assertEqual(process_telegram_outbox(), 0)
            TelegramOutbox.objects.filter(pk=self.outbox.pk).update(next_attempt_at=timezone.now() - timedelta(seconds=1))
            process_telegram_outbox()
        self.outbox.refresh_from_db()
        self.assertEqual(self.outbox.status, "failed")
        self.assertEqual(self.outbox.attempts, 2)

    def test_expired_claim_recovery_and_stale_completion(self):
        first = claim_outbox()
        self.assertIsNone(claim_outbox())
        TelegramOutbox.objects.filter(pk=first.pk).update(claimed_until=timezone.now() - timedelta(seconds=1))
        second = claim_outbox()
        self.assertNotEqual(first.claim_token, second.claim_token)
        _finish(first)
        self.outbox.refresh_from_db()
        self.assertEqual(self.outbox.status, "processing")
        _finish(second)
        self.outbox.refresh_from_db()
        self.assertEqual(self.outbox.status, "sent")

    def test_rate_limit_and_permanent_error(self):
        with patch("notifications.services.requests.post", return_value=Mock(status_code=429,
                json=lambda: {"ok": False, "error_code": 429, "parameters": {"retry_after": 300}})):
            process_telegram_outbox()
        self.outbox.refresh_from_db()
        self.assertGreater(self.outbox.next_attempt_at, timezone.now() + timedelta(seconds=290))
        TelegramOutbox.objects.filter(pk=self.outbox.pk).update(next_attempt_at=None)
        with patch("notifications.services.requests.post", return_value=Mock(status_code=403,
                json=lambda: {"ok": False, "error_code": 403})):
            process_telegram_outbox()
        self.outbox.refresh_from_db()
        self.assertEqual(self.outbox.status, "failed")
