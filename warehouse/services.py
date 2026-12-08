from django.db import transaction
from django.db.models import Q
from decimal import Decimal, InvalidOperation

from audit.services import log_action, record_stock_movement
from accounts.services import require_permission
from catalog.models import ProductVariant
from core.exceptions import BusinessMismatchError, ConflictError, InsufficientStockError, NotFoundError, PermissionDenied
from core.models import Store, Warehouse
from core.utils import get_accessible_stores
from .models import Transfer, TransferLine, WriteOff, WriteOffLine


def require_stock_access(actor, store, permission):
    store = Store.objects.select_related("business").get(pk=store.pk)
    if not actor or not actor.is_authenticated or not actor.is_active:
        raise PermissionDenied("An active authenticated actor is required")
    require_permission(actor, store.business, permission)
    if not store.is_active or not store.business.is_active or not get_accessible_stores(actor).filter(pk=store.pk).exists():
        raise PermissionDenied("Store is not accessible")
    return store


def validate_warehouse(store, warehouse):
    warehouse = Warehouse.objects.get(pk=warehouse.pk)
    if warehouse.store_id != store.pk:
        raise BusinessMismatchError("Warehouse does not belong to store")
    if not warehouse.is_active:
        raise ConflictError("Warehouse is inactive")
    return warehouse


def validate_variant(store, variant):
    color_components = [variant.color, *variant.additional_colors.all()]
    attributes = [variant.product, variant.size, *color_components]
    if variant.print_pattern_id:
        attributes.append(variant.print_pattern)
    if variant.store_id != store.pk or any(
        related.business_id != store.business_id
        for related in attributes
    ):
        raise BusinessMismatchError("Variant does not belong to store/business")


def stock_quantity(value, *, allow_zero=False):
    try:
        number = Decimal(str(value))
        if not number.is_finite() or number != number.to_integral_value() or number < (0 if allow_zero else 1) or number > 2147483647:
            raise ValueError
    except (InvalidOperation, TypeError, ValueError):
        raise ConflictError("Quantity must be a valid whole number") from None
    return int(number)


def _normalize_variant(item):
    variant = item.get("variant")
    if hasattr(variant, "id"):
        return variant
    try:
        return ProductVariant.objects.get(pk=variant)
    except (ProductVariant.DoesNotExist, ValueError, TypeError):
        raise NotFoundError("Товар не найден.") from None


def _normalize_items(items):
    normalized = {}
    for entry in items:
        variant = _normalize_variant(entry)
        qty = stock_quantity(entry.get("qty"))
        normalized[variant.id] = normalized.get(variant.id, 0) + qty
    if not normalized:
        raise NotFoundError("Нет позиций.")
    return normalized


@transaction.atomic
def create_writeoff(*, store, warehouse, reason, items, actor):
    store = require_stock_access(actor, store, "warehouse.writeoff")
    warehouse = validate_warehouse(store, warehouse)
    reason = (reason or "").strip()
    if not reason:
        raise ConflictError("Укажите причину списания.")
    if not items:
        raise NotFoundError("Нет позиций для списания.")

    normalized = _normalize_items(items)
    variants = ProductVariant.objects.select_for_update().filter(id__in=normalized.keys()).order_by("pk")
    variant_map = {variant.id: variant for variant in variants}

    lines = []
    for variant_id, qty in normalized.items():
        variant = variant_map.get(variant_id)
        if not variant:
            raise NotFoundError("Товар не найден.")
        validate_variant(store, variant)
        if variant.on_hand_qty < qty:
            raise InsufficientStockError("Недостаточно товара на складе.")
        lines.append((variant, qty))

    writeoff = WriteOff.objects.create(
        store=store,
        warehouse=warehouse,
        reason=reason,
        created_by=actor,
    )
    WriteOffLine.objects.bulk_create(
        [WriteOffLine(writeoff=writeoff, variant=variant, qty=qty) for variant, qty in lines]
    )

    for variant, qty in lines:
        variant.on_hand_qty -= qty
        variant.save(update_fields=["on_hand_qty"])
        record_stock_movement(
            variant=variant,
            store=store,
            warehouse=warehouse,
            delta=-qty,
            reason="write_off",
            ref_type="WriteOff",
            ref_id=writeoff.id,
            created_by=actor,
        )

    log_action(
        actor,
        "warehouse.writeoff.create",
        writeoff,
        after={
            "reason": reason,
            "items": [{"variant": variant.id, "qty": qty} for variant, qty in lines],
        },
    )
    return writeoff


@transaction.atomic
def create_transfer(*, source_store, destination_store, items, actor):
    source_store = require_stock_access(actor, source_store, "warehouse.transfer")
    destination_store = require_stock_access(actor, destination_store, "warehouse.transfer")
    if source_store.id == destination_store.id:
        raise ConflictError("Магазины отправки и получения должны отличаться.")
    if source_store.business_id != destination_store.business_id:
        raise BusinessMismatchError("Stores belong to different businesses")
    try:
        source_warehouse = validate_warehouse(source_store, source_store.warehouse)
        destination_warehouse = validate_warehouse(destination_store, destination_store.warehouse)
    except Warehouse.DoesNotExist:
        raise NotFoundError("Warehouse not found for store") from None
    if not items:
        raise NotFoundError("Нет позиций для перемещения.")

    normalized = _normalize_items(items)
    # Lock both sides in one global order, including for opposing transfers.
    variants = list(ProductVariant.objects.select_for_update().filter(
        Q(id__in=normalized) | Q(store=destination_store)
    ).order_by("pk"))
    source_map = {variant.id: variant for variant in variants if variant.id in normalized}
    destination_variants = [variant for variant in variants if variant.store_id == destination_store.pk]
    destination_map = {
        (variant.product_id, variant.variant_signature, variant.size_id): variant
        for variant in destination_variants
    }

    lines = []
    for variant_id, qty in normalized.items():
        source_variant = source_map.get(variant_id)
        if not source_variant:
            raise NotFoundError("Товар не найден.")
        validate_variant(source_store, source_variant)
        if source_variant.on_hand_qty < qty:
            raise InsufficientStockError("Недостаточно товара на складе.")
        key = (source_variant.product_id, source_variant.variant_signature, source_variant.size_id)
        destination_variant = destination_map.get(key)
        if not destination_variant:
            raise NotFoundError("Нет соответствующего варианта в магазине назначения.")
        validate_variant(destination_store, destination_variant)
        stock_quantity(destination_variant.on_hand_qty + qty, allow_zero=True)
        lines.append((source_variant, destination_variant, qty))

    transfer = Transfer.objects.create(
        source_store=source_store,
        source_warehouse=source_warehouse,
        destination_store=destination_store,
        destination_warehouse=destination_warehouse,
        created_by=actor,
    )

    TransferLine.objects.bulk_create(
        [
            TransferLine(
                transfer=transfer,
                variant=source_variant,
                destination_variant=destination_variant,
                qty=qty,
            )
            for source_variant, destination_variant, qty in lines
        ]
    )

    for source_variant, destination_variant, qty in lines:
        source_variant.on_hand_qty -= qty
        destination_variant.on_hand_qty += qty
        source_variant.save(update_fields=["on_hand_qty"])
        destination_variant.save(update_fields=["on_hand_qty"])
        record_stock_movement(
            variant=source_variant,
            store=source_store,
            warehouse=source_store.warehouse,
            delta=-qty,
            reason="transfer_out",
            ref_type="Transfer",
            ref_id=transfer.id,
            created_by=actor,
        )
        record_stock_movement(
            variant=destination_variant,
            store=destination_store,
            warehouse=destination_store.warehouse,
            delta=qty,
            reason="transfer_in",
            ref_type="Transfer",
            ref_id=transfer.id,
            created_by=actor,
        )

    log_action(
        actor,
        "warehouse.transfer.create",
        transfer,
        after={
            "from": source_store.id,
            "to": destination_store.id,
            "items": [
                {
                    "variant": source_variant.id,
                    "destination_variant": destination_variant.id,
                    "qty": qty,
                }
                for source_variant, destination_variant, qty in lines
            ],
        },
    )
    return transfer
