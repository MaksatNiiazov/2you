from django.conf import settings
from django.db import models
from django.db.models import Q

from core.models import Store, TimeStampedModel
from catalog.models import ProductVariant


class CashDeskSession(TimeStampedModel):
    class Status(models.TextChoices):
        OPEN = "open", "Открыта"
        CLOSED = "closed", "Закрыта"

    store = models.ForeignKey(Store, on_delete=models.PROTECT, related_name="cash_desks")
    opened_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="opened_cash_desks")
    opened_at = models.DateTimeField(auto_now_add=True)
    closed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="closed_cash_desks")
    closed_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.OPEN)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["store"],
                condition=Q(status="open"),
                name="unique_open_cashdesk_per_store",
            )
        ]
        verbose_name = "Смена кассы"
        verbose_name_plural = "Смены кассы"


class SaleReceipt(TimeStampedModel):
    class DiscountType(models.TextChoices):
        NONE = "none", "Без скидки"
        PERCENTAGE = "percentage", "Процент"
        FIXED = "fixed", "Фиксированная"

    class Status(models.TextChoices):
        COMPLETED = "completed", "Завершен"
        CANCELLED = "cancelled", "Отменен"
        REFUNDED = "refunded", "Возврат"

    store = models.ForeignKey(Store, on_delete=models.PROTECT, related_name="receipts")
    cash_desk = models.ForeignKey(
        CashDeskSession,
        on_delete=models.PROTECT,
        related_name="receipts",
        null=True,
        blank=True,
    )
    cashier = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="receipts")
    total_amount = models.DecimalField(max_digits=12, decimal_places=2)
    discount_type = models.CharField(max_length=20, choices=DiscountType.choices, default=DiscountType.NONE)
    discount_value = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    discount_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.COMPLETED)
    idempotency_key = models.CharField(max_length=64, null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["store", "cashier", "idempotency_key"], name="unique_sale_request")
        ]
        verbose_name = "Чек продажи"
        verbose_name_plural = "Чеки продаж"


class SalePayment(TimeStampedModel):
    class PaymentMethod(models.TextChoices):
        CASH = "cash", "Наличные"
        CARD = "card", "Карта"
        ONLINE = "online", "Онлайн / QR"

    receipt = models.ForeignKey(SaleReceipt, on_delete=models.CASCADE, related_name="payments")
    payment_method = models.CharField(max_length=10, choices=PaymentMethod.choices)
    amount = models.DecimalField(max_digits=12, decimal_places=2)

    class Meta:
        verbose_name = "Оплата продажи"
        verbose_name_plural = "Оплаты продаж"


class SaleItem(TimeStampedModel):
    class DiscountType(models.TextChoices):
        NONE = "none", "Без скидки"
        PERCENTAGE = "percentage", "Процент"
        FIXED = "fixed", "Фиксированная"

    receipt = models.ForeignKey(SaleReceipt, on_delete=models.CASCADE, related_name="items")
    variant = models.ForeignKey(ProductVariant, on_delete=models.PROTECT, related_name="sale_items")
    qty = models.PositiveIntegerField()
    unit_price = models.DecimalField(max_digits=12, decimal_places=2)
    # NULL means the historical cost is unknown; never substitute today's cost.
    unit_cost = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    line_discount_type = models.CharField(max_length=20, choices=DiscountType.choices, default=DiscountType.NONE)
    line_discount_value = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    line_discount_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    receipt_discount_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    line_total = models.DecimalField(max_digits=12, decimal_places=2)

    class Meta:
        verbose_name = "Позиция продажи"
        verbose_name_plural = "Позиции продаж"


class Refund(TimeStampedModel):
    class RefundType(models.TextChoices):
        FULL = "full", "Полный"
        PARTIAL = "partial", "Частичный"

    receipt = models.ForeignKey(SaleReceipt, on_delete=models.PROTECT, related_name="refunds")
    type = models.CharField(max_length=10, choices=RefundType.choices)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="refunds")
    total_amount = models.DecimalField(max_digits=12, decimal_places=2)
    idempotency_key = models.CharField(max_length=64, null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["receipt", "idempotency_key"], name="unique_refund_request")
        ]
        verbose_name = "Возврат"
        verbose_name_plural = "Возвраты"


class RefundPayment(TimeStampedModel):
    class PaymentMethod(models.TextChoices):
        CASH = "cash", "Наличные"
        CARD = "card", "Карта"
        ONLINE = "online", "Онлайн / QR"

    refund = models.ForeignKey(Refund, on_delete=models.CASCADE, related_name="payments")
    payment_method = models.CharField(max_length=10, choices=PaymentMethod.choices)
    amount = models.DecimalField(max_digits=12, decimal_places=2)

    class Meta:
        verbose_name = "Оплата возврата"
        verbose_name_plural = "Оплаты возвратов"


class RefundItem(TimeStampedModel):
    refund = models.ForeignKey(Refund, on_delete=models.CASCADE, related_name="items")
    sale_item = models.ForeignKey(SaleItem, on_delete=models.PROTECT, related_name="refund_items")
    qty = models.PositiveIntegerField()
    amount = models.DecimalField(max_digits=12, decimal_places=2)

    class Meta:
        verbose_name = "Позиция возврата"
        verbose_name_plural = "Позиции возвратов"


class ReceiptCancellation(TimeStampedModel):
    receipt = models.OneToOneField(SaleReceipt, on_delete=models.PROTECT, related_name="cancellation")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="receipt_cancellations")
    reason = models.TextField(blank=True)
    idempotency_key = models.CharField(max_length=64, null=True, blank=True)

    class Meta:
        verbose_name = "Отмена чека"
        verbose_name_plural = "Отмены чеков"


class CashDrawer(TimeStampedModel):
    store = models.OneToOneField(Store, on_delete=models.PROTECT, related_name="cash_drawer")
    # Null means that cash carries over until the administrator enables a reset.
    next_reset = models.DateField(null=True, blank=True)


class CashReset(TimeStampedModel):
    store = models.ForeignKey(Store, on_delete=models.PROTECT, related_name="cash_resets")
    day = models.DateField()
    opening_before_reset = models.DecimalField(max_digits=20, decimal_places=2)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["store", "day"], name="unique_cash_reset_per_day")
        ]
