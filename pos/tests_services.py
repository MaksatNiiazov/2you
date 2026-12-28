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
from core.exceptions import ConflictError, InsufficientStockError, NotFoundError, PermissionDenied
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
    def test_cash_received_above_total_records_due_and_returns_change(self):
        receipt = self.sale(
            qty=2,
            payments=[{"method": "cash", "amount": "20.00", "received": "50.00"}],
        )

        payment = receipt.payments.get()
        self.assertEqual(payment.amount, Decimal("20.00"))
        self.assertEqual(payment.payment_method, "cash")

    def test_cash_and_card_split_applies_cash_then_remaining_to_card(self):
        receipt = self.sale(
            qty=2,
            payments=[
                {"method": "card", "amount": "15.00"},
                {"method": "cash", "amount": "5.00", "received": "5.00"},
            ],
        )

        payments = {payment.payment_method: payment.amount for payment in receipt.payments.all()}
        self.assertEqual(payments, {"cash": Decimal("5.00"), "card": Decimal("15.00")})

    def test_cash_received_must_match_amount_applied_to_sale(self):
        with self.assertRaises(ConflictError):
            self.sale(
                qty=2,
                payments=[{"method": "cash", "amount": "19.00", "received": "50.00"}],
            )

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

    def test_adding_from_scanner_defaults_to_one_item_without_quantity_field(self):
        self.client.force_login(self.user)

        response = self.client.post(
            reverse("pos:add", args=[self.store.pk]),
            {"barcode": self.variant.barcode},
        )

        self.assertRedirects(response, reverse("pos:home", args=[self.store.pk]))
        self.assertEqual(self.client.session[f"pos_cart_{self.store.pk}"], {self.variant.barcode: 1})
        cart_page = self.client.get(reverse("pos:home", args=[self.store.pk]))
        self.assertContains(cart_page, 'aria-label="Количество: Product"')
        self.variant.refresh_from_db()
        self.assertEqual(self.variant.on_hand_qty, 20)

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

    def test_payment_form_submits_checkout_key_and_completes_sale(self):
        self.client.force_login(self.user)
        session = self.client.session
        session[f"pos_cart_{self.store.pk}"] = {self.variant.barcode: 1}
        session[f"pos_checkout_key_{self.store.pk}"] = "payment-form-key"
        session.save()

        page = self.client.get(reverse("pos:home", args=[self.store.pk]))
        self.assertContains(page, 'name="idempotency_key" value="payment-form-key"')

        response = self.client.post(
            reverse("pos:checkout", args=[self.store.pk]),
            {
                "idempotency_key": page.context["checkout_idempotency_key"],
                "payment_method": "cash",
                "payment_amount": "10.00",
                "payment_received": "10.00",
                "discount_type": "none",
                "discount_value": "0",
            },
        )

        receipt = SaleReceipt.objects.get()
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("pos:receipt", args=[self.store.pk, receipt.pk]))
        self.assertEqual(receipt.total_amount, Decimal("10.00"))

    def test_cart_update_returns_fresh_checkout_key(self):
        self.client.force_login(self.user)
        session = self.client.session
        session[f"pos_cart_{self.store.pk}"] = {self.variant.barcode: 1}
        session[f"pos_checkout_key_{self.store.pk}"] = "before-cart-update"
        session.save()

        response = self.client.post(
            reverse("pos:cart_update", args=[self.store.pk]),
            {"action": "set_qty", "barcode": self.variant.barcode, "qty": "2"},
        )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["cart"]["items"][0]["qty"], 2)
        self.assertTrue(payload["checkout_idempotency_key"])
        self.assertNotEqual(payload["checkout_idempotency_key"], "before-cart-update")
        self.assertEqual(
            payload["checkout_idempotency_key"],
            self.client.session[f"pos_checkout_key_{self.store.pk}"],
        )

    def test_checkout_cash_received_posts_change_but_records_only_sale_total(self):
        self.client.force_login(self.user)
        session = self.client.session
        session[f"pos_cart_{self.store.pk}"] = {self.variant.barcode: 2}
        session[f"pos_checkout_key_{self.store.pk}"] = "cash-change"
        session.save()

        response = self.client.post(
            reverse("pos:checkout", args=[self.store.pk]),
            {
                "idempotency_key": "cash-change",
                "payment_method": "cash",
                "payment_amount": "20.00",
                "payment_received": "50.00",
            },
        )

        self.assertEqual(response.status_code, 302)
        receipt = SaleReceipt.objects.get()
        self.assertEqual(receipt.total_amount, Decimal("20.00"))
        self.assertEqual(receipt.payments.get().amount, Decimal("20.00"))

    def test_checkout_rejects_a_cart_with_a_missing_variant_without_partial_sale(self):
        self.client.force_login(self.user)
        session = self.client.session
        session[f"pos_cart_{self.store.pk}"] = {
            self.variant.barcode: 1,
            "deleted-variant": 1,
        }
        session[f"pos_checkout_key_{self.store.pk}"] = "stale-cart"
        session.save()

        with patch("pos.views.get_variant_by_barcode", side_effect=[self.variant, NotFoundError("missing")]):
            response = self.client.post(
                reverse("pos:checkout", args=[self.store.pk]),
                {
                    "idempotency_key": "stale-cart",
                    "payment_method": "cash",
                    "payment_amount": "10.00",
                    "discount_type": "none",
                    "discount_value": "0",
                },
            )

        self.assertRedirects(response, reverse("pos:home", args=[self.store.pk]))
        self.assertFalse(SaleReceipt.objects.exists())
        self.variant.refresh_from_db()
        self.assertEqual(self.variant.on_hand_qty, 20)
        self.assertEqual(self.client.session[f"pos_cart_{self.store.pk}"], {self.variant.barcode: 1})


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


class MobileHistoryTests(PosFixture, TestCase):
    def test_refund_from_history_only_once(self):
        self.client.force_login(self.user)
        receipt = self.sale()
        args = [self.store.pk, receipt.pk]
        page = self.client.get(reverse("pos:receipt", args=args), {"refund": "1"})
        self.assertContains(page, 'name="from_history"')
        key = page.context["refund_idempotency_key"]
        self.assertContains(page, f'value="{key}"')
        data = {"refund_type": "full", "refund_payment_method": "cash", "refund_payment_amount": "20",
                "idempotency_key": key, "from_history": "1"}
        history = reverse("pos:history", args=[self.store.pk])
        self.assertRedirects(self.client.post(reverse("pos:refund", args=args), data), history)
        self.client.post(reverse("pos:refund", args=args), data)
        self.assertEqual(receipt.refunds.count(), 1)
        self.assertNotContains(self.client.get(history), "?refund=1")


    def test_history_links_sale_and_refund_to_receipt(self):
        self.client.force_login(self.user)
        session = self.client.session
        session["active_store_id"] = self.store.pk
        session.save()
        receipt = self.sale()
        self.refund(receipt)
        url = reverse("pos:history", args=[self.store.pk])
        page = self.client.get(url)
        self.assertContains(page, 'class="history-entry"', count=3)
        self.assertNotContains(page, 'Продажа №')
        self.assertContains(page, f'Возврат №{receipt.pk}')
        self.assertContains(page, '−10 сом')
        detail = reverse("pos:receipt", args=[self.store.pk, receipt.pk])
        self.assertContains(page, f'href="{detail}"', count=4)
        self.assertContains(page, f'href="{detail}?refund=1"', count=2)
        sales = self.client.get(url, {"type": "SALE"})
        self.assertContains(sales, 'class="history-entry"', count=1)
        self.assertNotContains(sales, f'Возврат №{receipt.pk}')
        self.assertContains(page, '<span class="variant-color">Black</span>', count=4)
        self.assertContains(page, '<span class="variant-size">M</span>', count=4)
        self.assertContains(page, "× 2", count=2)
        self.assertContains(page, "<b>−10 сом</b>", count=2)
        self.assertContains(sales, "Product", count=2)
        self.assertContains(sales, "<b>20 сом</b>", count=2)
        self.assertContains(sales, "10 × 2", count=2)
        self.sale(discount_type="fixed", discount_value="3", payments=[{"method": "cash", "amount": "17"}])
        discounted = self.client.get(url, {"type": "SALE"})
        self.assertContains(discounted, "<b>17 сом</b>", count=2)
        self.assertContains(discounted, "10 × 2 − 3", count=2)
