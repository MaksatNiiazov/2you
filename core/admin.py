from django.contrib import admin

from core.admin_utils import BusinessScopedAdminMixin
from core.models import Business, Store, Warehouse
from core.services import create_business, create_store, update_business, update_store
from unfold.admin import ModelAdmin


@admin.register(Business)
class BusinessAdmin(BusinessScopedAdminMixin, ModelAdmin):
    required_permission = "users.manage"
    business_field = "id"
    list_display = ("id", "name", "currency_code", "is_active")
    search_fields = ("id", "name")

    def save_model(self, request, obj, form, change):
        if not change:
            created = create_business(
                name=form.cleaned_data["name"],
                currency_code=form.cleaned_data.get("currency_code"),
                actor=request.user,
            )
            obj.pk = created.pk
        else:
            update_business(
                business=obj,
                name=form.cleaned_data.get("name"),
                currency_code=form.cleaned_data.get("currency_code"),
                is_active=form.cleaned_data.get("is_active"),
                actor=request.user,
            )

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Store)
class StoreAdmin(BusinessScopedAdminMixin, ModelAdmin):
    required_permission = "users.manage"
    business_field = "business"
    list_display = ("id", "name", "business", "is_active")
    list_filter = ("business", "is_active")
    search_fields = ("id", "name")

    def save_model(self, request, obj, form, change):
        if not change:
            store, _warehouse = create_store(
                business=form.cleaned_data["business"],
                name=form.cleaned_data["name"],
                address=form.cleaned_data.get("address", ""),
                timezone=form.cleaned_data.get("timezone", ""),
                warehouse_name="Main",
                actor=request.user,
            )
            obj.pk = store.pk
        else:
            update_store(
                store=obj,
                name=form.cleaned_data.get("name"),
                address=form.cleaned_data.get("address"),
                timezone=form.cleaned_data.get("timezone"),
                is_active=form.cleaned_data.get("is_active"),
                actor=request.user,
            )

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Warehouse)
class WarehouseAdmin(BusinessScopedAdminMixin, ModelAdmin):
    required_permission = "users.manage"
    business_field = "store__business"
    list_display = ("id", "store", "name", "is_active")
    list_filter = ("is_active",)
    readonly_fields = ("store", "name", "is_active")

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False

