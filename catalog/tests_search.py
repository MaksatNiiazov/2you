from decimal import Decimal

from django.test import TestCase

from catalog.models import Color, Product, ProductVariant, Size
from catalog.services import search_variants, update_product
from core.models import Business, Store


class ProductNameSearchTests(TestCase):
    def setUp(self):
        self.business = Business.objects.create(name="Бизнес")
        self.store = Store.objects.create(business=self.business, name="Магазин")
        product = Product.objects.create(business=self.business, name="Футболка Everyday")
        ProductVariant.objects.create(
            store=self.store,
            product=product,
            color=Color.objects.create(business=self.business, name="Молочный"),
            size=Size.objects.create(business=self.business, name="M"),
            barcode="123456789012",
            sell_price=Decimal("990.00"),
        )
        self.product = product

    def test_cyrillic_product_search_ignores_case(self):
        for query in ("футболка", "ФУТБОЛКА", "ФуТбОлКа"):
            with self.subTest(query=query):
                self.assertEqual(search_variants(store=self.store, query=query).count(), 1)

    def test_product_name_updates_refresh_normalized_search_value(self):
        update_product(product=self.product, name="Свитшот Urban")

        self.assertEqual(search_variants(store=self.store, query="СВИТШОТ").count(), 1)
        self.assertEqual(search_variants(store=self.store, query="футболка").count(), 0)
