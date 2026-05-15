from django.conf import settings
from django.db import models

from core.models import TimeStampedModel
from pos.models import SaleReceipt


class TelegramOutbox(TimeStampedModel):
    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        SENT = "sent", "Sent"
        FAILED = "failed", "Failed"

    receipt = models.ForeignKey(SaleReceipt, on_delete=models.CASCADE, related_name="telegram_outbox")
    recipient_user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="telegram_messages")
    payload = models.JSONField()
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    attempts = models.PositiveIntegerField(default=0)
    last_error = models.TextField(blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = "Очередь Telegram"
        verbose_name_plural = "Очередь Telegram"
