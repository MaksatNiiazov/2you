from django.core.paginator import Paginator
from django.db.models import F, Q, Subquery

from pos.models import CashDeskSession

from accounts.models import EmployeeProfile
from core.models import Business, Store


PAGE_SIZE_DEFAULT = 20
PAGE_SIZE_OPTIONS = (20, 50, 100)
_store_access_cache_generation = 0


def invalidate_store_access_cache():
    global _store_access_cache_generation
    _store_access_cache_generation += 1


def get_accessible_store_ids(user):
    cache = getattr(user, "_accessible_store_ids_cache", None)
    if cache and cache[0] == _store_access_cache_generation:
        return cache[1]
    ids = frozenset(get_accessible_stores(user).values_list("pk", flat=True))
    user._accessible_store_ids_cache = (_store_access_cache_generation, ids)
    return ids


def parse_page_size(value, default=PAGE_SIZE_DEFAULT, options=PAGE_SIZE_OPTIONS):
    try:
        size = int(value)
    except (TypeError, ValueError):
        return default
    if size not in options:
        return default
    return size


def paginate_queryset(request, items, default=PAGE_SIZE_DEFAULT, options=PAGE_SIZE_OPTIONS):
    page_size = parse_page_size(request.GET.get("page_size"), default=default, options=options)
    paginator = Paginator(items, page_size)
    page_number = request.GET.get("page") or 1
    page_obj = paginator.get_page(page_number)
    query_params = request.GET.copy()
    query_params.pop("page", None)
    return page_obj, page_size, options, query_params


def build_page_window(page_obj, radius=2):
    total_pages = page_obj.paginator.num_pages
    if total_pages <= 1:
        return []
    current = page_obj.number
    start = max(1, current - radius)
    end = min(total_pages, current + radius)
    pages = []
    if start > 1:
        pages.append(1)
        if start > 2:
            pages.append(None)
    pages.extend(range(start, end + 1))
    if end < total_pages:
        if end < total_pages - 1:
            pages.append(None)
        pages.append(total_pages)
    return pages


def is_cashdesk_open(store):
    if not store:
        return False
    return CashDeskSession.objects.filter(store=store, status=CashDeskSession.Status.OPEN).exists()


def get_user_businesses(user):
    if not getattr(user, "is_authenticated", False) or not getattr(user, "is_active", False):
        return Business.objects.none()
    if getattr(user, "is_superuser", False):
        return Business.objects.filter(is_active=True)
    return Business.objects.filter(is_active=True, employees__user=user, employees__is_active=True).distinct()


def get_accessible_stores(user):
    if not getattr(user, "is_authenticated", False) or not getattr(user, "is_active", False):
        return Store.objects.none()
    if getattr(user, "is_superuser", False):
        return Store.objects.filter(is_active=True, business__is_active=True)

    profiles = EmployeeProfile.objects.filter(
        user=user,
        is_active=True,
        business__is_active=True,
    )
    businesses_without_store_restrictions = profiles.filter(
        stores__isnull=True,
    ).values("business_id")
    explicitly_assigned_store_ids = profiles.filter(
        stores__is_active=True,
        stores__business_id=F("business_id"),
    ).values("stores__id")
    return Store.objects.filter(
        is_active=True,
        business__is_active=True,
    ).filter(
        Q(business_id__in=Subquery(businesses_without_store_restrictions))
        | Q(pk__in=Subquery(explicitly_assigned_store_ids))
    ).distinct()


def is_store_switch_blocked(user):
    """Only the user's own open shift prevents changing stores."""
    if not getattr(user, "is_authenticated", False):
        return False
    return CashDeskSession.objects.filter(opened_by=user, status=CashDeskSession.Status.OPEN).exists()
