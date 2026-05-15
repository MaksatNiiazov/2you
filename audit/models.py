from django.conf import settings
from django.db import models

from core.models import Business, Store, Warehouse, TimeStampedModel
from catalog.models import ProductVariant


class StockMovement(TimeStampedModel):
    class Reason(models.TextChoices):
        SALE = "sale", "Sale"
        REFUND = "refund", "Refund"
        CANCELLATION = "cancellation", "Cancellation"
        PURCHASE = "purchase", "Incoming"
        INVENTORY_ADJUST = "inventory_adjust", "Inventory Adjustment"
        CORRECTION = "correction", "Correction"
        WRITE_OFF = "write_off", "Write-Off"
        TRANSFER_OUT = "transfer_out", "Transfer Out"
        TRANSFER_IN = "transfer_in", "Transfer In"

    variant = models.ForeignKey(ProductVariant, on_delete=models.PROTECT, related_name="stock_movements")
    store = models.ForeignKey(Store, on_delete=models.PROTECT, related_name="stock_movements")
    warehouse = models.ForeignKey(Warehouse, on_delete=models.PROTECT, related_name="stock_movements")
    delta = models.IntegerField()
    reason = models.CharField(max_length=30, choices=Reason.choices)
    ref_type = models.CharField(max_length=50, blank=True)
    ref_id = models.CharField(max_length=64, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True)

    class Meta:
        verbose_name = "Движение товара"
        verbose_name_plural = "Движения товара"


class AuditLog(TimeStampedModel):
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True)
    business = models.ForeignKey(Business, on_delete=models.PROTECT, null=True, blank=True)
    action = models.CharField(max_length=100)
    entity_type = models.CharField(max_length=100)
    entity_id = models.CharField(max_length=64)
    before = models.JSONField(null=True, blank=True)
    after = models.JSONField(null=True, blank=True)
    metadata = models.JSONField(null=True, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=["entity_type", "entity_id"]),
            models.Index(fields=["action"]),
        ]
        verbose_name = "Журнал аудита"
        verbose_name_plural = "Журнал аудита"
