from decimal import Decimal

from django.conf import settings
from django.db.models import DecimalField, Sum, Value
from django.db.models.functions import Coalesce
from django.urls import reverse
from django.utils import timezone

from catalog.models import ProductVariant
from core.permissions import user_has_any_business_permission
from core.utils import get_accessible_stores
from notifications.models import TelegramOutbox
from pos.models import SaleReceipt
from purchasing.models import IncomingShipment
from warehouse.models import Transfer, WriteOff


def _fmt_money(value):
    if value is None:
        value = Decimal("0")
    return f"{value:,.2f}".replace(",", " ")


def dashboard_callback(request, context):
    today = timezone.localdate()
    low_stock_threshold = settings.LOW_STOCK_THRESHOLD

    today_receipts = SaleReceipt.objects.filter(created_at__date=today).exclude(status=SaleReceipt.Status.CANCELLED)
    today_sales_total = today_receipts.aggregate(
        total=Coalesce(
            Sum("total_amount"),
            Value(0, output_field=DecimalField(max_digits=12, decimal_places=2)),
        )
    )["total"]
    today_sales_count = today_receipts.count()

    pending_shipments = IncomingShipment.objects.filter(status__in=[IncomingShipment.Status.DRAFT, IncomingShipment.Status.SUBMITTED]).count()
    pending_telegram = TelegramOutbox.objects.filter(status=TelegramOutbox.Status.PENDING).count()
    low_stock_qs = ProductVariant.objects.filter(is_active=True, on_hand_qty__gt=0, on_hand_qty__lte=low_stock_threshold)
    low_stock_count = low_stock_qs.count()
    low_stock_items = list(
        low_stock_qs.select_related("store", "product", "color", "print_pattern", "size")
        .prefetch_related("additional_colors")
        .order_by("on_hand_qty", "product__name")[:8]
    )
    today_transfers = Transfer.objects.filter(created_at__date=today).count()
    today_writeoffs = WriteOff.objects.filter(created_at__date=today).count()
    today_shipments = IncomingShipment.objects.filter(created_at__date=today).count()

    activity = []
    for receipt in SaleReceipt.objects.select_related("store").order_by("-created_at")[:5]:
        activity.append(
            {
                "created_at": receipt.created_at,
                "type": "Продажа",
                "label": f"Чек #{receipt.id}",
                "place": receipt.store.name,
                "url": reverse("admin:pos_salereceipt_change", args=[receipt.id]),
            }
        )
    for transfer in Transfer.objects.select_related("source_store", "destination_store").order_by("-created_at")[:5]:
        activity.append(
            {
                "created_at": transfer.created_at,
                "type": "Перемещение",
                "label": f"Перемещение #{transfer.id}",
                "place": f"{transfer.source_store.name} -> {transfer.destination_store.name}",
                "url": reverse("admin:warehouse_transfer_change", args=[transfer.id]),
            }
        )
    for writeoff in WriteOff.objects.select_related("store").order_by("-created_at")[:5]:
        activity.append(
            {
                "created_at": writeoff.created_at,
                "type": "Списание",
                "label": f"Списание #{writeoff.id}",
                "place": writeoff.store.name,
                "url": reverse("admin:warehouse_writeoff_change", args=[writeoff.id]),
            }
        )
    for shipment in IncomingShipment.objects.select_related("store").order_by("-created_at")[:5]:
        activity.append(
            {
                "created_at": shipment.created_at,
                "type": "Поступление",
                "label": f"Поставка #{shipment.id}",
                "place": shipment.store.name,
                "url": reverse("admin:purchasing_incomingshipment_change", args=[shipment.id]),
            }
        )

    activity.sort(key=lambda row: row["created_at"], reverse=True)
    recent_activity = activity[:10]

    stores = get_accessible_stores(request.user).order_by("id")
    if stores.count() == 1:
        store_id = stores.first().id
        transfer_url = reverse("warehouse:transfers", args=[store_id])
        writeoff_url = reverse("warehouse:writeoffs", args=[store_id])
    else:
        transfer_url = reverse("warehouse:store_select")
        writeoff_url = reverse("warehouse:store_select")

    quick_actions = []
    if user_has_any_business_permission(request.user, ["employees.manage"]):
        quick_actions.append(
            {"title": "Добавить кассира", "url": reverse("admin:accounts_employeeprofile_add"), "icon": "person_add"}
        )
    if user_has_any_business_permission(request.user, ["roles.manage"]):
        quick_actions.append(
            {"title": "Роли и возможности", "url": reverse("admin:accounts_role_changelist"), "icon": "admin_panel_settings"}
        )
    if request.user.has_perm("catalog.add_product"):
        quick_actions.append({"title": "Добавить товар", "url": reverse("admin:catalog_product_add"), "icon": "inventory_2"})
    if request.user.has_perm("purchasing.add_incomingshipment"):
        quick_actions.append(
            {"title": "Создать поставку", "url": reverse("admin:purchasing_incomingshipment_add"), "icon": "local_shipping"}
        )
    if user_has_any_business_permission(request.user, ["warehouse.transfer"]):
        quick_actions.append({"title": "Новое перемещение", "url": transfer_url, "icon": "swap_horiz"})
    if user_has_any_business_permission(request.user, ["warehouse.writeoff"]):
        quick_actions.append({"title": "Новое списание", "url": writeoff_url, "icon": "delete_forever"})
    if request.user.has_perm("pos.view_salereceipt"):
        quick_actions.append({"title": "Открыть чеки", "url": reverse("admin:pos_salereceipt_changelist"), "icon": "receipt_long"})

    context.update(
        {
            "dashboard_today": today,
            "dashboard_kpis": [
                {"title": "Продажи за сегодня", "value": _fmt_money(today_sales_total), "suffix": "KGS", "icon": "payments"},
                {"title": "Чеки за сегодня", "value": str(today_sales_count), "suffix": "шт", "icon": "receipt_long"},
                {
                    "title": "Ожидают поставки",
                    "value": str(pending_shipments),
                    "suffix": "шт",
                    "icon": "inventory",
                },
                {"title": "Низкие остатки", "value": str(low_stock_count), "suffix": "позиций", "icon": "warning"},
            ],
            "dashboard_health_items": [
                {"label": "Ожидают подтверждения поставки", "value": pending_shipments, "icon": "inventory"},
                {"label": "Telegram в очереди", "value": pending_telegram, "icon": "send"},
                {"label": "Перемещения за сегодня", "value": today_transfers, "icon": "swap_horiz"},
                {"label": "Списания за сегодня", "value": today_writeoffs, "icon": "delete_forever"},
                {"label": "Поступления за сегодня", "value": today_shipments, "icon": "local_shipping"},
            ],
            "dashboard_stats_compact": [
                {"label": "Остатки <= порога", "value": low_stock_count},
                {"label": "Порог низкого остатка", "value": low_stock_threshold},
            ],
            "dashboard_low_stock_items": low_stock_items,
            "dashboard_recent_activity": recent_activity,
            "dashboard_quick_actions": quick_actions[:6],
            "dashboard_low_stock_threshold": low_stock_threshold,
            "dashboard_pending_telegram": pending_telegram,
            "dashboard_pending_shipments": pending_shipments,
        }
    )
    return context
