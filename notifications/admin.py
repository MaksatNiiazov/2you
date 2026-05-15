from django.contrib import admin

from core.admin_utils import BusinessScopedAdminMixin
from notifications.models import TelegramOutbox
from unfold.admin import ModelAdmin


@admin.register(TelegramOutbox)
class TelegramOutboxAdmin(BusinessScopedAdminMixin, ModelAdmin):
    required_permission = "notifications.receive_all_sales"
    business_field = "receipt__store__business"
    list_display = ("id", "receipt", "recipient_user", "status", "attempts", "created_at")
    list_filter = ("status",)
    search_fields = ("id", "receipt__id", "recipient_user__username")
    readonly_fields = (
        "receipt",
        "recipient_user",
        "payload",
        "status",
        "attempts",
        "last_error",
        "sent_at",
        "created_at",
        "updated_at",
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

