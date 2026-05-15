from django.conf import settings
from django.db import models


def get_default_currency_code():
    return getattr(settings, "DEFAULT_CURRENCY_CODE", "KGS")


class TimeStampedModel(models.Model):
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class Business(TimeStampedModel):
    name = models.CharField(max_length=255)
    currency_code = models.CharField(max_length=3, default=get_default_currency_code)
    is_active = models.BooleanField(default=True)

    class Meta:
        verbose_name = "Бизнес"
        verbose_name_plural = "Бизнесы"

    def __str__(self):
        return self.name


class Store(TimeStampedModel):
    business = models.ForeignKey(Business, on_delete=models.PROTECT, related_name="stores")
    name = models.CharField(max_length=255)
    address = models.CharField(max_length=255, blank=True)
    timezone = models.CharField(max_length=64, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        verbose_name = "Магазин"
        verbose_name_plural = "Магазины"

    def __str__(self):
        return f"{self.business.name} - {self.name}"


class Warehouse(TimeStampedModel):
    store = models.OneToOneField(Store, on_delete=models.PROTECT, related_name="warehouse")
    name = models.CharField(max_length=255, default="Main")
    is_active = models.BooleanField(default=True)

    class Meta:
        verbose_name = "Склад"
        verbose_name_plural = "Склады"

    def __str__(self):
        return f"{self.store.name} Warehouse"
