from django.db import transaction
from django.utils import timezone

from audit.services import log_action, record_stock_movement
from core.exceptions import AlreadyProcessedError, BusinessMismatchError
from catalog.services import update_purchase_price
from .models import IncomingShipment, IncomingShipmentLine


@transaction.atomic
def create_shipment(*, store, warehouse, supplier=None, created_by, notes=""):
    if warehouse.store_id != store.id:
        raise BusinessMismatchError("Warehouse does not belong to store")
    shipment = IncomingShipment.objects.create(
        store=store,
        warehouse=warehouse,
        supplier=supplier,
        created_by=created_by,
        notes=notes,
    )
    log_action(created_by, "purchase.create", shipment, after={"store": store.id})
    return shipment


@transaction.atomic
def update_shipment(*, shipment, supplier=None, notes=None, actor=None):
    before = {"supplier_id": shipment.supplier_id, "notes": shipment.notes}
    if supplier is not None:
        shipment.supplier = supplier
    if notes is not None:
        shipment.notes = notes
    shipment.save(update_fields=["supplier", "notes"])
    log_action(actor, "purchase.update", shipment, before=before, after={"notes": shipment.notes})
    return shipment


@transaction.atomic
def upsert_shipment_line(*, shipment, variant, qty, purchase_price=None, actor=None):
    if shipment.status == IncomingShipment.Status.CONFIRMED:
        raise AlreadyProcessedError("Поступление уже подтверждено")
    if variant.store_id != shipment.store_id:
        raise BusinessMismatchError("Variant does not belong to store")
    line, _ = IncomingShipmentLine.objects.update_or_create(
        shipment=shipment,
        variant=variant,
        defaults={"qty": qty, "purchase_price": purchase_price},
    )
    log_action(actor, "purchase.line.upsert", line, after={"qty": qty})
    return line


@transaction.atomic
def delete_shipment_line(*, line, actor=None):
    if line.shipment.status == IncomingShipment.Status.CONFIRMED:
        raise AlreadyProcessedError("Поступление уже подтверждено")
    log_action(actor, "purchase.line.delete", line, before={"qty": line.qty})
    line.delete()


@transaction.atomic
def confirm_shipment(*, shipment, actor):
    shipment = IncomingShipment.objects.select_for_update().get(pk=shipment.pk)
    if shipment.status == IncomingShipment.Status.CONFIRMED:
        raise AlreadyProcessedError("Shipment already confirmed")
    if shipment.warehouse.store_id != shipment.store_id:
        raise BusinessMismatchError("Warehouse does not belong to store")

    lines = IncomingShipmentLine.objects.select_for_update().filter(shipment=shipment).select_related("variant")
    for line in lines:
        variant = line.variant
        if variant.store_id != shipment.store_id:
            raise BusinessMismatchError("Variant does not belong to store")
        variant.on_hand_qty += line.qty
        variant.save(update_fields=["on_hand_qty"])

        if line.purchase_price is not None:
            update_purchase_price(variant=variant, new_price=line.purchase_price, actor=actor)

        record_stock_movement(
            variant=variant,
            store=shipment.store,
            warehouse=shipment.warehouse,
            delta=line.qty,
            reason="purchase",
            ref_type="IncomingShipment",
            ref_id=shipment.id,
            created_by=actor,
        )

    shipment.status = IncomingShipment.Status.CONFIRMED
    shipment.confirmed_by = actor
    shipment.confirmed_at = timezone.now()
    shipment.save(update_fields=["status", "confirmed_by", "confirmed_at"])

    log_action(actor, "purchase.confirm", shipment, after={"status": shipment.status})
    return shipment
