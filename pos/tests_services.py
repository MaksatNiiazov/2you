from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Barrier
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import close_old_connections, IntegrityError
from django.test import TestCase, TransactionTestCase, skipUnlessDBFeature
from django.urls import reverse

from accounts.models import EmployeeProfile, Permission
from accounts.services import create_role, seed_permissions, set_role_permissions, set_user_roles
from audit.models import AuditLog, StockMovement
from catalog.models import Color, Product, ProductVariant, Size
from core.exceptions import ConflictError, InsufficientStockError, PermissionDenied
from core.models import Business, Store, Warehouse
from pos.models import Refund, SaleReceipt
from pos.services import cancel_receipt, create_refund, create_sale, open_cash_desk


class PosFixture:
    def setUp(self):
        super().setUp()
        self.user = get_user_model().objects.create_superuser(username="cashier", password="test", email="")
        self.business = Business.objects.create(name="Business")
        self.store = Store.objects.create(business=self.business, name="Store")
        Warehouse.objects.create(store=self.store)
        self.variant = ProductVariant.objects.create(
            store=self.store, product=Product.objects.create(business=self.business, name="Product"),
            color=Color.objects.create(business=self.business, name="Black"),
            size=Size.objects.create(business=self.business, name="M"), barcode="123456",
            sell_price=Decimal("10"), purchase_price=Decimal("4"), on_hand_qty=20,
        )
        self.shift = open_cash_desk(store=self.store, actor=self.user)
        self.notifications = patch("pos.services.enqueue_sale_notifications")
        self.notifications.start()
        self.addCleanup(self.notifications.stop)

    def sale(self, qty=2, **kwargs):
        data = dict(store=self.store, cashier=self.user,
                    items=[{"variant": self.variant, "qty": qty}],
                    payments=[{"method": "cash", "amount": str(qty * 10)}])
        data.update(kwargs)
        return create_sale(**data)

    def refund(self, receipt, qty=1, **kwargs):
        data = dict(receipt=receipt, actor=self.user, refund_type="partial",
                    refund_items=[{"sale_item": receipt.items.get(), "qty": qty}],
                    refund_payments=[{"method": "cash", "amount": str(qty * 10)}])
        data.update(kwargs)
        return create_refund(**data)


class FinancialIntegrityTests(PosFixture, TestCase):
    def test_duplicate_sale_lines_cannot_oversell(self):
        with self.assertRaises(InsufficientStockError):
            self.sale(items=[{"variant": self.variant, "qty": 11}, {"variant": self.variant.pk, "qty": 10}])
        self.assertFalse(SaleReceipt.objects.exists())
        self.variant.refresh_from_db()
        self.assertEqual(self.variant.on_hand_qty, 20)

    def test_duplicate_lines_are_aggregated_and_cost_is_frozen(self):
        receipt = self.sale(items=[{"variant": self.variant, "qty": 1}, {"variant": str(self.variant.pk), "qty": 1}])
        item = receipt.items.get()
        self.assertEqual(item.qty, 2)
        self.assertEqual(item.unit_cost, Decimal("4"))
        self.variant.purchase_price = 8
        self.variant.save(update_fields=["purchase_price"])
        item.refresh_from_db()
        self.assertEqual(item.unit_cost, Decimal("4"))
        self.assertEqual(StockMovement.objects.get(reason="sale").delta, -2)
        self.assertEqual(AuditLog.objects.get(action="sale.create").actor, self.user)

    def test_invalid_and_overridden_prices_are_rejected(self):
        for price in ("NaN", "Infinity", "-1", "0", "1"):
            with self.subTest(price=price), self.assertRaises(ConflictError):
                self.sale(items=[{"variant": self.variant, "qty": 1},
                                 {"variant": self.variant, "qty": 1, "unit_price": price}])
        self.assertFalse(SaleReceipt.objects.exists())

    def test_negative_catalog_price_and_nonfinite_payment_are_rejected(self):
        for amount in ("NaN", "Infinity", "-1"):
            with self.subTest(amount=amount), self.assertRaises(ConflictError):
                self.sale(payments=[{"method": "cash", "amount": amount}])
        with self.assertRaises(IntegrityError):
            ProductVariant.objects.filter(pk=self.variant.pk).update(sell_price=-1)

    def test_fractional_quantities_and_nonfinite_discounts_are_rejected(self):
        with self.assertRaises(ConflictError):
            self.sale(items=[{"variant": self.variant, "qty": "1.5"}])
        for field in ("fixed", "percentage"):
            with self.subTest(field=field), self.assertRaises(ConflictError):
                self.sale(discount_type=field, discount_value="NaN")

    def restricted_cashier(self):
        user = get_user_model().objects.create_user(username="limited")
        profile = EmployeeProfile.objects.create(user=user, business=self.business, default_store=self.store)
        profile.stores.add(self.store)
        seed_permissions()
        role = create_role(business=self.business, name="Cashier")
        set_role_permissions(role=role, permissions=Permission.objects.filter(code="pos.sale.create"))
        set_user_roles(user=user, business=self.business, roles=[role])
        return user

    def test_line_discounts_require_permission(self):
        user = self.restricted_cashier()
        with self.assertRaises(PermissionDenied):
            self.sale(cashier=user, items=[{"variant": self.variant, "qty": 2,
                                         "line_discount_type": "fixed", "line_discount_value": "1"}])

    def test_service_rejects_unassigned_store(self):
        user = self.restricted_cashier()
        other = Store.objects.create(business=self.business, name="Other")
        with self.assertRaises(PermissionDenied):
            self.sale(store=other, cashier=user)

    def test_partial_refund_blocks_cancellation_without_restoring_twice(self):
        receipt = self.sale()
        self.refund(receipt)
        with self.assertRaises(ConflictError):
            cancel_receipt(receipt=receipt, actor=self.user)
        self.variant.refresh_from_db()
        self.assertEqual(self.variant.on_hand_qty, 19)
        self.assertFalse(StockMovement.objects.filter(reason="cancellation").exists())

    def test_duplicate_refund_lines_cannot_exceed_sold_quantity(self):
        receipt = self.sale()
        item = receipt.items.get()
        with self.assertRaises(InsufficientStockError):
            self.refund(receipt, refund_items=[{"sale_item": item, "qty": 2}, {"sale_item": item, "qty": 1}])
        self.assertFalse(Refund.objects.exists())

    def test_full_refund_cannot_be_used_for_partial_refund(self):
        receipt = self.sale()
        with self.assertRaises(ConflictError):
            self.refund(receipt, refund_type="full")

    def test_final_refund_includes_rounding_remainder(self):
        receipt = self.sale(qty=3, discount_type="fixed", discount_value="29",
                            payments=[{"method": "cash", "amount": "1"}])
        for amount in ("0.33", "0.33", "0.34"):
            self.refund(receipt, refund_payments=[{"method": "cash", "amount": amount}])
        receipt.refresh_from_db()
        self.assertEqual(receipt.status, SaleReceipt.Status.REFUNDED)
        self.assertEqual(sum(receipt.refunds.values_list("total_amount", flat=True)), Decimal("1"))

    def test_sale_retry_returns_one_receipt_even_after_shift_close(self):
        receipt = self.sale(idempotency_key="sale-key")
        from pos.services import close_cash_desk
        close_cash_desk(cash_desk=self.shift, actor=self.user)
        self.assertEqual(self.sale(idempotency_key="sale-key").pk, receipt.pk)
        self.assertEqual(SaleReceipt.objects.count(), 1)
        self.assertEqual(StockMovement.objects.filter(reason="sale").count(), 1)

    def test_refund_and_cancellation_keys_are_receipt_scoped(self):
        first, second = self.sale(), self.sale()
        a = self.refund(first, idempotency_key="same")
        b = self.refund(second, idempotency_key="same")
        self.assertNotEqual(a.pk, b.pk)
        self.assertEqual(self.refund(first, idempotency_key="same").pk, a.pk)
        third, fourth = self.sale(), self.sale()
        c = cancel_receipt(receipt=third, actor=self.user, idempotency_key="same")
        d = cancel_receipt(receipt=fourth, actor=self.user, idempotency_key="same")
        self.assertNotEqual(c.pk, d.pk)
        self.assertEqual(cancel_receipt(receipt=third, actor=self.user, idempotency_key="same").pk, c.pk)

    def test_mutating_endpoints_reject_get(self):
        self.client.force_login(self.user)
        receipt = self.sale()
        for name in ("add", "clear", "cart_update", "checkout", "open_cashdesk", "close_cashdesk", "refund", "cancel"):
            kwargs = {"store_id": self.store.pk}
            if name in ("refund", "cancel"):
                kwargs["receipt_id"] = receipt.pk
            with self.subTest(name=name):
                self.assertEqual(self.client.get(reverse(f"pos:{name}", kwargs=kwargs)).status_code, 405)

    def test_checkout_double_submission_redirects_to_same_receipt(self):
        self.client.force_login(self.user)
        session = self.client.session
        session[f"pos_cart_{self.store.pk}"] = {self.variant.barcode: 2}
        session[f"pos_checkout_key_{self.store.pk}"] = "checkout"
        session.save()
        url = reverse("pos:checkout", args=[self.store.pk])
        data = {"idempotency_key": "checkout", "payment_method": "cash", "payment_amount": "20"}
        first = self.client.post(url, data)
        second = self.client.post(url, data)
        self.assertEqual(first.status_code, 302)
        self.assertEqual(first.url, second.url)
        self.assertEqual(SaleReceipt.objects.count(), 1)


@skipUnlessDBFeature("has_select_for_update")
class ConcurrentFinancialTests(PosFixture, TransactionTestCase):
    def concurrently(self, operation):
        barrier = Barrier(2)
        def run(_):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                return operation().pk
            finally:
                close_old_connections()
        with ThreadPoolExecutor(max_workers=2) as pool:
            return list(pool.map(run, range(2)))

    def test_concurrent_checkout_retry(self):
        ids = self.concurrently(lambda: self.sale(idempotency_key="concurrent"))
        self.assertEqual(ids[0], ids[1])
        self.assertEqual(SaleReceipt.objects.count(), 1)
        self.variant.refresh_from_db()
        self.assertEqual(self.variant.on_hand_qty, 18)

    def test_concurrent_refund_retry(self):
        receipt = self.sale()
        ids = self.concurrently(lambda: self.refund(receipt, idempotency_key="concurrent"))
        self.assertEqual(ids[0], ids[1])
        self.assertEqual(Refund.objects.count(), 1)
        self.variant.refresh_from_db()
        self.assertEqual(self.variant.on_hand_qty, 19)

    def test_concurrent_cancellation_retry(self):
        receipt = self.sale()
        ids = self.concurrently(lambda: cancel_receipt(receipt=receipt, actor=self.user, idempotency_key="concurrent"))
        self.assertEqual(ids[0], ids[1])
        self.assertEqual(StockMovement.objects.filter(reason="cancellation").count(), 1)
        self.variant.refresh_from_db()
        self.assertEqual(self.variant.on_hand_qty, 20)
