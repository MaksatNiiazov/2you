from django.contrib.auth import get_user_model
from django.test import TestCase

from audit.models import AuditLog
from core.models import Business, Store, Warehouse
from core.services import create_store, create_warehouse


class WarehouseCreationTests(TestCase):
    def setUp(self):
        self.actor = get_user_model().objects.create_superuser(
            username="warehouse-admin",
            password="test",
            email="",
        )
        self.business = Business.objects.create(name="Business")

    def test_create_warehouse_for_legacy_store_is_idempotent_and_audited(self):
        store = Store.objects.create(business=self.business, name="Legacy store")

        warehouse = create_warehouse(store=store, name="Main", actor=self.actor)
        repeated = create_warehouse(store=store, name="Other name", actor=self.actor)

        self.assertEqual(repeated.pk, warehouse.pk)
        self.assertEqual(Warehouse.objects.filter(store=store).count(), 1)
        event = AuditLog.objects.get(action="warehouse.create")
        self.assertEqual(event.actor, self.actor)
        self.assertEqual(event.entity_id, str(warehouse.pk))

    def test_create_store_still_creates_and_audits_its_warehouse(self):
        store, warehouse = create_store(
            business=self.business,
            name="New store",
            warehouse_name="Stockroom",
            actor=self.actor,
        )

        self.assertEqual(warehouse.store_id, store.pk)
        self.assertEqual(warehouse.name, "Stockroom")
        self.assertEqual(
            list(AuditLog.objects.order_by("id").values_list("action", flat=True)),
            ["store.create", "warehouse.create"],
        )
