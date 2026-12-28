from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from uuid import uuid4

from django.contrib import messages
from django.contrib.auth import get_user_model, login
from django.contrib.auth.decorators import login_required
from django.db.models import Prefetch, Q, Sum
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST
from django.views.decorators.cache import never_cache

from accounts.services import authenticate_cashier_for_store, get_cashiers_for_store
from catalog.services import format_barcode_display, get_variant_by_barcode, search_variants
from core.exceptions import NotFoundError, PermissionDenied
from core.models import Store
from core.permissions import require_store_permission, user_has_store_permission
from core.utils import build_page_window, paginate_queryset
from pos.cash_services import cash_summary, set_auto_reset, sync_cash_drawer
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
from pos.services import (
    cancel_receipt,
    close_cash_desk,
    create_refund,
    create_sale,
    open_cash_desk,
)


def _cart_key(store_id):
    return f"pos_cart_{store_id}"


def _get_cart(request, store_id):
    return request.session.get(_cart_key(store_id), {})


def _set_cart(request, store_id, cart):
    request.session[f"pos_checkout_key_{store_id}"] = uuid4().hex
    request.session[_cart_key(store_id)] = cart
    request.session.modified = True


def _checkout_key(request, store_id):
    key = f"pos_checkout_key_{store_id}"
    if not request.session.get(key):
        request.session[key] = uuid4().hex
    return request.session[key]


def _resolve_store(request, store_id):
    if getattr(request.user, "is_superuser", False):
        return get_object_or_404(Store, pk=store_id)
    active_store = getattr(request, "active_store", None)
    if not active_store:
        raise PermissionDenied("Active store is not selected")
    if active_store.id != store_id:
        raise PermissionDenied("Store context mismatch")
    return active_store


def _normalize_cart(store, cart):
    normalized_cart = {}
    variant_map = {}
    for barcode, qty in cart.items():
        try:
            variant = get_variant_by_barcode(barcode)
        except NotFoundError:
            continue
        if variant.store_id != store.id or not variant.is_active or not variant.product.is_active:
            continue
        canonical_barcode = variant.barcode
        normalized_cart[canonical_barcode] = normalized_cart.get(canonical_barcode, 0) + qty
        variant_map[canonical_barcode] = variant
    return normalized_cart, variant_map


def _build_cart_items(store, cart, variant_map=None):
    items = []
    subtotal = Decimal("0")
    variant_map = variant_map or {}
    for barcode, qty in cart.items():
        variant = variant_map.get(barcode)
        if not variant:
            try:
                variant = get_variant_by_barcode(barcode)
            except NotFoundError:
                continue
            if variant.store_id != store.id or not variant.is_active or not variant.product.is_active:
                continue
        line_total = variant.sell_price * qty
        in_stock = variant.on_hand_qty
        available = max(in_stock - qty, 0)
        subtotal += line_total
        items.append(
            {
                "variant": variant,
                "barcode": variant.barcode,
                "product": variant.product.name,
                "color": variant.color_label,
                "print": variant.print_label,
                "size": variant.size.name,
                "price": variant.sell_price,
                "qty": qty,
                "line_total": line_total,
                "in_stock": in_stock,
                "available": available,
            }
        )
    return items, subtotal


def _serialize_cart(items, subtotal):
    return {
        "items": [
            {
                "barcode": item["barcode"],
                "product": item["product"],
                "color": item["color"],
                "size": item["size"],
                "price": str(item["price"]),
                "qty": item["qty"],
                "line_total": str(item["line_total"]),
                "in_stock": item["in_stock"],
                "available": item["available"],
            }
            for item in items
        ],
        "subtotal": str(subtotal),
    }


def _can_view_history(user, store):
    return user_has_store_permission(user, store, "pos.history.view") or user_has_store_permission(
        user, store, "pos.history.view_all"
    )


def _can_apply_discounts(user, store):
    return user_has_store_permission(user, store, "pos.discount.apply")


def _can_refund_partial(user, store):
    return user_has_store_permission(user, store, "pos.refund.partial") or user_has_store_permission(
        user,
        store,
        "pos.refund.create",
    )


def _can_refund_full(user, store):
    return user_has_store_permission(user, store, "pos.refund.full") or user_has_store_permission(
        user,
        store,
        "pos.refund.create",
    )


@login_required
def store_select(request):
    active_store = getattr(request, "active_store", None)
    if active_store:
        return redirect("pos:home", store_id=active_store.id)
    return redirect("core:store_select")


@login_required
def history_store_select(request):
    active_store = getattr(request, "active_store", None)
    if active_store:
        return redirect("pos:history", store_id=active_store.id)
    return redirect("core:store_select")


@login_required
@require_POST
def change_cash_reset(request, store_id):
    store = _resolve_store(request, store_id)
    value = request.POST.get("enabled")
    if value not in ("0", "1"):
        messages.error(request, "Выберите режим автосписания.")
    else:
        set_auto_reset(store=store, actor=request.user, enabled=value == "1")
        messages.success(request, "Автосписание включено со следующей полуночи." if value == "1"
                         else "Автосписание отключено. Остаток будет переноситься на следующий день.")
    return redirect("pos:history", store_id=store.pk)


@login_required
def history(request, store_id):
    store = _resolve_store(request, store_id)
    if not _can_view_history(request.user, store):
        raise PermissionDenied("Missing cash history permissions")
    can_view_all = user_has_store_permission(request.user, store, "pos.history.view_all")

    operation_types = [
        ("SALE", "Продажа"),
        ("REFUND", "Возврат"),
        ("RECEIPT_CANCELLATION", "Отмена чека"),
        ("CASH_DESK_OPEN", "Открытие кассы"),
        ("CASH_DESK_CLOSE", "Закрытие кассы"),
    ]
    operation_labels = dict(operation_types)
    allowed_types = set(operation_labels.keys())

    op_type = (request.GET.get("type") or "").strip()
    if op_type and op_type not in allowed_types:
        messages.error(request, "Некорректный тип операции.")
        op_type = ""

    def _parse_date(value, label):
        if not value:
            return None, ""
        try:
            return date.fromisoformat(value), value
        except ValueError:
            messages.error(request, f"Некорректная дата: {label}.")
            return None, ""

    def _parse_int(value, label):
        if not value:
            return None, ""
        try:
            return int(value), value
        except ValueError:
            messages.error(request, f"Некорректное значение: {label}.")
            return None, ""

    today = timezone.localdate()
    day_raw = (request.GET.get("day") or "").strip()
    if day_raw:
        selected_day, _ = _parse_date(day_raw, "Выбранный день")
        date_from = date_to = selected_day
        date_from_raw = date_to_raw = selected_day.isoformat() if selected_day else ""
    else:
        date_from_raw = (request.GET.get("from") or "").strip()
        date_to_raw = (request.GET.get("to") or "").strip()
        date_from, date_from_raw = _parse_date(date_from_raw, "Начало")
        date_to, date_to_raw = _parse_date(date_to_raw, "Конец")
    if not date_from and not date_to:
        date_from = date_to = today
        date_from_raw = date_to_raw = today.isoformat()
    if date_from and date_to and date_from > date_to:
        messages.error(request, "Дата начала больше даты окончания.")
        date_from, date_to = date_to, date_from
        date_from_raw = date_from.isoformat()
        date_to_raw = date_to.isoformat()

    cashier_raw = (request.GET.get("cashier") or "").strip()
    cashier_id, cashier_raw = _parse_int(cashier_raw, "Кассир")

    receipt_raw = (request.GET.get("receipt") or "").strip()
    receipt_id, receipt_raw = _parse_int(receipt_raw, "Чек")

    query = (request.GET.get("q") or "").strip()
    active_filter_count = sum(
        bool(value)
        for value in (
            request.GET.get("from") or request.GET.get("to"),
            cashier_id,
            op_type,
            receipt_id,
            query,
        )
    )

    def _apply_date_filters(qs, field_name):
        if date_from:
            qs = qs.filter(**{f"{field_name}__date__gte": date_from})
        if date_to:
            qs = qs.filter(**{f"{field_name}__date__lte": date_to})
        return qs

    discount_labels = dict(SaleReceipt.DiscountType.choices)
    status_labels = dict(SaleReceipt.Status.choices)
    refund_type_labels = dict(Refund.RefundType.choices)
    payment_labels = dict(SalePayment.PaymentMethod.choices)

    operations = []

    if op_type in ("", "SALE"):
        receipts = SaleReceipt.objects.filter(store=store)
        if receipt_id:
            receipts = receipts.filter(id=receipt_id)
        if query:
            receipt_query = Q(items__variant__product__name__icontains=query)
            if query.isdigit():
                receipt_query |= Q(id=int(query))
            receipts = receipts.filter(receipt_query).distinct()
        if cashier_id:
            receipts = receipts.filter(cashier_id=cashier_id)
        if not can_view_all:
            receipts = receipts.filter(cashier=request.user)
        receipts = _apply_date_filters(receipts, "created_at")
        receipts = receipts.select_related("cashier", "cash_desk").prefetch_related(
            Prefetch(
                "items",
                queryset=SaleItem.objects.select_related(
                    "variant",
                    "variant__product",
                    "variant__color",
                    "variant__print_pattern",
                    "variant__size",
                ).prefetch_related("variant__additional_colors"),
            ),
            "payments",
        )

        can_return = user_has_store_permission(request.user, store, "pos.sale.create") and (
            _can_refund_partial(request.user, store) or _can_refund_full(request.user, store)
        )
        for receipt in receipts:
            items = []
            subtotal = Decimal("0")
            line_discount_total = Decimal("0")
            for item in receipt.items.all():
                line_subtotal = item.unit_price * item.qty
                subtotal += line_subtotal
                line_discount_total += item.line_discount_amount
                items.append(
                    {
                        "product": item.variant.product.name,
                        "color": item.variant.color_label,
                        "print": item.variant.print_label,
                        "size": item.variant.size.name,
                        "qty": item.qty,
                        "unit_price": item.unit_price,
                        "discount": item.line_discount_amount + item.receipt_discount_amount,
                        "subtotal": line_subtotal,
                        "total": item.line_total,
                    }
                )

            receipt_discount_total = receipt.discount_amount or Decimal("0")
            discount_total = line_discount_total + receipt_discount_total
            payments = [
                {
                    "method": payment_labels.get(payment.payment_method, payment.payment_method),
                    "amount": payment.amount,
                }
                for payment in receipt.payments.all()
            ]
            paid_total = sum((payment.amount for payment in receipt.payments.all()), Decimal("0"))

            operations.append(
                {
                    "operation_id": f"SALE-{receipt.id}",
                    "type": "SALE",
                    "type_label": operation_labels["SALE"],
                    "timestamp": receipt.created_at,
                    "store": store,
                    "cash_desk": receipt.cash_desk,
                    "user": receipt.cashier,
                    "receipt_id": receipt.id,
                    "receipt_status": receipt.status,
                    "can_return": can_return and receipt.status == SaleReceipt.Status.COMPLETED,
                    "receipt_status_label": status_labels.get(receipt.status, receipt.status),
                    "items": items,
                    "payments": payments,
                    "discount": {
                        "type": receipt.discount_type,
                        "type_label": discount_labels.get(receipt.discount_type, receipt.discount_type),
                        "value": receipt.discount_value,
                        "amount": receipt.discount_amount,
                        "line_total": line_discount_total,
                        "receipt_total": receipt_discount_total,
                        "total": discount_total,
                    },
                    "totals": {
                        "subtotal": subtotal,
                        "total": receipt.total_amount,
                        "paid_total": paid_total,
                    },
                }
            )

    if op_type in ("", "REFUND"):
        refunds = Refund.objects.filter(receipt__store=store)
        if receipt_id:
            refunds = refunds.filter(receipt_id=receipt_id)
        if query:
            refund_query = Q(items__sale_item__variant__product__name__icontains=query)
            if query.isdigit():
                refund_query |= Q(receipt_id=int(query))
            refunds = refunds.filter(refund_query).distinct()
        if cashier_id:
            refunds = refunds.filter(created_by_id=cashier_id)
        if not can_view_all:
            refunds = refunds.filter(created_by=request.user)
        refunds = _apply_date_filters(refunds, "created_at")
        refunds = refunds.select_related("receipt", "receipt__cash_desk", "created_by").prefetch_related(
            Prefetch(
                "items",
                queryset=RefundItem.objects.select_related(
                    "sale_item",
                    "sale_item__variant",
                    "sale_item__variant__product",
                    "sale_item__variant__color",
                    "sale_item__variant__print_pattern",
                    "sale_item__variant__size",
                ).prefetch_related("sale_item__variant__additional_colors"),
            ),
            "payments",
            "receipt__payments",
        )
        refunds = list(refunds)

        refund_receipt_ids = {refund.receipt_id for refund in refunds}
        refund_totals = (
            Refund.objects.filter(receipt_id__in=refund_receipt_ids)
            .values("receipt_id")
            .annotate(total=Sum("total_amount"))
        )
        refunded_map = {row["receipt_id"]: row["total"] for row in refund_totals}

        for refund in refunds:
            items = []
            for item in refund.items.all():
                variant = item.sale_item.variant
                items.append(
                    {
                        "product": variant.product.name,
                        "color": variant.color_label,
                        "print": variant.print_label,
                        "size": variant.size.name,
                        "qty": item.qty,
                        "unit_price": item.sale_item.unit_price,
                        "amount": item.amount,
                    }
                )

            payments = [
                {
                    "method": payment_labels.get(payment.payment_method, payment.payment_method),
                    "amount": payment.amount,
                }
                for payment in refund.payments.all()
            ]
            paid_total = sum((payment.amount for payment in refund.receipt.payments.all()), Decimal("0"))
            refunded_total = refunded_map.get(refund.receipt_id, refund.total_amount)

            operations.append(
                {
                    "operation_id": f"REFUND-{refund.id}",
                    "type": "REFUND",
                    "type_label": operation_labels["REFUND"],
                    "timestamp": refund.created_at,
                    "store": store,
                    "cash_desk": refund.receipt.cash_desk,
                    "user": refund.created_by,
                    "receipt_id": refund.receipt_id,
                    "refund_type": refund.type,
                    "refund_type_label": refund_type_labels.get(refund.type, refund.type),
                    "items": items,
                    "payments": payments,
                    "totals": {
                        "total": refund.total_amount,
                        "paid_total": paid_total,
                        "refunded_total": refunded_total,
                        "within_paid": refunded_total <= paid_total,
                    },
                }
            )

    if op_type in ("", "RECEIPT_CANCELLATION"):
        cancellations = ReceiptCancellation.objects.filter(receipt__store=store)
        if receipt_id:
            cancellations = cancellations.filter(receipt_id=receipt_id)
        if query:
            cancel_query = Q(receipt__items__variant__product__name__icontains=query)
            if query.isdigit():
                cancel_query |= Q(receipt_id=int(query))
            cancellations = cancellations.filter(cancel_query).distinct()
        if cashier_id:
            cancellations = cancellations.filter(created_by_id=cashier_id)
        if not can_view_all:
            cancellations = cancellations.filter(created_by=request.user)
        cancellations = _apply_date_filters(cancellations, "created_at")
        cancellations = cancellations.select_related("receipt", "receipt__cash_desk", "created_by")

        for cancellation in cancellations:
            operations.append(
                {
                    "operation_id": f"CANCEL-{cancellation.id}",
                    "type": "RECEIPT_CANCELLATION",
                    "type_label": operation_labels["RECEIPT_CANCELLATION"],
                    "timestamp": cancellation.created_at,
                    "store": store,
                    "cash_desk": cancellation.receipt.cash_desk,
                    "user": cancellation.created_by,
                    "receipt_id": cancellation.receipt_id,
                    "reason": cancellation.reason,
                    "receipt_total": cancellation.receipt.total_amount,
                    "receipt_status_label": status_labels.get(
                        cancellation.receipt.status, cancellation.receipt.status
                    ),
                }
            )

    if op_type in ("", "CASH_DESK_OPEN", "CASH_DESK_CLOSE") and not (receipt_id or query):
        if op_type in ("", "CASH_DESK_OPEN"):
            open_sessions = CashDeskSession.objects.filter(store=store).select_related("opened_by")
            if cashier_id:
                open_sessions = open_sessions.filter(opened_by_id=cashier_id)
            if not can_view_all:
                open_sessions = open_sessions.filter(opened_by=request.user)
            open_sessions = _apply_date_filters(open_sessions, "opened_at")
            for cashdesk in open_sessions:
                operations.append(
                    {
                        "operation_id": f"CASH-OPEN-{cashdesk.id}",
                        "type": "CASH_DESK_OPEN",
                        "type_label": operation_labels["CASH_DESK_OPEN"],
                        "timestamp": cashdesk.opened_at,
                        "store": store,
                        "cash_desk": cashdesk,
                        "user": cashdesk.opened_by,
                    }
                )

        if op_type in ("", "CASH_DESK_CLOSE"):
            closed_sessions = CashDeskSession.objects.filter(
                store=store,
                closed_at__isnull=False,
            ).select_related("closed_by")
            if cashier_id:
                closed_sessions = closed_sessions.filter(closed_by_id=cashier_id)
            if not can_view_all:
                closed_sessions = closed_sessions.filter(closed_by=request.user)
            closed_sessions = _apply_date_filters(closed_sessions, "closed_at")
            for cashdesk in closed_sessions:
                operations.append(
                    {
                        "operation_id": f"CASH-CLOSE-{cashdesk.id}",
                        "type": "CASH_DESK_CLOSE",
                        "type_label": operation_labels["CASH_DESK_CLOSE"],
                        "timestamp": cashdesk.closed_at,
                        "store": store,
                        "cash_desk": cashdesk,
                        "user": cashdesk.closed_by,
                    }
                )

    operations.sort(key=lambda item: item["timestamp"], reverse=True)

    history_day = date_to or date_from or today

    def _day_url(target_day):
        params = request.GET.copy()
        for key in ("from", "to", "day", "page"):
            params.pop(key, None)
        params["day"] = target_day.isoformat()
        return "?" + params.urlencode()

    day_jump_filters = [
        ("type", op_type),
        ("cashier", cashier_raw),
        ("receipt", receipt_raw),
        ("q", query),
    ]

    def _user_label(user):
        if not user:
            return ""
        if hasattr(user, "get_full_name"):
            full_name = user.get_full_name().strip()
            if full_name:
                return full_name
        return getattr(user, "username", "") or str(user)

    if can_view_all:
        cashier_ids = set(SaleReceipt.objects.filter(store=store).values_list("cashier_id", flat=True))
        cashier_ids.update(
            Refund.objects.filter(receipt__store=store).values_list("created_by_id", flat=True)
        )
        cashier_ids.update(
            ReceiptCancellation.objects.filter(receipt__store=store).values_list("created_by_id", flat=True)
        )
        cashdesk_sessions = CashDeskSession.objects.filter(store=store)
        cashier_ids.update(cashdesk_sessions.values_list("opened_by_id", flat=True))
        cashier_ids.update(cashdesk_sessions.exclude(closed_by_id__isnull=True).values_list("closed_by_id", flat=True))
        cashier_users = get_user_model().objects.filter(pk__in=cashier_ids)
    else:
        cashier_users = [request.user]
    cashier_options = [
        {"id": user.id, "label": _user_label(user)}
        for user in sorted(cashier_users, key=lambda user: _user_label(user).lower())
    ]
    selected_cashier_label = next(
        (cashier["label"] for cashier in cashier_options if cashier["id"] == cashier_id),
        "",
    )

    page_obj, page_size, page_sizes, query_params = paginate_queryset(request, operations)
    page_numbers = build_page_window(page_obj)

    return render(
        request,
        "pos/history.html",
        {
            "store": store,
            "operations": page_obj,
            "operation_types": operation_types,
            "selected_type": op_type,
            "selected_type_label": operation_labels.get(op_type, "Все операции"),
            "cashiers": cashier_options,
            "can_view_all_cashiers": can_view_all,
            "date_from": date_from_raw,
            "date_to": date_to_raw,
            "today": today,
            "history_day": history_day,
            "daily": cash_summary(store=store, day=history_day, actor=request.user)
            if date_from == date_to and history_day <= today else None,
            "previous_day_url": _day_url(history_day - timedelta(days=1)),
            "today_url": _day_url(today),
            "next_day_url": _day_url(history_day + timedelta(days=1)),
            "day_jump_filters": day_jump_filters,
            "cashier_id": str(cashier_id) if cashier_id else "",
            "selected_cashier_label": selected_cashier_label,
            "active_filter_count": active_filter_count,
            "receipt_id": str(receipt_id) if receipt_id else "",
            "query": query,
            "page_obj": page_obj,
            "page_size": page_size,
            "page_sizes": page_sizes,
            "page_numbers": page_numbers,
            "query_params": query_params,
        },
    )


@login_required
@require_GET
@never_cache
def current_cash(request, store_id):
    store = _resolve_store(request, store_id)
    require_store_permission(request.user, store, "pos.sale.create")
    daily = cash_summary(store=store, day=timezone.localdate(), actor=request.user)
    return render(request, "pos/_current_cash.html", {"daily": daily, "store": store})


@login_required
def pos_home(request, store_id):
    store = _resolve_store(request, store_id)
    require_store_permission(request.user, store, "pos.sale.create")

    sync_cash_drawer(store)
    cashdesk_open = store.cash_desks.filter(status="open").select_related("opened_by").first()
    can_open_cashdesk = user_has_store_permission(request.user, store, "pos.cashdesk.open")
    can_close_cashdesk = user_has_store_permission(request.user, store, "pos.cashdesk.close")
    can_sell_without_shift = user_has_store_permission(request.user, store, "admin.access")
    can_apply_discounts = _can_apply_discounts(request.user, store)
    can_manage_receipts = (
        _can_refund_partial(request.user, store)
        or _can_refund_full(request.user, store)
        or user_has_store_permission(request.user, store, "pos.cancel.create")
    )

    cart = _get_cart(request, store_id)
    normalized_cart, variant_map = _normalize_cart(store, cart)
    if normalized_cart != cart:
        messages.warning(
            request,
            "Недоступные позиции удалены из корзины. Проверьте ее состав перед оплатой.",
        )
        _set_cart(request, store_id, normalized_cart)
        cart = normalized_cart

    items, subtotal = _build_cart_items(store, cart, variant_map)

    return render(
        request,
        "pos/pos_home.html",
        {
            "store": store,
            "items": items,
            "subtotal": subtotal,
            "cashdesk_open": cashdesk_open,
            "can_view_history": _can_view_history(request.user, store),
            "can_open_cashdesk": can_open_cashdesk,
            "can_sell_without_shift": can_sell_without_shift,
            "cashiers": get_cashiers_for_store(store) if can_open_cashdesk and not cashdesk_open else [],
            "pin_authenticated_cashier": _is_pin_authenticated_cashier(request),
            "can_close_cashdesk": can_close_cashdesk,
            "can_apply_discounts": can_apply_discounts,
            "can_manage_receipts": can_manage_receipts,
            "checkout_idempotency_key": _checkout_key(request, store_id),
        },
    )


def _is_pin_authenticated_cashier(request):
    """Staff accounts must explicitly choose the cashier before opening a shift."""
    return (
        not request.user.is_staff
        and request.session.get("pin_authenticated_user_id") == request.user.pk
    )


@login_required
def variant_lookup(request, store_id):
    store = _resolve_store(request, store_id)
    require_store_permission(request.user, store, "pos.sale.create")

    query = request.GET.get("q", "").strip()
    results = []
    if query:
        cart = _get_cart(request, store_id)
        variants = search_variants(store=store, query=query, limit=None).filter(product__is_active=True)[:20]
        for variant in variants:
            cart_qty = cart.get(variant.barcode, 0)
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
                    "price": str(variant.sell_price),
                    "stock": variant.on_hand_qty,
                    "available": max(variant.on_hand_qty - cart_qty, 0),
                }
            )

    return JsonResponse({"results": results})


@login_required
@require_POST
def add_to_cart(request, store_id):
    store = _resolve_store(request, store_id)
    require_store_permission(request.user, store, "pos.sale.create")

    barcode = request.POST.get("barcode", "").strip()
    try:
        qty = int(request.POST.get("qty", "1"))
    except ValueError:
        qty = 1
    if not barcode:
        messages.error(request, "Нужен штрихкод")
        return redirect("pos:home", store_id=store.id)

    try:
        variant = get_variant_by_barcode(barcode)
    except NotFoundError:
        messages.error(request, "Вариант не найден")
        return redirect("pos:home", store_id=store.id)

    if variant.store_id != store.id:
        messages.error(request, "Вариант не относится к этому магазину")
        return redirect("pos:home", store_id=store.id)
    if not variant.is_active or not variant.product.is_active:
        messages.error(request, "Товар неактивен и недоступен для продажи")
        return redirect("pos:home", store_id=store.id)

    barcode = variant.barcode
    cart = _get_cart(request, store_id)
    current_qty = cart.get(barcode, 0)
    available_qty = variant.on_hand_qty - current_qty
    if available_qty <= 0:
        messages.error(request, "Товар отсутствует на складе")
        return redirect("pos:home", store_id=store.id)
    if qty <= 0:
        messages.error(request, "Некорректное количество")
        return redirect("pos:home", store_id=store.id)
    if qty > available_qty:
        messages.error(request, f"Недостаточно товара. Доступно: {available_qty}")
        return redirect("pos:home", store_id=store.id)
    cart[barcode] = current_qty + qty
    _set_cart(request, store_id, cart)

    return redirect("pos:home", store_id=store.id)


@login_required
def receipt_lookup(request, store_id):
    store = _resolve_store(request, store_id)
    require_store_permission(request.user, store, "pos.sale.create")

    receipt_id_raw = request.POST.get("receipt_id") or request.GET.get("receipt_id") or ""
    receipt_id_raw = receipt_id_raw.strip()
    if not receipt_id_raw:
        messages.error(request, "Введите номер чека")
        return redirect("pos:home", store_id=store.id)
    try:
        receipt_id = int(receipt_id_raw)
    except ValueError:
        messages.error(request, "Некорректный номер чека")
        return redirect("pos:home", store_id=store.id)

    receipt = SaleReceipt.objects.filter(pk=receipt_id, store=store).first()
    if not receipt:
        messages.error(request, "Чек не найден")
        return redirect("pos:home", store_id=store.id)

    return redirect("pos:receipt", store_id=store.id, receipt_id=receipt.id)


@login_required
@require_POST
def clear_cart(request, store_id):
    store = _resolve_store(request, store_id)
    require_store_permission(request.user, store, "pos.sale.create")
    _set_cart(request, store_id, {})
    return redirect("pos:home", store_id=store.id)


@login_required
@require_POST
def update_cart(request, store_id):
    store = _resolve_store(request, store_id)
    require_store_permission(request.user, store, "pos.sale.create")
    if request.method != "POST":
        return JsonResponse({"error": "Метод не поддерживается."}, status=405)

    action = (request.POST.get("action") or "").strip()
    barcode = (request.POST.get("barcode") or "").strip()
    if not barcode:
        return JsonResponse({"error": "Штрихкод не указан."}, status=400)

    try:
        variant = get_variant_by_barcode(barcode)
    except NotFoundError:
        return JsonResponse({"error": "Товар не найден."}, status=404)
    if variant.store_id != store.id:
        return JsonResponse({"error": "Товар не относится к магазину."}, status=400)
    if not variant.is_active or not variant.product.is_active:
        return JsonResponse({"error": "Товар неактивен и недоступен для продажи."}, status=400)

    cart = _get_cart(request, store_id)
    normalized_cart, variant_map = _normalize_cart(store, cart)
    if normalized_cart != cart:
        _set_cart(request, store_id, normalized_cart)
        cart = normalized_cart

    if action == "remove":
        cart.pop(variant.barcode, None)
    elif action == "set_qty":
        try:
            qty = int(request.POST.get("qty", "0"))
        except ValueError:
            return JsonResponse({"error": "Некорректное количество."}, status=400)
        if qty < 1:
            return JsonResponse({"error": "Количество должно быть больше нуля."}, status=400)
        if qty > variant.on_hand_qty:
            return JsonResponse({"error": f"Недостаточно товара. Доступно: {variant.on_hand_qty}."}, status=400)
        cart[variant.barcode] = qty
    else:
        return JsonResponse({"error": "Некорректное действие."}, status=400)

    _set_cart(request, store_id, cart)
    items, subtotal = _build_cart_items(store, cart)
    return JsonResponse({
        "ok": True,
        "cart": _serialize_cart(items, subtotal),
        "checkout_idempotency_key": _checkout_key(request, store_id),
    })


@login_required
@require_POST
def checkout(request, store_id):
    store = _resolve_store(request, store_id)
    require_store_permission(request.user, store, "pos.sale.create")

    idempotency_key = request.POST.get("idempotency_key", "").strip()
    if not idempotency_key or len(idempotency_key) > 64:
        messages.error(request, "Обновите страницу кассы и повторите оплату.")
        return redirect("pos:home", store_id=store.id)
    existing = SaleReceipt.objects.filter(
        store=store, cashier=request.user, idempotency_key=idempotency_key,
    ).first()
    if existing:
        return redirect("pos:receipt", store_id=store.id, receipt_id=existing.pk)
    if idempotency_key != _checkout_key(request, store_id):
        messages.error(request, "Корзина изменилась. Обновите страницу кассы.")
        return redirect("pos:home", store_id=store.id)

    cart = _get_cart(request, store_id)
    if not cart:
        messages.error(request, "Корзина пуста")
        return redirect("pos:home", store_id=store.id)

    items = []
    valid_cart = {}
    cart_has_invalid_items = False
    for barcode, qty in cart.items():
        try:
            variant = get_variant_by_barcode(barcode)
        except NotFoundError:
            cart_has_invalid_items = True
            continue
        if variant.store_id != store.id:
            cart_has_invalid_items = True
            continue
        items.append({"variant": variant, "qty": qty})
        valid_cart[variant.barcode] = qty

    if cart_has_invalid_items:
        _set_cart(request, store_id, valid_cart)
        messages.error(
            request,
            "Корзина изменилась: недоступные позиции удалены, продажа не проведена. Проверьте состав и повторите оплату.",
        )
        return redirect("pos:home", store_id=store.id)

    if not items:
        messages.error(request, "В корзине нет подходящих товаров")
        return redirect("pos:home", store_id=store.id)

    methods = request.POST.getlist("payment_method")
    amounts = request.POST.getlist("payment_amount")
    received_amounts = request.POST.getlist("payment_received")
    if len(methods) != len(amounts) or (received_amounts and len(methods) != len(received_amounts)):
        messages.error(request, "Некорректные данные оплаты")
        return redirect("pos:home", store_id=store.id)
    payments = []
    for index, (method, amount_raw) in enumerate(zip(methods, amounts)):
        received_raw = received_amounts[index].strip() if received_amounts else ""
        if not method and not amount_raw and not received_raw:
            continue
        try:
            amount = Decimal(amount_raw)
        except (InvalidOperation, TypeError):
            messages.error(request, "Некорректная сумма оплаты")
            return redirect("pos:home", store_id=store.id)
        if not amount.is_finite() or amount < 0:
            messages.error(request, "Некорректная сумма оплаты")
            return redirect("pos:home", store_id=store.id)
        payment = {"method": method, "amount": amount}
        if received_raw:
            try:
                received = Decimal(received_raw)
            except (InvalidOperation, TypeError):
                messages.error(request, "Некорректная принятая сумма наличных")
                return redirect("pos:home", store_id=store.id)
            if not received.is_finite() or received < 0:
                messages.error(request, "Некорректная принятая сумма наличных")
                return redirect("pos:home", store_id=store.id)
            payment["received"] = received
        if amount != 0 or "received" in payment:
            payments.append(payment)

    discount_type = request.POST.get("discount_type") or None
    discount_value_raw = request.POST.get("discount_value", "").strip()
    discount_value = None
    if discount_type and discount_type != "none" and not _can_apply_discounts(request.user, store):
        messages.error(request, "Нет прав на применение скидок")
        return redirect("pos:home", store_id=store.id)
    if discount_value_raw:
        try:
            discount_value = Decimal(discount_value_raw)
        except (InvalidOperation, TypeError):
            messages.error(request, "Некорректное значение скидки")
            return redirect("pos:home", store_id=store.id)

    try:
        receipt = create_sale(
            store=store,
            cashier=request.user,
            payments=payments,
            items=items,
            discount_type=discount_type,
            discount_value=discount_value,
            actor=request.user,
            idempotency_key=idempotency_key,
        )
    except Exception as exc:
        messages.error(request, str(exc))
        return redirect("pos:home", store_id=store.id)

    _set_cart(request, store_id, {})
    return redirect("pos:receipt", store_id=store.id, receipt_id=receipt.id)


@login_required
@require_POST
def open_cashdesk_view(request, store_id):
    store = _resolve_store(request, store_id)
    require_store_permission(request.user, store, "pos.cashdesk.open")
    try:
        pin_authenticated = _is_pin_authenticated_cashier(request)
        if pin_authenticated:
            cashier = request.user
        else:
            cashier = authenticate_cashier_for_store(
                profile_id=request.POST.get("cashier_id"),
                store=store,
                pin=request.POST.get("cashier_pin", ""),
                actor=request.user,
            )
            if cashier is None:
                messages.error(request, "Не удалось подтвердить кассира. Проверьте PIN или обратитесь к администратору.")
                return redirect("pos:home", store_id=store.id)

        open_cash_desk(store=store, actor=cashier)
        if cashier.pk != request.user.pk:
            login(request, cashier, backend="django.contrib.auth.backends.ModelBackend")
            request.session.pop("pin_authenticated_user_id", None)
        request.session["active_store_id"] = store.id
        _set_cart(request, store.id, {})
        messages.success(request, "Касса открыта")
    except Exception as exc:
        messages.error(request, str(exc))
    return redirect("pos:home", store_id=store.id)


@login_required
@require_POST
def close_cashdesk_view(request, store_id):
    store = _resolve_store(request, store_id)
    require_store_permission(request.user, store, "pos.cashdesk.close")

    cashdesk = store.cash_desks.filter(status="open").first()
    if not cashdesk:
        messages.error(request, "Нет открытой кассы")
        return redirect("pos:home", store_id=store.id)

    try:
        close_cash_desk(cash_desk=cashdesk, actor=request.user)
        messages.success(request, "Касса закрыта")
    except Exception as exc:
        messages.error(request, str(exc))
    return redirect("pos:home", store_id=store.id)


@login_required
def receipt_detail(request, store_id, receipt_id):
    store = _resolve_store(request, store_id)
    require_store_permission(request.user, store, "pos.sale.create")

    receipt = get_object_or_404(SaleReceipt, pk=receipt_id, store=store)
    items = receipt.items.select_related(
        "variant", "variant__product", "variant__color", "variant__print_pattern", "variant__size"
    ).prefetch_related("variant__additional_colors")
    refunded_qty_map = {
        row["sale_item_id"]: row["qty"]
        for row in RefundItem.objects.filter(sale_item__receipt=receipt)
        .values("sale_item_id")
        .annotate(qty=Sum("qty"))
    }
    refunded_amount_map = {
        row["sale_item_id"]: row["amount"]
        for row in RefundItem.objects.filter(sale_item__receipt=receipt)
        .values("sale_item_id")
        .annotate(amount=Sum("amount"))
    }
    for item in items:
        item.refunded_qty = refunded_qty_map.get(item.id, 0)
        item.refundable_qty = max(item.qty - item.refunded_qty, 0)
        refunded_amount = refunded_amount_map.get(item.id, Decimal("0"))
        item.refundable_amount = max(item.line_total - refunded_amount, Decimal("0"))
    line_discount_total = sum((item.line_discount_amount for item in items), Decimal("0"))
    receipt_discount_total = receipt.discount_amount
    discount_total = line_discount_total + receipt_discount_total
    subtotal_amount = receipt.total_amount + discount_total
    refunded_total = receipt.refunds.aggregate(total=Sum("total_amount"))["total"] or Decimal("0")
    remaining_amount = max(receipt.total_amount - refunded_total, Decimal("0"))
    payments = receipt.payments.all()
    method_map = dict(SalePayment.PaymentMethod.choices)
    refund_method_choices = list(RefundPayment.PaymentMethod.choices)
    refund_payments = [
        {
            "refund_id": refund.id,
            "method": method_map.get(payment.payment_method, payment.payment_method),
            "amount": payment.amount,
        }
        for refund in receipt.refunds.all().prefetch_related("payments")
        for payment in refund.payments.all()
    ]
    completed = receipt.status == SaleReceipt.Status.COMPLETED
    can_refund_partial = completed and _can_refund_partial(request.user, store)
    can_refund_full = completed and _can_refund_full(request.user, store)
    can_cancel = (receipt.status == SaleReceipt.Status.COMPLETED and not receipt.refunds.exists()
                  and user_has_store_permission(request.user, store, "pos.cancel.create"))

    return render(
        request,
        "pos/receipt_detail.html",
        {
            "store": store,
            "receipt": receipt,
            "items": items,
            "subtotal_amount": subtotal_amount,
            "line_discount_total": line_discount_total,
            "receipt_discount_total": receipt_discount_total,
            "discount_total": discount_total,
            "refunded_total": refunded_total,
            "remaining_amount": remaining_amount,
            "payments": payments,
            "refund_payments": refund_payments,
            "refund_payment_methods": refund_method_choices,
            "refund_mode": request.GET.get("refund") == "1" and (can_refund_partial or can_refund_full),
            "refund_default_method": payments[0].payment_method if len(payments) == 1 else "",
            "can_refund": can_refund_partial or can_refund_full,
            "can_refund_partial": can_refund_partial,
            "can_refund_full": can_refund_full,
            "can_cancel": can_cancel,
            "refund_idempotency_key": uuid4().hex,
            "cancellation_idempotency_key": uuid4().hex,
        },
    )


@login_required
@require_POST
def refund_receipt(request, store_id, receipt_id):
    store = _resolve_store(request, store_id)
    refund_type = request.POST.get("refund_type", "partial")
    if refund_type == "full":
        if not _can_refund_full(request.user, store):
            raise PermissionDenied("Missing full refund permission")
    else:
        if not _can_refund_partial(request.user, store):
            raise PermissionDenied("Missing refund permission")

    receipt = get_object_or_404(SaleReceipt, pk=receipt_id, store=store)
    refund_items = []
    idempotency_key = request.POST.get("idempotency_key")
    if idempotency_key and receipt.refunds.filter(idempotency_key=idempotency_key).exists():
        messages.success(request, "Возврат уже оформлен")
        return redirect("pos:receipt", store_id=store.id, receipt_id=receipt.id)
    if refund_type == "full":
        refunded_qty_map = {
            row["sale_item_id"]: row["qty"]
            for row in RefundItem.objects.filter(sale_item__receipt=receipt)
            .values("sale_item_id")
            .annotate(qty=Sum("qty"))
        }
        for item in receipt.items.all():
            remaining_qty = item.qty - refunded_qty_map.get(item.id, 0)
            if remaining_qty > 0:
                refund_items.append({"sale_item": item, "qty": remaining_qty})
    else:
        for item in receipt.items.all():
            qty_key = f"qty_{item.id}"
            try:
                qty = int(request.POST.get(qty_key, "0"))
                if qty < 0:
                    raise ValueError
            except ValueError:
                messages.error(request, "Некорректное количество возврата")
                return redirect("pos:receipt", store_id=store.id, receipt_id=receipt.id)
            if qty > 0:
                refund_items.append({"sale_item": item, "qty": qty})

    if not refund_items:
        messages.error(request, "Не указано количество для возврата")
        return redirect("pos:receipt", store_id=store.id, receipt_id=receipt.id)

    payment_methods = request.POST.getlist("refund_payment_method")
    payment_amounts = request.POST.getlist("refund_payment_amount")
    if len(payment_methods) != len(payment_amounts):
        messages.error(request, "Некорректные данные по способам возврата")
        return redirect("pos:receipt", store_id=store.id, receipt_id=receipt.id)

    refund_payments = []
    for method, amount_raw in zip(payment_methods, payment_amounts):
        method = (method or "").strip()
        amount_raw = (amount_raw or "").strip()
        if not method and not amount_raw:
            continue
        if not method or not amount_raw:
            messages.error(request, "Заполните метод и сумму для каждой строки возврата")
            return redirect("pos:receipt", store_id=store.id, receipt_id=receipt.id)
        try:
            amount = Decimal(amount_raw)
        except (InvalidOperation, TypeError):
            messages.error(request, "Некорректная сумма возврата")
            return redirect("pos:receipt", store_id=store.id, receipt_id=receipt.id)
        if not amount.is_finite() or amount <= 0:
            messages.error(request, "Сумма возврата должна быть больше нуля")
            return redirect("pos:receipt", store_id=store.id, receipt_id=receipt.id)
        refund_payments.append({"method": method, "amount": amount})

    if not refund_payments:
        messages.error(request, "Укажите хотя бы один способ возврата")
        return redirect("pos:receipt", store_id=store.id, receipt_id=receipt.id)

    try:
        create_refund(
            receipt=receipt,
            refund_items=refund_items,
            refund_type=refund_type,
            refund_payments=refund_payments,
            actor=request.user,
            idempotency_key=request.POST.get("idempotency_key"),
        )
        messages.success(request, "Возврат оформлен")
        if request.POST.get("from_history") and _can_view_history(request.user, store):
            return redirect("pos:history", store_id=store.id)
    except Exception as exc:
        messages.error(request, str(exc))

    return redirect("pos:receipt", store_id=store.id, receipt_id=receipt.id)


@login_required
@require_POST
def cancel_receipt_view(request, store_id, receipt_id):
    store = _resolve_store(request, store_id)
    require_store_permission(request.user, store, "pos.cancel.create")

    receipt = get_object_or_404(SaleReceipt, pk=receipt_id, store=store)
    reason = request.POST.get("reason", "")
    try:
        cancel_receipt(receipt=receipt, actor=request.user, reason=reason,
                       idempotency_key=request.POST.get("idempotency_key"))
        messages.success(request, "Чек отменен")
    except Exception as exc:
        messages.error(request, str(exc))
    return redirect("pos:receipt", store_id=store.id, receipt_id=receipt.id)
