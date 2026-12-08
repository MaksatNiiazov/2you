from django.contrib import admin
from unfold.admin import ModelAdmin

from catalog.models import (
    BarcodeSequence,
    Color,
    PrintPattern,
    PriceHistory,
    Product,
    ProductColorImage,
    ProductColorImageSet,
    ProductImage,
    ProductVariant,
    Size,
)
from catalog.services import (
    create_color,
    create_color_image,
    create_color_image_set,
    create_print_pattern,
    create_product,
    create_product_image,
    create_size,
    create_variant,
    delete_color_image,
    delete_color_image_set,
    delete_product_image,
    update_color,
    update_color_image,
    update_color_image_set,
    update_product,
    update_product_image,
    update_purchase_price,
    update_print_pattern,
    update_sell_price,
    update_size,
    update_variant_status,
)
from core.admin_utils import BusinessScopedAdminMixin


@admin.register(Color)
class ColorAdmin(BusinessScopedAdminMixin, ModelAdmin):
    required_permission = "catalog.variant.manage"
    business_field = "business"
    list_display = ("id", "name", "business", "code", "is_component")
    list_filter = ("business", "is_component")
    search_fields = ("id", "name", "code")
    readonly_fields = ("is_component",)

    def save_model(self, request, obj, form, change):
        if not change:
            color = create_color(
                business=form.cleaned_data["business"],
                name=form.cleaned_data["name"],
                code=form.cleaned_data.get("code", ""),
                actor=request.user,
            )
            obj.pk = color.pk
        else:
            update_color(
                color=obj,
                name=form.cleaned_data.get("name"),
                code=form.cleaned_data.get("code"),
                actor=request.user,
            )

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(PrintPattern)
class PrintPatternAdmin(BusinessScopedAdminMixin, ModelAdmin):
    required_permission = "catalog.variant.manage"
    business_field = "business"
    list_display = ("id", "name", "business")
    list_filter = ("business",)
    search_fields = ("id", "name")

    def save_model(self, request, obj, form, change):
        if not change:
            pattern = create_print_pattern(
                business=form.cleaned_data["business"],
                name=form.cleaned_data["name"],
                actor=request.user,
            )
            obj.pk = pattern.pk
        else:
            update_print_pattern(print_pattern=obj, name=form.cleaned_data.get("name"), actor=request.user)

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Size)
class SizeAdmin(BusinessScopedAdminMixin, ModelAdmin):
    required_permission = "catalog.variant.manage"
    business_field = "business"
    list_display = ("id", "name", "business", "sort_order")
    list_filter = ("business",)
    search_fields = ("id", "name")

    def save_model(self, request, obj, form, change):
        if not change:
            size = create_size(
                business=form.cleaned_data["business"],
                name=form.cleaned_data["name"],
                sort_order=form.cleaned_data.get("sort_order", 0),
                actor=request.user,
            )
            obj.pk = size.pk
        else:
            update_size(
                size=obj,
                name=form.cleaned_data.get("name"),
                sort_order=form.cleaned_data.get("sort_order"),
                actor=request.user,
            )

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Product)
class ProductAdmin(BusinessScopedAdminMixin, ModelAdmin):
    required_permission = "catalog.product.manage"
    business_field = "business"
    list_display = ("id", "name", "business", "owner_admin", "is_active")
    list_filter = ("business", "is_active")
    search_fields = ("id", "name")

    def save_model(self, request, obj, form, change):
        if not change:
            product = create_product(
                business=form.cleaned_data["business"],
                name=form.cleaned_data["name"],
                description=form.cleaned_data.get("description", ""),
                owner_admin=form.cleaned_data.get("owner_admin"),
                actor=request.user,
            )
            obj.pk = product.pk
        else:
            update_product(
                product=obj,
                name=form.cleaned_data.get("name"),
                description=form.cleaned_data.get("description"),
                owner_admin=form.cleaned_data.get("owner_admin"),
                is_active=form.cleaned_data.get("is_active"),
                actor=request.user,
            )

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(ProductVariant)
class ProductVariantAdmin(BusinessScopedAdminMixin, ModelAdmin):
    required_permission = "catalog.variant.manage"
    business_field = "store__business"
    list_display = ("id", "product", "article", "color_label", "print_pattern", "size", "store", "barcode", "sell_price", "on_hand_qty", "is_active")
    list_filter = ("store", "is_active")
    search_fields = ("id", "barcode", "article", "product__name", "color__name", "additional_colors__name", "print_pattern__name")

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "color":
            kwargs["queryset"] = Color.objects.filter(is_component=True)
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def formfield_for_manytomany(self, db_field, request, **kwargs):
        if db_field.name == "additional_colors":
            kwargs["queryset"] = Color.objects.filter(is_component=True)
        return super().formfield_for_manytomany(db_field, request, **kwargs)

    def get_readonly_fields(self, request, obj=None):
        fields = list(super().get_readonly_fields(request, obj))
        if "on_hand_qty" not in fields:
            fields.append("on_hand_qty")
        if obj:
            for field in ("barcode", "article", "source_name", "minimum_sell_price", "source_data", "store", "product", "color", "additional_colors", "print_pattern", "size"):
                if field not in fields:
                    fields.append(field)
        return fields

    def save_model(self, request, obj, form, change):
        if not change:
            variant = create_variant(
                store=form.cleaned_data["store"],
                product=form.cleaned_data["product"],
                color=form.cleaned_data["color"],
                colors=[form.cleaned_data["color"], *form.cleaned_data.get("additional_colors", [])],
                print_pattern=form.cleaned_data.get("print_pattern"),
                size=form.cleaned_data["size"],
                sell_price=form.cleaned_data["sell_price"],
                purchase_price=form.cleaned_data.get("purchase_price"),
                barcode=form.cleaned_data.get("barcode") or None,
                actor=request.user,
            )
            obj.pk = variant.pk
        else:
            update_sell_price(variant=obj, new_price=form.cleaned_data.get("sell_price"), actor=request.user)
            update_purchase_price(variant=obj, new_price=form.cleaned_data.get("purchase_price"), actor=request.user)
            update_variant_status(variant=obj, is_active=form.cleaned_data.get("is_active"), actor=request.user)

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(ProductImage)
class ProductImageAdmin(BusinessScopedAdminMixin, ModelAdmin):
    required_permission = "catalog.image.manage"
    business_field = "product__business"
    list_display = ("id", "product", "sort_order")
    search_fields = ("id", "product__name")

    def save_model(self, request, obj, form, change):
        if not change:
            image = create_product_image(
                product=form.cleaned_data["product"],
                image=form.cleaned_data["image"],
                sort_order=form.cleaned_data.get("sort_order", 0),
                actor=request.user,
            )
            obj.pk = image.pk
        else:
            update_product_image(
                product_image=obj,
                sort_order=form.cleaned_data.get("sort_order"),
                actor=request.user,
            )

    def delete_model(self, request, obj):
        delete_product_image(product_image=obj, actor=request.user)

    def delete_queryset(self, request, queryset):
        for obj in queryset:
            delete_product_image(product_image=obj, actor=request.user)


@admin.register(ProductColorImageSet)
class ProductColorImageSetAdmin(BusinessScopedAdminMixin, ModelAdmin):
    required_permission = "catalog.image.manage"
    business_field = "product__business"
    list_display = ("id", "product", "color", "sort_order")
    search_fields = ("id", "product__name", "color__name")

    def save_model(self, request, obj, form, change):
        if not change:
            image_set = create_color_image_set(
                product=form.cleaned_data["product"],
                color=form.cleaned_data["color"],
                sort_order=form.cleaned_data.get("sort_order", 0),
                actor=request.user,
            )
            obj.pk = image_set.pk
        else:
            update_color_image_set(
                image_set=obj,
                sort_order=form.cleaned_data.get("sort_order"),
                actor=request.user,
            )

    def delete_model(self, request, obj):
        delete_color_image_set(image_set=obj, actor=request.user)

    def delete_queryset(self, request, queryset):
        for obj in queryset:
            delete_color_image_set(image_set=obj, actor=request.user)


@admin.register(ProductColorImage)
class ProductColorImageAdmin(BusinessScopedAdminMixin, ModelAdmin):
    required_permission = "catalog.image.manage"
    business_field = "image_set__product__business"
    list_display = ("id", "image_set", "sort_order")

    def save_model(self, request, obj, form, change):
        if not change:
            image = create_color_image(
                image_set=form.cleaned_data["image_set"],
                image=form.cleaned_data["image"],
                sort_order=form.cleaned_data.get("sort_order", 0),
                actor=request.user,
            )
            obj.pk = image.pk
        else:
            update_color_image(
                color_image=obj,
                sort_order=form.cleaned_data.get("sort_order"),
                actor=request.user,
            )

    def delete_model(self, request, obj):
        delete_color_image(color_image=obj, actor=request.user)

    def delete_queryset(self, request, queryset):
        for obj in queryset:
            delete_color_image(color_image=obj, actor=request.user)


@admin.register(PriceHistory)
class PriceHistoryAdmin(BusinessScopedAdminMixin, ModelAdmin):
    required_permission = "catalog.price.manage"
    business_field = "variant__store__business"
    list_display = ("id", "variant", "price_type", "old_price", "new_price", "changed_at")
    readonly_fields = ("variant", "price_type", "old_price", "new_price", "changed_by", "changed_at")
    search_fields = ("id", "variant__barcode", "variant__product__name")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(BarcodeSequence)
class BarcodeSequenceAdmin(ModelAdmin):
    list_display = ("id", "key", "next_value")
    search_fields = ("id", "key")
    readonly_fields = ("id", "key", "next_value")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

