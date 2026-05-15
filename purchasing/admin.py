from django.contrib import admin

from accounts.services import require_permission
from core.admin_utils import BusinessScopedAdminMixin
from purchasing.models import IncomingShipment, IncomingShipmentLine, Supplier
from purchasing.services import (
    confirm_shipment,
    create_shipment,
    delete_shipment_line,
    update_shipment,
    upsert_shipment_line,
)
from unfold.admin import ModelAdmin, TabularInline


@admin.register(Supplier)
class SupplierAdmin(BusinessScopedAdminMixin, ModelAdmin):
    required_permission = "purchasing.shipment.create"
    business_field = "business"
    list_display = ("id", "name", "business", "phone", "email")
    search_fields = ("id", "name", "phone", "email")
    list_filter = ("business",)

    def has_delete_permission(self, request, obj=None):
        return False


class IncomingShipmentLineInline(TabularInline):
    model = IncomingShipmentLine
    extra = 0


@admin.register(IncomingShipment)
class IncomingShipmentAdmin(BusinessScopedAdminMixin, ModelAdmin):
    required_permission = "purchasing.shipment.create"
    business_field = "store__business"
    list_display = ("id", "store", "warehouse", "supplier", "status", "created_at")
    list_filter = ("store", "status")
    search_fields = ("id", "supplier__name")
    inlines = [IncomingShipmentLineInline]
    actions = ["confirm_selected"]

    def has_delete_permission(self, request, obj=None):
        return False

    def save_model(self, request, obj, form, change):
        if not change:
            shipment = create_shipment(
                store=form.cleaned_data["store"],
                warehouse=form.cleaned_data["warehouse"],
                supplier=form.cleaned_data.get("supplier"),
                created_by=request.user,
                notes=form.cleaned_data.get("notes", ""),
            )
            obj.pk = shipment.pk
        else:
            update_shipment(
                shipment=obj,
                supplier=form.cleaned_data.get("supplier"),
                notes=form.cleaned_data.get("notes"),
                actor=request.user,
            )

    def save_formset(self, request, form, formset, change):
        if formset.model is IncomingShipmentLine:
            for formset_form in formset.forms:
                if not formset_form.has_changed():
                    continue
                if formset_form.cleaned_data.get("DELETE"):
                    if formset_form.instance.pk:
                        delete_shipment_line(line=formset_form.instance, actor=request.user)
                    continue
                upsert_shipment_line(
                    shipment=form.instance,
                    variant=formset_form.cleaned_data["variant"],
                    qty=formset_form.cleaned_data["qty"],
                    purchase_price=formset_form.cleaned_data.get("purchase_price"),
                    actor=request.user,
                )
        else:
            super().save_formset(request, form, formset, change)

    def confirm_selected(self, request, queryset):
        for shipment in queryset:
            require_permission(request.user, shipment.store.business, "purchasing.shipment.confirm")
            confirm_shipment(shipment=shipment, actor=request.user)
        self.message_user(request, "Selected shipments confirmed.")

    confirm_selected.short_description = "Confirm selected shipments"


@admin.register(IncomingShipmentLine)
class IncomingShipmentLineAdmin(BusinessScopedAdminMixin, ModelAdmin):
    required_permission = "purchasing.shipment.create"
    business_field = "shipment__store__business"
    list_display = ("id", "shipment", "variant", "qty", "purchase_price")
    list_filter = ("shipment__store",)
    search_fields = ("id", "variant__barcode", "variant__product__name")
    readonly_fields = ("shipment", "variant", "qty", "purchase_price")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

