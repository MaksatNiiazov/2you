import base64
from io import BytesIO

from barcode import Code128, EAN13
from barcode.errors import BarcodeError
from barcode.writer import ImageWriter
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_GET, require_POST

from accounts.services import (
    apply_product_ownership_scope,
    can_assign_product_owner,
    require_permission,
    user_has_permission,
)
from catalog.forms import (
    ProductCreateForm,
    ProductEditForm,
    build_color_image_formset,
    build_variant_edit_formset,
    build_variant_formset,
)
from catalog.models import PriceTagTemplate, Product, ProductVariant
from catalog.services import (
    lookup_price,
    search_price_catalog,
    create_price_tag_template,
    delete_price_tag_template,
    create_product_with_variants,
    delete_product,
    format_barcode_display,
    get_store_price_tag_state,
    get_variant_by_barcode,
    list_store_price_tag_templates,
    log_price_tags_print,
    resolve_barcode_payload,
    search_variants,
    select_price_tag_template_for_store,
    update_price_tag_template,
    update_store_price_tag_state,
    update_product_with_variants,
)
from core.exceptions import BusinessMismatchError, ConflictError, NotFoundError, PermissionDenied
from core.models import Store
from core.permissions import require_store_permission, user_has_any_business_permission, user_has_store_permission
from core.utils import build_page_window, paginate_queryset


LABEL_PRESETS = {
    "30x20": {"width": 30, "height": 20, "gap": 2.0, "margin": 6.0},
    "40x30": {"width": 40, "height": 30, "gap": 2.5, "margin": 6.0},
    "50x30": {"width": 50, "height": 30, "gap": 3.0, "margin": 6.0},
    "60x40": {"width": 60, "height": 40, "gap": 3.0, "margin": 6.0},
}
DEFAULT_LABEL_PRESET = "40x30"
DEFAULT_LABEL_SOURCE = "warehouse"
DEFAULT_BARCODE_WIDTH_PERCENT = 100
PRICE_TAG_STATE_CACHE_KEY = "_price_tag_state_cache"


def _tag_key(store_id):
    return f"price_tags_{store_id}"


def _settings_key(store_id):
    return f"price_tag_settings_{store_id}"


def _limit_key(store_id):
    return f"price_tag_limits_{store_id}"


def _clean_positive_int_map(raw):
    if isinstance(raw, list):
        return {barcode: 1 for barcode in raw}
    if isinstance(raw, dict):
        tags = {}
        for barcode, qty in raw.items():
            try:
                qty_value = int(qty)
            except (TypeError, ValueError):
                continue
            if qty_value > 0:
                tags[str(barcode)] = qty_value
        return tags
    return {}


def _get_session_price_tag_state(request, store_id):
    session_settings = request.session.get(_settings_key(store_id), {})
    if not isinstance(session_settings, dict):
        session_settings = {}
    session_tags = _clean_positive_int_map(request.session.get(_tag_key(store_id), {}))
    session_limits = _clean_positive_int_map(request.session.get(_limit_key(store_id), {}))
    return {
        "settings": session_settings,
        "tags": session_tags,
        "limits": session_limits,
        "selected_template_id": None,
    }


def _clear_session_price_tag_state(request, store_id):
    changed = False
    for key in (_settings_key(store_id), _tag_key(store_id), _limit_key(store_id)):
        if key in request.session:
            request.session.pop(key, None)
            changed = True
    if changed:
        request.session.modified = True


def _get_cached_price_tag_state(request):
    state_cache = getattr(request, PRICE_TAG_STATE_CACHE_KEY, None)
    if state_cache is None:
        state_cache = {}
        setattr(request, PRICE_TAG_STATE_CACHE_KEY, state_cache)
    return state_cache


def _load_store_price_tag_state(request, store):
    cache = _get_cached_price_tag_state(request)
    if store.id in cache:
        return cache[store.id]

    state = get_store_price_tag_state(store=store)
    session_state = _get_session_price_tag_state(request, store.id)
    if session_state["settings"] or session_state["tags"] or session_state["limits"]:
        needs_sync = not state["settings"] and not state["tags"] and not state["limits"]
        if needs_sync:
            update_store_price_tag_state(
                store=store,
                settings=session_state["settings"],
                tags=session_state["tags"],
                limits=session_state["limits"],
            )
            state = {
                "settings": session_state["settings"],
                "tags": session_state["tags"],
                "limits": session_state["limits"],
                "selected_template_id": state.get("selected_template_id"),
            }
        _clear_session_price_tag_state(request, store.id)

    cache[store.id] = state
    return state


def _save_store_price_tag_state(request, store, *, settings=None, tags=None, limits=None):
    current = _load_store_price_tag_state(request, store)
    next_settings = current["settings"] if settings is None else (settings if isinstance(settings, dict) else {})
    next_tags = current["tags"] if tags is None else _clean_positive_int_map(tags)
    next_limits = current["limits"] if limits is None else _clean_positive_int_map(limits)
    if (
        current["settings"] == next_settings
        and current["tags"] == next_tags
        and current["limits"] == next_limits
    ):
        return
    update_store_price_tag_state(
        store=store,
        settings=next_settings,
        tags=next_tags,
        limits=next_limits,
    )
    _get_cached_price_tag_state(request)[store.id] = {
        "settings": next_settings,
        "tags": next_tags,
        "limits": next_limits,
        "selected_template_id": current.get("selected_template_id"),
    }


def _set_cached_selected_template(request, store, template_id):
    cache = _get_cached_price_tag_state(request)
    current = cache.get(store.id)
    if current is None:
        current = _load_store_price_tag_state(request, store)
    current["selected_template_id"] = template_id
    cache[store.id] = current


def _get_tags(request, store):
    state = _load_store_price_tag_state(request, store)
    # Do not let a caller mutate the request cache before _save_store_price_tag_state
    # compares the old and new values; otherwise the service sees no change to save.
    return state["tags"].copy()


def _set_tags(request, store, tags):
    _save_store_price_tag_state(request, store, tags=tags)


def _get_tag_limits(request, store):
    state = _load_store_price_tag_state(request, store)
    return state["limits"]


def _set_tag_limits(request, store, limits):
    _save_store_price_tag_state(request, store, limits=limits)


def _parse_float(value, fallback, min_value, max_value, precision=1):
    if value is None:
        return fallback
    try:
        cleaned = str(value).strip().replace(",", ".")
        parsed = float(cleaned)
    except (TypeError, ValueError):
        return fallback
    if not (min_value <= parsed <= max_value):
        return fallback
    return round(parsed, precision)


def _parse_mm(value, fallback, min_value, max_value):
    return _parse_float(value, fallback, min_value, max_value, precision=1)


def _parse_percent(value, fallback, min_value, max_value):
    if value is None:
        return fallback
    try:
        parsed = int(str(value).strip())
    except (TypeError, ValueError):
        return fallback
    if not (min_value <= parsed <= max_value):
        return fallback
    return parsed


def _parse_bool(value, fallback=False):
    if value is None:
        return fallback
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("1", "true", "on", "yes", "y")


def _normalize_label_settings(payload):
    preset = (payload.get("preset") or DEFAULT_LABEL_PRESET).strip()
    if preset not in LABEL_PRESETS and preset != "custom":
        preset = DEFAULT_LABEL_PRESET

    preset_defaults = LABEL_PRESETS.get(preset, LABEL_PRESETS[DEFAULT_LABEL_PRESET])
    if preset == "custom":
        width = _parse_mm(payload.get("width_mm"), preset_defaults["width"], 20, 120)
        height = _parse_mm(payload.get("height_mm"), preset_defaults["height"], 15, 100)
    else:
        width = preset_defaults["width"]
        height = preset_defaults["height"]

    gap = _parse_mm(payload.get("gap_mm"), preset_defaults["gap"], 0.0, 10.0)
    margin = _parse_mm(payload.get("margin_mm"), preset_defaults["margin"], 0.0, 15.0)
    label_padding_mm = _parse_mm(payload.get("label_padding_mm"), 2.0, 0.0, 6.0)
    content_gap_mm = _parse_mm(payload.get("content_gap_mm"), 1.2, 0.0, 4.0)
    barcode_height_mm = _parse_mm(payload.get("barcode_height_mm"), None, 3.0, 20.0)
    barcode_width_mm = _parse_mm(payload.get("barcode_width_mm"), None, 10.0, 180.0)
    barcode_width_percent = _parse_percent(
        payload.get("barcode_width_percent"),
        DEFAULT_BARCODE_WIDTH_PERCENT,
        40,
        100,
    )
    source = payload.get("source") or DEFAULT_LABEL_SOURCE
    if source not in ("catalog", "warehouse"):
        source = DEFAULT_LABEL_SOURCE

    default_store_name = width >= 60 and height >= 40
    show_store_name = _parse_bool(payload.get("show_store_name"), default_store_name)
    show_product_name = _parse_bool(payload.get("show_product_name"), True)
    show_variant = _parse_bool(payload.get("show_variant"), True)
    show_price = _parse_bool(payload.get("show_price"), True)
    show_currency = _parse_bool(payload.get("show_currency"), True)
    show_barcode_image = _parse_bool(payload.get("show_barcode_image"), True)
    show_barcode_text = _parse_bool(payload.get("show_barcode_text"), True)

    return {
        "preset": preset,
        "width_mm": width,
        "height_mm": height,
        "gap_mm": gap,
        "margin_mm": margin,
        "label_padding_mm": label_padding_mm,
        "content_gap_mm": content_gap_mm,
        "barcode_height_mm": barcode_height_mm,
        "barcode_width_mm": barcode_width_mm,
        "barcode_width_percent": barcode_width_percent,
        "source": source,
        "show_store_name": show_store_name,
        "show_product_name": show_product_name,
        "show_variant": show_variant,
        "show_price": show_price,
        "show_currency": show_currency,
        "show_barcode_image": show_barcode_image,
        "show_barcode_text": show_barcode_text,
        "font_name_pt": _parse_float(payload.get("font_name_pt"), 0, 0, 24),
        "font_variant_pt": _parse_float(payload.get("font_variant_pt"), 0, 0, 24),
        "font_price_pt": _parse_float(payload.get("font_price_pt"), 0, 0, 32),
        "font_store_pt": _parse_float(payload.get("font_store_pt"), 0, 0, 18),
        "font_currency_pt": _parse_float(payload.get("font_currency_pt"), 0, 0, 18),
        "font_barcode_pt": _parse_float(payload.get("font_barcode_pt"), 0, 0, 18),
    }


def _extract_label_settings_payload(request):
    return {
        "preset": request.POST.get("preset"),
        "width_mm": request.POST.get("width_mm"),
        "height_mm": request.POST.get("height_mm"),
        "gap_mm": request.POST.get("gap_mm"),
        "margin_mm": request.POST.get("margin_mm"),
        "label_padding_mm": request.POST.get("label_padding_mm"),
        "content_gap_mm": request.POST.get("content_gap_mm"),
        "barcode_height_mm": request.POST.get("barcode_height_mm"),
        "barcode_width_mm": request.POST.get("barcode_width_mm"),
        "barcode_width_percent": request.POST.get("barcode_width_percent"),
        "source": request.POST.get("source"),
        "show_store_name": "1" if "show_store_name" in request.POST else "0",
        "show_product_name": "1" if "show_product_name" in request.POST else "0",
        "show_variant": "1" if "show_variant" in request.POST else "0",
        "show_price": "1" if "show_price" in request.POST else "0",
        "show_currency": "1" if "show_currency" in request.POST else "0",
        "show_barcode_image": "1" if "show_barcode_image" in request.POST else "0",
        "show_barcode_text": "1" if "show_barcode_text" in request.POST else "0",
        "font_name_pt": request.POST.get("font_name_pt"),
        "font_variant_pt": request.POST.get("font_variant_pt"),
        "font_price_pt": request.POST.get("font_price_pt"),
        "font_store_pt": request.POST.get("font_store_pt"),
        "font_currency_pt": request.POST.get("font_currency_pt"),
        "font_barcode_pt": request.POST.get("font_barcode_pt"),
    }


def _parse_positive_int(value):
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    if parsed <= 0:
        return None
    return parsed


def _default_barcode_height_mm(height_mm):
    if not height_mm:
        return 6.0
    auto_height = min(16.0, max(6.0, round(float(height_mm) * 0.4, 1)))
    return round(auto_height / 2, 1)


def _get_store_template(store, template_id):
    if not template_id:
        return None
    return PriceTagTemplate.objects.filter(store=store, id=template_id).first()


def _get_label_settings(request, store):
    state = _load_store_price_tag_state(request, store)
    payload = state["settings"] if isinstance(state["settings"], dict) else {}
    settings = _normalize_label_settings(payload)
    if settings != payload:
        _save_store_price_tag_state(request, store, settings=settings)
    return settings


def _set_label_settings(request, store, settings):
    _save_store_price_tag_state(request, store, settings=settings)


def _compute_label_typography(settings):
    height = settings["height_mm"]
    if height <= 22:
        sizes = {"name": 8, "variant": 6.5, "price": 10.5, "store": 6, "currency": 6.5, "barcode": 6}
    elif height <= 30:
        sizes = {"name": 9, "variant": 7.5, "price": 12, "store": 6.5, "currency": 7, "barcode": 6.5}
    else:
        sizes = {"name": 10, "variant": 8, "price": 14, "store": 7, "currency": 7.5, "barcode": 7}
    overrides = {
        "name": settings.get("font_name_pt"),
        "variant": settings.get("font_variant_pt"),
        "price": settings.get("font_price_pt"),
        "store": settings.get("font_store_pt"),
        "currency": settings.get("font_currency_pt"),
        "barcode": settings.get("font_barcode_pt"),
    }
    for key, value in overrides.items():
        if value:
            sizes[key] = value
    return {"sizes": sizes, "barcode_height_mm": _default_barcode_height_mm(height)}


def _resolve_currency_label(store):
    code = (store.business.currency_code or "").strip().upper()
    if code in ("KGS", "SOM"):
        return "сом"
    return code or "сом"


def _resolve_variant_image(variant):
    color_sets = variant.product.color_image_sets.filter(
        color_id__in=[color.pk for color in variant.color_components]
    ).order_by("sort_order", "id").prefetch_related("images")
    for color_set in color_sets:
        image = color_set.images.first()
        if image and image.image:
            return image.image.url
    image = variant.product.images.first()
    if image and image.image:
        return image.image.url
    return None


def _build_color_image_map(products):
    color_map = {}
    for product in products:
        for color_set in product.color_image_sets.all():
            color_map[(product.id, color_set.color_id)] = color_set
    return color_map


def _barcode_options_for_label(
    kind,
    label_width_mm,
    label_height_mm,
    barcode_height_mm=None,
    barcode_width_mm=None,
    encoded_length=12,
):
    module_width = 0.33 if kind == "ean13" else 0.3
    module_height = 14 if kind == "ean13" else 12
    quiet_zone = 2
    if label_width_mm and label_height_mm:
        module_width = min(0.45, max(0.22, round(label_width_mm / 180, 2)))
        module_height = min(20, max(8, round(label_height_mm * 0.45, 1)))
        quiet_zone = min(3.0, max(1.5, round(label_width_mm * 0.05, 1)))
    if barcode_height_mm:
        module_height = barcode_height_mm
    if barcode_width_mm:
        if kind == "ean13":
            module_count = 95
        else:
            module_count = max(90, 35 + (encoded_length * 11))
        module_width = min(0.9, max(0.15, round(barcode_width_mm / module_count, 3)))
        quiet_zone = min(2.0, max(0.5, round(barcode_width_mm * 0.02, 2)))
    return module_width, module_height, quiet_zone


def _barcode_data_uri(
    value,
    include_text=False,
    label_width_mm=None,
    label_height_mm=None,
    barcode_height_mm=None,
    barcode_width_mm=None,
):
    buffer = BytesIO()
    kind, encoded_value, display_value = resolve_barcode_payload(value)
    if not encoded_value:
        return None, ""
    module_width, module_height, quiet_zone = _barcode_options_for_label(
        kind,
        label_width_mm,
        label_height_mm,
        barcode_height_mm,
        barcode_width_mm,
        encoded_length=len(encoded_value),
    )
    options = {
        "module_width": module_width,
        "module_height": module_height,
        "quiet_zone": quiet_zone,
        "write_text": include_text,
        "background": "white",
        "foreground": "black",
    }
    try:
        if kind == "ean13":
            EAN13(encoded_value, writer=ImageWriter()).write(buffer, options)
        else:
            Code128(encoded_value, writer=ImageWriter()).write(buffer, options)
    except BarcodeError:
        return None, display_value or encoded_value
    encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
    return f"data:image/png;base64,{encoded}", display_value


def _build_price_tag_items(variants, include_barcode_text=False, label_settings=None):
    items = []
    label_width = label_settings["width_mm"] if label_settings else None
    label_height = label_settings["height_mm"] if label_settings else None
    barcode_height = label_settings.get("barcode_height_mm") if label_settings else None
    if label_settings and not barcode_height:
        barcode_height = _compute_label_typography(label_settings)["barcode_height_mm"]
    barcode_width = label_settings.get("barcode_width_mm") if label_settings else None
    for variant in variants:
        barcode_image, barcode_display = _barcode_data_uri(
            variant.barcode,
            include_text=include_barcode_text,
            label_width_mm=label_width,
            label_height_mm=label_height,
            barcode_height_mm=barcode_height,
            barcode_width_mm=barcode_width,
        )
        barcode_display = barcode_display or format_barcode_display(variant.barcode) or variant.barcode
        items.append(
            {
                "variant": variant,
                "image_url": _resolve_variant_image(variant),
                "barcode_image": barcode_image,
                "barcode_display": barcode_display or variant.barcode,
                "barcode_text_in_image": include_barcode_text,
            }
        )
    return items


def _resolve_tag_items(store, tags, limit_map=None):
    if not tags:
        return [], {}
    barcodes = list(tags.keys())
    variants = (
        ProductVariant.objects.filter(store=store, barcode__in=barcodes)
        .select_related("product", "color", "print_pattern", "size")
        .prefetch_related("additional_colors")
    )
    variant_map = {variant.barcode: variant for variant in variants}
    items = []
    valid_tags = {}
    for barcode, qty in tags.items():
        variant = variant_map.get(barcode)
        if not variant:
            continue
        stock_qty = max(0, variant.on_hand_qty)
        if limit_map and barcode in limit_map:
            allowed_qty = max(0, limit_map[barcode])
        else:
            allowed_qty = stock_qty
        final_qty = min(int(qty), allowed_qty) if allowed_qty > 0 else 0
        if final_qty <= 0:
            continue
        barcode_display = format_barcode_display(variant.barcode) or variant.barcode
        items.append(
            {
                "barcode": variant.barcode,
                "variant": variant,
                "stock": stock_qty,
                "qty": final_qty,
                "price": str(variant.sell_price),
                "barcode_display": barcode_display,
            }
        )
        valid_tags[variant.barcode] = final_qty
    return items, valid_tags


def _build_label_item_map(variants, label_settings):
    base_items = _build_price_tag_items(variants, include_barcode_text=False, label_settings=label_settings)
    item_map = {}
    for entry in base_items:
        variant = entry["variant"]
        item_map[variant.barcode] = {
            "variant": variant,
            "barcode_image": entry["barcode_image"],
            "barcode_display": entry["barcode_display"],
        }
    return item_map


def _resolve_store(request, store_id=None):
    if getattr(request.user, "is_superuser", False):
        if store_id:
            return get_object_or_404(Store, pk=store_id)
        active_store = getattr(request, "active_store", None)
        if active_store:
            return active_store
        raise PermissionDenied("Active store is not selected")
    active_store = getattr(request, "active_store", None)
    if not active_store:
        raise PermissionDenied("Active store is not selected")
    if store_id and active_store.id != store_id:
        raise PermissionDenied("Store context mismatch")
    return active_store


@login_required
def catalog_home(request):
    product_allowed = user_has_any_business_permission(
        request.user,
        ["catalog.create_products", "catalog.edit_products"],
    )
    variant_allowed = user_has_any_business_permission(request.user, ["catalog.variant.manage"])
    price_allowed = user_has_any_business_permission(request.user, ["catalog.price.manage"])
    return render(
        request,
        "catalog/home.html",
        {
            "product_allowed": product_allowed,
            "variant_allowed": variant_allowed,
            "price_allowed": price_allowed,
        },
    )


@login_required
def price_check(request):
    from core.context_processors import build_navigation

    store = _resolve_store(request)
    nav = build_navigation(request.user, store=store)
    if not (nav["pos"] or nav["catalog"]):
        return JsonResponse({"error": "Нет доступа к ценам."}, status=403)
    query = request.GET.get("q", "").strip()
    if query:
        products = search_price_catalog(
            store=store, user=request.user, query=query, catalog_only=not nav["pos"]
        )
        return JsonResponse({"products": products}, headers={"Cache-Control": "no-store"})
    result = lookup_price(store=store, user=request.user, barcode=request.GET.get("barcode", ""),
                          catalog_only=not nav["pos"])
    if not result:
        return JsonResponse({"error": "Товар не найден в этом магазине."}, status=404)
    return JsonResponse(result, headers={"Cache-Control": "no-store"})


@login_required
def catalog_list(request):
    selected_store = _resolve_store(request)
    if not (
        user_has_store_permission(request.user, selected_store, "catalog.variant.manage")
        or user_has_permission(request.user, selected_store.business, "catalog.create_products")
        or user_has_permission(request.user, selected_store.business, "catalog.edit_products")
    ):
        return render(request, "catalog/denied.html")

    query = request.GET.get("q", "").strip()
    if query:
        variants_qs = search_variants(store=selected_store, query=query, limit=None)
    else:
        variants_qs = ProductVariant.objects.filter(store=selected_store, is_active=True)

    variants_qs = (
        apply_product_ownership_scope(
            variants_qs,
            user=request.user,
            business=selected_store.business,
            product_field="product",
        )
        .select_related("product", "color", "print_pattern", "size")
        .prefetch_related("additional_colors")
        .order_by("product__name", "color__name", "size__sort_order", "size__name")
    )

    products_qs = Product.objects.filter(variants__in=variants_qs).distinct().order_by("name", "pk")
    page_obj, page_size, page_sizes, query_params = paginate_queryset(request, products_qs)
    page_numbers = build_page_window(page_obj)
    products = list(page_obj.object_list.prefetch_related("images", "color_image_sets__images"))
    product_ids = [product.pk for product in products]
    product_has_images = {product.pk: bool(product.images.all()) for product in products}
    variants = list(
        variants_qs.filter(product_id__in=product_ids)
        .select_related("product", "color", "print_pattern", "size")
        .prefetch_related("additional_colors")
        .order_by("product__name", "color__name", "size__sort_order", "size__name")
    )
    color_map = _build_color_image_map(products)

    grouped_rows = {
        product.pk: {"product": product, "variants": [], "total_stock": 0}
        for product in products
    }
    for variant in variants:
        has_color_image = any(
            color_map.get((variant.product_id, color.pk))
            and color_map[(variant.product_id, color.pk)].images.all()
            for color in variant.color_components
        )
        has_product_image = product_has_images.get(variant.product_id, False)

        if has_color_image:
            image_kind = "color"
            image_label = "Цвет"
        elif has_product_image:
            image_kind = "product"
            image_label = "Товар"
        else:
            image_kind = "none"
            image_label = "Нет"

        group = grouped_rows[variant.product_id]
        group["total_stock"] += variant.on_hand_qty
        group["variants"].append(
            {
                "variant": variant,
                "image_kind": image_kind,
                "image_label": image_label,
            }
        )

    return render(
        request,
        "catalog/list.html",
        {
            "selected_store": selected_store,
            "can_print_labels": user_has_store_permission(
                request.user,
                selected_store,
                "catalog.price.manage",
            ),
            "query": query,
            "rows": list(grouped_rows.values()),
            "page_obj": page_obj,
            "page_size": page_size,
            "page_sizes": page_sizes,
            "page_numbers": page_numbers,
            "query_params": query_params,
        },
    )


@login_required
def product_create(request):
    selected_store = _resolve_store(request)
    if not (
        user_has_store_permission(request.user, selected_store, "catalog.variant.manage")
        and user_has_permission(request.user, selected_store.business, "catalog.create_products")
    ):
        return render(request, "catalog/denied.html")

    store_queryset = Store.objects.filter(id=selected_store.id)
    product_form = ProductCreateForm(
        data=request.POST or None,
        files=request.FILES or None,
        stores=store_queryset,
        store=selected_store,
        fixed_store=True,
        prefix="product",
    )

    business = selected_store.business
    variant_formset = build_variant_formset(
        data=request.POST or None,
        prefix="variants",
        business=business,
        with_qty=False,
    )
    color_formset = build_color_image_formset(
        data=request.POST or None,
        files=request.FILES or None,
        prefix="colors",
        business=business,
    )

    can_manage_images = user_has_store_permission(request.user, selected_store, "catalog.image.manage")
    is_business_admin = user_has_store_permission(request.user, selected_store, "admin.access")
    can_edit_purchase = is_business_admin and user_has_store_permission(
        request.user,
        selected_store,
        "catalog.purchase_price.edit",
    )
    can_set_owner = can_assign_product_owner(request.user, selected_store.business)
    can_view_owner = can_set_owner or user_has_store_permission(request.user, selected_store, "catalog.view_owner")

    if request.method == "POST" and product_form.is_valid() and variant_formset.is_valid() and color_formset.is_valid():
        store = product_form.cleaned_data["store"]
        require_permission(request.user, store.business, "catalog.create_products")
        require_store_permission(request.user, store, "catalog.variant.manage")

        product_images = product_form.cleaned_data.get("product_images", [])
        color_images = []
        has_image_payload = product_images or any(
            request.FILES.getlist(form.add_prefix("images")) for form in color_formset.forms
        )
        if has_image_payload and not can_manage_images:
            messages.error(request, "Нет прав на управление изображениями")
            return render(
                request,
                "catalog/product_form.html",
                {
                    "product_form": product_form,
                    "variant_formset": variant_formset,
                    "color_formset": color_formset,
                    "can_manage_images": can_manage_images,
                },
            )

        for index, form in enumerate(color_formset.forms):
            if not form.cleaned_data or form.cleaned_data.get("DELETE"):
                continue
            color = form.cleaned_data.get("color")
            images = form.cleaned_data.get("images", [])
            if not color or not images:
                continue
            color_images.append({"color": color, "images": images, "sort_order": index})

        variants_payload = []
        for form in variant_formset.forms:
            if not form.cleaned_data or form.cleaned_data.get("DELETE"):
                continue
            variants_payload.append(
                {
                    "colors": form.cleaned_data.get("colors"),
                    "print_pattern": form.cleaned_data.get("print_pattern"),
                    "size": form.cleaned_data["size"],
                    "sell_price": form.cleaned_data["sell_price"],
                    "purchase_price": form.cleaned_data.get("purchase_price") if can_edit_purchase else None,
                }
            )

        try:
            create_product_with_variants(
                store=store,
                name=product_form.cleaned_data["name"],
                description=product_form.cleaned_data.get("description", ""),
                owner_admin=product_form.cleaned_data.get("owner_admin") if can_set_owner else None,
                variants=variants_payload,
                product_images=product_images if can_manage_images else [],
                color_images=color_images if can_manage_images else [],
                actor=request.user,
                allow_purchase_price=can_edit_purchase,
            )
            messages.success(request, "Товар и варианты созданы")
            return redirect("catalog:home")
        except (BusinessMismatchError, ConflictError, ValueError) as exc:
            messages.error(request, str(exc))

    return render(
        request,
        "catalog/product_form.html",
        {
            "product_form": product_form,
            "variant_formset": variant_formset,
            "color_formset": color_formset,
            "can_manage_images": can_manage_images,
            "can_edit_purchase": can_edit_purchase,
            "can_set_owner": can_set_owner,
            "can_view_owner": can_view_owner,
            "store": selected_store,
        },
    )


@login_required
def product_detail(request, store_id, product_id):
    store = _resolve_store(request, store_id)
    can_manage_product = user_has_permission(request.user, store.business, "catalog.edit_products")
    can_manage_variant = user_has_store_permission(request.user, store, "catalog.variant.manage")
    if not (can_manage_product or can_manage_variant):
        return render(request, "catalog/denied.html")

    product = get_object_or_404(
        apply_product_ownership_scope(
            Product.objects.filter(business=store.business),
            user=request.user,
            business=store.business,
            product_field="",
        ),
        pk=product_id,
    )
    variants_qs = (
        ProductVariant.objects.filter(store=store, product=product, is_active=True)
        .select_related("color", "print_pattern", "size")
        .prefetch_related("additional_colors")
        .order_by("color__name", "size__sort_order", "size__name")
    )
    page_obj, page_size, page_sizes, query_params = paginate_queryset(request, variants_qs)
    page_numbers = build_page_window(page_obj)
    variants = page_obj.object_list
    variant_total = page_obj.paginator.count
    product_images = list(product.images.all().order_by("sort_order", "id"))
    color_sets = list(
        product.color_image_sets.select_related("color").prefetch_related("images").order_by("sort_order", "id")
    )

    return render(
        request,
        "catalog/product_detail.html",
        {
            "store": store,
            "product": product,
            "variants": variants,
            "variant_total": variant_total,
            "can_manage_images": (can_manage_product or can_manage_variant)
            and user_has_any_business_permission(request.user, ["catalog.image.manage"]),
            "product_images": product_images,
            "color_sets": color_sets,
            "can_manage_product": can_manage_product,
            "can_manage_variant": can_manage_variant,
            "can_view_owner": user_has_store_permission(request.user, store, "catalog.view_owner")
            or user_has_store_permission(request.user, store, "catalog.assign_owner"),
            "can_view_purchase": user_has_store_permission(request.user, store, "admin.access")
            and (
                user_has_store_permission(request.user, store, "catalog.purchase_price.view")
                or user_has_store_permission(request.user, store, "catalog.purchase_price.edit")
            ),
            "page_obj": page_obj,
            "page_size": page_size,
            "page_sizes": page_sizes,
            "page_numbers": page_numbers,
            "query_params": query_params,
        },
    )


@login_required
@require_POST
def product_delete(request, store_id, product_id):
    store = _resolve_store(request, store_id)
    if not user_has_permission(request.user, store.business, "catalog.edit_products"):
        return render(request, "catalog/denied.html")

    product = get_object_or_404(
        apply_product_ownership_scope(
            Product.objects.filter(business=store.business),
            user=request.user,
            business=store.business,
            product_field="",
        ),
        pk=product_id,
    )
    try:
        result = delete_product(product=product, actor=request.user)
    except ConflictError as exc:
        messages.error(request, str(exc))
    else:
        if result["status"] == "deleted":
            messages.success(request, "Товар и его варианты удалены.")
        elif result["already_archived"]:
            messages.info(request, "Товар уже в архиве; остатки и история сохранены.")
        else:
            messages.success(request, "Товар перемещён в архив: остатки и история операций сохранены.")
    return redirect("catalog:list")


@login_required
def product_edit(request, store_id, product_id):
    store = _resolve_store(request, store_id)
    can_manage_product = user_has_permission(request.user, store.business, "catalog.edit_products")
    can_manage_variant = user_has_store_permission(request.user, store, "catalog.variant.manage")
    if not (can_manage_product or can_manage_variant):
        return render(request, "catalog/denied.html")

    product = get_object_or_404(
        apply_product_ownership_scope(
            Product.objects.filter(business=store.business),
            user=request.user,
            business=store.business,
            product_field="",
        ),
        pk=product_id,
    )
    variants = (
        ProductVariant.objects.filter(store=store, product=product)
        .select_related("color", "print_pattern", "size")
        .prefetch_related("additional_colors")
        .order_by("color__name", "size__sort_order", "size__name")
    )
    variant_map = {variant.id: variant for variant in variants}
    product_images = list(product.images.all().order_by("sort_order", "id"))
    color_sets = list(
        product.color_image_sets.select_related("color").prefetch_related("images").order_by("sort_order", "id")
    )

    can_manage_images = user_has_any_business_permission(request.user, ["catalog.image.manage"])
    is_business_admin = user_has_store_permission(request.user, store, "admin.access")
    can_edit_purchase = is_business_admin and user_has_store_permission(
        request.user,
        store,
        "catalog.purchase_price.edit",
    )
    can_view_purchase = is_business_admin and (
        user_has_store_permission(request.user, store, "catalog.purchase_price.view")
        or can_edit_purchase
    )
    can_set_owner = can_assign_product_owner(request.user, store.business)
    can_view_owner = can_set_owner or user_has_store_permission(request.user, store, "catalog.view_owner")

    product_form = ProductEditForm(
        data=request.POST or None,
        business=store.business,
        initial={
            "name": product.name,
            "description": product.description,
            "owner_admin": product.owner_admin_id,
        },
    )
    variant_formset = build_variant_edit_formset(
        data=request.POST or None,
        prefix="variants",
        business=store.business,
        variants=variants,
        can_edit_purchase=can_edit_purchase,
    )
    color_formset = None
    if can_manage_images:
        color_formset = build_color_image_formset(
            data=request.POST or None,
            files=request.FILES or None,
            prefix="colors",
            business=store.business,
        )

    if request.method == "POST":
        is_valid = True
        if can_manage_product:
            is_valid = product_form.is_valid() and is_valid
        if can_manage_variant:
            is_valid = variant_formset.is_valid() and is_valid
        if can_manage_images and color_formset:
            is_valid = color_formset.is_valid() and is_valid

        if is_valid:
            product_data = None
            if can_manage_product:
                product_data = {
                    "name": product_form.cleaned_data["name"],
                    "description": product_form.cleaned_data.get("description", ""),
                    "owner_admin": product_form.cleaned_data.get("owner_admin") if can_set_owner else product.owner_admin,
                }

            variant_updates = []
            variant_creates = []
            variant_deletes = []
            if can_manage_variant:
                for form in variant_formset.forms:
                    if not form.cleaned_data:
                        continue
                    if form.cleaned_data.get("DELETE"):
                        variant_id = form.cleaned_data.get("variant_id")
                        if variant_id:
                            variant = variant_map.get(variant_id)
                            if variant:
                                variant_deletes.append(variant)
                        continue

                    selected_colors = form.cleaned_data.get("colors")
                    print_pattern = form.cleaned_data.get("print_pattern")
                    size = form.cleaned_data.get("size")
                    sell_price = form.cleaned_data.get("sell_price")
                    barcode = (form.cleaned_data.get("barcode") or "").strip()
                    variant_id = form.cleaned_data.get("variant_id")
                    has_payload = any([selected_colors, print_pattern, size, sell_price is not None, barcode, variant_id])
                    if not has_payload:
                        continue

                    variant = variant_map.get(variant_id)
                    if variant:
                        variant_updates.append(
                            {
                                "variant": variant,
                                "colors": selected_colors,
                                "print_pattern": print_pattern,
                                "size": size,
                                "sell_price": sell_price,
                                "purchase_price": form.cleaned_data.get("purchase_price") if can_edit_purchase else None,
                                "barcode": barcode,
                                "is_active": form.cleaned_data.get("is_active", False),
                            }
                        )
                    else:
                        variant_creates.append(
                            {
                                "colors": selected_colors,
                                "print_pattern": print_pattern,
                                "size": size,
                                "sell_price": sell_price,
                                "purchase_price": form.cleaned_data.get("purchase_price") if can_edit_purchase else None,
                                "barcode": None,
                            }
                        )

            if can_manage_variant and not variant_creates and len(variant_deletes) == len(variants):
                messages.error(request, "Нельзя удалить все варианты товара.")
                return render(
                    request,
                    "catalog/product_edit.html",
                    {
                        "store": store,
                        "product": product,
                        "variants": variants,
                        "product_images": product_images,
                        "color_sets": color_sets,
                        "product_form": product_form,
                        "variant_formset": variant_formset,
                        "color_formset": color_formset,
                        "can_manage_product": can_manage_product,
                        "can_manage_variant": can_manage_variant,
                        "can_manage_images": can_manage_images,
                        "can_edit_purchase": can_edit_purchase,
                        "can_view_purchase": can_view_purchase,
                        "can_set_owner": can_set_owner,
                        "can_view_owner": can_view_owner,
                    },
                )

            new_product_images = request.FILES.getlist("product_images")
            delete_product_image_ids = [
                int(value)
                for value in request.POST.getlist("delete_product_image_ids")
                if value.isdigit()
            ]
            delete_color_image_ids = [
                int(value)
                for value in request.POST.getlist("delete_color_image_ids")
                if value.isdigit()
            ]
            color_images = []
            if can_manage_images and color_formset:
                for index, form in enumerate(color_formset.forms):
                    if not form.cleaned_data or form.cleaned_data.get("DELETE"):
                        continue
                    color = form.cleaned_data.get("color")
                    images = form.cleaned_data.get("images", [])
                    if not color or not images:
                        continue
                    color_images.append({"color": color, "images": images, "sort_order": index})

            try:
                update_product_with_variants(
                    product=product,
                    store=store,
                    product_data=product_data,
                    variant_updates=variant_updates,
                    variant_creates=variant_creates,
                    variant_deletes=variant_deletes,
                    new_product_images=new_product_images,
                    delete_product_image_ids=delete_product_image_ids,
                    new_color_images=color_images,
                    delete_color_image_ids=delete_color_image_ids,
                    actor=request.user,
                    allow_purchase_price=can_edit_purchase,
                    can_manage_images=can_manage_images,
                )
                messages.success(request, "Изменения сохранены")
                return redirect("catalog:product_detail", store_id=store.id, product_id=product.id)
            except (BusinessMismatchError, ConflictError, ValueError) as exc:
                messages.error(request, str(exc))

    return render(
        request,
        "catalog/product_edit.html",
        {
            "store": store,
            "product": product,
            "variants": variants,
            "product_images": product_images,
            "color_sets": color_sets,
            "product_form": product_form,
            "variant_formset": variant_formset,
            "color_formset": color_formset,
            "can_manage_product": can_manage_product,
            "can_manage_variant": can_manage_variant,
            "can_manage_images": can_manage_images,
            "can_edit_purchase": can_edit_purchase,
            "can_view_purchase": can_view_purchase,
            "can_set_owner": can_set_owner,
            "can_view_owner": can_view_owner,
        },
    )


@login_required
def price_tags_select(request):
    active_store = _resolve_store(request)
    return redirect("catalog:price_tags", store_id=active_store.id)


@login_required
def price_tags(request, store_id):
    store = _resolve_store(request, store_id)
    require_store_permission(request.user, store, "catalog.price.manage")

    state = _load_store_price_tag_state(request, store)
    settings = _get_label_settings(request, store)
    default_settings = _normalize_label_settings({})
    _set_tag_limits(request, store, {})
    templates = list(list_store_price_tag_templates(store=store))
    selected_template_id = state.get("selected_template_id")
    selected_template = next((item for item in templates if item.id == selected_template_id), None)
    if selected_template_id and selected_template is None:
        select_price_tag_template_for_store(store=store, template=None, actor=request.user)
        _set_cached_selected_template(request, store, None)

    if request.method == "POST":
        action = request.POST.get("action")
        remove_barcode = request.POST.get("remove")
        if remove_barcode:
            action = "remove"
        tags = _get_tags(request, store)
        template_id = _parse_positive_int(request.POST.get("template_id"))
        form_template = _get_store_template(store, template_id) if template_id else None
        if action in ("template_select", "template_update", "template_delete"):
            selected_template = form_template
        else:
            selected_template = form_template or selected_template

        if action == "settings":
            settings = _normalize_label_settings(_extract_label_settings_payload(request))
            _set_label_settings(request, store, settings)
            if selected_template:
                try:
                    update_price_tag_template(
                        template=selected_template,
                        settings=settings,
                        actor=request.user,
                    )
                except ValueError:
                    pass
            messages.success(request, "Настройки ценников обновлены.")
        elif action == "template_create":
            template_name = (request.POST.get("template_name") or "").strip()
            settings = _normalize_label_settings(_extract_label_settings_payload(request))
            try:
                template = create_price_tag_template(
                    store=store,
                    name=template_name,
                    settings=settings,
                    actor=request.user,
                )
            except ValueError as exc:
                messages.error(request, str(exc))
            else:
                _set_label_settings(request, store, settings)
                select_price_tag_template_for_store(store=store, template=template, actor=request.user)
                _set_cached_selected_template(request, store, template.id)
                messages.success(request, "Шаблон создан и применен.")
        elif action == "template_update":
            template_name = (request.POST.get("template_name") or "").strip()
            settings = _normalize_label_settings(_extract_label_settings_payload(request))
            if not selected_template:
                messages.error(request, "Выберите шаблон для редактирования.")
            else:
                try:
                    update_price_tag_template(
                        template=selected_template,
                        name=template_name,
                        settings=settings,
                        actor=request.user,
                    )
                except ValueError as exc:
                    messages.error(request, str(exc))
                else:
                    _set_label_settings(request, store, settings)
                    select_price_tag_template_for_store(store=store, template=selected_template, actor=request.user)
                    _set_cached_selected_template(request, store, selected_template.id)
                    messages.success(request, "Шаблон обновлен.")
        elif action == "template_select":
            if template_id and not selected_template:
                messages.error(request, "Шаблон не найден.")
            elif not selected_template:
                select_price_tag_template_for_store(store=store, template=None, actor=request.user)
                _set_cached_selected_template(request, store, None)
                messages.success(request, "Включен ручной режим настроек.")
            else:
                settings = _normalize_label_settings(selected_template.settings or {})
                _set_label_settings(request, store, settings)
                select_price_tag_template_for_store(store=store, template=selected_template, actor=request.user)
                _set_cached_selected_template(request, store, selected_template.id)
                messages.success(request, f'Шаблон "{selected_template.name}" применен.')
        elif action == "template_delete":
            if not selected_template:
                messages.error(request, "Шаблон не найден.")
            else:
                delete_price_tag_template(template=selected_template, actor=request.user)
                _set_cached_selected_template(request, store, None)
                messages.success(request, "Шаблон удален.")
        elif action == "add":
            barcode = request.POST.get("barcode", "").strip()
            qty_raw = request.POST.get("qty", "").strip()
            if not barcode:
                messages.error(request, "Введите штрихкод или название.")
            else:
                try:
                    variant = get_variant_by_barcode(barcode)
                    if variant.store_id != store.id:
                        raise ConflictError("Вариант принадлежит другому магазину")
                except (NotFoundError, ConflictError):
                    messages.error(request, "Вариант не найден.")
                else:
                    stock_qty = max(0, variant.on_hand_qty)
                    if stock_qty <= 0:
                        messages.error(request, "Нет остатка для печати ценников.")
                    else:
                        already_listed = variant.barcode in tags
                        if settings["source"] == "warehouse":
                            desired_qty = tags.get(variant.barcode, stock_qty)
                        else:
                            try:
                                desired_qty = int(qty_raw or 1)
                            except (TypeError, ValueError):
                                desired_qty = 0
                        if desired_qty <= 0:
                            messages.error(request, "Введите количество больше нуля.")
                        else:
                            final_qty = min(desired_qty, stock_qty)
                            if final_qty < desired_qty:
                                messages.warning(
                                    request,
                                    f"Количество этикеток ограничено остатком: {final_qty} шт.",
                                )
                            tags[variant.barcode] = final_qty
                            _set_tags(request, store, tags)
                            if final_qty >= desired_qty:
                                if already_listed and settings["source"] == "warehouse":
                                    messages.success(
                                        request,
                                        f"Товар уже в списке. Количество по остатку: {final_qty} шт.",
                                    )
                                elif already_listed:
                                    messages.success(
                                        request,
                                        f"Количество этикеток обновлено: {final_qty} шт.",
                                    )
                                else:
                                    messages.success(
                                        request,
                                        f"Добавлено в список ценников: {variant.product.name} — {final_qty} шт.",
                                    )
        elif action == "update":
            if tags:
                barcodes = list(tags.keys())
                variants = ProductVariant.objects.filter(store=store, barcode__in=barcodes)
                variant_map = {variant.barcode: variant for variant in variants}
                updated_tags = tags.copy()
                for barcode in barcodes:
                    variant = variant_map.get(barcode)
                    if not variant:
                        continue
                    raw_qty = request.POST.get(f"qty_{barcode}")
                    if raw_qty is None:
                        continue
                    try:
                        qty_value = int(raw_qty)
                    except (TypeError, ValueError):
                        messages.error(request, f"Некорректное количество для {variant.product.name}.")
                        continue
                    if qty_value <= 0:
                        updated_tags.pop(barcode, None)
                        continue
                    max_qty = max(0, variant.on_hand_qty)
                    if qty_value > max_qty:
                        qty_value = max_qty
                        messages.error(
                            request,
                            f"Количество для {variant.product.name} ограничено остатком.",
                        )
                    if qty_value > 0:
                        updated_tags[barcode] = qty_value
                _set_tags(request, store, updated_tags)
        elif action == "remove":
            barcode = remove_barcode or request.POST.get("barcode")
            if barcode in tags:
                tags.pop(barcode, None)
                _set_tags(request, store, tags)
        elif action == "clear":
            _set_tags(request, store, {})
        return redirect("catalog:price_tags", store_id=store.id)

    templates = list(list_store_price_tag_templates(store=store))
    state = _load_store_price_tag_state(request, store)
    selected_template_id = state.get("selected_template_id")
    selected_template = next((item for item in templates if item.id == selected_template_id), None)

    tags = _get_tags(request, store)
    items, valid_tags = _resolve_tag_items(store, tags)
    if valid_tags != tags:
        _set_tags(request, store, valid_tags)

    total_labels = sum(item["qty"] for item in items)
    page_obj, page_size, page_sizes, query_params = paginate_queryset(request, items)
    page_numbers = build_page_window(page_obj)
    typography = _compute_label_typography(settings)
    preview_barcode_height = settings.get("barcode_height_mm") or typography["barcode_height_mm"]
    typography_defaults = _compute_label_typography(
        {
            **settings,
            "font_name_pt": 0,
            "font_variant_pt": 0,
            "font_price_pt": 0,
            "font_store_pt": 0,
            "font_currency_pt": 0,
            "font_barcode_pt": 0,
        }
    )["sizes"]
    preview_item = None
    if items:
        preview_variant = items[0]["variant"]
        preview_item = _build_price_tag_items(
            [preview_variant],
            include_barcode_text=False,
            label_settings=settings,
        )[0]

    return render(
        request,
        "catalog/price_tags.html",
        {
            "store": store,
            "items": page_obj.object_list,
            "page_obj": page_obj,
            "page_size": page_size,
            "page_sizes": page_sizes,
            "page_numbers": page_numbers,
            "query_params": query_params,
            "settings": settings,
            "presets": LABEL_PRESETS,
            "default_settings": default_settings,
            "templates": templates,
            "selected_template": selected_template,
            "total_labels": total_labels,
            "currency_label": _resolve_currency_label(store),
            "preview_item": preview_item,
            "preview_barcode_height": preview_barcode_height,
            "typography": typography,
            "typography_defaults": typography_defaults,
        },
    )


@login_required
def price_tags_print(request, store_id):
    store = _resolve_store(request, store_id)
    require_store_permission(request.user, store, "catalog.price.manage")

    state = _load_store_price_tag_state(request, store)
    selected_template = _get_store_template(store, state.get("selected_template_id"))
    settings = _get_label_settings(request, store)
    tags = _get_tags(request, store)
    limit_map = _get_tag_limits(request, store)
    items, valid_tags = _resolve_tag_items(store, tags, limit_map=limit_map)
    if valid_tags != tags:
        _set_tags(request, store, valid_tags)

    variants = [item["variant"] for item in items]
    item_map = _build_label_item_map(variants, settings)
    labels = []
    for item in items:
        entry = item_map.get(item["barcode"])
        if not entry:
            continue
        labels.extend([entry] * item["qty"])

    currency_label = _resolve_currency_label(store)
    total_labels = len(labels)
    typography = _compute_label_typography(settings)
    barcode_height = settings.get("barcode_height_mm") or typography["barcode_height_mm"]

    return render(
        request,
        "catalog/price_tags_print.html",
        {
            "store": store,
            "labels": labels,
            "settings": settings,
            "currency_label": currency_label,
            "total_labels": total_labels,
            "typography": typography,
            "barcode_height_mm": barcode_height,
            "selected_template": selected_template,
        },
    )


@login_required
def price_tags_bulk_set(request, store_id):
    store = _resolve_store(request, store_id)
    require_store_permission(request.user, store, "catalog.price.manage")

    if request.method != "POST":
        return redirect("catalog:price_tags", store_id=store.id)

    return_url = request.POST.get("return_url") or None
    selected = [value for value in request.POST.getlist("selected") if value]
    existing_tags = _get_tags(request, store)
    existing_limits = _get_tag_limits(request, store)
    if not selected:
        selected = list(existing_tags.keys())
        if not selected:
            messages.error(request, "Выберите товары для печати.")
            if return_url:
                return redirect(return_url)
            return redirect("catalog:price_tags", store_id=store.id)

    limit_source = request.POST.get("limit_source") or ""
    variants = (
        ProductVariant.objects.filter(store=store, barcode__in=selected)
        .select_related("product", "color", "print_pattern", "size")
        .prefetch_related("additional_colors")
    )
    variant_map = {variant.barcode: variant for variant in variants}
    tags = {}
    limit_map = {}

    for barcode in selected:
        variant = variant_map.get(barcode)
        if not variant:
            continue
        raw_qty = request.POST.get(f"qty_{barcode}")
        if raw_qty is None:
            qty_value = int(existing_tags.get(barcode, 0))
        else:
            try:
                qty_value = int(raw_qty)
            except (TypeError, ValueError):
                qty_value = 0
        if qty_value <= 0:
            continue

        if limit_source == "incoming":
            tags[barcode] = qty_value
            limit_map[barcode] = int(existing_limits.get(barcode, qty_value))
            continue

        stock_qty = max(0, variant.on_hand_qty)
        if qty_value > stock_qty:
            qty_value = stock_qty
            messages.error(request, f"Количество для {variant.product.name} ограничено остатком.")
        if qty_value > 0:
            tags[barcode] = qty_value

    if not tags:
        messages.error(request, "Нет доступных товаров для печати.")
        if return_url:
            return redirect(return_url)
        return redirect("catalog:price_tags", store_id=store.id)

    _set_tags(request, store, tags)
    if limit_source == "incoming":
        _set_tag_limits(request, store, limit_map)
    else:
        _set_tag_limits(request, store, {})

    return redirect("catalog:price_tags_print", store_id=store.id)


@login_required
def price_tags_print_log(request, store_id):
    store = _resolve_store(request, store_id)
    require_store_permission(request.user, store, "catalog.price.manage")

    if request.method != "POST":
        return JsonResponse({"error": "Method not allowed"}, status=405)

    state = _load_store_price_tag_state(request, store)
    selected_template = _get_store_template(store, state.get("selected_template_id"))
    settings = _get_label_settings(request, store)
    tags = _get_tags(request, store)
    limit_map = _get_tag_limits(request, store)
    items, _ = _resolve_tag_items(store, tags, limit_map=limit_map)
    total_labels = sum(item["qty"] for item in items)
    if total_labels <= 0:
        return JsonResponse({"error": "No labels"}, status=400)

    metadata = {
        "store_id": store.id,
        "label_count": total_labels,
        "variant_count": len(items),
        "label_width_mm": settings["width_mm"],
        "label_height_mm": settings["height_mm"],
        "gap_mm": settings["gap_mm"],
        "margin_mm": settings["margin_mm"],
        "label_padding_mm": settings.get("label_padding_mm"),
        "content_gap_mm": settings.get("content_gap_mm"),
        "barcode_height_mm": settings.get("barcode_height_mm"),
        "barcode_width_mm": settings.get("barcode_width_mm"),
        "barcode_width_percent": settings.get("barcode_width_percent"),
        "show_store_name": settings.get("show_store_name"),
        "show_product_name": settings.get("show_product_name"),
        "show_variant": settings.get("show_variant"),
        "show_price": settings.get("show_price"),
        "show_currency": settings.get("show_currency"),
        "show_barcode_image": settings.get("show_barcode_image"),
        "show_barcode_text": settings.get("show_barcode_text"),
        "font_name_pt": settings.get("font_name_pt"),
        "font_variant_pt": settings.get("font_variant_pt"),
        "font_price_pt": settings.get("font_price_pt"),
        "font_store_pt": settings.get("font_store_pt"),
        "font_currency_pt": settings.get("font_currency_pt"),
        "font_barcode_pt": settings.get("font_barcode_pt"),
        "template_id": selected_template.id if selected_template else None,
        "template_name": selected_template.name if selected_template else "",
        "source": settings["source"],
        "limit_source": "incoming" if limit_map else "stock",
    }
    log_price_tags_print(actor=request.user, store=store, metadata=metadata)
    return JsonResponse({"status": "ok"})


@login_required
def price_tags_lookup(request, store_id):
    store = _resolve_store(request, store_id)
    require_store_permission(request.user, store, "catalog.price.manage")

    query = request.GET.get("q", "").strip()
    results = []
    if query:
        variants = search_variants(store=store, query=query, limit=None).filter(product__is_active=True)[:20]
        for variant in variants:
            barcode_display = format_barcode_display(variant.barcode) or variant.barcode
            results.append(
                {
                    "id": variant.id,
                    "product": variant.product.name,
                    "color": variant.color_label,
                    "print": variant.print_label,
                    "size": variant.size.name,
                    "barcode": variant.barcode,
                    "barcode_display": barcode_display,
                    "stock": variant.on_hand_qty,
                    "price": str(variant.sell_price),
                }
            )

    return JsonResponse({"results": results})


@login_required
@require_GET
def price_tags_preview_data(request, store_id):
    store = _resolve_store(request, store_id)
    require_store_permission(request.user, store, "catalog.price.manage")

    barcode = request.GET.get("barcode", "").strip()
    if not barcode:
        return JsonResponse({"error": "Не выбран товар для предпросмотра."}, status=400)

    variant = (
        ProductVariant.objects.filter(store=store, barcode=barcode, product__is_active=True)
        .select_related("product", "color", "print_pattern", "size")
        .prefetch_related("additional_colors")
        .first()
    )
    if variant is None:
        return JsonResponse({"error": "Товар не найден в этом магазине."}, status=404)

    settings = _normalize_label_settings(
        {
            "preset": "custom",
            "width_mm": request.GET.get("width_mm"),
            "height_mm": request.GET.get("height_mm"),
            "barcode_height_mm": request.GET.get("barcode_height_mm"),
            "barcode_width_mm": request.GET.get("barcode_width_mm"),
            "font_name_pt": request.GET.get("font_name_pt"),
            "font_variant_pt": request.GET.get("font_variant_pt"),
            "font_price_pt": request.GET.get("font_price_pt"),
            "font_store_pt": request.GET.get("font_store_pt"),
            "font_currency_pt": request.GET.get("font_currency_pt"),
            "font_barcode_pt": request.GET.get("font_barcode_pt"),
        }
    )
    label = _build_price_tag_items([variant], label_settings=settings)[0]
    typography = _compute_label_typography(settings)
    typography_defaults = _compute_label_typography(
        {
            **settings,
            "font_name_pt": 0,
            "font_variant_pt": 0,
            "font_price_pt": 0,
            "font_store_pt": 0,
            "font_currency_pt": 0,
            "font_barcode_pt": 0,
        }
    )["sizes"]
    return JsonResponse(
        {
            "barcode_image": label["barcode_image"],
            "barcode_display": label["barcode_display"],
            "typography": typography["sizes"],
            "typography_defaults": typography_defaults,
            "barcode_height_mm": settings.get("barcode_height_mm") or typography["barcode_height_mm"],
        }
    )
