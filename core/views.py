from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import DecimalField, Sum, Value
from django.db.models.functions import Coalesce
from django.shortcuts import redirect, render
from django.utils import timezone

from audit.services import log_action
from catalog.models import ProductVariant
from core.permissions import user_has_any_business_permission
from core.utils import get_accessible_stores, is_cashdesk_open
from pos.models import CashDeskSession, SaleReceipt


@login_required
def home(request):
    nav = {
        "pos": user_has_any_business_permission(request.user, ["pos.sale.create"]),
        "cash_history": user_has_any_business_permission(
            request.user,
            ["pos.history.view", "pos.history.view_all"],
        ),
        "warehouse": user_has_any_business_permission(
            request.user,
            [
                "warehouse.view",
                "warehouse.writeoff",
                "warehouse.transfer",
            ],
        ),
        "purchases": user_has_any_business_permission(
            request.user, ["purchasing.shipment.create", "purchasing.shipment.confirm"]
        ),
        "catalog": user_has_any_business_permission(
            request.user,
            [
                "catalog.create_products",
                "catalog.edit_products",
                "catalog.variant.manage",
                "catalog.price.manage",
            ],
        ),
        "reports": user_has_any_business_permission(request.user, ["reports.view"]),
        "administration": user_has_any_business_permission(
            request.user,
            ["stores.manage", "employees.manage", "users.manage", "roles.manage", "admin.access"],
        ),
    }
    active_store = getattr(request, "active_store", None)
    store_ids = [active_store.id] if active_store else []

    show_sales = nav["reports"] or nav["pos"] or nav["cash_history"]
    show_stock = nav["catalog"] or nav["reports"] or nav["warehouse"]
    show_cashdesk = (nav["pos"] or nav["cash_history"]) and bool(store_ids)

    today_sales_total = 0
    today_sales_count = 0
    low_stock_threshold = settings.LOW_STOCK_THRESHOLD
    low_stock_limit = settings.DASHBOARD_LOW_STOCK_LIMIT
    low_stock_count = 0
    low_stock_items = []
    cashdesk_open_count = 0
    cashdesk_total = 0

    if store_ids and show_sales:
        receipts = SaleReceipt.objects.filter(
            store_id__in=store_ids,
            created_at__date=timezone.localdate(),
        ).exclude(status=SaleReceipt.Status.CANCELLED)
        today_sales_total = receipts.aggregate(
            total=Coalesce(
                Sum("total_amount"),
                Value(0, output_field=DecimalField(max_digits=12, decimal_places=2)),
            )
        )["total"]
        today_sales_count = receipts.count()

    if store_ids and show_stock:
        low_stock_base = ProductVariant.objects.filter(
            store_id__in=store_ids,
            is_active=True,
            on_hand_qty__lte=low_stock_threshold,
        )
        low_stock_count = low_stock_base.count()
        low_stock_items = list(
            low_stock_base.select_related("product", "color", "size", "store")
            .order_by("on_hand_qty", "product__name")[:low_stock_limit]
        )

    if show_cashdesk:
        cashdesk_total = len(store_ids)
        cashdesk_open_count = CashDeskSession.objects.filter(
            store_id__in=store_ids,
            status=CashDeskSession.Status.OPEN,
        ).count()

    return render(
        request,
        "home.html",
        {
            "nav": nav,
            "show_sales": show_sales,
            "show_stock": show_stock,
            "show_cashdesk": show_cashdesk,
            "active_store": active_store,
            "today_sales_total": today_sales_total,
            "today_sales_count": today_sales_count,
            "low_stock_count": low_stock_count,
            "low_stock_items": low_stock_items,
            "low_stock_threshold": low_stock_threshold,
            "cashdesk_open_count": cashdesk_open_count,
            "cashdesk_total": cashdesk_total,
        },
    )


@login_required
def administration(request):
    can_stores = user_has_any_business_permission(request.user, ["stores.manage"])
    can_employees = user_has_any_business_permission(request.user, ["employees.manage", "users.manage"])
    can_roles = user_has_any_business_permission(request.user, ["roles.manage"])
    can_role_assignment = user_has_any_business_permission(request.user, ["roles.manage", "admin.access"])
    can_admin = user_has_any_business_permission(request.user, ["admin.access"])

    return render(
        request,
        "administration/home.html",
        {
            "can_stores": can_stores,
            "can_employees": can_employees,
            "can_roles": can_roles,
            "can_role_assignment": can_role_assignment,
            "can_admin": can_admin,
        },
    )


@login_required
def store_select(request):
    stores = get_accessible_stores(request.user)
    active_store_id = request.session.get("active_store_id")
    is_superuser = getattr(request.user, "is_superuser", False)
    if active_store_id and not is_superuser:
        return redirect("core:home")

    active_store = stores.filter(id=active_store_id).first() if active_store_id else None
    switch_blocked = is_cashdesk_open(active_store) if active_store else False
    block_message = "Закройте смену кассы перед сменой магазина."
    can_switch = is_superuser and not switch_blocked

    if request.method == "POST":
        if switch_blocked:
            messages.error(request, block_message)
            return redirect("core:home")
        store_id = request.POST.get("store_id")
        store = stores.filter(id=store_id).first()
        if not store:
            messages.error(request, "Выберите доступный магазин.")
        else:
            previous_store_id = active_store.id if active_store else None
            request.session["active_store_id"] = store.id
            request.session.modified = True
            if is_superuser and store.id != previous_store_id:
                log_action(
                    request.user,
                    "store.switch",
                    store,
                    before={"store_id": previous_store_id},
                    after={"store_id": store.id},
                    metadata={"from": previous_store_id, "to": store.id},
                    business=store.business,
                )
            return redirect(request.POST.get("next") or "core:home")

    return render(
        request,
        "core/store_select.html",
        {
            "stores": stores,
            "active_store_id": active_store_id,
            "can_switch": can_switch,
            "switch_blocked": switch_blocked,
            "block_message": block_message,
        },
    )
