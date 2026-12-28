from django.urls import reverse
from warehouse.models import WriteOff
from django.contrib.auth import get_user_model
from django.test import TestCase

from accounts.models import EmployeeProfile, Permission, Role, RolePermission, UserRole
from audit.models import AuditLog, StockMovement
from catalog.models import Color, Product, ProductVariant, Size
from core.exceptions import BusinessMismatchError, ConflictError, InsufficientStockError, NotFoundError, PermissionDenied
from core.models import Business, Store, Warehouse
from warehouse.services import create_transfer, create_writeoff


class StockFixture:
    def setUp(self):
        self.actor = get_user_model().objects.create_superuser(username="stock-admin", password="test")
        self.business = Business.objects.create(name="Business")
        self.store = Store.objects.create(business=self.business, name="Source")
        self.destination = Store.objects.create(business=self.business, name="Destination")
        self.warehouse = Warehouse.objects.create(store=self.store)
        self.destination_warehouse = Warehouse.objects.create(store=self.destination)
        self.product = Product.objects.create(business=self.business, name="Product")
        self.color = Color.objects.create(business=self.business, name="Color")
        self.size = Size.objects.create(business=self.business, name="Size")
        self.variant = self.make_variant(self.store, "source", 5)
        self.target = self.make_variant(self.destination, "target", 2)

    def make_variant(self, store, barcode, qty, **kwargs):
        return ProductVariant.objects.create(store=store, product=kwargs.get("product", self.product),
            color=self.color, size=self.size, barcode=barcode, sell_price="10.00", on_hand_qty=qty)

    def restricted_actor(self, *codes):
        user = get_user_model().objects.create_user(username="restricted")
        profile = EmployeeProfile.objects.create(user=user, business=self.business, default_store=self.store)
        profile.stores.add(self.store)
        role = Role.objects.create(business=self.business, name="Stock role")
        UserRole.objects.create(user=user, role=role, business=self.business)
        for code in codes:
            permission, _ = Permission.objects.get_or_create(code=code, defaults={"module": "stock", "action": "test"})
            RolePermission.objects.create(role=role, permission=permission)
        return user

    def quantities(self):
        self.variant.refresh_from_db()
        self.target.refresh_from_db()
        return self.variant.on_hand_qty, self.target.on_hand_qty


class WarehouseServiceTests(StockFixture, TestCase):
    def transfer(self, **kwargs):
        args = dict(source_store=self.store, destination_store=self.destination,
            items=[{"variant": self.variant, "qty": 2}], actor=self.actor)
        args.update(kwargs)
        return create_transfer(**args)

    def test_transfer_uses_reverse_warehouse_relation_and_audits_both_sides(self):
        transfer = self.transfer()
        self.assertEqual(self.quantities(), (3, 4))
        self.assertEqual(transfer.source_warehouse_id, self.warehouse.pk)
        self.assertEqual(transfer.destination_warehouse_id, self.destination_warehouse.pk)
        self.assertEqual(list(StockMovement.objects.order_by("delta").values_list("delta", flat=True)), [-2, 2])
        self.assertTrue(AuditLog.objects.filter(action="warehouse.transfer.create").exists())

    def test_opposite_transfer_preserves_total(self):
        self.transfer()
        self.transfer(source_store=self.destination, destination_store=self.store,
            items=[{"variant": self.target, "qty": 3}])
        self.assertEqual(self.quantities(), (6, 1))

    def test_destination_store_access_is_required(self):
        user = self.restricted_actor("warehouse.transfer")
        with self.assertRaises(PermissionDenied):
            self.transfer(actor=user)
        self.assertEqual(self.quantities(), (5, 2))

    def test_insufficient_duplicate_items_roll_back(self):
        with self.assertRaises(InsufficientStockError):
            self.transfer(items=[{"variant": self.variant, "qty": 3}] * 2)
        self.assertEqual(self.quantities(), (5, 2))
        self.assertFalse(StockMovement.objects.exists())

    def test_missing_warehouse_is_domain_error(self):
        self.destination_warehouse.delete()
        with self.assertRaises(NotFoundError):
            self.transfer()

    def test_cross_business_variant_is_rejected(self):
        other = Business.objects.create(name="Other")
        self.product.business = other
        self.product.save(update_fields=["business"])
        with self.assertRaises(BusinessMismatchError):
            self.transfer()

    def test_writeoff_checks_quantity_and_permission(self):
        for qty in ("1.5", 0, -1, True, "NaN"):
            with self.subTest(qty=qty), self.assertRaises(ConflictError):
                create_writeoff(store=self.store, warehouse=self.warehouse, reason="Damaged",
                    items=[{"variant": self.variant, "qty": qty}], actor=self.actor)
        with self.assertRaises(PermissionDenied):
            create_writeoff(store=self.store, warehouse=self.warehouse, reason="Damaged",
                items=[{"variant": self.variant, "qty": 1}], actor=self.restricted_actor())
        self.assertEqual(self.quantities(), (5, 2))

    def test_writeoff_audits_stock(self):
        create_writeoff(store=self.store, warehouse=self.warehouse, reason="Damaged",
            items=[{"variant": self.variant, "qty": 2}], actor=self.actor)
        self.assertEqual(self.quantities(), (3, 2))
        self.assertEqual(StockMovement.objects.get().delta, -2)


class WriteoffFormTests(StockFixture, TestCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.actor)
        session = self.client.session
        session["active_store_id"] = self.store.pk
        session.save()
        self.url = reverse("warehouse:writeoffs", args=[self.store.pk])
        self.qty_field = f"qty_{self.variant.pk}"

    def test_lookup_add_update_confirm_and_review_movement(self):
        result = self.client.get(reverse("warehouse:lookup", args=[self.store.pk]), {"q": "Product"}).json()
        self.assertEqual(len(result["results"]), 1)
        barcode = result["results"][0]["barcode"]
        self.client.post(self.url, {"action": "add", "barcode": barcode, "qty": "1"})
        updated = self.client.post(self.url, {"action": "update", self.qty_field: 2, "reason": "Брак"}, follow=True)
        self.assertContains(updated, "Брак")
        self.assertFalse(StockMovement.objects.exists())
        payload = {"action": "confirm", self.qty_field: 2, "reason": "Брак"}
        response = self.client.post(self.url, payload, follow=True)
        self.assertContains(response, "Списание подтверждено")
        self.assertEqual(response.context["rows"], [])
        self.client.post(self.url, payload)
        self.assertEqual(self.quantities(), (3, 2))
        movement = StockMovement.objects.get()
        self.assertEqual((movement.variant_id, movement.delta, movement.reason, movement.created_by),
                         (self.variant.pk, -2, "write_off", self.actor))
        self.assertEqual(WriteOff.objects.get(pk=movement.ref_id).reason, "Брак")
        history = self.client.get(reverse("warehouse:movements", args=[self.store.pk]))
        self.assertContains(history, "Списание")
        self.assertContains(history, "-2")

    def test_invalid_input_and_insufficient_stock_do_not_write_off(self):
        for qty in ["", "0", "x", "6"]:
            self.client.post(self.url, {"action": "add", "barcode": self.variant.barcode, "qty": qty})
        self.assertFalse(self.client.get(self.url).context["rows"])
        self.client.post(self.url, {"action": "add", "barcode": self.variant.barcode, "qty": 2})
        for qty, reason in [("1.2", "Брак"), (-1, "Брак"), (2, ""), (6, "Брак")]:
            self.client.post(self.url, {"action": "confirm", self.qty_field: qty, "reason": reason})
        self.assertEqual(self.quantities(), (5, 2))
        self.assertFalse(StockMovement.objects.exists())
        self.assertFalse(WriteOff.objects.exists())
