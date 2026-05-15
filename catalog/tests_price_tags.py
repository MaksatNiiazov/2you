from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from catalog.models import Color, PriceTagTemplate, Product, ProductVariant, Size
from catalog.services import (
    get_store_price_tag_state,
    select_price_tag_template_for_store,
    update_store_price_tag_state,
)
from core.models import Business, Store


class PriceTagFlowTests(TestCase):
    def setUp(self):
        user_model = get_user_model()
        self.user = user_model.objects.create_user(
            username="owner",
            password="pass12345",
            is_superuser=True,
            is_staff=True,
        )
        self.client.force_login(self.user)

        self.business = Business.objects.create(name="Biz")
        self.store = Store.objects.create(business=self.business, name="Store A")
        self.url = reverse("catalog:price_tags", args=[self.store.id])

    def test_settings_post_persists_all_boolean_flags(self):
        payload = {
            "action": "settings",
            "preset": "40x30",
            "source": "warehouse",
            "width_mm": "40",
            "height_mm": "30",
            "gap_mm": "2.5",
            "margin_mm": "6",
            "label_padding_mm": "1.4",
            "content_gap_mm": "0.8",
            "barcode_height_mm": "",
            "barcode_width_mm": "42.5",
            "barcode_width_percent": "90",
            "font_name_pt": "11",
            "font_variant_pt": "9",
            "font_price_pt": "14",
            "font_store_pt": "7",
            "font_currency_pt": "6",
            "font_barcode_pt": "6.5",
        }

        response = self.client.post(self.url, payload)
        self.assertEqual(response.status_code, 302)

        settings = get_store_price_tag_state(store=self.store)["settings"]
        self.assertFalse(settings["show_store_name"])
        self.assertFalse(settings["show_product_name"])
        self.assertFalse(settings["show_variant"])
        self.assertFalse(settings["show_price"])
        self.assertFalse(settings["show_currency"])
        self.assertFalse(settings["show_barcode_image"])
        self.assertFalse(settings["show_barcode_text"])
        self.assertEqual(settings["label_padding_mm"], 1.4)
        self.assertEqual(settings["content_gap_mm"], 0.8)
        self.assertEqual(settings["barcode_width_mm"], 42.5)
        self.assertEqual(settings["barcode_width_percent"], 90)
        self.assertEqual(settings["font_name_pt"], 11.0)
        self.assertEqual(settings["font_barcode_pt"], 6.5)

    def test_settings_update_selected_template_in_db(self):
        template = PriceTagTemplate.objects.create(
            store=self.store,
            name="Main",
            settings={"preset": "40x30"},
        )
        select_price_tag_template_for_store(store=self.store, template=template, actor=self.user)

        payload = {
            "action": "settings",
            "template_id": str(template.id),
            "preset": "custom",
            "source": "catalog",
            "width_mm": "55",
            "height_mm": "35",
            "gap_mm": "1.5",
            "margin_mm": "5",
            "label_padding_mm": "1.2",
            "content_gap_mm": "0.9",
            "barcode_height_mm": "7",
            "barcode_width_mm": "48",
            "barcode_width_percent": "85",
            "font_name_pt": "12",
            "font_variant_pt": "8",
            "font_price_pt": "16",
            "font_store_pt": "7",
            "font_currency_pt": "6",
            "font_barcode_pt": "6",
            "show_store_name": "on",
            "show_product_name": "on",
            "show_variant": "on",
            "show_price": "on",
            "show_currency": "on",
            "show_barcode_image": "on",
            "show_barcode_text": "on",
        }

        response = self.client.post(self.url, payload)
        self.assertEqual(response.status_code, 302)

        template.refresh_from_db()
        state = get_store_price_tag_state(store=self.store)

        self.assertEqual(state["selected_template_id"], template.id)
        self.assertEqual(state["settings"]["width_mm"], 55.0)
        self.assertEqual(template.settings["width_mm"], 55.0)
        self.assertEqual(template.settings["label_padding_mm"], 1.2)
        self.assertEqual(template.settings["content_gap_mm"], 0.9)
        self.assertEqual(template.settings["barcode_height_mm"], 7.0)
        self.assertEqual(template.settings["barcode_width_mm"], 48.0)
        self.assertTrue(template.settings["show_product_name"])

    def test_print_uses_saved_settings_values(self):
        product = Product.objects.create(business=self.business, name="Hidden Product")
        color = Color.objects.create(business=self.business, name="Black")
        size = Size.objects.create(business=self.business, name="M")
        variant = ProductVariant.objects.create(
            store=self.store,
            product=product,
            color=color,
            size=size,
            barcode="000000123456",
            sell_price=Decimal("12345.67"),
            on_hand_qty=10,
        )

        settings = {
            "preset": "custom",
            "width_mm": 50.0,
            "height_mm": 30.0,
            "gap_mm": 2.0,
            "margin_mm": 6.0,
            "label_padding_mm": 1.5,
            "content_gap_mm": 0.9,
            "barcode_height_mm": None,
            "barcode_width_mm": 38.0,
            "barcode_width_percent": 80,
            "source": "catalog",
            "show_store_name": True,
            "show_product_name": False,
            "show_variant": False,
            "show_price": False,
            "show_currency": False,
            "show_barcode_image": True,
            "show_barcode_text": True,
            "font_name_pt": 0,
            "font_variant_pt": 0,
            "font_price_pt": 0,
            "font_store_pt": 0,
            "font_currency_pt": 0,
            "font_barcode_pt": 0,
        }
        update_store_price_tag_state(
            store=self.store,
            settings=settings,
            tags={variant.barcode: 1},
            limits={},
        )

        response = self.client.get(reverse("catalog:price_tags_print", args=[self.store.id]))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode("utf-8")

        self.assertIn("--label-padding: 1.5mm;", html)
        self.assertIn("--content-gap: 0.9mm;", html)
        self.assertIn("--barcode-height: 6.0mm;", html)
        self.assertIn("--barcode-width: 38.0mm;", html)
        self.assertNotIn("--barcode-width: 80%;", html)
        self.assertNotIn("--label-padding: 1,5mm;", html)
        self.assertNotIn("--content-gap: 0,9mm;", html)
        self.assertNotIn("Hidden Product", html)
        self.assertNotIn("12345.67", html)

    def test_bulk_print_without_selected_uses_existing_tags(self):
        product = Product.objects.create(business=self.business, name="Bulk Product")
        color = Color.objects.create(business=self.business, name="Blue")
        size = Size.objects.create(business=self.business, name="L")
        variant = ProductVariant.objects.create(
            store=self.store,
            product=product,
            color=color,
            size=size,
            barcode="000000999111",
            sell_price=Decimal("199.99"),
            on_hand_qty=10,
        )
        update_store_price_tag_state(
            store=self.store,
            settings={},
            tags={variant.barcode: 3},
            limits={},
        )

        response = self.client.post(reverse("catalog:price_tags_bulk", args=[self.store.id]), {})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("catalog:price_tags_print", args=[self.store.id]))

        state = get_store_price_tag_state(store=self.store)
        self.assertEqual(state["tags"], {variant.barcode: 3})
