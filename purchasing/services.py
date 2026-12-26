from django.db import transaction
from django.utils import timezone
from django.core.exceptions import ValidationError
from decimal import Decimal, InvalidOperation

from accounts.services import require_permission
from audit.services import log_action, record_stock_movement
from core.exceptions import AlreadyProcessedError, BusinessMismatchError, ConflictError
from core.permissions import user_has_store_permission
from catalog.models import Product, ProductVariant, normalize_product_search_name
from catalog.services import (
    append_product_images, create_product, create_variant, find_variant_for_receipt,
    update_product, update_purchase_price, update_sell_price, update_variant_status,
)
from .lookup import receiving_products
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


def _receive_variant(*, shipment, product, colors, print_pattern, size, sell_price, purchase_price, qty, actor):
    store = shipment.store
    qty = stock_quantity(qty)
    if purchase_price is not None:
        require_permission(actor, store.business, "catalog.purchase_price.edit")
    attributes = dict(store=store, product=product, colors=colors, print_pattern=print_pattern, size=size)
    variant = find_variant_for_receipt(**attributes)
    pending_price = None
    if variant is None:
        variant = create_variant(
            **attributes, sell_price=sell_price, purchase_price=purchase_price,
            is_active=product.is_active, actor=actor,
        )
    else:
        if shipment.lines.filter(variant=variant).exists():
            raise ConflictError("Вариант уже в поступлении. Измените количество в его строке.")
        if purchase_price is None:
            purchase_price = variant.purchase_price
        if sell_price != variant.sell_price:
            if product.is_active and variant.is_active:
                raise ConflictError("Вариант уже активен с другой ценой. Добавьте его из списка вариантов.")
            pending_price = _price(sell_price)
    line = upsert_shipment_line(
        shipment=shipment, variant=variant, qty=qty, purchase_price=purchase_price, actor=actor,
    )
    if pending_price is not None:
        line.pending_sell_price = pending_price
        line.save(update_fields=["pending_sell_price"])
        log_action(actor, "purchase.line.sell_price", line, after={"sell_price": str(pending_price)})
    return line


@transaction.atomic
def add_new_shipment_variant(*, shipment, product, colors, print_pattern, size, sell_price, purchase_price, qty, actor):
    shipment = _locked_shipment(shipment, actor)
    require_permission(actor, shipment.store.business, "catalog.variant.manage")
    require_permission(actor, shipment.store.business, "catalog.edit_products")
    product = Product.objects.select_for_update().get(pk=product.pk, business=shipment.store.business)
    return _receive_variant(
        shipment=shipment, product=product, colors=colors, print_pattern=print_pattern,
        size=size, sell_price=sell_price, purchase_price=purchase_price, qty=qty, actor=actor,
    )


@transaction.atomic
def add_shipment_product(*, shipment, name, description, owner_admin, variants, product_images, color_images, actor):
    shipment = _locked_shipment(shipment, actor)
    store = shipment.store
    require_permission(actor, store.business, "catalog.variant.manage")
    require_permission(actor, store.business, "catalog.create_products")
    if not variants:
        raise ConflictError("Добавьте хотя бы один вариант.")
    matches = receiving_products(store, allow_empty=True).filter(name_search=normalize_product_search_name(name))
    candidates = list(Product.objects.select_for_update().filter(pk__in=matches.values("pk"))[:2])
    if len(candidates) > 1:
        raise ConflictError("Несколько карточек с таким названием. Уточните товар по штрихкоду.")
    if candidates:
        product = candidates[0]
        require_permission(actor, store.business, "catalog.edit_products")
        if product.is_active and (description or owner_admin or product_images or color_images):
            raise ConflictError("Товар уже есть в каталоге. Измените его описание, владельца или фото в карточке.")
        if description or owner_admin:
            product = update_product(
                product=product, description=description or None, actor=actor,
                **({"owner_admin": owner_admin} if owner_admin else {}),
            )
    else:
        product = create_product(
            business=store.business, name=name, description=description, owner_admin=owner_admin, actor=actor,
        )
    for row in variants:
        _receive_variant(shipment=shipment, product=product, actor=actor, **row)
    if product_images or color_images:
        require_permission(actor, store.business, "catalog.image.manage")
        append_product_images(product=product, product_images=product_images, color_images=color_images, actor=actor)
    return product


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
        if not variant.product.is_active:
            update_product(product=variant.product, is_active=True, actor=actor)
        if not variant.is_active:
            variant = update_variant_status(variant=variant, is_active=True, actor=actor)
        if line.pending_sell_price is not None:
            variant = update_sell_price(variant=variant, new_price=line.pending_sell_price, actor=actor)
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
