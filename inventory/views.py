from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render

from core.models import Store
from core.permissions import require_store_permission, user_has_store_permission
from core.utils import build_page_window, paginate_queryset
from core.exceptions import PermissionDenied
from catalog.services import format_barcode_display, search_variants
from inventory.models import InventorySession
from inventory.services import accept_session, reject_session, scan_barcode, start_session, submit_session


@login_required
def store_select(request):
    def _has_access(store):
        return any(
            user_has_store_permission(request.user, store, code)
            for code in [
                "inventory.session.start",
                "inventory.session.submit",
                "inventory.session.accept",
                "inventory.session.reject",
            ]
        )

    active_store = getattr(request, "active_store", None)
    if active_store:
        return redirect("inventory:list", store_id=active_store.id)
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
def session_list(request, store_id):
    store = _resolve_store(request, store_id)
    if not any(
        user_has_store_permission(request.user, store, code)
        for code in [
            "inventory.session.start",
            "inventory.session.submit",
            "inventory.session.accept",
            "inventory.session.reject",
        ]
    ):
        raise PermissionDenied("Missing inventory permissions")
    sessions = InventorySession.objects.filter(store=store).order_by("-created_at")
    page_obj, page_size, page_sizes, query_params = paginate_queryset(request, sessions)
    page_numbers = build_page_window(page_obj)
    can_start = user_has_store_permission(request.user, store, "inventory.session.start")
    return render(
        request,
        "inventory/session_list.html",
        {
            "store": store,
            "sessions": page_obj,
            "can_start": can_start,
            "page_obj": page_obj,
            "page_size": page_size,
            "page_sizes": page_sizes,
            "page_numbers": page_numbers,
            "query_params": query_params,
        },
    )


@login_required
def start_session_view(request, store_id):
    store = _resolve_store(request, store_id)
    require_store_permission(request.user, store, "inventory.session.start")

    session = start_session(store=store, warehouse=store.warehouse, actor=request.user)
    messages.success(request, "Инвентаризация начата")
    return redirect("inventory:detail", store_id=store.id, session_id=session.id)


@login_required
def session_detail(request, store_id, session_id):
    store = _resolve_store(request, store_id)
    if not any(
        user_has_store_permission(request.user, store, code)
        for code in [
            "inventory.session.start",
            "inventory.session.submit",
            "inventory.session.accept",
            "inventory.session.reject",
        ]
    ):
        raise PermissionDenied("Missing inventory permissions")

    session = get_object_or_404(InventorySession, pk=session_id, store=store)
    items = session.items.select_related(
        "variant", "variant__product", "variant__color", "variant__print_pattern", "variant__size"
    ).prefetch_related("variant__additional_colors")
    page_obj, page_size, page_sizes, query_params = paginate_queryset(request, items)
    page_numbers = build_page_window(page_obj)
    can_scan = user_has_store_permission(request.user, store, "inventory.session.start")
    can_submit = user_has_store_permission(request.user, store, "inventory.session.submit")
    can_accept = user_has_store_permission(request.user, store, "inventory.session.accept")
    can_reject = user_has_store_permission(request.user, store, "inventory.session.reject")
    return render(
        request,
        "inventory/session_detail.html",
        {
            "store": store,
            "session": session,
            "items": page_obj,
            "can_scan": can_scan,
            "can_submit": can_submit,
            "can_accept": can_accept,
            "can_reject": can_reject,
            "page_obj": page_obj,
            "page_size": page_size,
            "page_sizes": page_sizes,
            "page_numbers": page_numbers,
            "query_params": query_params,
        },
    )


@login_required
def session_lookup(request, store_id, session_id):
    store = _resolve_store(request, store_id)
    if not any(
        user_has_store_permission(request.user, store, code)
        for code in [
            "inventory.session.start",
            "inventory.session.submit",
            "inventory.session.accept",
            "inventory.session.reject",
        ]
    ):
        raise PermissionDenied("Missing inventory permissions")

    query = request.GET.get("q", "").strip()
    results = []
    if query:
        for variant in search_variants(store=store, query=query, limit=20, include_empty=True):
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
                }
            )

    return JsonResponse({"results": results})


@login_required
def scan_view(request, store_id, session_id):
    store = _resolve_store(request, store_id)
    require_store_permission(request.user, store, "inventory.session.start")

    session = get_object_or_404(InventorySession, pk=session_id, store=store)
    barcode = request.POST.get("barcode", "").strip()
    variant_id = request.POST.get("variant_id", "").strip()
    if not barcode and variant_id:
        try:
            barcode = store.variants.get(pk=variant_id).barcode
        except Exception:
            barcode = ""
    if not barcode:
        messages.error(request, "Нужен штрихкод или товар")
        return redirect("inventory:detail", store_id=store.id, session_id=session.id)

    try:
        scan_barcode(session=session, barcode=barcode, actor=request.user)
        messages.success(request, "Сканировано")
    except Exception as exc:
        messages.error(request, str(exc))

    return redirect("inventory:detail", store_id=store.id, session_id=session.id)


@login_required
def submit_view(request, store_id, session_id):
    store = _resolve_store(request, store_id)
    require_store_permission(request.user, store, "inventory.session.submit")

    session = get_object_or_404(InventorySession, pk=session_id, store=store)
    try:
        submit_session(session=session, actor=request.user)
        messages.success(request, "Сессия отправлена")
    except Exception as exc:
        messages.error(request, str(exc))
    return redirect("inventory:detail", store_id=store.id, session_id=session.id)


@login_required
def accept_view(request, store_id, session_id):
    store = _resolve_store(request, store_id)
    require_store_permission(request.user, store, "inventory.session.accept")

    session = get_object_or_404(InventorySession, pk=session_id, store=store)
    try:
        accept_session(session=session, actor=request.user)
        messages.success(request, "Сессия принята")
    except Exception as exc:
        messages.error(request, str(exc))
    return redirect("inventory:detail", store_id=store.id, session_id=session.id)


@login_required
def reject_view(request, store_id, session_id):
    store = _resolve_store(request, store_id)
    require_store_permission(request.user, store, "inventory.session.reject")

    session = get_object_or_404(InventorySession, pk=session_id, store=store)
    reason = request.POST.get("reason", "")
    try:
        reject_session(session=session, actor=request.user, reason=reason)
        messages.success(request, "Сессия отклонена")
    except Exception as exc:
        messages.error(request, str(exc))
    return redirect("inventory:detail", store_id=store.id, session_id=session.id)
