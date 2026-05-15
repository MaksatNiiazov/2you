from django.core.paginator import Paginator

from pos.models import CashDeskSession

from accounts.models import EmployeeProfile
from core.models import Business, Store


PAGE_SIZE_DEFAULT = 20
PAGE_SIZE_OPTIONS = (20, 50, 100)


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
    if getattr(user, "is_superuser", False):
        return Business.objects.all()
    return Business.objects.filter(employees__user=user, employees__is_active=True).distinct()


def get_accessible_stores(user):
    if getattr(user, "is_superuser", False):
        return Store.objects.all()

    profiles = EmployeeProfile.objects.filter(user=user, is_active=True).prefetch_related("stores")
    if not profiles.exists():
        return Store.objects.none()

    store_ids = set()
    business_ids = set()

    for profile in profiles:
        assigned = list(profile.stores.values_list("id", flat=True))
        if assigned:
            store_ids.update(assigned)
        else:
            business_ids.add(profile.business_id)

    qs = Store.objects.none()
    if business_ids:
        qs = qs | Store.objects.filter(business_id__in=business_ids)
    if store_ids:
        qs = qs | Store.objects.filter(id__in=store_ids)
    return qs.distinct()
