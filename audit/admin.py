from django.contrib import admin
from unfold.admin import ModelAdmin

from audit.models import AuditLog, StockMovement
from core.admin_utils import BusinessScopedAdminMixin


@admin.register(AuditLog)
class AuditLogAdmin(BusinessScopedAdminMixin, ModelAdmin):
    required_permission = "admin.access"
    business_field = "business"
    list_display = ("id", "action", "entity_type", "entity_id", "actor", "created_at")
    list_filter = ("action",)
    search_fields = ("id", "entity_type", "entity_id")
    readonly_fields = (
        "actor",
        "business",
        "action",
        "entity_type",
        "entity_id",
        "before",
        "after",
        "metadata",
        "created_at",
        "updated_at",
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(StockMovement)
class StockMovementAdmin(BusinessScopedAdminMixin, ModelAdmin):
    required_permission = "admin.access"
    business_field = "store__business"
    list_display = ("id", "variant", "store", "delta", "reason", "created_at")
    list_filter = ("reason", "store")
    search_fields = ("id", "variant__barcode")
    readonly_fields = (
        "variant",
        "store",
        "warehouse",
        "delta",
        "reason",
        "ref_type",
        "ref_id",
        "created_by",
        "created_at",
        "updated_at",
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

