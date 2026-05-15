from django.contrib import admin

from accounts.services import require_permission
from core.admin_utils import BusinessScopedAdminMixin
from inventory.models import InventorySession, InventorySessionItem
from inventory.services import accept_session, reject_session
from unfold.admin import ModelAdmin, TabularInline


class InventorySessionItemInline(TabularInline):
    model = InventorySessionItem
    extra = 0
    readonly_fields = ("variant", "expected_qty", "counted_qty", "difference_qty")
    can_delete = False

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(InventorySession)
class InventorySessionAdmin(BusinessScopedAdminMixin, ModelAdmin):
    required_permission = "inventory.session.accept"
    business_field = "store__business"
    list_display = ("id", "store", "warehouse", "status", "created_by", "created_at")
    list_filter = ("store", "status")
    search_fields = ("id", "store__name")
    inlines = [InventorySessionItemInline]
    actions = ["accept_selected", "reject_selected"]

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def accept_selected(self, request, queryset):
        for session in queryset:
            require_permission(request.user, session.store.business, "inventory.session.accept")
            accept_session(session=session, actor=request.user)
        self.message_user(request, "Selected sessions accepted.")

    def reject_selected(self, request, queryset):
        for session in queryset:
            require_permission(request.user, session.store.business, "inventory.session.reject")
            reject_session(session=session, actor=request.user, reason="Rejected via admin")
        self.message_user(request, "Selected sessions rejected.")

    accept_selected.short_description = "Accept selected sessions"
    reject_selected.short_description = "Reject selected sessions"


@admin.register(InventorySessionItem)
class InventorySessionItemAdmin(BusinessScopedAdminMixin, ModelAdmin):
    required_permission = "inventory.session.accept"
    business_field = "session__store__business"
    list_display = ("id", "session", "variant", "expected_qty", "counted_qty", "difference_qty")
    list_filter = ("session__store",)
    search_fields = ("id", "variant__barcode", "variant__product__name")
    readonly_fields = ("session", "variant", "expected_qty", "counted_qty", "difference_qty")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

