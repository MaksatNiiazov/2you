from django.contrib import messages
from django.contrib.auth.decorators import login_required
from decimal import Decimal, InvalidOperation
from django.db.models import DecimalField, ExpressionWrapper, F, Sum
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST
from django.views.decorators.vary import vary_on_headers

from accounts.services import can_assign_product_owner, require_permission, user_has_permission
from catalog.forms import ProductCreateForm, build_color_image_formset, build_variant_formset
from catalog.models import Color, PrintPattern, Size
from catalog.services import (
    create_product_with_variants,
    get_variant_by_barcode,
)
from core.exceptions import AlreadyProcessedError, BusinessMismatchError, ConflictError, PermissionDenied
from core.models import Store
from core.permissions import require_store_permission, user_has_store_permission
from core.utils import build_page_window, paginate_queryset
from purchasing.lookup import receiving_products, shipment_choices
from purchasing.models import IncomingShipment, Supplier
from purchasing.services import (
    add_new_shipment_variant, confirm_shipment, create_shipment, delete_shipment_line, upsert_shipment_line,
)


def _parse_purchase_price(raw_value):
    value = (raw_value or "").strip()
    if not value:
        return None
    normalized = value.replace(",", ".")
    try:
        price = Decimal(normalized)
    except (InvalidOperation, ValueError) as exc:
        raise ValueError("Некорректная закупочная цена") from exc
    if price < 0:
        raise ValueError("Закупочная цена не может быть отрицательной")
    return price


def _parse_id(value):
    if value and value.isascii() and value.isdigit() and len(value) <= 18:
        return int(value)
    return None


def _return_to_product(shipment, product_id, query):
    return redirect(reverse(
        "purchasing:detail", args=[shipment.store_id, shipment.pk],
        query={"product": product_id, "q": query.strip()[:255]},
    ))


def _redirect_to_detail_with_next(request, store_id, shipment_id):
    next_url = request.POST.get("next") or request.GET.get("next")
    if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}):
        return redirect(next_url)
    return redirect("purchasing:detail", store_id=store_id, shipment_id=shipment_id)


@login_required
def store_select(request):
    def _has_access(store):
        return any(
            user_has_store_permission(request.user, store, code)
            for code in [
                "purchasing.shipment.create",
                "purchasing.shipment.confirm",
            ]
        )

    active_store = getattr(request, "active_store", None)
    if active_store:
        return redirect("purchasing:list", store_id=active_store.id)
    return redirect("core:store_select")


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
def shipment_list(request, store_id):
    store = _resolve_store(request, store_id)
    if not any(
        user_has_store_permission(request.user, store, code)
        for code in [
            "purchasing.shipment.create",
            "purchasing.shipment.confirm",
        ]
    ):
        raise PermissionDenied("Missing purchasing permissions")
    shipments = IncomingShipment.objects.filter(store=store).order_by("-created_at")
    page_obj, page_size, page_sizes, query_params = paginate_queryset(request, shipments)
    page_numbers = build_page_window(page_obj)
    can_create = user_has_store_permission(request.user, store, "purchasing.shipment.create")
    return render(
        request,
        "purchasing/shipment_list.html",
        {
            "store": store,
            "shipments": page_obj,
            "can_create": can_create,
            "page_obj": page_obj,
            "page_size": page_size,
            "page_sizes": page_sizes,
            "page_numbers": page_numbers,
            "query_params": query_params,
        },
    )


@login_required
def shipment_create(request, store_id):
    store = _resolve_store(request, store_id)
    require_store_permission(request.user, store, "purchasing.shipment.create")

    if request.method == "POST":
        supplier_id = request.POST.get("supplier")
        supplier = Supplier.objects.filter(pk=supplier_id).first() if supplier_id else None
        shipment = create_shipment(
            store=store,
            warehouse=store.warehouse,
            supplier=supplier,
            created_by=request.user,
            notes=request.POST.get("notes", ""),
        )
        return redirect("purchasing:detail", store_id=store.id, shipment_id=shipment.id)

    suppliers = Supplier.objects.filter(business=store.business)
    return render(request, "purchasing/shipment_create.html", {"store": store, "suppliers": suppliers})


@login_required
@vary_on_headers("X-Shipment-Refresh")
def shipment_detail(request, store_id, shipment_id):
    store = _resolve_store(request, store_id)
    if not any(
        user_has_store_permission(request.user, store, code)
        for code in [
            "purchasing.shipment.create",
            "purchasing.shipment.confirm",
        ]
    ):
        raise PermissionDenied("Missing purchasing permissions")

    shipment = get_object_or_404(IncomingShipment, pk=shipment_id, store=store)
    lines_qs = shipment.lines.select_related(
        "variant", "variant__product", "variant__color", "variant__print_pattern", "variant__size"
    ).prefetch_related("variant__additional_colors").annotate(
        line_total=ExpressionWrapper(
            F("qty") * F("purchase_price"),
            output_field=DecimalField(max_digits=14, decimal_places=2),
        )
    ).order_by("-id")
    page_obj, page_size, page_sizes, query_params = paginate_queryset(request, lines_qs)
    page_numbers = build_page_window(page_obj)
    summary = lines_qs.aggregate(total_qty=Sum("qty"), total_cost=Sum("line_total"))
    line_count = page_obj.paginator.count
    total_qty = summary.get("total_qty") or 0
    total_cost = summary.get("total_cost") or Decimal("0")
    can_create_product = (
        user_has_store_permission(request.user, store, "catalog.variant.manage")
        and user_has_permission(request.user, store.business, "catalog.create_products")
    )
    can_add_variant = (
        user_has_store_permission(request.user, store, "catalog.variant.manage")
        and user_has_permission(request.user, store.business, "catalog.edit_products")
    )
    can_edit_lines = (
        user_has_store_permission(request.user, store, "purchasing.shipment.create")
        and shipment.status != IncomingShipment.Status.CONFIRMED
    )
    can_confirm = (
        user_has_store_permission(request.user, store, "purchasing.shipment.confirm")
        and shipment.status != IncomingShipment.Status.CONFIRMED
    )
    can_edit_purchase_price = user_has_store_permission(request.user, store, "catalog.purchase_price.edit")
    can_view_purchase_price = can_edit_purchase_price or user_has_store_permission(
        request.user,
        store,
        "catalog.purchase_price.view",
    )
    can_print_labels = user_has_store_permission(request.user, store, "catalog.price.manage")
    if not can_edit_lines:
        can_create_product = False
        can_add_variant = False
    can_manage_images = user_has_permission(request.user, store.business, "catalog.image.manage")
    can_set_owner = can_assign_product_owner(request.user, store.business)
    can_view_owner = can_set_owner or user_has_store_permission(request.user, store, "catalog.view_owner")
    product_form = None
    variant_formset = None
    color_formset = None
    selected_product = None
    selected_id = _parse_id(request.GET.get("product"))
    if can_edit_lines and selected_id:
        choices = shipment_choices(
            shipment=shipment, can_view_prices=can_view_purchase_price, can_add_variant=can_add_variant,
            product_id=selected_id,
        )
        selected_product = next(iter(choices["results"]), None)

    refresh_lines = request.headers.get("X-Shipment-Refresh") == "lines"
    colors_for_variant = Color.objects.none()
    prints_for_variant = PrintPattern.objects.none()
    sizes_for_variant = Size.objects.none()
    if can_create_product and not refresh_lines:
        product_form = ProductCreateForm(
            stores=Store.objects.filter(pk=store.id),
            store=store,
            fixed_store=True,
            prefix="product",
        )
        variant_formset = build_variant_formset(
            prefix="variants",
            business=store.business,
            with_qty=True,
        )
        color_formset = build_color_image_formset(
            prefix="colors",
            business=store.business,
        )
    if can_add_variant and not refresh_lines:
        colors_for_variant = Color.objects.filter(business=store.business, is_component=True).order_by("name")
        prints_for_variant = PrintPattern.objects.filter(business=store.business).order_by("name")
        sizes_for_variant = Size.objects.filter(business=store.business).order_by("sort_order", "name")

    return render(
        request,
        "purchasing/_shipment_refresh.html" if refresh_lines else "purchasing/shipment_detail.html",
        {
            "store": store,
            "shipment": shipment,
            "lines": page_obj,
            "selected_product": selected_product,
            "search_query": request.GET.get("q", "").strip()[:255] if selected_product else "",
            "can_create_product": can_create_product,
            "can_edit_lines": can_edit_lines,
            "can_confirm": can_confirm,
            "can_print_labels": can_print_labels,
            "can_manage_images": can_manage_images,
            "can_set_owner": can_set_owner,
            "can_view_owner": can_view_owner,
            "can_view_purchase_price": can_view_purchase_price,
            "can_edit_purchase_price": can_edit_purchase_price,
            "product_form": product_form,
            "variant_formset": variant_formset,
            "color_formset": color_formset,
            "page_obj": page_obj,
            "page_size": page_size,
            "page_sizes": page_sizes,
            "page_numbers": page_numbers,
            "query_params": query_params,
            "line_count": line_count,
            "total_qty": total_qty,
            "total_cost": total_cost,
            "can_add_variant": can_add_variant,
            "colors_for_variant": colors_for_variant,
            "prints_for_variant": prints_for_variant,
            "sizes_for_variant": sizes_for_variant,
        },
    )


@login_required
def shipment_lookup(request, store_id, shipment_id):
    store = _resolve_store(request, store_id)
    if not any(
        user_has_store_permission(request.user, store, code)
        for code in [
            "purchasing.shipment.create",
            "purchasing.shipment.confirm",
        ]
    ):
        raise PermissionDenied("Missing purchasing permissions")

    shipment = get_object_or_404(IncomingShipment, pk=shipment_id, store=store)
    choices = shipment_choices(
        shipment=shipment, query=request.GET.get("q", "").strip()[:255],
        can_view_prices=any(user_has_store_permission(request.user, store, code) for code in (
            "catalog.purchase_price.view", "catalog.purchase_price.edit",
        )),
        can_add_variant=(
            user_has_store_permission(request.user, store, "catalog.variant.manage")
            and user_has_permission(request.user, store.business, "catalog.edit_products")
        ),
    )
    return JsonResponse(choices, headers={"Cache-Control": "no-store"})


@login_required
def shipment_create_product(request, store_id, shipment_id):
    store = _resolve_store(request, store_id)
    if request.method != "POST":
        return redirect("purchasing:detail", store_id=store.id, shipment_id=shipment_id)
    require_store_permission(request.user, store, "purchasing.shipment.create")
    require_store_permission(request.user, store, "catalog.variant.manage")
    require_permission(request.user, store.business, "catalog.create_products")

    shipment = get_object_or_404(IncomingShipment, pk=shipment_id, store=store)
    can_edit_purchase_price = user_has_store_permission(request.user, store, "catalog.purchase_price.edit")
    can_view_purchase_price = can_edit_purchase_price or user_has_store_permission(
        request.user,
        store,
        "catalog.purchase_price.view",
    )
    can_set_owner = can_assign_product_owner(request.user, store.business)
    can_view_owner = can_set_owner or user_has_store_permission(request.user, store, "catalog.view_owner")
    if shipment.status == IncomingShipment.Status.CONFIRMED:
        messages.error(request, "Поступление уже подтверждено")
        return _redirect_to_detail_with_next(request, store_id=store.id, shipment_id=shipment.id)
    lines = shipment.lines.select_related(
        "variant", "variant__product", "variant__color", "variant__print_pattern", "variant__size"
    ).prefetch_related("variant__additional_colors").annotate(
        line_total=ExpressionWrapper(
            F("qty") * F("purchase_price"),
            output_field=DecimalField(max_digits=14, decimal_places=2),
        )
    ).order_by("-id")
    summary = lines.aggregate(total_qty=Sum("qty"), total_cost=Sum("line_total"))
    line_count = lines.count()
    total_qty = summary.get("total_qty") or 0
    total_cost = summary.get("total_cost") or Decimal("0")

    product_form = ProductCreateForm(
        data=request.POST or None,
        files=request.FILES or None,
        stores=Store.objects.filter(pk=store.id),
        store=store,
        fixed_store=True,
        prefix="product",
    )
    variant_formset = build_variant_formset(
        data=request.POST or None,
        prefix="variants",
        business=store.business,
        with_qty=True,
    )
    color_formset = build_color_image_formset(
        data=request.POST or None,
        files=request.FILES or None,
        prefix="colors",
        business=store.business,
    )
    can_manage_images = user_has_permission(request.user, store.business, "catalog.image.manage")

    if product_form.is_valid() and variant_formset.is_valid() and color_formset.is_valid():
        product_images = request.FILES.getlist(product_form.add_prefix("product_images"))
        color_images = []
        has_image_payload = product_images or any(
            request.FILES.getlist(form.add_prefix("images")) for form in color_formset.forms
        )
        if has_image_payload and not can_manage_images:
            messages.error(request, "Нет прав на управление изображениями")
            return render(
                request,
                "purchasing/shipment_detail.html",
                {
                    "store": store,
                    "shipment": shipment,
                    "lines": lines,
                    "can_create_product": True,
                    "can_edit_lines": True,
                    "can_confirm": user_has_store_permission(request.user, store, "purchasing.shipment.confirm")
                    and shipment.status != IncomingShipment.Status.CONFIRMED,
                    "can_print_labels": user_has_store_permission(request.user, store, "catalog.price.manage"),
                    "can_manage_images": can_manage_images,
                    "can_set_owner": can_set_owner,
                    "can_view_owner": can_view_owner,
                    "can_view_purchase_price": can_view_purchase_price,
                    "can_edit_purchase_price": can_edit_purchase_price,
                    "product_form": product_form,
                    "variant_formset": variant_formset,
                    "color_formset": color_formset,
                    "line_count": line_count,
                    "total_qty": total_qty,
                    "total_cost": total_cost,
                    "can_add_variant": (
                        user_has_store_permission(request.user, store, "catalog.variant.manage")
                        and user_has_permission(request.user, store.business, "catalog.edit_products")
                    ),
                    "colors_for_variant": Color.objects.filter(business=store.business, is_component=True).order_by("name"),
                    "prints_for_variant": PrintPattern.objects.filter(business=store.business).order_by("name"),
                    "sizes_for_variant": Size.objects.filter(business=store.business).order_by("sort_order", "name"),
                },
            )

        for index, form in enumerate(color_formset.forms):
            if not form.cleaned_data or form.cleaned_data.get("DELETE"):
                continue
            color = form.cleaned_data.get("color")
            images = request.FILES.getlist(form.add_prefix("images"))
            if not color or not images:
                continue
            color_images.append({"color": color, "images": images, "sort_order": index})

        variants_payload = []
        qty_map = []
        for form in variant_formset.forms:
            if not form.cleaned_data or form.cleaned_data.get("DELETE"):
                continue
            variants_payload.append(
                {
                    "colors": form.cleaned_data.get("colors"),
                    "print_pattern": form.cleaned_data.get("print_pattern"),
                    "size": form.cleaned_data["size"],
                    "sell_price": form.cleaned_data["sell_price"],
                    "purchase_price": form.cleaned_data.get("purchase_price") if can_edit_purchase_price else None,
                }
            )
            qty_map.append(form.cleaned_data.get("qty") or 0)

        try:
            product, created_variants = create_product_with_variants(
                store=store,
                name=product_form.cleaned_data["name"],
                description=product_form.cleaned_data.get("description", ""),
                owner_admin=product_form.cleaned_data.get("owner_admin") if can_set_owner else None,
                variants=variants_payload,
                product_images=product_images if can_manage_images else [],
                color_images=color_images if can_manage_images else [],
                actor=request.user,
                allow_purchase_price=can_edit_purchase_price,
            )
            for qty, variant in zip(qty_map, created_variants):
                if qty:
                    upsert_shipment_line(
                        shipment=shipment,
                        variant=variant,
                        qty=qty,
                        purchase_price=variant.purchase_price,
                        actor=request.user,
                    )
            messages.success(request, "Товар создан и добавлен в поступление")
            return _return_to_product(shipment, product.pk, product.name)
        except (BusinessMismatchError, ConflictError, ValueError) as exc:
            messages.error(request, str(exc))

    return render(
        request,
        "purchasing/shipment_detail.html",
        {
            "store": store,
            "shipment": shipment,
            "lines": lines,
            "can_create_product": True,
            "can_edit_lines": True,
            "can_confirm": user_has_store_permission(request.user, store, "purchasing.shipment.confirm")
            and shipment.status != IncomingShipment.Status.CONFIRMED,
            "can_print_labels": user_has_store_permission(request.user, store, "catalog.price.manage"),
            "can_manage_images": can_manage_images,
            "can_set_owner": can_set_owner,
            "can_view_owner": can_view_owner,
            "can_view_purchase_price": can_view_purchase_price,
            "can_edit_purchase_price": can_edit_purchase_price,
            "product_form": product_form,
            "variant_formset": variant_formset,
            "color_formset": color_formset,
            "line_count": line_count,
            "total_qty": total_qty,
            "total_cost": total_cost,
            "can_add_variant": (
                user_has_store_permission(request.user, store, "catalog.variant.manage")
                and user_has_permission(request.user, store.business, "catalog.edit_products")
            ),
            "colors_for_variant": Color.objects.filter(business=store.business, is_component=True).order_by("name"),
            "prints_for_variant": PrintPattern.objects.filter(business=store.business).order_by("name"),
            "sizes_for_variant": Size.objects.filter(business=store.business).order_by("sort_order", "name"),
        },
    )


@login_required
def shipment_create_variant(request, store_id, shipment_id):
    store = _resolve_store(request, store_id)
    if request.method != "POST":
        return redirect("purchasing:detail", store_id=store.id, shipment_id=shipment_id)
    require_store_permission(request.user, store, "purchasing.shipment.create")
    require_store_permission(request.user, store, "catalog.variant.manage")
    require_permission(request.user, store.business, "catalog.edit_products")

    shipment = get_object_or_404(IncomingShipment, pk=shipment_id, store=store)
    if shipment.status == IncomingShipment.Status.CONFIRMED:
        messages.error(request, "Поступление уже подтверждено")
        return _redirect_to_detail_with_next(request, store_id=store.id, shipment_id=shipment.id)

    product_id = _parse_id(request.POST.get("product_id"))
    product = receiving_products(store, allow_empty=True).filter(pk=product_id).first()
    if not product:
        messages.error(request, "Выберите действующий товар этого магазина.")
        return redirect("purchasing:detail", store_id=store.id, shipment_id=shipment.id)
    back = _return_to_product(shipment, product.pk, request.POST.get("q") or product.name)
    color_ids = request.POST.getlist("color_ids") or request.POST.getlist("color_id")
    print_pattern_id = request.POST.get("print_pattern_id")
    size_id = request.POST.get("size_id")
    sell_price_raw = (request.POST.get("sell_price") or "").strip()
    try:
        qty = int(request.POST.get("qty", "1"))
    except ValueError:
        qty = 0
    if qty <= 0:
        messages.error(request, "Количество должно быть больше нуля")
        return back

    try:
        sell_price = Decimal(sell_price_raw.replace(",", "."))
        if sell_price < 0:
            raise ValueError
    except (InvalidOperation, ValueError):
        messages.error(request, "Некорректная цена продажи")
        return back

    can_edit_purchase_price = user_has_store_permission(request.user, store, "catalog.purchase_price.edit")
    purchase_price = None
    if can_edit_purchase_price:
        try:
            purchase_price = _parse_purchase_price(request.POST.get("purchase_price"))
        except ValueError as exc:
            messages.error(request, str(exc))
            return back

    if not _parse_id(size_id) or (print_pattern_id and not _parse_id(print_pattern_id)) or not all(map(_parse_id, color_ids)):
        messages.error(request, "Проверьте цвет, принт и размер.")
        return back
    colors = list(Color.objects.filter(business=store.business, is_component=True, pk__in=color_ids).order_by("name"))
    print_pattern = PrintPattern.objects.filter(business=store.business, pk=print_pattern_id).first() if print_pattern_id else None
    size = Size.objects.filter(business=store.business, pk=size_id).first()
    if len(colors) != len(set(color_ids)) or not size:
        messages.error(request, "Выберите товар, доступные цвета и размер")
        return back
    if print_pattern_id and not print_pattern:
        messages.error(request, "Выберите принт из этого магазина")
        return back

    try:
        add_new_shipment_variant(
            shipment=shipment, product=product, colors=colors, print_pattern=print_pattern,
            size=size, sell_price=sell_price, purchase_price=purchase_price, qty=qty, actor=request.user,
        )
        messages.success(request, "Новый вариант добавлен в поступление")
    except (AlreadyProcessedError, BusinessMismatchError, ConflictError, ValueError) as exc:
        messages.error(request, str(exc))
    return back


@login_required
def add_line(request, store_id, shipment_id):
    store = _resolve_store(request, store_id)
    require_store_permission(request.user, store, "purchasing.shipment.create")

    shipment = get_object_or_404(IncomingShipment, pk=shipment_id, store=store)
    if shipment.status == IncomingShipment.Status.CONFIRMED:
        messages.error(request, "Поступление уже подтверждено")
        return redirect("purchasing:detail", store_id=store.id, shipment_id=shipment.id)
    barcode = request.POST.get("barcode", "").strip()
    try:
        qty = int(request.POST.get("qty", "1"))
    except ValueError:
        qty = 0
    if qty <= 0:
        messages.error(request, "Количество должно быть больше нуля")
        return _redirect_to_detail_with_next(request, store_id=store.id, shipment_id=shipment.id)
    can_edit_purchase_price = user_has_store_permission(request.user, store, "catalog.purchase_price.edit")
    purchase_price = None
    if can_edit_purchase_price:
        try:
            purchase_price = _parse_purchase_price(request.POST.get("purchase_price"))
        except ValueError as exc:
            messages.error(request, str(exc))
            return _redirect_to_detail_with_next(request, store_id=store.id, shipment_id=shipment.id)

    if not barcode:
        messages.error(request, "Нужен штрихкод")
        return _redirect_to_detail_with_next(request, store_id=store.id, shipment_id=shipment.id)

    try:
        variant = get_variant_by_barcode(barcode)
    except Exception:
        messages.error(request, "Вариант не найден")
        return _redirect_to_detail_with_next(request, store_id=store.id, shipment_id=shipment.id)

    if variant.store_id != store.id:
        messages.error(request, "Вариант не относится к магазину")
        return _redirect_to_detail_with_next(request, store_id=store.id, shipment_id=shipment.id)
    if not variant.is_active or not variant.product.is_active:
        messages.error(request, "Товар неактивен и недоступен для поступления")
        return _redirect_to_detail_with_next(request, store_id=store.id, shipment_id=shipment.id)

    selected_id = _parse_id(request.POST.get("product_id"))
    if request.POST.get("product_id") and selected_id != variant.product_id:
        messages.error(request, "Выбранный вариант не относится к этому товару.")
        return _redirect_to_detail_with_next(request, store_id=store.id, shipment_id=shipment.id)
    try:
        existed = shipment.lines.filter(variant=variant).exists()
        upsert_shipment_line(
            shipment=shipment,
            variant=variant,
            qty=qty,
            purchase_price=purchase_price,
            actor=request.user,
        )
        if existed:
            messages.success(request, "Позиция обновлена")
        else:
            messages.success(request, "Позиция добавлена")
    except Exception as exc:
        messages.error(request, str(exc))

    if selected_id:
        return _return_to_product(shipment, selected_id, request.POST.get("q") or variant.product.name)
    return _redirect_to_detail_with_next(request, store_id=store.id, shipment_id=shipment.id)


@login_required
def update_line(request, store_id, shipment_id, line_id):
    store = _resolve_store(request, store_id)
    require_store_permission(request.user, store, "purchasing.shipment.create")
    if request.method != "POST":
        return _redirect_to_detail_with_next(request, store_id=store.id, shipment_id=shipment_id)

    shipment = get_object_or_404(IncomingShipment, pk=shipment_id, store=store)
    line = get_object_or_404(
        shipment.lines.select_related(
            "variant", "variant__product", "variant__color", "variant__print_pattern", "variant__size"
        ).prefetch_related("variant__additional_colors"),
        pk=line_id,
    )
    if shipment.status == IncomingShipment.Status.CONFIRMED:
        messages.error(request, "Поступление уже подтверждено")
        return _redirect_to_detail_with_next(request, store_id=store.id, shipment_id=shipment.id)

    try:
        qty = int(request.POST.get("qty", line.qty))
    except ValueError:
        qty = line.qty
    if qty <= 0:
        messages.error(request, "Количество должно быть больше нуля")
        return _redirect_to_detail_with_next(request, store_id=store.id, shipment_id=shipment.id)

    can_edit_purchase_price = user_has_store_permission(request.user, store, "catalog.purchase_price.edit")
    purchase_price = line.purchase_price
    if can_edit_purchase_price:
        try:
            purchase_price = _parse_purchase_price(request.POST.get("purchase_price"))
        except ValueError as exc:
            messages.error(request, str(exc))
            return _redirect_to_detail_with_next(request, store_id=store.id, shipment_id=shipment.id)

    try:
        upsert_shipment_line(
            shipment=shipment,
            variant=line.variant,
            qty=qty,
            purchase_price=purchase_price,
            actor=request.user,
        )
        messages.success(request, "Позиция обновлена")
    except Exception as exc:
        messages.error(request, str(exc))
    return _redirect_to_detail_with_next(request, store_id=store.id, shipment_id=shipment.id)


@login_required
def delete_line(request, store_id, shipment_id, line_id):
    store = _resolve_store(request, store_id)
    require_store_permission(request.user, store, "purchasing.shipment.create")
    if request.method != "POST":
        return _redirect_to_detail_with_next(request, store_id=store.id, shipment_id=shipment_id)

    shipment = get_object_or_404(IncomingShipment, pk=shipment_id, store=store)
    line = get_object_or_404(shipment.lines.select_related("variant", "variant__product"), pk=line_id)
    if shipment.status == IncomingShipment.Status.CONFIRMED:
        messages.error(request, "Поступление уже подтверждено")
        return _redirect_to_detail_with_next(request, store_id=store.id, shipment_id=shipment.id)

    try:
        delete_shipment_line(line=line, actor=request.user)
        messages.success(request, "Позиция удалена")
    except Exception as exc:
        messages.error(request, str(exc))
    return _redirect_to_detail_with_next(request, store_id=store.id, shipment_id=shipment.id)


@login_required
@require_POST
def confirm_view(request, store_id, shipment_id):
    store = _resolve_store(request, store_id)
    require_store_permission(request.user, store, "purchasing.shipment.confirm")

    shipment = get_object_or_404(IncomingShipment, pk=shipment_id, store=store)
    try:
        confirm_shipment(shipment=shipment, actor=request.user)
        messages.success(request, "Поступление подтверждено")
    except Exception as exc:
        messages.error(request, str(exc))
    return redirect("purchasing:detail", store_id=store.id, shipment_id=shipment.id)
