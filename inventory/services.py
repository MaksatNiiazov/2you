from django.db import transaction
from django.utils import timezone

from audit.services import log_action, record_stock_movement
from audit.models import StockMovement
from catalog.services import expand_barcode_candidates
from catalog.models import ProductVariant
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


@transaction.atomic
def start_session(*, store, warehouse, actor):
    store = require_stock_access(actor, store, "inventory.session.start")
    warehouse = validate_warehouse(store, warehouse)
    # Complete all locks before recording the snapshot timestamp.
    variants = list(ProductVariant.objects.select_for_update().filter(store=store).order_by("pk"))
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
def apply_import_stock_counts(*, store, warehouse, actor, counted_qty_by_variant_id, source_sha256, metadata):
    """Apply imported quantities directly and audit every changed variant."""
    store = require_stock_access(actor, store, "inventory.session.accept")
    warehouse = validate_warehouse(store, warehouse)
    variants = list(
        ProductVariant.objects.select_for_update()
        .filter(store=store)
        .order_by("pk")
    )
    if {variant.pk for variant in variants} != set(counted_qty_by_variant_id):
        raise ConflictError("Импортные количества не покрывают все варианты магазина.")

    before_total = sum(variant.on_hand_qty for variant in variants)
    changed = []
    for variant in variants:
        validate_variant(store, variant)
        counted_qty = stock_quantity(counted_qty_by_variant_id[variant.pk], allow_zero=True)
        delta = counted_qty - variant.on_hand_qty
        if not delta:
            continue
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

    after_total = sum(counted_qty_by_variant_id.values())
    log_action(
        actor,
        "stock.import_sync",
        store,
        before={"variant_count": len(variants), "stock_total": before_total},
        after={"variant_count": len(variants), "stock_total": after_total, "changed_variants": len(changed)},
        metadata={**(metadata or {}), "source_sha256": source_sha256, "movements": changed},
        business=store.business,
    )
    return {"variant_count": len(variants), "before_total": before_total, "after_total": after_total, "movements": changed}


@transaction.atomic
def accept_session(*, session, actor):
    session = _locked_session(session, actor, "inventory.session.accept", InventorySession.Status.SUBMITTED)
    variants = {variant.pk: variant for variant in ProductVariant.objects.select_for_update().filter(store=session.store).order_by("pk")}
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
