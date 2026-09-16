from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.messages.storage.fallback import FallbackStorage
from django.test import RequestFactory, TestCase
from django.utils import timezone

from catalog.models import Color, Product, ProductVariant, Size
from core.exceptions import PermissionDenied
from core.models import Business, Store
from pos.models import CashDeskSession, Refund, RefundItem, RefundPayment, SaleItem, SalePayment, SaleReceipt
from reports import views
from reports.services import payment_ledger, profit_ledger


class ReportTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="reporter", is_superuser=True)
        self.business = Business.objects.create(name="One")
        self.store = Store.objects.create(business=self.business, name="Shop")
        self.desk = CashDeskSession.objects.create(store=self.store, opened_by=self.user)
        self.receipt = SaleReceipt.objects.create(store=self.store, cash_desk=self.desk,
            cashier=self.user, total_amount=150)
        variant = ProductVariant.objects.create(store=self.store,
            product=Product.objects.create(business=self.business, name="Product"),
            color=Color.objects.create(business=self.business, name="Red"),
            size=Size.objects.create(business=self.business, name="M"),
            barcode="report-test", sell_price=100, purchase_price=999)
        self.item = SaleItem.objects.create(receipt=self.receipt, variant=variant, qty=2,
            unit_price=100, unit_cost=40, line_discount_amount=20,
            receipt_discount_amount=30, line_total=150)
        SalePayment.objects.create(receipt=self.receipt, payment_method="cash", amount=150)
        self.refund = Refund.objects.create(receipt=self.receipt, created_by=self.user,
            type="partial", total_amount=75)
        RefundItem.objects.create(refund=self.refund, sale_item=self.item, qty=1, amount=75)
        RefundPayment.objects.create(refund=self.refund, payment_method="cash", amount=75)
        self.today = timezone.localdate()
        yesterday = timezone.now() - timedelta(days=1)
        SaleReceipt.objects.filter(pk=self.receipt.pk).update(created_at=yesterday)

    def request(self, **params):
        request = RequestFactory().get("/reports/", params)
        request.user, request.active_store = self.user, self.store
        request.session = {}
        request._messages = FallbackStorage(request)
        return request

    def test_discounted_profit_historical_cost_and_event_dates(self):
        rows, total, unknown = profit_ledger(self.store)
        self.assertEqual(total, Decimal("35"))
        self.assertEqual(unknown, 0)
        self.assertEqual([r[2] for r in rows], [2, -1])
        self.assertEqual(profit_ledger(self.store, self.today, self.today)[1], Decimal("-35"))
        yesterday = self.today - timedelta(days=1)
        self.assertEqual(profit_ledger(self.store, yesterday, yesterday)[1], Decimal("70"))

    def test_unknown_cost_is_explicit(self):
        SaleItem.objects.filter(pk=self.item.pk).update(unit_cost=None)
        rows, total, unknown = profit_ledger(self.store)
        self.assertEqual(unknown, 2)
        self.assertEqual(rows[0][4:], ["Неизвестно", "Неизвестно"])
        with patch("reports.views.render", side_effect=lambda request, template, context: context):
            context = views.profit_report(self.request())
        self.assertIn("Неизвестно", context["total_profit"])

    def test_refunds_net_on_refund_date_and_cancel_excluded(self):
        self.assertEqual(payment_ledger(self.store)[1], {"cash": Decimal("75")})
        self.assertEqual(payment_ledger(self.store, self.today, self.today)[1], {"cash": Decimal("-75")})
        SaleReceipt.objects.filter(pk=self.receipt.pk).update(status="cancelled")
        self.assertEqual(payment_ledger(self.store), ([], {}))
        self.assertEqual(profit_ledger(self.store), ([], Decimal("0"), 0))

    def test_daily_cash_and_payments_agree(self):
        with patch("reports.views.render", side_effect=lambda request, template, context: context):
            daily = views.daily_cash_report(self.request(date=self.today.isoformat()))
            payments = views.payment_report(self.request(**{"from": self.today.isoformat(), "to": self.today.isoformat()}))
        self.assertEqual(daily["total"], payments["rows"][0][1])

    def test_all_scope_cannot_cross_businesses(self):
        other = Store.objects.create(business=Business.objects.create(name="Other"), name="Other")
        desk = CashDeskSession.objects.create(store=other, opened_by=self.user)
        SaleReceipt.objects.create(store=other, cash_desk=desk, cashier=self.user, total_amount=99999)
        for view in (views.monthly_sales_report, views.weekday_sales_report, views.daily_sales_dynamics_report):
            with self.subTest(view=view.__name__), patch("reports.views.render", side_effect=lambda r, t, c: c):
                context = view(self.request(scope="all"))
                self.assertLessEqual(context["summary"]["total"], 150)

    def test_report_access_and_export_permissions(self):
        self.user.is_superuser = False
        self.user.save()
        for view in (views.report_home, views.profit_report, views.payment_report, views.daily_cash_report):
            with self.subTest(view=view.__name__), self.assertRaises(PermissionDenied):
                view(self.request())
        from accounts.models import EmployeeProfile
        from accounts.services import create_role, seed_permissions, set_role_permissions, set_user_roles
        from accounts.models import Permission
        EmployeeProfile.objects.create(user=self.user, business=self.business, default_store=self.store)
        seed_permissions()
        role = create_role(business=self.business, name="Reporter")
        set_role_permissions(role=role, permissions=Permission.objects.filter(code="reports.view"))
        set_user_roles(user=self.user, business=self.business, roles=[role])
        with self.assertRaises(PermissionDenied):
            views.payment_report(self.request(export="1"))
        with self.assertRaises(PermissionDenied):
            views.profit_report(self.request())

    def test_bad_dates_and_months_are_graceful(self):
        for view, params in [(views.daily_cash_report, {"date": "oops"}),
                             (views.profit_report, {"from": "oops"}),
                             (views.payment_report, {"from": "2026-12-01", "to": "2026-01-01"}),
                             (views.daily_sales_dynamics_report, {"month": "2026-13"}),
                             (views.daily_sales_dynamics_report, {"month": "0-01"})]:
            with self.subTest(params=params), patch("reports.views.render", side_effect=lambda r, t, c: c):
                self.assertIsInstance(view(self.request(**params)), dict)
