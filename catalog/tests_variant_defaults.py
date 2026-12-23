from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from accounts.models import EmployeeProfile, Permission
from accounts.services import create_role, seed_permissions, set_role_permissions, set_user_roles
from catalog.forms import build_variant_edit_formset
from catalog.models import Color, Product, ProductVariant, Size
from catalog.services import create_product_with_variants, update_variant_details
from core.exceptions import ConflictError
from core.models import Business, Store


class VariantDefaultsTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser(
            username="catalog-admin",
            password="pass12345",
            email="",
        )
        self.business = Business.objects.create(name="Variant defaults business")
        self.store = Store.objects.create(business=self.business, name="Variant defaults store")
        self.product = Product.objects.create(business=self.business, name="Basic T-shirt")
        self.color = Color.objects.create(business=self.business, name="Graphite")
        self.other_color = Color.objects.create(business=self.business, name="Milk")
        self.size = Size.objects.create(business=self.business, name="M")
        self.variant = ProductVariant.objects.create(
            store=self.store,
            product=self.product,
            color=self.color,
            size=self.size,
            barcode="000000000005",
            sell_price=Decimal("3890.00"),
            purchase_price=Decimal("1750.00"),
        )

    def test_new_variant_row_inherits_prices_and_barcode_is_read_only(self):
        formset = build_variant_edit_formset(
            business=self.business,
            variants=[self.variant],
            can_edit_purchase=True,
        )
        self.assertEqual(len(formset.forms), 1)
        new_form = formset.empty_form

        self.assertEqual(new_form["sell_price"].value(), Decimal("3890.00"))
        self.assertEqual(new_form["purchase_price"].value(), Decimal("1750.00"))
        self.assertTrue(new_form.fields["barcode"].disabled)

        submitted = build_variant_edit_formset(
            data={
                "variants-TOTAL_FORMS": "2",
                "variants-INITIAL_FORMS": "1",
                "variants-MIN_NUM_FORMS": "0",
                "variants-MAX_NUM_FORMS": "1000",
                "variants-0-variant_id": str(self.variant.id),
                "variants-0-color": str(self.color.id),
                "variants-0-size": str(self.size.id),
                "variants-0-sell_price": "3890.00",
                "variants-0-purchase_price": "1750.00",
                "variants-0-is_active": "on",
                "variants-1-color": "",
                "variants-1-size": "",
                "variants-1-sell_price": "3890.00",
                "variants-1-purchase_price": "1750.00",
            },
            business=self.business,
            variants=[self.variant],
            can_edit_purchase=True,
        )
        self.assertTrue(submitted.is_valid(), submitted.errors)

    def test_extra_variant_errors_point_to_size_and_keep_selected_colors(self):
        data = {
            "variants-TOTAL_FORMS": "2", "variants-INITIAL_FORMS": "1",
            "variants-0-variant_id": self.variant.id, "variants-0-colors": [self.color.pk],
            "variants-0-size": self.size.id, "variants-0-sell_price": "3890.00",
            "variants-1-new_row": "1", "variants-1-sell_price": "3890.00",
        }
        for colors, size in (([], ""), ([str(self.color.pk)], str(self.size.pk))):
            with self.subTest(colors=colors, size=size):
                formset = build_variant_edit_formset(
                    business=self.business, variants=[self.variant],
                    data={**data, "variants-1-colors": colors, "variants-1-size": size},
                )
                self.assertFalse(formset.is_valid())
                self.assertIn("size", formset.forms[1].errors)
                self.assertEqual(formset.forms[1]["colors"].value(), colors)

    def test_edit_form_links_fields_and_handles_multiple_colors(self):
        self.client.force_login(self.user)
        url = reverse("catalog:product_edit", args=[self.store.pk, self.product.pk])
        page = self.client.get(url)
        self.assertContains(page, f'id="variant-{self.variant.pk}"')
        self.assertContains(page, 'for="id_variants-0-sell_price"')
        self.assertContains(page, 'id="color-picker"')
        self.assertContains(page, 'id="missing-variant"')
        self.assertContains(page, f'href="#variant-{self.variant.pk}"')
        self.assertNotContains(page, 'id="id_variants-1-size"')
        response = self.client.post(url, {
            "name": self.product.name,
            "variants-TOTAL_FORMS": "1", "variants-INITIAL_FORMS": "1",
            "variants-0-variant_id": self.variant.pk,
            "variants-0-colors": [self.color.pk, self.other_color.pk],
            "variants-0-size": self.size.pk, "variants-0-is_active": "on",
            "variants-0-sell_price": "2999.50", "variants-0-purchase_price": "1700.75",
            "colors-TOTAL_FORMS": "0", "colors-INITIAL_FORMS": "0",
        })
        self.assertEqual(response.status_code, 302)
        self.variant.refresh_from_db()
        self.assertEqual({color.pk for color in self.variant.color_components}, {self.color.pk, self.other_color.pk})
        self.assertEqual(self.variant.sell_price, Decimal("2999.50"))
        self.assertEqual(self.variant.purchase_price, Decimal("1700.75"))
        self.assertEqual(self.variant.barcode, "000000000005")
        self.assertEqual(self.product.variants.count(), 1)

    def test_new_variants_get_generated_barcode_and_purchase_price_is_opt_in(self):
        product, variants = create_product_with_variants(
            store=self.store,
            name="Generated barcode item",
            variants=[{
                "color": self.other_color,
                "size": self.size,
                "sell_price": Decimal("2400.00"),
                "purchase_price": Decimal("900.00"),
                "barcode": "999999999999",
            }],
            actor=self.user,
        )

        created = variants[0]
        self.assertNotEqual(created.barcode, "999999999999")
        self.assertTrue(created.barcode.isdigit())
        self.assertEqual(len(created.barcode), 12)
        self.assertIsNone(created.purchase_price)

    def test_existing_variant_barcode_cannot_be_changed(self):
        with self.assertRaises(ConflictError):
            update_variant_details(
                variant=self.variant,
                color=self.color,
                size=self.size,
                sell_price=self.variant.sell_price,
                barcode="111111111111",
                actor=self.user,
            )

        self.variant.refresh_from_db()
        self.assertEqual(self.variant.barcode, "000000000005")

    def test_admin_edit_page_shows_cost_and_disables_barcode_input(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("catalog:product_edit", args=[self.store.id, self.product.id]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Цена закупки")
        self.assertContains(response, "1750.00")
        self.assertContains(response, 'name="variants-0-barcode"')
        self.assertContains(response, "disabled")

    def test_purchase_price_view_permission_does_not_expose_cost_to_non_admin(self):
        employee = get_user_model().objects.create_user(username="catalog-viewer", password="pass12345")
        self.product.owner_admin = employee
        self.product.save(update_fields=["owner_admin"])
        profile = EmployeeProfile.objects.create(
            user=employee,
            business=self.business,
            default_store=self.store,
            is_active=True,
        )
        profile.stores.add(self.store)
        seed_permissions()
        role = create_role(business=self.business, name="Product editor")
        permissions = Permission.objects.filter(code__in=["catalog.variant.manage", "catalog.purchase_price.view"])
        set_role_permissions(role=role, permissions=permissions)
        set_user_roles(user=employee, business=self.business, roles=[role])

        self.client.force_login(employee)
        session = self.client.session
        session["active_store_id"] = self.store.id
        session.save()
        response = self.client.get(reverse("catalog:product_edit", args=[self.store.id, self.product.id]))

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "Цена закупки")
        self.assertNotContains(response, "1750.00")
