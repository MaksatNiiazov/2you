from django.conf import settings
from django.db import models
from django.core.validators import MinValueValidator

from core.models import Business, Store, TimeStampedModel


class Color(TimeStampedModel):
    business = models.ForeignKey(Business, on_delete=models.PROTECT, related_name="colors")
    name = models.CharField(max_length=50)
    code = models.CharField(max_length=30, blank=True)

    class Meta:
        unique_together = ("business", "name")
        verbose_name = "Цвет"
        verbose_name_plural = "Цвета"

    def __str__(self):
        return self.name


class Size(TimeStampedModel):
    business = models.ForeignKey(Business, on_delete=models.PROTECT, related_name="sizes")
    name = models.CharField(max_length=50)
    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        unique_together = ("business", "name")
        verbose_name = "Размер"
        verbose_name_plural = "Размеры"

    def __str__(self):
        return self.name


class Product(TimeStampedModel):
    business = models.ForeignKey(Business, on_delete=models.PROTECT, related_name="products")
    name = models.CharField(max_length=255)
    description = models.TextField(blank=True)
    owner_admin = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        verbose_name = "Товар"
        verbose_name_plural = "Товары"

    def __str__(self):
        return self.name


class ProductVariant(TimeStampedModel):
    store = models.ForeignKey(Store, on_delete=models.PROTECT, related_name="variants")
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="variants")
    color = models.ForeignKey(Color, on_delete=models.PROTECT, related_name="variants")
    size = models.ForeignKey(Size, on_delete=models.PROTECT, related_name="variants")
    barcode = models.CharField(max_length=64, unique=True)
    sell_price = models.DecimalField(max_digits=12, decimal_places=2, validators=[MinValueValidator(0)])
    purchase_price = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True, validators=[MinValueValidator(0)])
    on_hand_qty = models.IntegerField(default=0, validators=[MinValueValidator(0)])
    is_active = models.BooleanField(default=True)

    class Meta:
        unique_together = ("store", "product", "color", "size")
        constraints = [
            models.CheckConstraint(condition=models.Q(on_hand_qty__gte=0), name="catalog_variant_stock_nonnegative"),
            models.CheckConstraint(condition=models.Q(sell_price__gte=0), name="catalog_variant_sell_nonnegative"),
            models.CheckConstraint(condition=models.Q(purchase_price__isnull=True) | models.Q(purchase_price__gte=0), name="catalog_variant_purchase_nonnegative"),
        ]
        verbose_name = "Вариант товара"
        verbose_name_plural = "Варианты товара"

    def __str__(self):
        return f"{self.product.name} {self.color.name} {self.size.name}"


class BarcodeSequence(TimeStampedModel):
    key = models.CharField(max_length=50, unique=True)
    next_value = models.BigIntegerField(default=1)

    class Meta:
        verbose_name = "Счетчик штрихкодов"
        verbose_name_plural = "Счетчики штрихкодов"


class ProductImage(TimeStampedModel):
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="images")
    image = models.ImageField(upload_to="products/")
    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        verbose_name = "Изображение товара"
        verbose_name_plural = "Изображения товара"


class ProductColorImageSet(TimeStampedModel):
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="color_image_sets")
    color = models.ForeignKey(Color, on_delete=models.PROTECT, related_name="color_image_sets")
    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        unique_together = ("product", "color")
        verbose_name = "Набор изображений по цвету"
        verbose_name_plural = "Наборы изображений по цвету"


class ProductColorImage(TimeStampedModel):
    image_set = models.ForeignKey(ProductColorImageSet, on_delete=models.CASCADE, related_name="images")
    image = models.ImageField(upload_to="products/colors/")
    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        verbose_name = "Изображение цвета"
        verbose_name_plural = "Изображения цвета"


class PriceHistory(TimeStampedModel):
    class PriceType(models.TextChoices):
        SELL = "sell", "Sell"
        PURCHASE = "purchase", "Purchase"

    variant = models.ForeignKey(ProductVariant, on_delete=models.CASCADE, related_name="price_history")
    price_type = models.CharField(max_length=20, choices=PriceType.choices)
    old_price = models.DecimalField(max_digits=12, decimal_places=2)
    new_price = models.DecimalField(max_digits=12, decimal_places=2)
    changed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True)
    changed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "История цен"
        verbose_name_plural = "История цен"


class StorePriceTagState(TimeStampedModel):
    store = models.OneToOneField(Store, on_delete=models.CASCADE, related_name="price_tag_state")
    selected_template = models.ForeignKey(
        "PriceTagTemplate",
        on_delete=models.SET_NULL,
        related_name="selected_in_states",
        null=True,
        blank=True,
    )
    settings = models.JSONField(default=dict, blank=True)
    tags = models.JSONField(default=dict, blank=True)
    limits = models.JSONField(default=dict, blank=True)

    class Meta:
        verbose_name = "Состояние ценников магазина"
        verbose_name_plural = "Состояния ценников магазинов"


class PriceTagTemplate(TimeStampedModel):
    store = models.ForeignKey(Store, on_delete=models.CASCADE, related_name="price_tag_templates")
    name = models.CharField(max_length=120)
    settings = models.JSONField(default=dict, blank=True)

    class Meta:
        verbose_name = "Шаблон ценника"
        verbose_name_plural = "Шаблоны ценников"
        ordering = ("name", "id")

    def __str__(self):
        return f"{self.store.name} - {self.name}"
