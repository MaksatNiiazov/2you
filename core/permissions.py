from accounts.services import (
    can_view_all_reports,
    expand_permission_codes,
    get_user_effective_permission_codes,
    get_user_role_policy,
    require_permission,
    user_has_permission,
)
from core.exceptions import PermissionDenied
from core.utils import get_accessible_store_ids, get_accessible_stores, get_user_businesses


def has_perm(user, permission_code, *, store=None, business=None):
    if store is not None:
        if business is not None and store.business_id != business.pk:
            return False
        if store.pk not in get_accessible_store_ids(user):
            return False
    resolved_business = business or (store.business if store else None)
    if resolved_business is None:
        raise ValueError("store or business must be provided for permission checks")
    return user_has_permission(user, resolved_business, permission_code)


def require_perm(user, permission_code, *, store=None, business=None):
    resolved_business = business or (store.business if store else None)
    if resolved_business is None:
        raise ValueError("store or business must be provided for permission checks")
    if not has_perm(user, permission_code, store=store, business=business):
        raise PermissionDenied(f"Missing permission or store access: {permission_code}")


def require_store_permission(user, store, permission_code):
    return require_perm(user, permission_code, store=store)


def user_has_store_permission(user, store, permission_code):
    return has_perm(user, permission_code, store=store)


def user_has_any_business_permission(user, permission_codes):
    candidates = {
        expanded
        for code in permission_codes
        for expanded in expand_permission_codes(code)
    }
    for business in get_user_businesses(user):
        if candidates.intersection(get_user_effective_permission_codes(user, business)):
            return True
    return False


def get_effective_permissions(user, *, store=None, business=None):
    if store is not None and (not get_accessible_stores(user).filter(pk=store.pk).exists()
                              or (business is not None and store.business_id != business.pk)):
        return set()
    resolved_business = business or (store.business if store else None)
    if resolved_business is None:
        return set()
    return get_user_effective_permission_codes(user, resolved_business)


def get_role_policy(user, *, store=None, business=None):
    resolved_business = business or (store.business if store else None)
    if store is not None and (not get_accessible_stores(user).filter(pk=store.pk).exists()
                              or (business is not None and store.business_id != business.pk)):
        resolved_business = None
    if resolved_business is None:
        return {
            "ownership_mode": "owned_only",
            "can_view_product_owner": False,
            "can_assign_product_owner": False,
            "report_scope": "store_only",
        }
    return get_user_role_policy(user, resolved_business)


def can_view_reports_all_stores(user, *, store=None, business=None):
    return get_role_policy(user, store=store, business=business)["report_scope"] == "all_stores"
