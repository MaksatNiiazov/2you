from core.permissions import user_has_any_business_permission
from core.utils import is_cashdesk_open


NAV_CODES = {
    "pos": ["pos.sale.create"],
    "warehouse": ["warehouse.view", "warehouse.writeoff", "warehouse.transfer"],
    "purchases": ["purchasing.shipment.create", "purchasing.shipment.confirm"],
    "catalog": [
        "catalog.create_products",
        "catalog.edit_products",
        "catalog.variant.manage",
        "catalog.price.manage",
    ],
    "cash_history": ["pos.history.view", "pos.history.view_all"],
    "reports": ["reports.view"],
    "administration": ["stores.manage", "employees.manage", "users.manage", "roles.manage", "admin.access"],
}


def navigation(request):
    user = request.user
    if not getattr(user, "is_authenticated", False):
        return {
            "nav": {key: False for key in NAV_CODES},
            "active_store": None,
            "can_switch_store": False,
            "store_switch_blocked": False,
        }

    nav = {key: user_has_any_business_permission(user, codes) for key, codes in NAV_CODES.items()}
    active_store = getattr(request, "active_store", None)
    store_switch_blocked = bool(
        active_store and getattr(user, "is_superuser", False) and is_cashdesk_open(active_store)
    )
    can_switch_store = getattr(user, "is_superuser", False) and not store_switch_blocked
    return {
        "nav": nav,
        "active_store": active_store,
        "can_switch_store": can_switch_store,
        "store_switch_blocked": store_switch_blocked,
    }
