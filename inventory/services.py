from django.db import transaction
from django.utils import timezone

from audit.services import log_action, record_stock_movement
from catalog.services import expand_barcode_candidates
from catalog.models import ProductVariant
from core.exceptions import BusinessMismatchError, InventorySessionStateError, NotFoundError
from .models import InventorySession, InventorySessionItem


@transaction.atomic
def start_session(*, store, warehouse, actor):
    if warehouse.store_id != store.id:
        raise BusinessMismatchError("Warehouse does not belong to store")

    session = InventorySession.objects.create(
        store=store,
        warehouse=warehouse,
        status=InventorySession.Status.COUNTING,
        snapshot_at=timezone.now(),
        created_by=actor,
    )

    variants = ProductVariant.objects.filter(store=store).values("id", "on_hand_qty")
    items = [
        InventorySessionItem(
            session=session,
            variant_id=variant["id"],
            expected_qty=variant["on_hand_qty"],
            counted_qty=0,
            difference_qty=0,
        )
        for variant in variants
    ]
    if items:
        InventorySessionItem.objects.bulk_create(items, batch_size=1000)

    log_action(actor, "inventory.session.start", session, after={"status": session.status})
    return session


@transaction.atomic
def scan_barcode(*, session, barcode, actor=None):
    if session.status != InventorySession.Status.COUNTING:
        raise InventorySessionStateError("Session is not in counting state")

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

    item, _ = InventorySessionItem.objects.select_for_update().get_or_create(
        session=session,
        variant=variant,
        defaults={
            "expected_qty": 0,
            "counted_qty": 0,
            "difference_qty": 0,
        },
    )

    item.counted_qty += 1
    item.difference_qty = item.counted_qty - item.expected_qty
    item.save(update_fields=["counted_qty", "difference_qty"])

    return item


@transaction.atomic
def submit_session(*, session, actor):
    if session.status != InventorySession.Status.COUNTING:
        raise InventorySessionStateError("Session is not in counting state")

    session.status = InventorySession.Status.SUBMITTED
    session.save(update_fields=["status"])
    log_action(actor, "inventory.session.submit", session, after={"status": session.status})
    return session


@transaction.atomic
def accept_session(*, session, actor):
    if session.status != InventorySession.Status.SUBMITTED:
        raise InventorySessionStateError("Session is not in submitted state")

    items = InventorySessionItem.objects.select_for_update().filter(session=session)
    variants = {
        item.variant_id: item.variant
        for item in ProductVariant.objects.select_for_update().filter(id__in=items.values_list("variant_id", flat=True))
    }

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
    if session.status != InventorySession.Status.SUBMITTED:
        raise InventorySessionStateError("Session is not in submitted state")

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
    variant = ProductVariant.objects.select_for_update().get(pk=variant.pk)
    if variant.store_id != store.id or warehouse.store_id != store.id:
        raise BusinessMismatchError("Variant or warehouse does not belong to store")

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
