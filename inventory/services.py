from django.db import transaction
from django.utils import timezone

from audit.services import log_action, record_stock_movement
from audit.models import StockMovement
from catalog.services import expand_barcode_candidates
from catalog.models import Product, ProductVariant
from core.exceptions import BusinessMismatchError, ConflictError, InventorySessionStateError, NotFoundError
from warehouse.services import require_stock_access, validate_warehouse, validate_variant, stock_quantity
from .models import InventorySession, InventorySessionItem


def _locked_session(session, actor, permission, expected_status):
    session = InventorySession.objects.select_for_update().get(pk=session.pk)
    require_stock_access(actor, session.store, permission)
    validate_warehouse(session.store, session.warehouse)
    if session.status != expected_status:
        raise InventorySessionStateError(f"Session must be in {expected_status} state")
    return session


def variants_for_stock_count(store):
    """Omit empty archived variants but retain any physical stock for reconciliation."""
    return ProductVariant.objects.filter(store=store).exclude(is_active=False, on_hand_qty=0)


@transaction.atomic
def start_session(*, store, warehouse, actor):
    store = require_stock_access(actor, store, "inventory.session.start")
    warehouse = validate_warehouse(store, warehouse)
    # Complete all locks before recording the snapshot timestamp.
    variants = list(variants_for_stock_count(store).select_for_update().order_by("pk"))
    for variant in variants:
        validate_variant(store, variant)
        stock_quantity(variant.on_hand_qty, allow_zero=True)

    session = InventorySession.objects.create(
        store=store,
        warehouse=warehouse,
        status=InventorySession.Status.COUNTING,
        snapshot_at=timezone.now(),
        created_by=actor,
    )

    items = [
        InventorySessionItem(
            session=session,
            variant_id=variant.pk,
            expected_qty=variant.on_hand_qty,
            counted_qty=0,
            difference_qty=-variant.on_hand_qty,
        )
        for variant in variants
    ]
    if items:
        InventorySessionItem.objects.bulk_create(items, batch_size=1000)

    log_action(actor, "inventory.session.start", session, after={"status": session.status})
    return session


@transaction.atomic
def scan_barcode(*, session, barcode, actor=None):
    session = _locked_session(session, actor, "inventory.session.start", InventorySession.Status.COUNTING)

    candidates = expand_barcode_candidates(barcode)
    variant = None
    for candidate in candidates:
        try:
            variant = ProductVariant.objects.select_for_update().get(barcode=candidate)
            break
        except ProductVariant.DoesNotExist:
            continue
    if not variant:
        raise NotFoundError("Variant not found for barcode")

    if variant.store_id != session.store_id:
        raise BusinessMismatchError("Variant does not belong to store")
    validate_variant(session.store, variant)

    try:
        item = InventorySessionItem.objects.select_for_update().get(session=session, variant=variant)
    except InventorySessionItem.DoesNotExist:
        raise ConflictError("Catalog changed after inventory snapshot; restart the inventory session") from None

    item.counted_qty += 1
    item.difference_qty = item.counted_qty - item.expected_qty
    item.save(update_fields=["counted_qty", "difference_qty"])
    log_action(actor, "inventory.session.scan", item, after={"counted_qty": item.counted_qty}, business=session.store.business)

    return item


@transaction.atomic
def submit_session(*, session, actor):
    session = _locked_session(session, actor, "inventory.session.submit", InventorySession.Status.COUNTING)

    session.status = InventorySession.Status.SUBMITTED
    session.save(update_fields=["status"])
    log_action(actor, "inventory.session.submit", session, after={"status": session.status})
    return session


@transaction.atomic
def apply_import_stock_counts(
    *, store, warehouse, actor, counted_qty_by_variant_id, source_sha256, metadata,
    deactivate_zero_stock=False,
):
    """Apply imported quantities directly and audit every changed variant."""
    store = require_stock_access(actor, store, "inventory.session.accept")
    warehouse = validate_warehouse(store, warehouse)
    if deactivate_zero_stock:
        from accounts.services import require_permission
        from catalog.services import update_product, update_variant_status

        require_permission(actor, store.business, "catalog.product.edit")
        require_permission(actor, store.business, "catalog.variant.manage")
    variants = list(
        ProductVariant.objects.select_for_update()
        .filter(store=store)
        .select_related("product", "color", "size")
        .prefetch_related("additional_colors", "print_pattern")
        .order_by("pk")
    )
    if {variant.pk for variant in variants} != set(counted_qty_by_variant_id):
        raise ConflictError("Импортные количества не покрывают все варианты магазина.")
    before_total = sum(variant.on_hand_qty for variant in variants)
    changed = []
    deactivated_variant_ids = []
    for variant in variants:
        validate_variant(store, variant)
        counted_qty = stock_quantity(counted_qty_by_variant_id[variant.pk], allow_zero=True)
        delta = counted_qty - variant.on_hand_qty
        if delta:
            before_qty = variant.on_hand_qty
            variant.on_hand_qty = counted_qty
            variant.save(update_fields=["on_hand_qty"])
            record_stock_movement(
                variant=variant,
                store=store,
                warehouse=warehouse,
                delta=delta,
                reason=StockMovement.Reason.CORRECTION,
                ref_type="StockSync",
                ref_id=source_sha256,
                created_by=actor,
            )
            changed.append({
                "variant_id": variant.pk,
                "barcode": variant.barcode,
                "before_qty": before_qty,
                "counted_qty": counted_qty,
                "delta": delta,
            })
        if deactivate_zero_stock and counted_qty == 0 and variant.is_active:
            update_variant_status(variant=variant, is_active=False, actor=actor)
            deactivated_variant_ids.append(variant.pk)

    deactivated_product_ids = []
    if deactivate_zero_stock:
        # A product can also be sold in another store.
        archived_ids = set(deactivated_variant_ids)
        affected_products = {v.product_id for v in variants if v.pk in archived_ids}
        products_to_deactivate = Product.objects.filter(
            business=store.business, pk__in=affected_products, is_active=True,
        ).exclude(variants__is_active=True).order_by("pk")
        for product in products_to_deactivate:
            update_product(product=product, is_active=False, actor=actor)
            deactivated_product_ids.append(product.pk)

    after_total = sum(counted_qty_by_variant_id.values())
    log_action(
        actor,
        "stock.import_sync",
        store,
        before={"variant_count": len(variants), "stock_total": before_total},
        after={
            "variant_count": len(variants),
            "stock_total": after_total,
            "changed_variants": len(changed),
            "deactivated_variants": len(deactivated_variant_ids),
            "deactivated_products": len(deactivated_product_ids),
        },
        metadata={
            **(metadata or {}),
            "source_sha256": source_sha256,
            "movements": changed,
            "deactivated_variant_ids": deactivated_variant_ids,
            "deactivated_product_ids": deactivated_product_ids,
        },
        business=store.business,
    )
    return {
        "variant_count": len(variants),
        "before_total": before_total,
        "after_total": after_total,
        "movements": changed,
        "deactivated_variants": len(deactivated_variant_ids),
        "deactivated_products": len(deactivated_product_ids),
    }


@transaction.atomic
def accept_session(*, session, actor):
    session = _locked_session(session, actor, "inventory.session.accept", InventorySession.Status.SUBMITTED)
    variants = {variant.pk: variant for variant in variants_for_stock_count(session.store).select_for_update().order_by("pk")}
    items = list(InventorySessionItem.objects.select_for_update().filter(session=session).order_by("variant_id"))
    if not session.snapshot_at or set(variants) != {item.variant_id for item in items}:
        raise ConflictError("Catalog changed after inventory snapshot; restart the inventory session")
    if StockMovement.objects.filter(store=session.store, created_at__gte=session.snapshot_at).exists():
        raise ConflictError("Stock moved during inventory; restart the inventory session")
    for item in items:
        variant = variants[item.variant_id]
        validate_variant(session.store, variant)
        stock_quantity(item.counted_qty, allow_zero=True)
        if variant.on_hand_qty != item.expected_qty:
            raise ConflictError("Stock changed after inventory snapshot; restart the inventory session")
        # Derive from the actual count, including old sessions with zero differences.
        item.difference_qty = item.counted_qty - item.expected_qty
    InventorySessionItem.objects.bulk_update(items, ["difference_qty"])

    for item in items:
        if item.difference_qty == 0:
            continue
        variant = variants[item.variant_id]
        variant.on_hand_qty += item.difference_qty
        variant.save(update_fields=["on_hand_qty"])
        record_stock_movement(
            variant=variant,
            store=session.store,
            warehouse=session.warehouse,
            delta=item.difference_qty,
            reason="inventory_adjust",
            ref_type="InventorySession",
            ref_id=session.id,
            created_by=actor,
        )

    session.status = InventorySession.Status.ACCEPTED
    session.accepted_by = actor
    session.accepted_at = timezone.now()
    session.save(update_fields=["status", "accepted_by", "accepted_at"])
    log_action(actor, "inventory.session.accept", session, after={"status": session.status})
    return session


@transaction.atomic
def reject_session(*, session, actor, reason=""):
    session = _locked_session(session, actor, "inventory.session.reject", InventorySession.Status.SUBMITTED)

    session.status = InventorySession.Status.REJECTED
    session.rejected_by = actor
    session.rejected_at = timezone.now()
    if reason:
        session.notes = reason
    session.save(update_fields=["status", "rejected_by", "rejected_at", "notes"])
    log_action(actor, "inventory.session.reject", session, after={"status": session.status})
    return session


@transaction.atomic
def adjust_stock(*, variant, store, warehouse, new_qty, actor, reason="Manual correction"):
    store = require_stock_access(actor, store, "inventory.session.accept")
    warehouse = validate_warehouse(store, warehouse)
    new_qty = stock_quantity(new_qty, allow_zero=True)
    variant = ProductVariant.objects.select_for_update().get(pk=variant.pk)
    validate_variant(store, variant)

    delta = int(new_qty) - int(variant.on_hand_qty)
    if delta == 0:
        return variant

    before = {"on_hand_qty": variant.on_hand_qty}
    variant.on_hand_qty = int(new_qty)
    variant.save(update_fields=["on_hand_qty"])
    record_stock_movement(
        variant=variant,
        store=store,
        warehouse=warehouse,
        delta=delta,
        reason="correction",
        ref_type="Manual",
        ref_id="",
        created_by=actor,
    )
    log_action(
        actor,
        "stock.correction",
        variant,
        before=before,
        after={"on_hand_qty": variant.on_hand_qty, "reason": reason},
    )
    return variant
