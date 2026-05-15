from django.conf import settings
from django.db import models

from core.models import Store, Warehouse, TimeStampedModel
from catalog.models import ProductVariant


class InventorySession(TimeStampedModel):
    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        COUNTING = "counting", "Counting"
        SUBMITTED = "submitted", "Submitted"
        ACCEPTED = "accepted", "Accepted"
        REJECTED = "rejected", "Rejected"

    store = models.ForeignKey(Store, on_delete=models.PROTECT, related_name="inventory_sessions")
    warehouse = models.ForeignKey(Warehouse, on_delete=models.PROTECT, related_name="inventory_sessions")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.DRAFT)
    snapshot_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="inventory_sessions")
    accepted_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="accepted_inventory_sessions")
    accepted_at = models.DateTimeField(null=True, blank=True)
    rejected_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="rejected_inventory_sessions")
    rejected_at = models.DateTimeField(null=True, blank=True)
    notes = models.TextField(blank=True)

    class Meta:
        verbose_name = "Сессия инвентаризации"
        verbose_name_plural = "Сессии инвентаризации"


class InventorySessionItem(TimeStampedModel):
    session = models.ForeignKey(InventorySession, on_delete=models.CASCADE, related_name="items")
    variant = models.ForeignKey(ProductVariant, on_delete=models.PROTECT, related_name="inventory_items")
    expected_qty = models.PositiveIntegerField(default=0)
    counted_qty = models.PositiveIntegerField(default=0)
    difference_qty = models.IntegerField(default=0)

    class Meta:
        unique_together = ("session", "variant")
        verbose_name = "Позиция инвентаризации"
        verbose_name_plural = "Позиции инвентаризации"
