from django.db import transaction

from audit.services import log_action
from .models import Business, Store, Warehouse


@transaction.atomic
def create_business(*, name, currency_code=None, actor=None):
    business = Business.objects.create(
        name=name,
        currency_code=currency_code or Business._meta.get_field("currency_code").get_default(),
    )
    log_action(actor, "business.create", business, after={"name": name})
    return business


@transaction.atomic
def create_store(*, business, name, address="", timezone="", warehouse_name="Main", actor=None):
    store = Store.objects.create(
        business=business,
        name=name,
        address=address,
        timezone=timezone,
    )
    from core.utils import invalidate_store_access_cache
    invalidate_store_access_cache()
    log_action(actor, "store.create", store, after={"name": name})
    warehouse = create_warehouse(store=store, name=warehouse_name, actor=actor)
    return store, warehouse


@transaction.atomic
def create_warehouse(*, store, name="Main", actor=None):
    store = Store.objects.select_for_update().select_related("business").get(pk=store.pk)
    existing = Warehouse.objects.filter(store=store).first()
    if existing:
        return existing

    name = (name or "").strip()
    if not name:
        raise ValueError("Warehouse name is required.")

    warehouse = Warehouse.objects.create(store=store, name=name)
    log_action(actor, "warehouse.create", warehouse, after={"name": warehouse.name}, business=store.business)
    return warehouse


@transaction.atomic
def update_business(*, business, name=None, currency_code=None, is_active=None, actor=None):
    before = {"name": business.name, "currency_code": business.currency_code, "is_active": business.is_active}
    if name is not None:
        business.name = name
    if currency_code is not None:
        business.currency_code = currency_code
    if is_active is not None:
        business.is_active = is_active
    business.save(update_fields=["name", "currency_code", "is_active"])
    if before["is_active"] != business.is_active:
        from accounts.services import invalidate_permission_cache
        invalidate_permission_cache()
        from core.utils import invalidate_store_access_cache
        invalidate_store_access_cache()
    log_action(actor, "business.update", business, before=before, after={"name": business.name})
    return business


@transaction.atomic
def update_store(*, store, name=None, address=None, timezone=None, is_active=None, actor=None):
    before = {"name": store.name, "address": store.address, "timezone": store.timezone, "is_active": store.is_active}
    if name is not None:
        store.name = name
    if address is not None:
        store.address = address
    if timezone is not None:
        store.timezone = timezone
    if is_active is not None:
        store.is_active = is_active
    store.save(update_fields=["name", "address", "timezone", "is_active"])
    from core.utils import invalidate_store_access_cache
    invalidate_store_access_cache()
    log_action(actor, "store.update", store, before=before, after={"name": store.name})
    return store
