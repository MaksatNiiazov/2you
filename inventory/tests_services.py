from django.test import TestCase

from audit.models import StockMovement
from core.exceptions import ConflictError, InventorySessionStateError, PermissionDenied
from inventory.models import InventorySession, InventorySessionItem
from inventory.services import accept_session, adjust_stock, reject_session, scan_barcode, start_session, submit_session
from warehouse.tests_services import StockFixture


class InventoryServiceTests(StockFixture, TestCase):
    def start(self):
        return start_session(store=self.store, warehouse=self.warehouse, actor=self.actor)

    def test_unscanned_stock_is_removed_only_on_accept(self):
        session = self.start()
        self.assertEqual(session.items.get().difference_qty, -5)
        submit_session(session=session, actor=self.actor)
        self.assertEqual(self.quantities()[0], 5)
        accept_session(session=session, actor=self.actor)
        self.assertEqual(self.quantities()[0], 0)
        self.assertEqual(StockMovement.objects.get().delta, -5)

    def test_accept_recomputes_legacy_zero_difference_and_maps_variants(self):
        session = self.start()
        scan_barcode(session=session, barcode=self.variant.barcode, actor=self.actor)
        InventorySessionItem.objects.filter(session=session).update(difference_qty=0)
        submit_session(session=session, actor=self.actor)
        accept_session(session=session, actor=self.actor)
        self.assertEqual(self.quantities()[0], 1)
        self.assertEqual(session.items.get().difference_qty, -4)

    def test_stale_accept_cannot_apply_stock_twice(self):
        session = self.start()
        submitted = submit_session(session=session, actor=self.actor)
        accept_session(session=submitted, actor=self.actor)
        with self.assertRaises(InventorySessionStateError):
            accept_session(session=submitted, actor=self.actor)
        self.assertEqual(StockMovement.objects.count(), 1)

    def test_stale_scan_and_submit_cannot_reopen_session(self):
        session = self.start()
        submit_session(session=session, actor=self.actor)
        with self.assertRaises(InventorySessionStateError):
            scan_barcode(session=session, barcode=self.variant.barcode, actor=self.actor)
        with self.assertRaises(InventorySessionStateError):
            submit_session(session=session, actor=self.actor)

    def test_net_zero_stock_movements_require_recount(self):
        session = self.start()
        for qty in (4, 5):
            adjust_stock(variant=self.variant, store=self.store, warehouse=self.warehouse, new_qty=qty, actor=self.actor)
        submit_session(session=session, actor=self.actor)
        with self.assertRaisesMessage(ConflictError, "Stock moved"):
            accept_session(session=session, actor=self.actor)
        self.assertEqual(self.quantities()[0], 5)
        session.refresh_from_db()
        self.assertEqual(session.status, InventorySession.Status.SUBMITTED)

    def test_unlogged_stock_change_is_also_rejected(self):
        session = self.start()
        self.variant.on_hand_qty = 4
        self.variant.save(update_fields=["on_hand_qty"])
        submit_session(session=session, actor=self.actor)
        with self.assertRaises(ConflictError):
            accept_session(session=session, actor=self.actor)
        self.assertEqual(self.quantities()[0], 4)

    def test_rejected_session_cannot_be_accepted_from_stale_object(self):
        session = self.start()
        submitted = submit_session(session=session, actor=self.actor)
        reject_session(session=submitted, actor=self.actor, reason="Recount")
        with self.assertRaises(InventorySessionStateError):
            accept_session(session=submitted, actor=self.actor)
        self.assertEqual(self.quantities()[0], 5)

    def test_permissions_are_required_even_when_calling_service_directly(self):
        user = self.restricted_actor("inventory.session.start")
        session = start_session(store=self.store, warehouse=self.warehouse, actor=user)
        with self.assertRaises(PermissionDenied):
            submit_session(session=session, actor=user)
        with self.assertRaises(PermissionDenied):
            scan_barcode(session=session, barcode=self.variant.barcode)
        with self.assertRaises(PermissionDenied):
            start_session(store=self.destination, warehouse=self.destination_warehouse, actor=user)

    def test_manual_correction_rejects_negative_and_fractional_quantity(self):
        for qty in (-1, "1.5", "Infinity"):
            with self.subTest(qty=qty), self.assertRaises(ConflictError):
                adjust_stock(variant=self.variant, store=self.store, warehouse=self.warehouse, new_qty=qty, actor=self.actor)
        self.assertEqual(self.quantities()[0], 5)
