from django.contrib import admin

from core.admin_utils import BusinessScopedAdminMixin
from pos.models import (
    CashDeskSession,
    ReceiptCancellation,
    Refund,
    RefundItem,
    RefundPayment,
    SaleItem,
    SalePayment,
    SaleReceipt,
)
from unfold.admin import ModelAdmin, TabularInline

class SaleItemInline(TabularInline):
    model = SaleItem
    extra = 0
    readonly_fields = (
        "variant",
        "qty",
        "unit_price",
        "line_discount_type",
        "line_discount_value",
        "line_discount_amount",
        "receipt_discount_amount",
        "line_total",
    )
    can_delete = False

    def has_add_permission(self, request, obj=None):
        return False


class RefundItemInline(TabularInline):
    model = RefundItem
    extra = 0
    readonly_fields = ("sale_item", "qty", "amount")
    can_delete = False

    def has_add_permission(self, request, obj=None):
        return False


class SalePaymentInline(TabularInline):
    model = SalePayment
    extra = 0
    readonly_fields = ("payment_method", "amount")
    can_delete = False

    def has_add_permission(self, request, obj=None):
        return False


class RefundPaymentInline(TabularInline):
    model = RefundPayment
    extra = 0
    readonly_fields = ("payment_method", "amount")
    can_delete = False

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(CashDeskSession)
class CashDeskSessionAdmin(BusinessScopedAdminMixin, ModelAdmin):
    required_permission = "pos.cashdesk.open"
    business_field = "store__business"
    list_display = ("id", "store", "status", "opened_by", "opened_at", "closed_at")
    list_filter = ("store", "status")
    search_fields = ("id", "store__name", "opened_by__username")
    readonly_fields = ("store", "status", "opened_by", "opened_at", "closed_by", "closed_at")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(SaleReceipt)
class SaleReceiptAdmin(BusinessScopedAdminMixin, ModelAdmin):
    required_permission = "pos.sale.create"
    business_field = "store__business"
    list_display = ("id", "store", "cashier", "total_amount", "discount_amount", "status", "created_at")
    list_filter = ("store", "status")
    search_fields = ("id", "cashier__username")
    inlines = [SaleItemInline, SalePaymentInline]
    readonly_fields = (
        "store",
        "cash_desk",
        "cashier",
        "total_amount",
        "discount_type",
        "discount_value",
        "discount_amount",
        "status",
        "created_at",
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Refund)
class RefundAdmin(BusinessScopedAdminMixin, ModelAdmin):
    required_permission = "pos.refund.create"
    business_field = "receipt__store__business"
    list_display = ("id", "receipt", "type", "total_amount", "created_by", "created_at")
    list_filter = ("type",)
    search_fields = ("id", "receipt__id", "created_by__username")
    inlines = [RefundItemInline, RefundPaymentInline]
    readonly_fields = ("receipt", "type", "created_by", "total_amount", "created_at")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(ReceiptCancellation)
class ReceiptCancellationAdmin(BusinessScopedAdminMixin, ModelAdmin):
    required_permission = "pos.cancel.create"
    business_field = "receipt__store__business"
    list_display = ("id", "receipt", "created_by", "created_at")
    search_fields = ("id", "receipt__id", "created_by__username")
    readonly_fields = ("receipt", "created_by", "reason", "created_at")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(SaleItem)
class SaleItemAdmin(BusinessScopedAdminMixin, ModelAdmin):
    required_permission = "pos.sale.create"
    business_field = "receipt__store__business"
    list_display = ("id", "receipt", "variant", "qty", "unit_price", "line_total")
    list_filter = ("receipt__store",)
    search_fields = ("id", "variant__barcode", "variant__product__name")
    readonly_fields = (
        "receipt",
        "variant",
        "qty",
        "unit_price",
        "line_discount_type",
        "line_discount_value",
        "line_discount_amount",
        "receipt_discount_amount",
        "line_total",
        "created_at",
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(SalePayment)
class SalePaymentAdmin(BusinessScopedAdminMixin, ModelAdmin):
    required_permission = "pos.sale.create"
    business_field = "receipt__store__business"
    list_display = ("id", "receipt", "payment_method", "amount", "created_at")
    list_filter = ("payment_method", "receipt__store")
    search_fields = ("id", "receipt__id")
    readonly_fields = ("receipt", "payment_method", "amount", "created_at")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(RefundItem)
class RefundItemAdmin(BusinessScopedAdminMixin, ModelAdmin):
    required_permission = "pos.refund.create"
    business_field = "refund__receipt__store__business"
    list_display = ("id", "refund", "sale_item", "qty", "amount")
    list_filter = ("refund__receipt__store",)
    search_fields = ("id", "sale_item__variant__barcode")
    readonly_fields = ("refund", "sale_item", "qty", "amount", "created_at")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(RefundPayment)
class RefundPaymentAdmin(BusinessScopedAdminMixin, ModelAdmin):
    required_permission = "pos.refund.create"
    business_field = "refund__receipt__store__business"
    list_display = ("id", "refund", "payment_method", "amount", "created_at")
    list_filter = ("payment_method",)
    search_fields = ("id", "refund__id")
    readonly_fields = ("refund", "payment_method", "amount", "created_at")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

