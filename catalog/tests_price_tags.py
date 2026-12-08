import re
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from catalog.models import Color, PriceTagTemplate, Product, ProductVariant, Size
from catalog.views import _build_price_tag_items, _normalize_label_settings
from catalog.services import (
    format_barcode_display,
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

    def test_template_editor_renders_as_labeled_modal(self):
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'role="dialog"')
        self.assertContains(response, 'aria-modal="true"')
        self.assertContains(response, 'aria-labelledby="label-settings-title"')
        self.assertContains(response, 'for="label-template-name"')
        self.assertContains(response, 'id="label-settings-layout"')
        self.assertContains(response, 'id="label-preview-scale"')
        self.assertContains(response, 'class="price-tag-label"')
        self.assertContains(response, f'data-preview-url="/catalog/price-tags/{self.store.id}/preview-data/"')
        self.assertContains(response, "Предпросмотр термоэтикетки")
        self.assertNotContains(response, "A4")
        self.assertNotContains(response, "Отступ между ценниками")
        self.assertNotContains(response, "Поля страницы")

    def test_price_tags_page_has_direct_add_guidance_and_one_print_action(self):
        product = Product.objects.create(business=self.business, name="Товар в списке")
        variant = ProductVariant.objects.create(
            store=self.store,
            product=product,
            color=Color.objects.create(business=self.business, name="Черный"),
            size=Size.objects.create(business=self.business, name="M"),
            barcode="000000654320",
            sell_price=Decimal("100.00"),
            on_hand_qty=1,
        )
        update_store_price_tag_state(
            store=self.store,
            settings={},
            tags={variant.barcode: 1},
            limits={},
        )
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Выберите вариант в результатах — он сразу добавится в список.")
        self.assertContains(response, 'aria-label="Добавить ценник по штрихкоду"')
        self.assertContains(response, 'data-print-all-label="Печатать весь список"')
        self.assertContains(response, 'aria-label="Выбрать все товары на странице"')
        self.assertNotContains(response, "Предпросмотр</a>")
        self.assertEqual(response.content.decode().count('id="price-tags-print-button"'), 1)

    def test_preview_data_uses_requested_barcode_and_label_dimensions(self):
        product = Product.objects.create(business=self.business, name="Товар для ценника")
        color = Color.objects.create(business=self.business, name="Белый")
        size = Size.objects.create(business=self.business, name="M")
        variant = ProductVariant.objects.create(
            store=self.store,
            product=product,
            color=color,
            size=size,
            barcode="000000123456",
            sell_price=Decimal("1250.00"),
            on_hand_qty=4,
        )

        response = self.client.get(
            reverse("catalog:price_tags_preview_data", args=[self.store.id]),
            {
                "barcode": variant.barcode,
                "width_mm": "55",
                "height_mm": "35",
                "barcode_height_mm": "7",
                "barcode_width_mm": "42",
                "font_price_pt": "16",
            },
        )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["barcode_image"].startswith("data:image/png;base64,"))
        self.assertEqual(payload["barcode_display"], format_barcode_display(variant.barcode))
        self.assertEqual(payload["barcode_height_mm"], 7)
        self.assertEqual(payload["typography"]["price"], 16)
        self.assertEqual(payload["typography_defaults"]["price"], 14)

    def test_default_barcode_raster_height_matches_label_css_height(self):
        product = Product.objects.create(business=self.business, name="Товар со штрихкодом")
        variant = ProductVariant.objects.create(
            store=self.store,
            product=product,
            color=Color.objects.create(business=self.business, name="Черный"),
            size=Size.objects.create(business=self.business, name="M"),
            barcode="000000123456",
            sell_price=Decimal("100.00"),
            on_hand_qty=1,
        )
        settings = _normalize_label_settings({"preset": "40x30"})

        with patch("catalog.views._barcode_options_for_label", return_value=(0.3, 6.0, 2.0)) as barcode_options:
            _build_price_tag_items([variant], label_settings=settings)

        self.assertEqual(barcode_options.call_args.args[3], 6.0)

    def test_preview_data_does_not_return_another_stores_or_unknown_barcode(self):
        response = self.client.get(
            reverse("catalog:price_tags_preview_data", args=[self.store.id]),
            {"barcode": "000000999999"},
        )

        self.assertEqual(response.status_code, 404)
        self.assertIn("error", response.json())

    def test_lookup_returns_case_insensitive_product_matches(self):
        product = Product.objects.create(business=self.business, name="Футболка Everyday")
        color = Color.objects.create(business=self.business, name="Молочный")
        size = Size.objects.create(business=self.business, name="M")
        ProductVariant.objects.create(
            store=self.store,
            product=product,
            color=color,
            size=size,
            barcode="000000123456",
            sell_price=Decimal("990.00"),
            on_hand_qty=4,
        )

        response = self.client.get(
            reverse("catalog:price_tags_lookup", args=[self.store.id]),
            {"q": "футболка"},
        )

        self.assertEqual(response.status_code, 200)
        results = response.json()["results"]
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["product"], "Футболка Everyday")
        self.assertEqual(results[0]["barcode"], "000000123456")
        self.assertEqual(results[0]["stock"], 4)

    def test_add_from_lookup_persists_selected_variant_to_tag_queue(self):
        product = Product.objects.create(business=self.business, name="Футболка Everyday")
        color = Color.objects.create(business=self.business, name="Молочный")
        size = Size.objects.create(business=self.business, name="M")
        variant = ProductVariant.objects.create(
            store=self.store,
            product=product,
            color=color,
            size=size,
            barcode="000000123456",
            sell_price=Decimal("990.00"),
            on_hand_qty=4,
        )

        response = self.client.post(
            self.url,
            {"action": "add", "barcode": variant.barcode, "qty": "1"},
            follow=True,
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            get_store_price_tag_state(store=self.store)["tags"],
            {variant.barcode: 4},
        )
        self.assertContains(response, f"Добавлено в список ценников: {product.name} — 4 шт.")

    def test_catalog_source_adds_the_requested_label_quantity(self):
        product = Product.objects.create(business=self.business, name="Товар для ручного тиража")
        variant = ProductVariant.objects.create(
            store=self.store,
            product=product,
            color=Color.objects.create(business=self.business, name="Белый"),
            size=Size.objects.create(business=self.business, name="M"),
            barcode="000000654321",
            sell_price=Decimal("1250.00"),
            on_hand_qty=4,
        )
        update_store_price_tag_state(
            store=self.store,
            settings={"source": "catalog"},
            tags={},
            limits={},
        )

        response = self.client.post(
            self.url,
            {"action": "add", "barcode": variant.barcode, "qty": "2"},
            follow=True,
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            get_store_price_tag_state(store=self.store)["tags"],
            {variant.barcode: 2},
        )
        self.assertContains(response, f"Добавлено в список ценников: {product.name} — 2 шт.")

    def test_catalog_list_offers_label_selection_only_for_variants_with_stock(self):
        product = Product.objects.create(business=self.business, name="Футболка Everyday")
        color = Color.objects.create(business=self.business, name="Молочный")
        in_stock = ProductVariant.objects.create(
            store=self.store,
            product=product,
            color=color,
            size=Size.objects.create(business=self.business, name="M"),
            barcode="000000123456",
            sell_price=Decimal("990.00"),
            on_hand_qty=4,
        )
        out_of_stock = ProductVariant.objects.create(
            store=self.store,
            product=product,
            color=color,
            size=Size.objects.create(business=self.business, name="L"),
            barcode="000000123457",
            sell_price=Decimal("990.00"),
            on_hand_qty=0,
        )

        response = self.client.get(reverse("catalog:list"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="catalog-price-tags-form"')
        self.assertContains(response, 'target="_blank"')
        self.assertContains(response, f'name="selected" value="{in_stock.barcode}"')
        self.assertContains(response, f'name="qty_{in_stock.barcode}" value="4"')
        self.assertNotContains(response, f'name="selected" value="{out_of_stock.barcode}"')

    def test_bulk_print_from_catalog_uses_only_selected_variants(self):
        product = Product.objects.create(business=self.business, name="Футболка Everyday")
        color = Color.objects.create(business=self.business, name="Молочный")
        selected = ProductVariant.objects.create(
            store=self.store,
            product=product,
            color=color,
            size=Size.objects.create(business=self.business, name="M"),
            barcode="000000123456",
            sell_price=Decimal("990.00"),
            on_hand_qty=4,
        )
        unselected = ProductVariant.objects.create(
            store=self.store,
            product=product,
            color=color,
            size=Size.objects.create(business=self.business, name="L"),
            barcode="000000123457",
            sell_price=Decimal("990.00"),
            on_hand_qty=3,
        )

        response = self.client.post(
            reverse("catalog:price_tags_bulk", args=[self.store.id]),
            {
                "selected": [selected.barcode],
                f"qty_{selected.barcode}": "2",
                f"qty_{unselected.barcode}": "3",
            },
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("catalog:price_tags_print", args=[self.store.id]))
        self.assertEqual(
            get_store_price_tag_state(store=self.store)["tags"],
            {selected.barcode: 2},
        )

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

    def test_template_create_and_update_actions_persist_selected_template(self):
        create_response = self.client.post(
            self.url,
            {
                "action": "template_create",
                "template_name": "A4 demo",
                "preset": "40x30",
                "source": "warehouse",
                "width_mm": "40",
                "height_mm": "30",
                "gap_mm": "2.5",
                "margin_mm": "6",
                "label_padding_mm": "2",
                "content_gap_mm": "1.2",
            },
        )

        self.assertEqual(create_response.status_code, 302)
        template = PriceTagTemplate.objects.get(store=self.store, name="A4 demo")
        self.assertEqual(get_store_price_tag_state(store=self.store)["selected_template_id"], template.id)

        update_response = self.client.post(
            self.url,
            {
                "action": "template_update",
                "template_id": str(template.id),
                "template_name": "A4 revised",
                "preset": "custom",
                "source": "catalog",
                "width_mm": "55",
                "height_mm": "35",
                "gap_mm": "1.5",
                "margin_mm": "5",
                "label_padding_mm": "1.2",
                "content_gap_mm": "0.9",
            },
        )

        self.assertEqual(update_response.status_code, 302)
        template.refresh_from_db()
        state = get_store_price_tag_state(store=self.store)
        self.assertEqual(template.name, "A4 revised")
        self.assertEqual(template.settings["width_mm"], 55.0)
        self.assertEqual(state["selected_template_id"], template.id)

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
            tags={variant.barcode: 3},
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

        self.assertIn("size: 50.0mm 30.0mm;", html)
        self.assertIn("Каждая наклейка печатается отдельно.", html)
        self.assertEqual(html.count('class="thermal-label-card"'), 3)
        self.assertNotIn("A4", html)
        self.assertNotIn("page-indicator", html)
        self.assertEqual(len(response.context["labels"]), 3)
        print_css = html.split("@media print {", 1)[1]
        self.assertIn("break-after: page;", print_css)
        self.assertIn("width: var(--label-width);", print_css)
        label_rule = re.search(r"\.price-tag-label\s*\{([^}]*)\}", print_css, re.DOTALL)
        self.assertIsNotNone(label_rule)
        self.assertIn("height: var(--label-height);", label_rule.group(1))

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
