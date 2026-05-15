from django.conf import settings
from django.db import models

from core.models import Store, Warehouse, TimeStampedModel
from catalog.models import ProductVariant


class WriteOff(TimeStampedModel):
    store = models.ForeignKey(Store, on_delete=models.PROTECT, related_name="writeoffs")
    warehouse = models.ForeignKey(Warehouse, on_delete=models.PROTECT, related_name="writeoffs")
    reason = models.TextField()
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="writeoffs")

    class Meta:
        verbose_name = "Списание"
        verbose_name_plural = "Списания"


class WriteOffLine(TimeStampedModel):
    writeoff = models.ForeignKey(WriteOff, on_delete=models.CASCADE, related_name="lines")
    variant = models.ForeignKey(ProductVariant, on_delete=models.PROTECT, related_name="writeoff_lines")
    qty = models.PositiveIntegerField()

    class Meta:
        unique_together = ("writeoff", "variant")
        verbose_name = "Строка списания"
        verbose_name_plural = "Строки списания"


class Transfer(TimeStampedModel):
    source_store = models.ForeignKey(Store, on_delete=models.PROTECT, related_name="outgoing_transfers")
    source_warehouse = models.ForeignKey(Warehouse, on_delete=models.PROTECT, related_name="outgoing_transfers")
    destination_store = models.ForeignKey(Store, on_delete=models.PROTECT, related_name="incoming_transfers")
    destination_warehouse = models.ForeignKey(Warehouse, on_delete=models.PROTECT, related_name="incoming_transfers")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="transfers")

    class Meta:
        verbose_name = "Перемещение"
        verbose_name_plural = "Перемещения"


class TransferLine(TimeStampedModel):
    transfer = models.ForeignKey(Transfer, on_delete=models.CASCADE, related_name="lines")
    variant = models.ForeignKey(ProductVariant, on_delete=models.PROTECT, related_name="transfer_lines")
    destination_variant = models.ForeignKey(
        ProductVariant,
        on_delete=models.PROTECT,
        related_name="incoming_transfer_lines",
    )
    qty = models.PositiveIntegerField()

    class Meta:
        unique_together = ("transfer", "variant", "destination_variant")
        verbose_name = "Строка перемещения"
        verbose_name_plural = "Строки перемещения"
