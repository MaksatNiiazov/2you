from calendar import monthrange
from datetime import date, timedelta
from decimal import Decimal

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Count, DecimalField, Sum, Value
from django.db.models.functions import Coalesce, ExtractWeekDay, TruncDay, TruncMonth
from django.shortcuts import render
from django.utils import timezone

from catalog.models import ProductVariant
from core.exceptions import PermissionDenied
from core.permissions import can_view_reports_all_stores, require_store_permission, user_has_store_permission
from core.utils import build_page_window, paginate_queryset
from pos.models import SaleItem, SalePayment, SaleReceipt
from reports.utils import build_workbook, workbook_response

MONTH_LABELS = [
    "Янв",
    "Фев",
    "Мар",
    "Апр",
    "Май",
    "Июн",
    "Июл",
    "Авг",
    "Сен",
    "Окт",
    "Ноя",
    "Дек",
]
WEEKDAY_LABELS = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]


def _resolve_store(request):
    store = getattr(request, "active_store", None)
    if not store:
        raise PermissionDenied("Active store is not selected")
    return store


def _parse_date(value, label, request):
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        messages.error(request, f"Некорректная дата: {label}.")
        return None


def _parse_range(request, default_start, default_end):
    start_raw = (request.GET.get("from") or "").strip()
    end_raw = (request.GET.get("to") or "").strip()
    start = _parse_date(start_raw, "Начало", request) or default_start
    end = _parse_date(end_raw, "Конец", request) or default_end
    if start and end and start > end:
        messages.error(request, "Дата начала больше даты окончания.")
        start, end = end, start
    return start, end, start.isoformat(), end.isoformat()


def _resolve_scope(request):
    store = _resolve_store(request)
    can_view_all = can_view_reports_all_stores(request.user, store=store)
    is_all = False
    scope = (request.GET.get("scope") or "store").strip()
    if can_view_all and scope == "all":
        is_all = True
    elif scope == "all" and not can_view_all:
        messages.error(request, "Недостаточно прав для просмотра всех магазинов.")
        scope = "store"
    scope_label = "Все магазины" if is_all else store.name
    return store, is_all, can_view_all, scope, scope_label


def _iter_days(start, end):
    total_days = (end - start).days
    for offset in range(total_days + 1):
        yield start + timedelta(days=offset)


def _iter_months(start, end):
    current = start.replace(day=1)
    end_month = end.replace(day=1)
    while current <= end_month:
        yield current
        year = current.year + (current.month // 12)
        month = 1 if current.month == 12 else current.month + 1
        current = current.replace(year=year, month=month)


def _build_daily_stats(receipts, start, end):
    daily_totals = {day: Decimal("0") for day in _iter_days(start, end)}
    daily_counts = {day: 0 for day in daily_totals}
    money_output = DecimalField(max_digits=12, decimal_places=2)
    rows = (
        receipts.annotate(day=TruncDay("created_at"))
        .values("day")
        .annotate(total=Coalesce(Sum("total_amount"), Value(0, output_field=money_output)), count=Count("id"))
    )
    for row in rows:
        day = row["day"].date()
        if day in daily_totals:
            daily_totals[day] = row["total"] or Decimal("0")
            daily_counts[day] = row["count"] or 0

    total_revenue = sum(daily_totals.values(), Decimal("0"))
    day_count = len(daily_totals) or 1
    avg_daily = total_revenue / day_count if daily_totals else Decimal("0")
    max_daily = max(daily_totals.values()) if daily_totals else Decimal("0")
    min_daily = min(daily_totals.values()) if daily_totals else Decimal("0")
    return {
        "totals": daily_totals,
        "counts": daily_counts,
        "summary": {
            "total": total_revenue,
            "avg_daily": avg_daily,
            "max_daily": max_daily,
            "min_daily": min_daily,
        },
    }


def _build_tick_labels(labels, max_ticks=7):
    if len(labels) <= max_ticks:
        return labels
    step = max(1, len(labels) // (max_ticks - 1))
    ticks = ["" for _ in labels]
    for index in range(0, len(labels), step):
        ticks[index] = labels[index]
    ticks[-1] = labels[-1]
    return ticks


@login_required
def report_home(request):
    store = _resolve_store(request)
    require_store_permission(request.user, store, "reports.view")
    return render(
        request,
        "reports/home.html",
        {
            "store": store,
            "can_view_purchase_price": user_has_store_permission(
                request.user,
                store,
                "catalog.view_purchase_price",
            ),
        },
    )


@login_required
def monthly_sales_report(request):
    store, is_all, can_view_all, scope, scope_label = _resolve_scope(request)
    require_store_permission(request.user, store, "reports.view")

    today = timezone.localdate()
    default_end = today
    default_start = (today.replace(day=1) - timedelta(days=330)).replace(day=1)
    start_date, end_date, start_raw, end_raw = _parse_range(request, default_start, default_end)
    if request.GET.get("export") == "1":
        require_store_permission(request.user, store, "reports.export")

    receipts = SaleReceipt.objects.exclude(status=SaleReceipt.Status.CANCELLED)
    if not is_all:
        receipts = receipts.filter(store=store)
    receipts = receipts.filter(created_at__date__gte=start_date, created_at__date__lte=end_date)

    daily_stats = _build_daily_stats(receipts, start_date, end_date)
    money_output = DecimalField(max_digits=12, decimal_places=2)
    monthly_rows = (
        receipts.annotate(month=TruncMonth("created_at"))
        .values("month")
        .annotate(total=Coalesce(Sum("total_amount"), Value(0, output_field=money_output)), count=Count("id"))
        .order_by("month")
    )
    monthly_map = {row["month"].date().replace(day=1): row for row in monthly_rows}

    rows = []
    chart_data = []
    labels = []
    for month in _iter_months(start_date, end_date):
        row = monthly_map.get(month)
        total = row["total"] if row else Decimal("0")
        count = row["count"] if row else 0
        avg_receipt = total / count if count else Decimal("0")
        label = f"{MONTH_LABELS[month.month - 1]} {month.year}"
        labels.append(label)
        rows.append([label, total, count, avg_receipt])
        chart_data.append(
            {
                "label": label,
                "value": float(total or 0),
                "display": str(total),
                "count": count,
            }
        )

    if request.GET.get("export") == "1":
        workbook = build_workbook(
            "Monthly Sales",
            ["Month", "Revenue", "Receipts", "Avg Receipt"],
            rows,
        )
        return workbook_response(workbook, "monthly_sales.xlsx")

    page_obj, page_size, page_sizes, query_params = paginate_queryset(request, rows)
    query_params.pop("export", None)
    page_numbers = build_page_window(page_obj)

    return render(
        request,
        "reports/monthly_sales.html",
        {
            "store": store,
            "scope": scope,
            "scope_label": scope_label,
            "can_view_all": can_view_all,
            "date_from": start_raw,
            "date_to": end_raw,
            "summary": daily_stats["summary"],
            "rows": page_obj.object_list,
            "chart_data": chart_data,
            "label_ticks": _build_tick_labels(labels, max_ticks=8),
            "page_obj": page_obj,
            "page_size": page_size,
            "page_sizes": page_sizes,
            "page_numbers": page_numbers,
            "query_params": query_params,
        },
    )


@login_required
def weekday_sales_report(request):
    store, is_all, can_view_all, scope, scope_label = _resolve_scope(request)
    require_store_permission(request.user, store, "reports.view")

    today = timezone.localdate()
    default_end = today
    default_start = today - timedelta(days=90)
    start_date, end_date, start_raw, end_raw = _parse_range(request, default_start, default_end)
    if request.GET.get("export") == "1":
        require_store_permission(request.user, store, "reports.export")

    receipts = SaleReceipt.objects.exclude(status=SaleReceipt.Status.CANCELLED)
    if not is_all:
        receipts = receipts.filter(store=store)
    receipts = receipts.filter(created_at__date__gte=start_date, created_at__date__lte=end_date)

    daily_stats = _build_daily_stats(receipts, start_date, end_date)
    money_output = DecimalField(max_digits=12, decimal_places=2)
    weekday_rows = (
        receipts.annotate(weekday=ExtractWeekDay("created_at"))
        .values("weekday")
        .annotate(total=Coalesce(Sum("total_amount"), Value(0, output_field=money_output)))
    )
    weekday_index_map = {1: 6, 2: 0, 3: 1, 4: 2, 5: 3, 6: 4, 7: 5}
    weekday_totals = {index: Decimal("0") for index in range(7)}
    for row in weekday_rows:
        index = weekday_index_map.get(row["weekday"])
        if index is not None:
            weekday_totals[index] = row["total"] or Decimal("0")

    day_counts = {index: 0 for index in range(7)}
    for day in _iter_days(start_date, end_date):
        day_counts[day.weekday()] += 1

    totals = [weekday_totals[index] for index in range(7)]

    max_total = max(totals) if totals else Decimal("0")
    min_total = min(totals) if totals else Decimal("0")
    highlight_best = max_total != min_total

    rows = []
    chart_data = []
    for index, label in enumerate(WEEKDAY_LABELS):
        total = totals[index]
        avg = total / day_counts[index] if day_counts[index] else Decimal("0")
        is_best = highlight_best and total == max_total
        is_worst = highlight_best and total == min_total
        rows.append([label, total, avg, "best" if is_best else "worst" if is_worst else ""])
        chart_data.append(
            {
                "label": label,
                "value": float(total or 0),
                "display": str(total),
                "best": is_best,
                "worst": is_worst,
            }
        )

    if request.GET.get("export") == "1":
        workbook = build_workbook(
            "Weekday Sales",
            ["Weekday", "Revenue", "Avg Revenue", "Highlight"],
            rows,
        )
        return workbook_response(workbook, "weekday_sales.xlsx")

    page_obj, page_size, page_sizes, query_params = paginate_queryset(request, rows)
    query_params.pop("export", None)
    page_numbers = build_page_window(page_obj)

    return render(
        request,
        "reports/weekday_sales.html",
        {
            "store": store,
            "scope": scope,
            "scope_label": scope_label,
            "can_view_all": can_view_all,
            "date_from": start_raw,
            "date_to": end_raw,
            "summary": daily_stats["summary"],
            "rows": page_obj.object_list,
            "chart_data": chart_data,
            "labels": WEEKDAY_LABELS,
            "page_obj": page_obj,
            "page_size": page_size,
            "page_sizes": page_sizes,
            "page_numbers": page_numbers,
            "query_params": query_params,
        },
    )


@login_required
def daily_sales_dynamics_report(request):
    store, is_all, can_view_all, scope, scope_label = _resolve_scope(request)
    require_store_permission(request.user, store, "reports.view")

    today = timezone.localdate()
    month_raw = (request.GET.get("month") or "").strip()
    if month_raw:
        try:
            year, month = [int(value) for value in month_raw.split("-", 1)]
        except ValueError:
            messages.error(request, "Некорректный месяц.")
            year, month = today.year, today.month
    else:
        year, month = today.year, today.month
    start_date = date(year, month, 1)
    end_date = date(year, month, monthrange(year, month)[1])

    if request.GET.get("export") == "1":
        require_store_permission(request.user, store, "reports.export")

    receipts = SaleReceipt.objects.exclude(status=SaleReceipt.Status.CANCELLED)
    if not is_all:
        receipts = receipts.filter(store=store)
    receipts = receipts.filter(created_at__date__gte=start_date, created_at__date__lte=end_date)

    daily_stats = _build_daily_stats(receipts, start_date, end_date)
    totals = daily_stats["totals"]
    counts = daily_stats["counts"]
    max_daily = daily_stats["summary"]["max_daily"]

    chart_data = []
    labels = []
    calendar_cells = [{"is_empty": True} for _ in range(start_date.weekday())]
    rows = []
    for day in _iter_days(start_date, end_date):
        total = totals[day]
        count = counts[day]
        labels.append(day.strftime("%d"))
        chart_data.append(
            {
                "label": day.strftime("%d.%m"),
                "value": float(total or 0),
                "display": str(total),
            }
        )
        heat = float(total / max_daily) if max_daily else 0
        calendar_cells.append(
            {
                "is_empty": False,
                "date": day,
                "total": total,
                "count": count,
                "heat": heat,
            }
        )
        rows.append([day.isoformat(), total, count])

    while len(calendar_cells) % 7 != 0:
        calendar_cells.append({"is_empty": True})

    if request.GET.get("export") == "1":
        workbook = build_workbook(
            "Daily Sales",
            ["Date", "Revenue", "Receipts"],
            rows,
        )
        return workbook_response(workbook, "daily_sales.xlsx")

    return render(
        request,
        "reports/daily_sales.html",
        {
            "store": store,
            "scope": scope,
            "scope_label": scope_label,
            "can_view_all": can_view_all,
            "month": f"{year:04d}-{month:02d}",
            "summary": daily_stats["summary"],
            "chart_data": chart_data,
            "label_ticks": _build_tick_labels(labels, max_ticks=8),
            "calendar_cells": calendar_cells,
        },
    )


@login_required
def daily_cash_report(request):
    report_date = request.GET.get("date") or str(timezone.localdate())
    export = request.GET.get("export") == "1"

    store = _resolve_store(request)
    require_store_permission(request.user, store, "reports.view")
    if export:
        require_store_permission(request.user, store, "reports.export")
    receipts = SaleReceipt.objects.filter(store=store, created_at__date=report_date)

    receipts = receipts.exclude(status=SaleReceipt.Status.CANCELLED)
    payments = SalePayment.objects.filter(receipt__in=receipts).select_related("receipt", "receipt__store")
    money_output = DecimalField(max_digits=12, decimal_places=2)
    method_totals = (
        payments.values("payment_method")
        .annotate(total=Coalesce(Sum("amount"), Value(0, output_field=money_output)))
        .order_by("payment_method")
    )
    method_map = {key: total for key, total in SalePayment.PaymentMethod.choices}
    totals = {row["payment_method"]: row["total"] for row in method_totals}
    total_amount = payments.aggregate(total=Coalesce(Sum("amount"), Value(0, output_field=money_output)))["total"]

    rows = [
        [
            payment.receipt.id,
            payment.receipt.store.name,
            method_map.get(payment.payment_method, payment.payment_method),
            payment.amount,
            payment.receipt.created_at,
        ]
        for payment in payments
    ]

    if export:
        workbook = build_workbook(
            "Daily Cash",
            ["Receipt", "Store", "Payment", "Amount", "Date"],
            rows,
        )
        return workbook_response(workbook, "daily_cash.xlsx")

    page_obj, page_size, page_sizes, query_params = paginate_queryset(request, rows)
    query_params.pop("export", None)
    page_numbers = build_page_window(page_obj)

    return render(
        request,
        "reports/daily_cash.html",
        {
            "store": store,
            "date": report_date,
            "total": total_amount,
            "totals": totals,
            "rows": page_obj.object_list,
            "page_obj": page_obj,
            "page_size": page_size,
            "page_sizes": page_sizes,
            "page_numbers": page_numbers,
            "query_params": query_params,
        },
    )


@login_required
def profit_report(request):
    date_from = request.GET.get("from")
    date_to = request.GET.get("to")
    export = request.GET.get("export") == "1"

    store = _resolve_store(request)
    require_store_permission(request.user, store, "reports.view")
    require_store_permission(request.user, store, "catalog.view_purchase_price")
    if export:
        require_store_permission(request.user, store, "reports.export")
    sale_items = SaleItem.objects.select_related("receipt", "variant", "variant__product").filter(
        receipt__store=store
    )

    if date_from:
        sale_items = sale_items.filter(receipt__created_at__date__gte=date_from)
    if date_to:
        sale_items = sale_items.filter(receipt__created_at__date__lte=date_to)

    rows = []
    total_profit = 0
    for item in sale_items:
        purchase_price = item.variant.purchase_price or 0
        profit = (item.unit_price - purchase_price) * item.qty
        total_profit += profit
        rows.append([
            item.receipt.id,
            item.variant.product.name,
            item.qty,
            item.unit_price,
            purchase_price,
            profit,
        ])

    if export:
        workbook = build_workbook(
            "Profit",
            ["Receipt", "Product", "Qty", "Sell", "Purchase", "Profit"],
            rows,
        )
        return workbook_response(workbook, "profit.xlsx")

    page_obj, page_size, page_sizes, query_params = paginate_queryset(request, rows)
    query_params.pop("export", None)
    page_numbers = build_page_window(page_obj)

    return render(
        request,
        "reports/profit.html",
        {
            "store": store,
            "rows": page_obj.object_list,
            "total_profit": total_profit,
            "date_from": date_from or "",
            "date_to": date_to or "",
            "page_obj": page_obj,
            "page_size": page_size,
            "page_sizes": page_sizes,
            "page_numbers": page_numbers,
            "query_params": query_params,
        },
    )


@login_required
def inventory_report(request):
    export = request.GET.get("export") == "1"
    store = _resolve_store(request)
    require_store_permission(request.user, store, "reports.view")
    if export:
        require_store_permission(request.user, store, "reports.export")
    variants = ProductVariant.objects.select_related("product", "color", "size", "store").filter(store=store)

    rows = [
        [
            variant.store.name,
            variant.product.name,
            variant.color.name,
            variant.size.name,
            variant.on_hand_qty,
            variant.sell_price,
        ]
        for variant in variants
    ]

    if export:
        workbook = build_workbook(
            "Inventory",
            ["Store", "Product", "Color", "Size", "Qty", "Sell Price"],
            rows,
        )
        return workbook_response(workbook, "inventory.xlsx")

    page_obj, page_size, page_sizes, query_params = paginate_queryset(request, rows)
    query_params.pop("export", None)
    page_numbers = build_page_window(page_obj)

    return render(
        request,
        "reports/inventory.html",
        {
            "store": store,
            "rows": page_obj.object_list,
            "page_obj": page_obj,
            "page_size": page_size,
            "page_sizes": page_sizes,
            "page_numbers": page_numbers,
            "query_params": query_params,
        },
    )


@login_required
def payment_report(request):
    date_from = request.GET.get("from")
    date_to = request.GET.get("to")
    export = request.GET.get("export") == "1"

    store = _resolve_store(request)
    require_store_permission(request.user, store, "reports.view")
    if export:
        require_store_permission(request.user, store, "reports.export")
    receipts = SaleReceipt.objects.exclude(status=SaleReceipt.Status.CANCELLED).filter(store=store)

    if date_from:
        receipts = receipts.filter(created_at__date__gte=date_from)
    if date_to:
        receipts = receipts.filter(created_at__date__lte=date_to)

    payments = SalePayment.objects.filter(receipt__in=receipts)
    money_output = DecimalField(max_digits=12, decimal_places=2)
    rows = (
        payments.values("payment_method")
        .annotate(total=Coalesce(Sum("amount"), Value(0, output_field=money_output)))
        .order_by("payment_method")
    )
    rendered_rows = [
        [dict(SalePayment.PaymentMethod.choices).get(row["payment_method"], row["payment_method"]), row["total"]]
        for row in rows
    ]

    if export:
        workbook = build_workbook(
            "Payments",
            ["Payment Method", "Total"],
            rendered_rows,
        )
        return workbook_response(workbook, "payment_methods.xlsx")

    page_obj, page_size, page_sizes, query_params = paginate_queryset(request, rendered_rows)
    query_params.pop("export", None)
    page_numbers = build_page_window(page_obj)

    return render(
        request,
        "reports/payment.html",
        {
            "store": store,
            "rows": page_obj.object_list,
            "date_from": date_from or "",
            "date_to": date_to or "",
            "page_obj": page_obj,
            "page_size": page_size,
            "page_sizes": page_sizes,
            "page_numbers": page_numbers,
            "query_params": query_params,
        },
    )
