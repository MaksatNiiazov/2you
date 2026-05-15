from accounts.services import (
    can_view_all_reports,
    get_user_effective_permission_codes,
    get_user_role_policy,
    require_permission,
    user_has_permission,
)
from core.utils import get_user_businesses


def has_perm(user, permission_code, *, store=None, business=None):
    resolved_business = business or (store.business if store else None)
    if resolved_business is None:
        raise ValueError("store or business must be provided for permission checks")
    return user_has_permission(user, resolved_business, permission_code)


def require_perm(user, permission_code, *, store=None, business=None):
    resolved_business = business or (store.business if store else None)
    if resolved_business is None:
        raise ValueError("store or business must be provided for permission checks")
    return require_permission(user, resolved_business, permission_code)


def require_store_permission(user, store, permission_code):
    return require_perm(user, permission_code, store=store)


def user_has_store_permission(user, store, permission_code):
    return has_perm(user, permission_code, store=store)


def user_has_any_business_permission(user, permission_codes):
    if getattr(user, "is_superuser", False):
        return True
    for business in get_user_businesses(user):
        for code in permission_codes:
            if has_perm(user, code, business=business):
                return True
    return False


def get_effective_permissions(user, *, store=None, business=None):
    resolved_business = business or (store.business if store else None)
    if resolved_business is None:
        return set()
    return get_user_effective_permission_codes(user, resolved_business)


def get_role_policy(user, *, store=None, business=None):
    resolved_business = business or (store.business if store else None)
    if resolved_business is None:
        return {
            "ownership_mode": "owned_only",
            "can_view_product_owner": False,
            "can_assign_product_owner": False,
            "report_scope": "store_only",
        }
    return get_user_role_policy(user, resolved_business)


def can_view_reports_all_stores(user, *, store=None, business=None):
    resolved_business = business or (store.business if store else None)
    if resolved_business is None:
        return False
    return can_view_all_reports(user, resolved_business)
