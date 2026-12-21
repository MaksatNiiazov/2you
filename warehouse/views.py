from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render

from audit.models import StockMovement
from catalog.models import Product, ProductVariant
from catalog.services import format_barcode_display, get_variant_by_barcode, prefer_stocked_variants, search_variants
from core.exceptions import PermissionDenied
from core.models import Store
from core.permissions import require_store_permission, user_has_store_permission
from core.utils import build_page_window, get_accessible_stores, paginate_queryset
from warehouse.services import create_transfer, create_writeoff


def _writeoff_key(store_id):
    return f"warehouse_writeoff_{store_id}"


def _transfer_key(store_id):
    return f"warehouse_transfer_{store_id}"


def _transfer_destination_key(store_id):
    return f"warehouse_transfer_dest_{store_id}"


def _get_session_map(request, key):
    return request.session.get(key, {})


def _set_session_map(request, key, value):
    request.session[key] = value
    request.session.modified = True


def _normalize_item_map(items):
    normalized = {}
    for key, value in (items or {}).items():
        try:
            variant_id = int(key)
            qty = int(value)
        except (TypeError, ValueError):
            continue
        if qty <= 0:
            continue
        normalized[variant_id] = qty
    return normalized


def _apply_qty_updates(request, items):
    updated = {}
    for variant_id, qty in items.items():
        raw = request.POST.get(f"qty_{variant_id}", str(qty))
        try:
            value = int(raw)
        except (TypeError, ValueError):
            value = qty
        if value <= 0:
            continue
        updated[variant_id] = value
    return updated


def _load_variants(store, items):
    variant_ids = list(items.keys())
    if not variant_ids:
        return {}, {}
    variants = (
        ProductVariant.objects.filter(store=store, id__in=variant_ids)
        .select_related("product", "color", "print_pattern", "size")
        .prefetch_related("additional_colors")
        .order_by("product__name", "color__name", "size__sort_order", "size__name")
    )
    variant_map = {variant.id: variant for variant in variants}
    valid_items = {variant_id: items[variant_id] for variant_id in variant_map.keys()}
    return valid_items, variant_map


def _store_accessible_for(user, store, codes):
    return any(user_has_store_permission(user, store, code) for code in codes)


def _resolve_store(request, store_id):
    if getattr(request.user, "is_superuser", False):
        return get_object_or_404(Store, pk=store_id)
    active_store = getattr(request, "active_store", None)
    if not active_store:
        raise PermissionDenied("Active store is not selected")
    if active_store.id != store_id:
        raise PermissionDenied("Store context mismatch")
    return active_store


@login_required
def store_select(request):
    active_store = getattr(request, "active_store", None)
    if active_store:
        return redirect("warehouse:home", store_id=active_store.id)
    return redirect("core:store_select")


@login_required
def warehouse_home(request, store_id):
    store = _resolve_store(request, store_id)
    if not _store_accessible_for(
        request.user,
        store,
        [
            "warehouse.view",
            "warehouse.writeoff",
            "warehouse.transfer",
            "inventory.session.start",
            "inventory.session.accept",
        ],
    ):
        raise PermissionDenied("Missing warehouse permissions")

    can_view = user_has_store_permission(request.user, store, "warehouse.view")
    can_writeoff = user_has_store_permission(request.user, store, "warehouse.writeoff")
    can_transfer = user_has_store_permission(request.user, store, "warehouse.transfer")
    can_inventory = _store_accessible_for(
        request.user,
        store,
        ["inventory.session.start", "inventory.session.submit", "inventory.session.accept"],
    )

    return render(
        request,
        "warehouse/home.html",
        {
            "store": store,
            "can_view": can_view,
            "can_writeoff": can_writeoff,
            "can_transfer": can_transfer,
            "can_inventory": can_inventory,
        },
    )


@login_required
def stock_overview(request, store_id):
    store = _resolve_store(request, store_id)
    require_store_permission(request.user, store, "warehouse.view")

    query = request.GET.get("q", "").strip()
    viewable_stores = [
        item
        for item in get_accessible_stores(request.user).filter(business=store.business, is_active=True)
        if user_has_store_permission(request.user, item, "warehouse.view")
    ]
    if not viewable_stores:
        raise PermissionDenied("Missing warehouse permissions")

    selected_store_ids_raw = request.GET.getlist("stores")
    selected_store_ids = {int(value) for value in selected_store_ids_raw if value.isdigit()}
    viewable_store_ids = {item.id for item in viewable_stores}
    selected_store_ids = selected_store_ids.intersection(viewable_store_ids)
    if not selected_store_ids:
        selected_store_ids = viewable_store_ids

    variants = ProductVariant.objects.filter(
        store_id__in=selected_store_ids,
        is_active=True,
    ).select_related("product", "color", "print_pattern", "size", "store").prefetch_related("additional_colors")
    if query:
        variants = variants.filter(
            Q(barcode__icontains=query)
            | Q(product__name__icontains=query)
            | Q(color__name__icontains=query)
            | Q(additional_colors__name__icontains=query)
            | Q(print_pattern__name__icontains=query)
            | Q(size__name__icontains=query)
        ).distinct()
    variants = prefer_stocked_variants(variants).order_by(
        "store__name",
        "product__name",
        "color__name",
        "size__sort_order",
        "size__name",
    )

    low_stock_threshold = settings.LOW_STOCK_THRESHOLD
    products = Product.objects.filter(variants__in=variants).distinct().order_by("name", "pk")
    page_obj, page_size, page_sizes, query_params = paginate_queryset(request, products)
    page_numbers = build_page_window(page_obj)
    page_products = list(page_obj.object_list)
    product_ids = [product.pk for product in page_products]
    page_variants = variants.filter(product_id__in=product_ids).order_by(
        "product__name",
        "store__name",
        "color__name",
        "size__sort_order",
        "size__name",
    )
    grouped_rows = {
        product.pk: {"product": product, "variants": [], "total_stock": 0}
        for product in page_products
    }
    for variant in page_variants:
        group = grouped_rows[variant.product_id]
        group["total_stock"] += variant.on_hand_qty
        group["variants"].append(
            {
                "variant": variant,
                "barcode_display": format_barcode_display(variant.barcode) or variant.barcode,
                "is_low": variant.on_hand_qty <= low_stock_threshold,
            }
        )
    can_print_labels = user_has_store_permission(request.user, store, "catalog.price.manage")

    return render(
        request,
        "warehouse/stock_overview.html",
        {
            "store": store,
            "query": query,
            "rows": list(grouped_rows.values()),
            "low_stock_threshold": low_stock_threshold,
            "can_print_labels": can_print_labels,
            "viewable_stores": viewable_stores,
            "selected_store_ids": sorted(selected_store_ids),
            "page_obj": page_obj,
            "page_size": page_size,
            "page_sizes": page_sizes,
            "page_numbers": page_numbers,
            "query_params": query_params,
        },
    )


@login_required
def stock_movements(request, store_id):
    store = _resolve_store(request, store_id)
    require_store_permission(request.user, store, "warehouse.view")

    query = request.GET.get("q", "").strip()
    variant_id_raw = (request.GET.get("variant_id") or "").strip()
    selected_variant = None
    movements = StockMovement.objects.filter(store=store).select_related(
        "variant",
        "variant__product",
        "variant__color",
        "variant__print_pattern",
        "variant__size",
        "created_by",
    ).prefetch_related("variant__additional_colors")
    if variant_id_raw.isdigit():
        selected_variant = ProductVariant.objects.filter(
            store=store,
            id=int(variant_id_raw),
        ).select_related("product", "color", "print_pattern", "size").prefetch_related("additional_colors").first()
        if selected_variant:
            movements = movements.filter(variant_id=selected_variant.id)
    if query:
        movements = movements.filter(
            Q(variant__barcode__icontains=query)
            | Q(variant__product__name__icontains=query)
            | Q(variant__color__name__icontains=query)
            | Q(variant__additional_colors__name__icontains=query)
            | Q(variant__print_pattern__name__icontains=query)
            | Q(variant__size__name__icontains=query)
        ).distinct()

    movements = movements.order_by("-created_at", "-id")
    page_obj, page_size, page_sizes, query_params = paginate_queryset(request, movements)
    page_numbers = build_page_window(page_obj)

    return render(
        request,
        "warehouse/stock_movements.html",
        {
            "store": store,
            "query": query,
            "selected_variant": selected_variant,
            "movements": page_obj,
            "page_obj": page_obj,
            "page_size": page_size,
            "page_sizes": page_sizes,
            "page_numbers": page_numbers,
            "query_params": query_params,
        },
    )


@login_required
def writeoffs(request, store_id):
    store = _resolve_store(request, store_id)
    require_store_permission(request.user, store, "warehouse.writeoff")

    items = _normalize_item_map(_get_session_map(request, _writeoff_key(store_id)))
    items, variant_map = _load_variants(store, items)
    if items:
        _set_session_map(request, _writeoff_key(store_id), items)

    if request.method == "POST":
        action = request.POST.get("action")
        if action == "add":
            barcode = request.POST.get("barcode", "").strip()
            try:
                qty = int(request.POST.get("qty", "1"))
            except ValueError:
                qty = 1
            if not barcode:
                messages.error(request, "Нужен штрихкод или название.")
                return redirect("warehouse:writeoffs", store_id=store.id)
            if qty <= 0:
                messages.error(request, "Некорректное количество.")
                return redirect("warehouse:writeoffs", store_id=store.id)
            try:
                variant = get_variant_by_barcode(barcode)
            except Exception:
                messages.error(request, "Товар не найден.")
                return redirect("warehouse:writeoffs", store_id=store.id)
            if variant.store_id != store.id:
                messages.error(request, "Вариант не относится к магазину.")
                return redirect("warehouse:writeoffs", store_id=store.id)
            items[variant.id] = items.get(variant.id, 0) + qty
            _set_session_map(request, _writeoff_key(store_id), items)
            return redirect("warehouse:writeoffs", store_id=store.id)

        items = _apply_qty_updates(request, items)
        if action == "clear":
            _set_session_map(request, _writeoff_key(store_id), {})
            return redirect("warehouse:writeoffs", store_id=store.id)
        if action == "confirm":
            reason = request.POST.get("reason", "").strip()
            try:
                create_writeoff(
                    store=store,
                    warehouse=store.warehouse,
                    reason=reason,
                    items=[{"variant": variant_id, "qty": qty} for variant_id, qty in items.items()],
                    actor=request.user,
                )
            except Exception as exc:
                messages.error(request, str(exc))
            else:
                _set_session_map(request, _writeoff_key(store_id), {})
                messages.success(request, "Списание подтверждено.")
            return redirect("warehouse:writeoffs", store_id=store.id)

        _set_session_map(request, _writeoff_key(store_id), items)
        return redirect("warehouse:writeoffs", store_id=store.id)

    items, variant_map = _load_variants(store, items)
    rows = [
        {
            "variant": variant_map[variant_id],
            "qty": qty,
            "barcode_display": format_barcode_display(variant_map[variant_id].barcode)
            or variant_map[variant_id].barcode,
        }
        for variant_id, qty in items.items()
    ]

    return render(
        request,
        "warehouse/writeoffs.html",
        {"store": store, "rows": rows},
    )


@login_required
def transfers(request, store_id):
    store = _resolve_store(request, store_id)
    require_store_permission(request.user, store, "warehouse.transfer")

    items = _normalize_item_map(_get_session_map(request, _transfer_key(store_id)))
    items, variant_map = _load_variants(store, items)
    if items:
        _set_session_map(request, _transfer_key(store_id), items)

    destination_store_id = request.session.get(_transfer_destination_key(store_id))
    if destination_store_id:
        try:
            destination_store_id = int(destination_store_id)
        except (TypeError, ValueError):
            destination_store_id = None

    destination_stores = [
        store_option
        for store_option in get_accessible_stores(request.user)
        if store_option.id != store.id
        and store_option.business_id == store.business_id
        and user_has_store_permission(request.user, store_option, "warehouse.transfer")
    ]

    destination_store = None
    if destination_store_id:
        destination_store = next(
            (entry for entry in destination_stores if entry.id == destination_store_id),
            None,
        )
        if destination_store is None:
            request.session.pop(_transfer_destination_key(store_id), None)
            request.session.modified = True

    if request.method == "POST":
        action = request.POST.get("action")
        requested_destination = request.POST.get("destination_store")
        if requested_destination:
            try:
                requested_id = int(requested_destination)
            except (TypeError, ValueError):
                requested_id = None
            if requested_id:
                destination_store = next(
                    (entry for entry in destination_stores if entry.id == requested_id),
                    None,
                )
                if destination_store:
                    request.session[_transfer_destination_key(store_id)] = destination_store.id
                    request.session.modified = True

        if action == "add":
            barcode = request.POST.get("barcode", "").strip()
            try:
                qty = int(request.POST.get("qty", "1"))
            except ValueError:
                qty = 1
            if not barcode:
                messages.error(request, "Нужен штрихкод или название.")
                return redirect("warehouse:transfers", store_id=store.id)
            if qty <= 0:
                messages.error(request, "Некорректное количество.")
                return redirect("warehouse:transfers", store_id=store.id)
            try:
                variant = get_variant_by_barcode(barcode)
            except Exception:
                messages.error(request, "Товар не найден.")
                return redirect("warehouse:transfers", store_id=store.id)
            if variant.store_id != store.id:
                messages.error(request, "Вариант не относится к магазину.")
                return redirect("warehouse:transfers", store_id=store.id)
            items[variant.id] = items.get(variant.id, 0) + qty
            _set_session_map(request, _transfer_key(store_id), items)
            return redirect("warehouse:transfers", store_id=store.id)

        items = _apply_qty_updates(request, items)
        if action == "clear":
            _set_session_map(request, _transfer_key(store_id), {})
            return redirect("warehouse:transfers", store_id=store.id)
        if action == "confirm":
            if not destination_store:
                messages.error(request, "Выберите магазин назначения.")
                return redirect("warehouse:transfers", store_id=store.id)
            try:
                create_transfer(
                    source_store=store,
                    destination_store=destination_store,
                    items=[{"variant": variant_id, "qty": qty} for variant_id, qty in items.items()],
                    actor=request.user,
                )
            except Exception as exc:
                messages.error(request, str(exc))
            else:
                _set_session_map(request, _transfer_key(store_id), {})
                messages.success(request, "Перемещение подтверждено.")
            return redirect("warehouse:transfers", store_id=store.id)

        _set_session_map(request, _transfer_key(store_id), items)
        return redirect("warehouse:transfers", store_id=store.id)

    items, variant_map = _load_variants(store, items)
    rows = [
        {
            "variant": variant_map[variant_id],
            "qty": qty,
            "barcode_display": format_barcode_display(variant_map[variant_id].barcode)
            or variant_map[variant_id].barcode,
        }
        for variant_id, qty in items.items()
    ]

    return render(
        request,
        "warehouse/transfers.html",
        {
            "store": store,
            "rows": rows,
            "destination_store": destination_store,
            "destination_stores": destination_stores,
        },
    )


@login_required
def variant_lookup(request, store_id):
    store = _resolve_store(request, store_id)
    if not _store_accessible_for(
        request.user, store, ["warehouse.view", "warehouse.writeoff", "warehouse.transfer"]
    ):
        raise PermissionDenied("Missing warehouse permissions")

    query = request.GET.get("q", "").strip()
    results = []
    if query:
        for variant in search_variants(store=store, query=query, limit=20):
            results.append(
                {
                    "id": variant.id,
                    "product": variant.product.name,
                    "color": variant.color_label,
                    "print": variant.print_label,
                    "size": variant.size.name,
                    "barcode": variant.barcode,
                    "barcode_display": format_barcode_display(variant.barcode) or variant.barcode,
                    "stock": variant.on_hand_qty,
                }
            )

    return JsonResponse({"results": results})
