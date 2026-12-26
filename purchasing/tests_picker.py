from django.test import TestCase
from django.urls import reverse

from audit.models import StockMovement
from catalog.services import create_size, create_variant, format_barcode_display, update_product, update_variant_status
from core.exceptions import ConflictError
from purchasing.services import add_new_shipment_variant, confirm_shipment, create_shipment, upsert_shipment_line
from warehouse.tests_services import StockFixture


class ReceivingProductTests(StockFixture, TestCase):
    def setUp(self):
        super().setUp()
        self.product = update_product(product=self.product, name="Платье Элона", actor=self.actor)
        self.shipment = create_shipment(store=self.store, warehouse=self.warehouse, created_by=self.actor)
        self.client.force_login(self.actor)
        session = self.client.session
        session["active_store_id"] = self.store.pk
        session.save()

    def url(self, view):
        return reverse("purchasing:" + view, args=[self.store.pk, self.shipment.pk])

    def size_for(self, name):
        return create_size(business=self.business, name=name, actor=self.actor)

    def test_confirmed_shipment_keeps_label_selection_without_editor(self):
        upsert_shipment_line(shipment=self.shipment, variant=self.variant, qty=1, actor=self.actor)
        confirm_shipment(shipment=self.shipment, actor=self.actor)
        page = self.client.get(self.url("detail"))
        self.assertNotContains(page, 'id="shipment-add-form"')
        self.assertContains(page, 'id="shipment-select-all"')
        self.assertContains(page, 'name="selected"')
        self.assertContains(page, "shipment-picker.js")

    def test_choices_are_products_and_include_every_size_in_this_store(self):
        for number in range(21):
            create_variant(
                store=self.store, product=self.product, color=self.color, size=self.size_for(str(number)),
                sell_price=100, actor=self.actor,
            )
        data = self.client.get(self.url("lookup"), {"q": "эЛоНа"}).json()
        self.assertEqual(len(data["results"]), 1)
        product = data["results"][0]
        self.assertEqual(product["stock"], 5)
        self.assertEqual(len(product["variants"]), 22)
        self.assertNotIn(self.target.barcode, {row["barcode"] for row in product["variants"]})
        self.assertFalse(self.client.get(self.url("lookup"), {"q": self.color.name}).json()["results"])

    def test_new_variant_reopens_product_and_existing_variant_is_still_selectable(self):
        response = self.client.post(self.url("create_variant"), {
            "product_id": self.product.pk, "color_ids": [self.color.pk], "size_id": self.size_for("L").pk,
            "sell_price": "35.00", "purchase_price": "12.50", "qty": "3", "q": "элона",
        }, follow=True)
        self.assertEqual(response.context["search_query"], "элона")
        self.assertContains(response, 'id="shipment-initial-product"')
        self.assertContains(response, 'value="12.50"')
        choices = response.context["selected_product"]["variants"]
        self.assertEqual(len(choices), 2)
        new = next(row for row in choices if row["size"] == "L")
        self.assertEqual((new["incoming_qty"], new["stock"]), (3, 0))
        result = self.client.post(self.url("add_line"), {
            "product_id": self.product.pk, "barcode": self.variant.barcode, "qty": 2, "q": "элона",
        }, follow=True)
        self.assertEqual(result.context["selected_product"]["id"], self.product.pk)
        self.assertEqual(result.context["total_qty"], 5)
        self.assertEqual(result.context["line_count"], 2)
        self.assertFalse(StockMovement.objects.exists())

    def test_display_barcode_identifies_variant_without_disclosing_purchase_cost(self):
        variant = create_variant(
            store=self.store, product=self.product, color=self.color, size=self.size_for("M"),
            sell_price=100, purchase_price=75, actor=self.actor,
        )
        self.client.force_login(self.restricted_actor("purchasing.shipment.create"))
        data = self.client.get(self.url("lookup"), {"q": format_barcode_display(variant.barcode)}).json()
        self.assertEqual(data["barcode"], variant.barcode)
        options = data["results"][0]["variants"]
        self.assertEqual(len(options), 2)
        self.assertTrue(all(not item["purchase_price"] for item in options))

    def test_reselecting_size_without_price_permission_preserves_draft_cost(self):
        data = {"product_id": self.product.pk, "barcode": self.variant.barcode, "qty": 1}
        self.client.post(self.url("add_line"), {**data, "purchase_price": "25.00"})
        self.client.force_login(self.restricted_actor("purchasing.shipment.create"))
        self.client.post(self.url("add_line"), {**data, "qty": 4, "purchase_price": "1.00"})
        line = self.shipment.lines.get()
        self.assertEqual((line.qty, line.purchase_price), (4, 25))

    def test_inline_save_refreshes_summary_and_replaces_quantity(self):
        data = {"product_id": self.product.pk, "barcode": self.variant.barcode,
                "purchase_price": "12.50", "q": "элона"}
        for qty in (3, 5):
            response = self.client.post(
                self.url("add_line"), {**data, "qty": qty}, follow=True,
                HTTP_X_SHIPMENT_REFRESH="lines",
            )
            self.assertTemplateUsed(response, "purchasing/_shipment_refresh.html")
            self.assertContains(response, "purchase-control-card")
            self.assertContains(response, "shipment-lines-form")
            self.assertNotContains(response, "shipment-create-product-modal")
            self.assertIn("X-Shipment-Refresh", response["Vary"])
            self.assertEqual(response.context["line_count"], 1)
            self.assertEqual(response.context["total_qty"], qty)
            self.assertEqual(response.context["total_cost"], qty * 12.5)
            self.assertEqual(response.context["selected_product"]["variants"][0]["incoming_qty"], qty)
        self.assertEqual(self.shipment.lines.get().qty, 5)
        self.assertFalse(StockMovement.objects.exists())

    def test_invalid_inline_quantity_leaves_draft_unmodified(self):
        response = self.client.post(self.url("add_line"), {
            "product_id": self.product.pk, "barcode": self.variant.barcode, "qty": "0",
        }, follow=True, HTTP_X_SHIPMENT_REFRESH="lines")
        self.assertContains(response, "Количество должно быть больше нуля")
        self.assertFalse(self.shipment.lines.exists())

    def test_invalid_line_does_not_leave_new_catalog_variant(self):
        size = self.size_for("XL")
        with self.assertRaises(ConflictError):
            add_new_shipment_variant(
                shipment=self.shipment, product=self.product, colors=[self.color], print_pattern=None,
                size=size, sell_price=100, purchase_price=None, qty=0, actor=self.actor,
            )
        self.assertFalse(self.product.variants.filter(size=size).exists())
        self.assertFalse(self.shipment.lines.exists())

    def test_create_product_receives_archived_and_new_sizes_together(self):
        update_product(product=self.product, is_active=False, actor=self.actor)
        update_variant_status(variant=self.variant, is_active=False, actor=self.actor)
        sibling = create_variant(store=self.store, product=self.product, size=self.size_for("XS"),
                                 color=self.color, sell_price=20, is_active=False, actor=self.actor)
        self.assertFalse(self.client.get(self.url("lookup"), {"q": "элона"}).json()["results"])
        data = {
            "product-store": self.store.pk, "product-name": "платье  ЭЛОНА",
            "variants-TOTAL_FORMS": 2, "variants-INITIAL_FORMS": 0,
            "colors-TOTAL_FORMS": 0, "colors-INITIAL_FORMS": 0,
        }
        for i, size in enumerate((self.size, self.size_for("XL"))):
            data.update({
                f"variants-{i}-colors": [self.color.pk], f"variants-{i}-size": size.pk,
                f"variants-{i}-sell_price": "35", f"variants-{i}-qty": 2,
                f"variants-{i}-purchase_price": "12.50",
            })
        response = self.client.post(self.url("create_product"), data, follow=True)
        self.assertEqual(self.shipment.lines.count(), 2)
        self.assertEqual(response.context["selected_product"]["id"], self.product.pk)
        self.assertEqual(len(response.context["selected_product"]["variants"]), 2)
        self.assertContains(response, "Новая цена продажи")
        self.variant.refresh_from_db()
        self.product.refresh_from_db()
        self.assertFalse(self.product.is_active or self.variant.is_active)
        self.assertEqual((self.variant.sell_price, self.variant.on_hand_qty), (10, 5))
        self.assertFalse(StockMovement.objects.exists())
        confirm_shipment(shipment=self.shipment, actor=self.actor)
        self.product.refresh_from_db()
        self.variant.refresh_from_db()
        sibling.refresh_from_db()
        self.assertTrue(self.product.is_active and self.variant.is_active)
        self.assertFalse(sibling.is_active)
        self.assertEqual((self.variant.barcode, self.variant.sell_price, self.variant.on_hand_qty), ("source", 35, 7))
        self.assertEqual(self.product.variants.get(size__name="XL").on_hand_qty, 2)
        self.assertEqual(StockMovement.objects.count(), 2)

    def test_new_variant_form_reuses_archived_size(self):
        update_variant_status(variant=self.variant, is_active=False, actor=self.actor)
        data = {"product_id": self.product.pk, "color_ids": [self.color.pk], "size_id": self.size.pk,
                "sell_price": "10", "qty": 3}
        self.client.post(self.url("create_variant"), data)
        self.client.post(self.url("create_variant"), {**data, "qty": 9})
        line = self.shipment.lines.get()
        self.assertEqual((line.variant_id, line.qty), (self.variant.pk, 3))
        self.assertFalse(line.variant.is_active)
        confirm_shipment(shipment=self.shipment, actor=self.actor)
        self.variant.refresh_from_db()
        self.assertTrue(self.variant.is_active)
        self.assertEqual(self.variant.on_hand_qty, 8)

    def test_archived_barcode_can_be_received(self):
        update_product(product=self.product, is_active=False, actor=self.actor)
        result = self.client.get(self.url("lookup"), {"q": self.variant.barcode}).json()
        self.assertEqual(result["barcode"], self.variant.barcode)
        self.client.post(self.url("add_line"), {"barcode": self.variant.barcode, "qty": 1})
        self.assertEqual(self.shipment.lines.get().variant_id, self.variant.pk)
