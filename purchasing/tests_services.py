from django.test import TestCase
from django.urls import reverse

from audit.models import StockMovement
from catalog.services import update_product, update_variant_status
from catalog.models import Color, PriceHistory, ProductVariant
from core.exceptions import AlreadyProcessedError, BusinessMismatchError, ConflictError, PermissionDenied
from core.models import Business
from purchasing.models import IncomingShipment, IncomingShipmentLine, Supplier
from purchasing.services import confirm_shipment, create_shipment, delete_shipment_line, update_shipment, upsert_shipment_line
from warehouse.tests_services import StockFixture


class PurchasingServiceTests(StockFixture, TestCase):
    def shipment(self):
        return create_shipment(store=self.store, warehouse=self.warehouse, created_by=self.actor)

    def line(self, shipment, **kwargs):
        args = dict(shipment=shipment, variant=self.variant, qty=2, purchase_price="4.00", actor=self.actor)
        args.update(kwargs)
        return upsert_shipment_line(**args)

    def test_confirmation_updates_locked_stock_and_price_once(self):
        shipment = self.shipment()
        self.line(shipment)
        confirm_shipment(shipment=shipment, actor=self.actor)
        with self.assertRaises(AlreadyProcessedError):
            confirm_shipment(shipment=shipment, actor=self.actor)
        self.assertEqual(self.quantities()[0], 7)
        self.assertEqual(StockMovement.objects.get().delta, 2)
        self.assertEqual(PriceHistory.objects.count(), 1)

    def test_confirmed_shipment_cannot_be_edited_through_stale_objects(self):
        shipment = self.shipment()
        line = self.line(shipment)
        confirm_shipment(shipment=shipment, actor=self.actor)
        for operation in (
            lambda: update_shipment(shipment=shipment, notes="Changed", actor=self.actor),
            lambda: self.line(shipment, qty=4),
            lambda: delete_shipment_line(line=line, actor=self.actor),
        ):
            with self.assertRaises(AlreadyProcessedError):
                operation()
        line.refresh_from_db()
        self.assertEqual(line.qty, 2)

    def test_supplier_must_belong_to_same_business(self):
        supplier = Supplier.objects.create(business=Business.objects.create(name="Other"), name="Other supplier")
        with self.assertRaises(BusinessMismatchError):
            create_shipment(store=self.store, warehouse=self.warehouse, supplier=supplier, created_by=self.actor)
        shipment = self.shipment()
        with self.assertRaises(BusinessMismatchError):
            update_shipment(shipment=shipment, supplier=supplier, actor=self.actor)
        IncomingShipment.objects.filter(pk=shipment.pk).update(supplier=supplier)
        with self.assertRaises(BusinessMismatchError):
            confirm_shipment(shipment=shipment, actor=self.actor)

    def test_invalid_quantities_and_prices_are_rejected(self):
        shipment = self.shipment()
        for qty in (0, -1, "1.5", True, "NaN"):
            with self.subTest(qty=qty), self.assertRaises(ConflictError):
                self.line(shipment, qty=qty)
        for price in ("-1", "NaN", "Infinity", "1.001", "10000000000.00"):
            with self.subTest(price=price), self.assertRaises(ConflictError):
                self.line(shipment, purchase_price=price)
        self.assertFalse(shipment.lines.exists())

    def test_confirmation_revalidates_legacy_lines_and_rolls_back_all_stock(self):
        shipment = self.shipment()
        self.line(shipment)
        update_product(product=self.product, is_active=False, actor=self.actor)
        update_variant_status(variant=self.variant, is_active=False, actor=self.actor)
        IncomingShipmentLine.objects.create(shipment=shipment, variant=self.target, qty=1)
        with self.assertRaises(BusinessMismatchError):
            confirm_shipment(shipment=shipment, actor=self.actor)
        self.product.refresh_from_db()
        self.variant.refresh_from_db()
        self.assertFalse(self.product.is_active or self.variant.is_active)
        self.assertEqual(self.quantities(), (5, 2))
        self.assertFalse(StockMovement.objects.exists())
        self.assertFalse(PriceHistory.objects.exists())

    def test_empty_confirmation_is_rejected(self):
        with self.assertRaises(ConflictError):
            confirm_shipment(shipment=self.shipment(), actor=self.actor)

    def test_create_permission_does_not_allow_confirmation_or_other_store(self):
        user = self.restricted_actor("purchasing.shipment.create")
        shipment = create_shipment(store=self.store, warehouse=self.warehouse, created_by=user)
        self.line(shipment, actor=user)
        with self.assertRaises(PermissionDenied):
            confirm_shipment(shipment=shipment, actor=user)
        with self.assertRaises(PermissionDenied):
            create_shipment(store=self.destination, warehouse=self.destination_warehouse, created_by=user)


class PurchasingConfirmationViewTests(StockFixture, TestCase):
    def setUp(self):
        super().setUp()
        self.shipment = create_shipment(store=self.store, warehouse=self.warehouse, created_by=self.actor)
        upsert_shipment_line(
            shipment=self.shipment,
            variant=self.variant,
            qty=2,
            purchase_price="4.00",
            actor=self.actor,
        )
        self.client.force_login(self.actor)
        session = self.client.session
        session["active_store_id"] = self.store.pk
        session.save()
        self.confirm_url = reverse("purchasing:confirm", args=[self.store.pk, self.shipment.pk])

    def test_shipment_detail_renders_clear_steps_and_sidebar_navigation(self):
        empty_shipment = create_shipment(store=self.store, warehouse=self.warehouse, created_by=self.actor)
        response = self.client.get(reverse("purchasing:detail", args=[self.store.pk, empty_shipment.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Найдите товар и укажите количество")
        self.assertContains(response, "Товары в поступлении")
        self.assertRegex(
            response.content.decode(),
            r'class="btn btn-success purchase-confirm-button"[^>]*disabled',
        )
        self.assertContains(response, "Товары и склад")
        self.assertContains(response, "Поступления")
        self.assertContains(response, "Архивный сохранит прежний штрихкод")

    def test_adding_variant_ignores_submitted_barcode_and_generates_one(self):
        color = Color.objects.create(business=self.business, name="New color")
        response = self.client.post(
            reverse("purchasing:create_variant", args=[self.store.pk, self.shipment.pk]),
            {
                "product_id": self.product.pk,
                "color_id": color.pk,
                "size_id": self.size.pk,
                "sell_price": "25.00",
                "qty": "1",
                "barcode": "999999999999",
            },
        )

        self.assertEqual(response.status_code, 302)
        created = ProductVariant.objects.get(product=self.product, color=color, size=self.size)
        self.assertNotEqual(created.barcode, "999999999999")
        self.assertTrue(created.barcode.isdigit())
        self.assertTrue(self.shipment.lines.filter(variant=created, qty=1).exists())

    def test_get_does_not_confirm_or_change_stock(self):
        response = self.client.get(self.confirm_url)

        self.assertEqual(response.status_code, 405)
        self.assertEqual(self.quantities()[0], 5)
        self.assertEqual(StockMovement.objects.count(), 0)

    def test_post_confirms_shipment_and_adds_stock_once(self):
        response = self.client.post(self.confirm_url)

        self.assertRedirects(
            response,
            reverse("purchasing:detail", args=[self.store.pk, self.shipment.pk]),
        )
        self.assertEqual(self.quantities()[0], 7)
        self.assertEqual(StockMovement.objects.filter(reason="purchase").count(), 1)
