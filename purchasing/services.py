from django.db import transaction
from django.utils import timezone
from django.core.exceptions import ValidationError
from decimal import Decimal, InvalidOperation

from accounts.services import require_permission
from audit.services import log_action, record_stock_movement
from core.exceptions import AlreadyProcessedError, BusinessMismatchError, ConflictError
from core.permissions import user_has_store_permission
from catalog.models import ProductVariant
from catalog.services import create_variant, update_purchase_price
from warehouse.services import require_stock_access, validate_warehouse, validate_variant, stock_quantity
from .models import IncomingShipment, IncomingShipmentLine, Supplier


def _supplier(store, supplier):
    if supplier is not None:
        supplier = Supplier.objects.get(pk=supplier.pk)
        if supplier.business_id != store.business_id:
            raise BusinessMismatchError("Supplier does not belong to business")
    return supplier


def _price(value):
    if value is None:
        return None
    try:
        value = Decimal(str(value))
        if not value.is_finite() or value < 0:
            raise ValueError
        IncomingShipmentLine._meta.get_field("purchase_price").run_validators(value)
    except (InvalidOperation, ValueError, TypeError, ValidationError):
        raise ConflictError("Purchase price must be a non-negative amount with at most two decimal places") from None
    return value


def _locked_shipment(shipment, actor, permission="purchasing.shipment.create"):
    shipment = IncomingShipment.objects.select_for_update().get(pk=shipment.pk)
    require_stock_access(actor, shipment.store, permission)
    validate_warehouse(shipment.store, shipment.warehouse)
    _supplier(shipment.store, shipment.supplier)
    if shipment.status == IncomingShipment.Status.CONFIRMED:
        raise AlreadyProcessedError("Shipment already confirmed")
    if shipment.status not in (IncomingShipment.Status.DRAFT, IncomingShipment.Status.SUBMITTED):
        raise ConflictError("Invalid shipment status")
    return shipment


@transaction.atomic
def create_shipment(*, store, warehouse, supplier=None, created_by, notes=""):
    store = require_stock_access(created_by, store, "purchasing.shipment.create")
    warehouse = validate_warehouse(store, warehouse)
    supplier = _supplier(store, supplier)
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
    shipment = _locked_shipment(shipment, actor)
    before = {"supplier_id": shipment.supplier_id, "notes": shipment.notes}
    if supplier is not None:
        shipment.supplier = _supplier(shipment.store, supplier)
    if notes is not None:
        shipment.notes = notes
    shipment.save(update_fields=["supplier", "notes"])
    log_action(actor, "purchase.update", shipment, before=before, after={"notes": shipment.notes})
    return shipment


@transaction.atomic
def upsert_shipment_line(*, shipment, variant, qty, purchase_price=None, actor=None):
    shipment = _locked_shipment(shipment, actor)
    variant = ProductVariant.objects.select_for_update().get(pk=variant.pk)
    validate_variant(shipment.store, variant)
    qty = stock_quantity(qty)
    defaults = {"qty": qty}
    if user_has_store_permission(actor, shipment.store, "catalog.purchase_price.edit"):
        defaults["purchase_price"] = _price(purchase_price)
    line, _ = IncomingShipmentLine.objects.update_or_create(
        shipment=shipment,
        variant=variant,
        defaults=defaults,
    )
    log_action(actor, "purchase.line.upsert", line, after={"qty": qty})
    return line


@transaction.atomic
def add_new_shipment_variant(*, shipment, product, colors, print_pattern, size, sell_price, purchase_price, qty, actor):
    """Create the catalog entry and its draft line together, without changing stock."""
    shipment = _locked_shipment(shipment, actor)
    require_permission(actor, shipment.store.business, "catalog.variant.manage")
    require_permission(actor, shipment.store.business, "catalog.edit_products")
    if purchase_price is not None:
        require_permission(actor, shipment.store.business, "catalog.purchase_price.edit")
    if not product.is_active:
        raise ConflictError("Товар в архиве.")
    variant = create_variant(
        store=shipment.store, product=product, colors=colors, print_pattern=print_pattern,
        size=size, sell_price=sell_price, purchase_price=purchase_price, actor=actor,
    )
    return upsert_shipment_line(
        shipment=shipment, variant=variant, qty=qty, purchase_price=purchase_price, actor=actor,
    )


@transaction.atomic
def delete_shipment_line(*, line, actor=None):
    shipment_id = IncomingShipmentLine.objects.values_list("shipment_id", flat=True).get(pk=line.pk)
    _locked_shipment(IncomingShipment(pk=shipment_id), actor)
    line = IncomingShipmentLine.objects.select_for_update().get(pk=line.pk)
    log_action(actor, "purchase.line.delete", line, before={"qty": line.qty})
    line.delete()


@transaction.atomic
def confirm_shipment(*, shipment, actor):
    shipment = _locked_shipment(shipment, actor, "purchasing.shipment.confirm")
    lines = list(IncomingShipmentLine.objects.select_for_update().filter(shipment=shipment).order_by("variant_id"))
    if not lines:
        raise ConflictError("Cannot confirm an empty shipment")
    variants = {variant.pk: variant for variant in ProductVariant.objects.select_for_update().filter(pk__in=[line.variant_id for line in lines]).order_by("pk")}
    for line in lines:
        variant = variants[line.variant_id]
        validate_variant(shipment.store, variant)
        qty = stock_quantity(line.qty)
        price = _price(line.purchase_price)
        variant.on_hand_qty = stock_quantity(variant.on_hand_qty + qty, allow_zero=True)
        variant.save(update_fields=["on_hand_qty"])

        if line.purchase_price is not None:
            update_purchase_price(variant=variant, new_price=price, actor=actor)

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
