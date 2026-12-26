from django.conf import settings
from django.db import models

from core.models import Business, Store, Warehouse, TimeStampedModel
from catalog.models import ProductVariant


class Supplier(TimeStampedModel):
    business = models.ForeignKey(Business, on_delete=models.PROTECT, related_name="suppliers")
    name = models.CharField(max_length=255)
    phone = models.CharField(max_length=50, blank=True)
    email = models.EmailField(blank=True)
    notes = models.TextField(blank=True)

    class Meta:
        unique_together = ("business", "name")
        verbose_name = "Поставщик"
        verbose_name_plural = "Поставщики"

    def __str__(self):
        return self.name


class IncomingShipment(TimeStampedModel):
    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        SUBMITTED = "submitted", "Submitted"
        CONFIRMED = "confirmed", "Confirmed"

    store = models.ForeignKey(Store, on_delete=models.PROTECT, related_name="incoming_shipments")
    warehouse = models.ForeignKey(Warehouse, on_delete=models.PROTECT, related_name="incoming_shipments")
    supplier = models.ForeignKey(Supplier, on_delete=models.PROTECT, null=True, blank=True, related_name="incoming_shipments")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.DRAFT)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="created_shipments")
    confirmed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="confirmed_shipments")
    confirmed_at = models.DateTimeField(null=True, blank=True)
    notes = models.TextField(blank=True)

    class Meta:
        verbose_name = "Поступление"
        verbose_name_plural = "Поступления"


class IncomingShipmentLine(TimeStampedModel):
    shipment = models.ForeignKey(IncomingShipment, on_delete=models.CASCADE, related_name="lines")
    variant = models.ForeignKey(ProductVariant, on_delete=models.PROTECT, related_name="incoming_lines")
    qty = models.PositiveIntegerField()
    pending_sell_price = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    purchase_price = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)

    class Meta:
        unique_together = ("shipment", "variant")
        verbose_name = "Строка поступления"
        verbose_name_plural = "Строки поступления"
