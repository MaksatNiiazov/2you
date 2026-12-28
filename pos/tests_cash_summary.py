from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditLog, StockMovement
from pos.cash_services import cash_summary, initialize_daily_cash, set_auto_reset
from pos.models import CashDrawer, CashReset
from pos.services import cancel_receipt
from pos.tests_services import PosFixture
from warehouse.tests_services import StockFixture


class DailyCashTests(PosFixture, TestCase):
    def setUp(self):
        super().setUp()
        self.today = timezone.localdate()
        self.tomorrow = self.today + timedelta(days=1)
        self.client.force_login(self.user)
        self.url = reverse("pos:history", args=[self.store.pk])
        self.switch = reverse("pos:cash_reset", args=[self.store.pk])

    def summary(self, day):
        return cash_summary(store=self.store, day=day, actor=self.user)

    def test_split_tenders_refunds_cancellations_and_filters(self):
        receipt = self.sale(qty=3, payments=[
            {"method": "card", "amount": 12}, {"method": "online", "amount": 8},
            {"method": "cash", "amount": 10},
        ])
        self.refund(receipt)
        cancel_receipt(receipt=self.sale(), actor=self.user)
        self.sale(payments=[{"method": "cash", "amount": 20, "received": 50}])
        page = self.client.get(self.url, {"type": "REFUND"})
        daily = page.context["daily"]
        self.assertEqual([daily[k] for k in ("cash", "card", "qr", "total", "expected")], [20, 12, 8, 40, 20])
        self.assertEqual((daily["count"], daily["average"]), (2, 25))
        self.assertFalse(daily["auto_reset"])
        self.assertContains(page, "Включить автосписание")

    def test_desktop_totals_refresh_after_sale(self):
        url = reverse("pos:current_cash", args=[self.store.pk])
        self.assertContains(self.client.get(reverse("pos:home", args=[self.store.pk])), url)
        self.assertEqual(self.client.get(url).context["daily"]["count"], 0)
        self.sale()
        response = self.client.get(url)
        self.assertEqual(response.context["daily"]["count"], 1)
        self.assertContains(response, "20 сом")
        self.assertIn("no-store", response["Cache-Control"])

    def test_overnight_carry_and_reversal_date(self):
        receipt = self.sale()
        with patch("django.utils.timezone.now", return_value=timezone.now() + timedelta(days=1)):
            cancel_receipt(receipt=receipt, actor=self.user)
            self.assertEqual(self.summary(self.today)["total"], 20)
            daily = self.summary(self.tomorrow)
            self.assertEqual((daily["opening"], daily["cash"], daily["expected"]), (20, -20, 0))

    def test_next_midnight_reset_once_and_disable_without_restoring_old_cash(self):
        self.sale()
        self.assertEqual(self.client.get(self.switch).status_code, 405)
        self.client.post(self.switch, {"enabled": "1"})
        self.assertEqual(self.summary(self.today)["expected"], 20)
        self.assertFalse(CashReset.objects.exists())
        now = timezone.now()
        with patch("django.utils.timezone.now", return_value=now + timedelta(days=1)):
            self.sale(qty=1)
            daily = self.summary(self.tomorrow)
            self.assertEqual((daily["opening"], daily["expected"]), (0, 10))
            self.assertEqual(self.summary(self.today)["expected"], 20)
            self.assertEqual(CashReset.objects.get().opening_before_reset, 20)
            self.client.post(self.switch, {"enabled": "0"})
        with patch("django.utils.timezone.now", return_value=now + timedelta(days=2)):
            self.assertEqual(self.summary(timezone.localdate())["expected"], 10)
        self.assertEqual(AuditLog.objects.filter(action="pos.cash.reset").count(), 1)
        self.assertEqual(AuditLog.objects.filter(action="pos.cash.auto_reset").count(), 2)
        self.assertEqual(StockMovement.objects.count(), 2)

    def test_historical_daily_openings_keep_receipts_and_only_count_today(self):
        now = timezone.now()
        with patch("django.utils.timezone.now", return_value=now - timedelta(days=2)):
            self.sale()
        self.sale(qty=1)
        self.assertEqual(self.summary(self.today)["expected"], 30)
        initialize_daily_cash(store=self.store)
        daily = self.summary(self.today)
        self.assertTrue(daily["auto_reset"])
        self.assertEqual((daily["opening"], daily["expected"]), (0, 10))
        self.assertEqual(self.summary(self.today - timedelta(days=2))["expected"], 20)
        self.assertEqual(self.summary(self.today - timedelta(days=1))["expected"], 0)
        with self.assertRaises(ValueError):
            initialize_daily_cash(store=self.store)
        self.assertEqual(CashReset.objects.count(), 2)

    def test_days_without_visits_are_recorded_separately(self):
        self.sale()
        set_auto_reset(store=self.store, actor=self.user, enabled=True)
        now = timezone.now()
        with patch("django.utils.timezone.now", return_value=now + timedelta(days=1)):
            self.sale(qty=1)
        with patch("django.utils.timezone.now", return_value=now + timedelta(days=3)):
            self.assertEqual(self.summary(timezone.localdate())["expected"], 0)
            self.assertEqual(self.summary(self.tomorrow)["expected"], 10)
        self.assertEqual(list(CashReset.objects.order_by("day").values_list("opening_before_reset", flat=True)), [20, 10, 0])


class CashPermissionsTests(StockFixture, TestCase):
    def test_personal_history_does_not_expose_store_drawer_or_allow_reset(self):
        user = self.restricted_actor("pos.history.view")
        self.client.force_login(user)
        session = self.client.session
        session["active_store_id"] = self.store.pk
        session.save()
        page = self.client.get(reverse("pos:history", args=[self.store.pk]))
        self.assertContains(page, "Мои итоги дня")
        self.assertNotContains(page, "Автосписание")
        self.assertNotIn("expected", page.context["daily"])
        response = self.client.post(reverse("pos:cash_reset", args=[self.store.pk]), {"enabled": "1"})
        self.assertEqual(response.status_code, 403)
        self.assertFalse(CashDrawer.objects.exists())
