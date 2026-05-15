from django.contrib import admin
from unfold.admin import ModelAdmin, TabularInline

from core.admin_utils import BusinessScopedAdminMixin
from warehouse.models import Transfer, TransferLine, WriteOff, WriteOffLine


class WriteOffLineInline(TabularInline):
    model = WriteOffLine
    extra = 0
    readonly_fields = ("variant", "qty", "created_at")
    can_delete = False

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(WriteOff)
class WriteOffAdmin(BusinessScopedAdminMixin, ModelAdmin):
    required_permission = "warehouse.writeoff"
    business_field = "store__business"
    list_display = ("id", "store", "warehouse", "reason", "created_by", "created_at")
    list_filter = ("store",)
    search_fields = ("id", "store__name", "lines__variant__barcode", "lines__variant__product__name")
    readonly_fields = ("store", "warehouse", "reason", "created_by", "created_at", "updated_at")
    inlines = [WriteOffLineInline]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


class TransferLineInline(TabularInline):
    model = TransferLine
    extra = 0
    readonly_fields = ("variant", "destination_variant", "qty", "created_at")
    can_delete = False

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(Transfer)
class TransferAdmin(BusinessScopedAdminMixin, ModelAdmin):
    required_permission = "warehouse.transfer"
    business_field = "source_store__business"
    list_display = (
        "id",
        "source_store",
        "destination_store",
        "created_by",
        "created_at",
    )
    list_filter = ("source_store", "destination_store")
    search_fields = (
        "id",
        "source_store__name",
        "destination_store__name",
        "lines__variant__barcode",
        "lines__variant__product__name",
    )
    readonly_fields = (
        "source_store",
        "source_warehouse",
        "destination_store",
        "destination_warehouse",
        "created_by",
        "created_at",
        "updated_at",
    )
    inlines = [TransferLineInline]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
