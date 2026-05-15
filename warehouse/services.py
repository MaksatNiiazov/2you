from django.db import transaction

from audit.services import log_action, record_stock_movement
from accounts.services import require_permission
from catalog.models import ProductVariant
from core.exceptions import BusinessMismatchError, ConflictError, InsufficientStockError, NotFoundError
from .models import Transfer, TransferLine, WriteOff, WriteOffLine


def _normalize_variant(item):
    variant = item.get("variant")
    if hasattr(variant, "id"):
        return variant
    return ProductVariant.objects.get(pk=variant)


def _normalize_items(items):
    normalized = {}
    for entry in items:
        variant = _normalize_variant(entry)
        qty = int(entry.get("qty") or 0)
        if qty <= 0:
            raise ConflictError("Некорректное количество.")
        normalized[variant.id] = normalized.get(variant.id, 0) + qty
    return normalized


@transaction.atomic
def create_writeoff(*, store, warehouse, reason, items, actor):
    require_permission(actor, store.business, "warehouse.writeoff")
    if warehouse.store_id != store.id:
        raise BusinessMismatchError("Warehouse does not belong to store")
    reason = (reason or "").strip()
    if not reason:
        raise ConflictError("Укажите причину списания.")
    if not items:
        raise NotFoundError("Нет позиций для списания.")

    normalized = _normalize_items(items)
    variants = ProductVariant.objects.select_for_update().filter(id__in=normalized.keys())
    variant_map = {variant.id: variant for variant in variants}

    lines = []
    for variant_id, qty in normalized.items():
        variant = variant_map.get(variant_id)
        if not variant:
            raise NotFoundError("Товар не найден.")
        if variant.store_id != store.id:
            raise BusinessMismatchError("Variant does not belong to store")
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
    require_permission(actor, source_store.business, "warehouse.transfer")
    if source_store.id == destination_store.id:
        raise ConflictError("Магазины отправки и получения должны отличаться.")
    if source_store.business_id != destination_store.business_id:
        raise BusinessMismatchError("Stores belong to different businesses")
    if source_store.warehouse_id is None or destination_store.warehouse_id is None:
        raise NotFoundError("Warehouse not found for store")
    if not items:
        raise NotFoundError("Нет позиций для перемещения.")

    normalized = _normalize_items(items)
    source_variants = ProductVariant.objects.select_for_update().filter(id__in=normalized.keys())
    source_map = {variant.id: variant for variant in source_variants}

    variant_keys = [(variant.product_id, variant.color_id, variant.size_id) for variant in source_variants]
    destination_variants = ProductVariant.objects.select_for_update().filter(
        store=destination_store,
        product_id__in=[key[0] for key in variant_keys],
        color_id__in=[key[1] for key in variant_keys],
        size_id__in=[key[2] for key in variant_keys],
    )
    destination_map = {
        (variant.product_id, variant.color_id, variant.size_id): variant
        for variant in destination_variants
    }

    lines = []
    for variant_id, qty in normalized.items():
        source_variant = source_map.get(variant_id)
        if not source_variant:
            raise NotFoundError("Товар не найден.")
        if source_variant.store_id != source_store.id:
            raise BusinessMismatchError("Variant does not belong to store")
        if source_variant.on_hand_qty < qty:
            raise InsufficientStockError("Недостаточно товара на складе.")
        key = (source_variant.product_id, source_variant.color_id, source_variant.size_id)
        destination_variant = destination_map.get(key)
        if not destination_variant:
            raise NotFoundError("Нет соответствующего варианта в магазине назначения.")
        lines.append((source_variant, destination_variant, qty))

    transfer = Transfer.objects.create(
        source_store=source_store,
        source_warehouse=source_store.warehouse,
        destination_store=destination_store,
        destination_warehouse=destination_store.warehouse,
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
