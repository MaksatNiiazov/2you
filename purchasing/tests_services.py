from django.test import TestCase

from audit.models import StockMovement
from catalog.models import PriceHistory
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
        IncomingShipmentLine.objects.create(shipment=shipment, variant=self.target, qty=1)
        with self.assertRaises(BusinessMismatchError):
            confirm_shipment(shipment=shipment, actor=self.actor)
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
