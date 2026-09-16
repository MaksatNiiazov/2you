from core.permissions import has_perm
from core.utils import get_accessible_stores, is_store_switch_blocked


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
    "inventory": ["inventory.session.start", "inventory.session.submit", "inventory.session.accept", "inventory.session.reject"],
    "administration": ["stores.manage", "employees.manage", "users.manage", "roles.manage", "admin.access"],
}


def build_navigation(user, *, store=None, business=None):
    """Build navigation only for the currently selected store/business."""
    if store is None and business is None:
        return {key: False for key in NAV_CODES}
    return {
        key: any(has_perm(user, code, store=store, business=business) for code in codes)
        for key, codes in NAV_CODES.items()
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

    active_store = getattr(request, "active_store", None)
    nav = build_navigation(user, store=active_store)
    store_switch_blocked = is_store_switch_blocked(user)
    can_switch_store = get_accessible_stores(user).count() > 1 and not store_switch_blocked
    return {
        "nav": nav,
        "active_store": active_store,
        "can_switch_store": can_switch_store,
        "store_switch_blocked": store_switch_blocked,
    }
