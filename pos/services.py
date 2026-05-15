from decimal import Decimal, ROUND_HALF_UP

from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from audit.services import log_action, record_stock_movement
from core.exceptions import (
    AlreadyProcessedError,
    CashDeskClosedError,
    ConflictError,
    InsufficientStockError,
    NotFoundError,
)
from notifications.services import enqueue_sale_notifications
from catalog.models import ProductVariant
from core.permissions import require_store_permission, user_has_store_permission
from .models import (
    CashDeskSession,
    ReceiptCancellation,
    Refund,
    RefundItem,
    RefundPayment,
    SaleItem,
    SalePayment,
    SaleReceipt,
)


def _normalize_variant(item):
    variant = item.get("variant")
    if hasattr(variant, "id"):
        return variant
    return ProductVariant.objects.get(pk=variant)


def _require_refund_permission(actor, store, refund_type):
    if refund_type == Refund.RefundType.FULL:
        if user_has_store_permission(actor, store, "pos.refund.full") or user_has_store_permission(
            actor,
            store,
            "pos.refund.create",
        ):
            return
        require_store_permission(actor, store, "pos.refund.full")
    if user_has_store_permission(actor, store, "pos.refund.partial") or user_has_store_permission(
        actor,
        store,
        "pos.refund.create",
    ):
        return
    require_store_permission(actor, store, "pos.refund.partial")


def _normalize_payment_method(value):
    allowed = {choice for choice, _ in RefundPayment.PaymentMethod.choices}
    if value not in allowed:
        raise ConflictError('Недопустимый способ оплаты.')
    return value


def _quantize_money(value):
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _normalize_discount(discount_type, discount_value):
    if not discount_type or discount_type == SaleReceipt.DiscountType.NONE:
        return SaleReceipt.DiscountType.NONE, Decimal("0")
    try:
        value = Decimal(discount_value or 0)
    except Exception as exc:  # pragma: no cover - defensive
        raise ConflictError('Некорректное значение скидки.') from exc
    if value < 0:
        raise ConflictError('Скидка не может быть отрицательной.')
    if discount_type == SaleReceipt.DiscountType.PERCENTAGE and value > 100:
        raise ConflictError('Процент скидки не может превышать 100.')
    if discount_type not in {choice for choice, _ in SaleReceipt.DiscountType.choices}:
        raise ConflictError('Недопустимый тип скидки.')
    return discount_type, value


def _normalize_line_discount(discount_type, discount_value):
    if not discount_type or discount_type == SaleItem.DiscountType.NONE:
        return SaleItem.DiscountType.NONE, Decimal("0")
    try:
        value = Decimal(discount_value or 0)
    except Exception as exc:  # pragma: no cover - defensive
        raise ConflictError('Некорректное значение скидки по позиции.') from exc
    if value < 0:
        raise ConflictError('Скидка по позиции не может быть отрицательной.')
    if discount_type == SaleItem.DiscountType.PERCENTAGE and value > 100:
        raise ConflictError('Процент скидки по позиции не может превышать 100.')
    if discount_type not in {choice for choice, _ in SaleItem.DiscountType.choices}:
        raise ConflictError('Недопустимый тип скидки по позиции.')
    return discount_type, value


@transaction.atomic
def open_cash_desk(*, store, actor):
    require_store_permission(actor, store, "pos.cashdesk.open")
    if CashDeskSession.objects.filter(store=store, status=CashDeskSession.Status.OPEN).exists():
        raise AlreadyProcessedError('Касса уже открыта.')

    cash_desk = CashDeskSession.objects.create(store=store, opened_by=actor)
    log_action(actor, "cashdesk.open", cash_desk, after={"status": cash_desk.status})
    return cash_desk


@transaction.atomic
def close_cash_desk(*, cash_desk, actor):
    require_store_permission(actor, cash_desk.store, "pos.cashdesk.close")
    cash_desk = CashDeskSession.objects.select_for_update().get(pk=cash_desk.pk)
    if cash_desk.status != CashDeskSession.Status.OPEN:
        raise AlreadyProcessedError('Касса уже закрыта.')

    cash_desk.status = CashDeskSession.Status.CLOSED
    cash_desk.closed_by = actor
    cash_desk.closed_at = timezone.now()
    cash_desk.save(update_fields=["status", "closed_by", "closed_at"])
    log_action(actor, "cashdesk.close", cash_desk, after={"status": cash_desk.status})
    return cash_desk


@transaction.atomic
def close_open_cash_desks_on_logout(*, actor):
    open_sessions = (
        CashDeskSession.objects
        .select_for_update()
        .filter(opened_by=actor, status=CashDeskSession.Status.OPEN)
    )
    closed_count = 0
    for cash_desk in open_sessions:
        cash_desk.status = CashDeskSession.Status.CLOSED
        cash_desk.closed_by = actor
        cash_desk.closed_at = timezone.now()
        cash_desk.save(update_fields=["status", "closed_by", "closed_at"])
        log_action(
            actor,
            "cashdesk.close.logout",
            cash_desk,
            after={"status": cash_desk.status},
        )
        closed_count += 1
    return closed_count


@transaction.atomic
def create_sale(*, store, cashier, payments, items, discount_type=None, discount_value=None, actor=None):
    require_store_permission(cashier, store, "pos.sale.create")
    if not items:
        raise NotFoundError('Корзина пуста или товары не указаны.')

    cash_desk = CashDeskSession.objects.select_for_update().filter(
        store=store,
        status=CashDeskSession.Status.OPEN,
    ).first()
    if not cash_desk:
        raise CashDeskClosedError('Нет открытой кассы для продажи.')

    discount_type, discount_value = _normalize_discount(discount_type, discount_value)
    if discount_type != SaleReceipt.DiscountType.NONE:
        require_store_permission(cashier, store, "pos.discount.apply")

    variant_ids = [
        item["variant"].id if hasattr(item["variant"], "id") else item["variant"]
        for item in items
    ]
    variants = ProductVariant.objects.select_for_update().filter(id__in=variant_ids)
    variant_map = {variant.id: variant for variant in variants}

    item_rows = []
    subtotal_amount = Decimal("0")

    for item in items:
        variant = variant_map.get(item["variant"].id if hasattr(item["variant"], "id") else item["variant"])
        if not variant:
            raise NotFoundError('Товар не найден.')
        if variant.store_id != store.id:
            raise NotFoundError('Товар не относится к этому магазину.')

        qty = int(item["qty"])
        if qty <= 0:
            raise NotFoundError('Некорректное количество.')
        if variant.on_hand_qty < qty:
            raise InsufficientStockError('Недостаточно товара на складе.')

        unit_price = Decimal(item.get("unit_price") or variant.sell_price)
        line_subtotal = _quantize_money(unit_price * qty)

        line_discount_type, line_discount_value = _normalize_line_discount(
            item.get("line_discount_type"),
            item.get("line_discount_value"),
        )
        if line_discount_type == SaleItem.DiscountType.PERCENTAGE:
            line_discount_amount = _quantize_money(
                line_subtotal * line_discount_value / Decimal("100")
            )
        elif line_discount_type == SaleItem.DiscountType.FIXED:
            line_discount_amount = _quantize_money(line_discount_value)
            if line_discount_amount > line_subtotal:
                line_discount_amount = line_subtotal
        else:
            line_discount_amount = Decimal("0")

        line_subtotal_after = _quantize_money(line_subtotal - line_discount_amount)
        subtotal_amount += line_subtotal_after
        item_rows.append(
            {
                "variant": variant,
                "qty": qty,
                "unit_price": unit_price,
                "line_discount_type": line_discount_type,
                "line_discount_value": line_discount_value,
                "line_discount_amount": line_discount_amount,
                "line_subtotal_after": line_subtotal_after,
            }
        )

    if discount_type == SaleReceipt.DiscountType.PERCENTAGE:
        receipt_discount_amount = _quantize_money(
            subtotal_amount * discount_value / Decimal("100")
        )
    elif discount_type == SaleReceipt.DiscountType.FIXED:
        receipt_discount_amount = _quantize_money(discount_value)
        if receipt_discount_amount > subtotal_amount:
            receipt_discount_amount = subtotal_amount
    else:
        receipt_discount_amount = Decimal("0")

    sale_items = []
    total_amount = Decimal("0")
    remaining_discount = receipt_discount_amount

    for idx, row in enumerate(item_rows):
        if subtotal_amount > 0:
            if idx == len(item_rows) - 1:
                receipt_alloc = max(remaining_discount, Decimal("0"))
            else:
                receipt_alloc = _quantize_money(
                    receipt_discount_amount * row["line_subtotal_after"] / subtotal_amount
                )
                if receipt_alloc > remaining_discount:
                    receipt_alloc = remaining_discount
                remaining_discount -= receipt_alloc
        else:
            receipt_alloc = Decimal("0")

        line_total = _quantize_money(row["line_subtotal_after"] - receipt_alloc)
        total_amount += line_total
        sale_items.append(
            SaleItem(
                variant=row["variant"],
                qty=row["qty"],
                unit_price=row["unit_price"],
                line_discount_type=row["line_discount_type"],
                line_discount_value=row["line_discount_value"],
                line_discount_amount=row["line_discount_amount"],
                receipt_discount_amount=receipt_alloc,
                line_total=line_total,
            )
        )

    if total_amount > 0 and not payments:
        raise ConflictError('Не указаны оплаты.')

    normalized_payments = []
    payment_total = Decimal("0")
    for entry in payments or []:
        method = _normalize_payment_method(entry.get("method") or entry.get("payment_method"))
        raw_amount = entry.get("amount")
        if raw_amount is None:
            raise ConflictError('Не указана сумма оплаты.')
        amount = _quantize_money(Decimal(raw_amount))
        if amount <= 0:
            raise ConflictError('Сумма оплаты должна быть больше нуля.')
        payment_total += amount
        normalized_payments.append({"method": method, "amount": amount})

    if payments:
        if _quantize_money(payment_total) != _quantize_money(total_amount):
            raise ConflictError('Сумма оплат должна быть равна итогу.')
    elif total_amount > 0:
        raise ConflictError('Не указаны оплаты.')

    receipt = SaleReceipt.objects.create(
        store=store,
        cash_desk=cash_desk,
        cashier=cashier,
        total_amount=total_amount,
        discount_type=discount_type,
        discount_value=discount_value,
        discount_amount=receipt_discount_amount,
    )

    for item in sale_items:
        item.receipt = receipt
    SaleItem.objects.bulk_create(sale_items)

    if normalized_payments:
        SalePayment.objects.bulk_create(
            [
                SalePayment(
                    receipt=receipt,
                    payment_method=payment["method"],
                    amount=payment["amount"],
                )
                for payment in normalized_payments
            ]
        )

    for item in sale_items:
        variant = item.variant
        variant.on_hand_qty -= item.qty
        variant.save(update_fields=["on_hand_qty"])
        record_stock_movement(
            variant=variant,
            store=store,
            warehouse=store.warehouse,
            delta=-item.qty,
            reason="sale",
            ref_type="SaleReceipt",
            ref_id=receipt.id,
            created_by=actor,
        )

    log_action(
        actor,
        "sale.create",
        receipt,
        after={
            "total_amount": str(total_amount),
            "discount_type": discount_type,
            "discount_value": str(discount_value),
            "discount_amount": str(receipt_discount_amount),
            "payments": [
                {"method": payment["method"], "amount": str(payment["amount"])}
                for payment in normalized_payments
            ],
        },
    )

    transaction.on_commit(lambda: enqueue_sale_notifications(receipt_id=receipt.id))
    return receipt

@transaction.atomic
def create_refund(*, receipt, refund_items, refund_type, refund_payments, actor, idempotency_key=None):
    _require_refund_permission(actor, receipt.store, refund_type)
    if idempotency_key:
        existing = Refund.objects.filter(idempotency_key=idempotency_key).first()
        if existing:
            return existing

    if refund_type not in {choice for choice, _ in Refund.RefundType.choices}:
        raise ConflictError("Недопустимый тип возврата.")

    receipt = SaleReceipt.objects.select_for_update().get(pk=receipt.pk)
    if receipt.status == SaleReceipt.Status.CANCELLED:
        raise AlreadyProcessedError("Чек уже отменен.")
    if receipt.status == SaleReceipt.Status.REFUNDED:
        raise AlreadyProcessedError("Чек уже возвращен.")

    sale_item_ids = [
        item["sale_item"].id if hasattr(item["sale_item"], "id") else item["sale_item"]
        for item in refund_items
    ]
    sale_items = SaleItem.objects.select_for_update().filter(id__in=sale_item_ids, receipt=receipt)
    sale_item_map = {sale_item.id: sale_item for sale_item in sale_items}

    refunded_qty_map = {
        row["sale_item_id"]: row["qty"]
        for row in RefundItem.objects.filter(sale_item_id__in=sale_item_ids)
        .values("sale_item_id")
        .annotate(qty=Sum("qty"))
    }
    refunded_amount_map = {
        row["sale_item_id"]: row["amount"]
        for row in RefundItem.objects.filter(sale_item_id__in=sale_item_ids)
        .values("sale_item_id")
        .annotate(amount=Sum("amount"))
    }

    total_refunded_amount = (
        Refund.objects.filter(receipt=receipt).aggregate(total=Sum("total_amount"))["total"]
        or Decimal("0")
    )
    remaining_amount = receipt.total_amount - total_refunded_amount

    total_amount = Decimal("0")
    refund_item_models = []
    for item in refund_items:
        sale_item_id = item["sale_item"].id if hasattr(item["sale_item"], "id") else item["sale_item"]
        sale_item = sale_item_map.get(sale_item_id)
        if not sale_item:
            raise NotFoundError("Позиция не найдена в чеке.")

        qty = int(item["qty"])
        if qty <= 0:
            raise NotFoundError("Некорректное количество.")

        already_refunded = refunded_qty_map.get(sale_item_id, 0)
        available_qty = sale_item.qty - already_refunded
        if qty > available_qty:
            raise InsufficientStockError("Запрошенное количество превышает доступное для возврата.")

        available_amount = sale_item.line_total - refunded_amount_map.get(sale_item_id, Decimal("0"))
        if sale_item.qty > 0:
            amount = _quantize_money(sale_item.line_total * Decimal(qty) / Decimal(sale_item.qty))
        else:
            amount = Decimal("0")
        if amount > available_amount:
            amount = available_amount

        total_amount += amount
        refund_item_models.append(
            RefundItem(
                sale_item=sale_item,
                qty=qty,
                amount=amount,
            )
        )

    if total_amount <= 0:
        raise ConflictError("Сумма возврата должна быть больше нуля.")
    if total_amount > remaining_amount:
        raise ConflictError("Сумма возврата превышает доступный остаток.")

    if not refund_payments:
        raise ConflictError("Не указаны способы возврата.")

    payments_by_method = {}
    payment_total = Decimal("0")
    for entry in refund_payments:
        method = _normalize_payment_method(entry.get("method") or entry.get("payment_method"))
        raw_amount = entry.get("amount")
        if raw_amount is None:
            raise ConflictError("Не указана сумма возврата.")
        try:
            amount = _quantize_money(Decimal(raw_amount))
        except Exception as exc:  # pragma: no cover - defensive
            raise ConflictError("Некорректная сумма возврата.") from exc
        if amount <= 0:
            raise ConflictError("Сумма возврата должна быть больше нуля.")
        payments_by_method[method] = payments_by_method.get(method, Decimal("0")) + amount
        payment_total += amount

    if _quantize_money(payment_total) != _quantize_money(total_amount):
        raise ConflictError("Сумма возврата по способам должна быть равна сумме возврата.")

    refund = Refund.objects.create(
        receipt=receipt,
        type=refund_type,
        created_by=actor,
        total_amount=total_amount,
        idempotency_key=idempotency_key,
    )

    for item in refund_item_models:
        item.refund = refund
    RefundItem.objects.bulk_create(refund_item_models)

    refund_payment_models = [
        RefundPayment(
            refund=refund,
            payment_method=method,
            amount=_quantize_money(amount),
        )
        for method, amount in payments_by_method.items()
        if amount > 0
    ]
    RefundPayment.objects.bulk_create(refund_payment_models)
    for refund_payment in refund_payment_models:
        log_action(
            actor,
            "refund.payment.create",
            refund_payment,
            after={
                "method": refund_payment.payment_method,
                "amount": str(refund_payment.amount),
            },
        )

    for item in refund_item_models:
        variant = item.sale_item.variant
        variant.on_hand_qty += item.qty
        variant.save(update_fields=["on_hand_qty"])
        record_stock_movement(
            variant=variant,
            store=receipt.store,
            warehouse=receipt.store.warehouse,
            delta=item.qty,
            reason="refund",
            ref_type="Refund",
            ref_id=refund.id,
            created_by=actor,
        )

    total_refunded_qty = (
        RefundItem.objects.filter(sale_item__receipt=receipt)
        .values("sale_item_id")
        .annotate(qty=Sum("qty"))
    )
    refunded_map = {row["sale_item_id"]: row["qty"] for row in total_refunded_qty}
    all_sale_items = SaleItem.objects.filter(receipt=receipt)
    fully_refunded = True
    for sale_item in all_sale_items:
        if refunded_map.get(sale_item.id, 0) < sale_item.qty:
            fully_refunded = False
            break
    if fully_refunded:
        receipt.status = SaleReceipt.Status.REFUNDED
        receipt.save(update_fields=["status"])

    log_action(
        actor,
        "refund.create",
        refund,
        after={
            "total_amount": str(total_amount),
            "discount_type": receipt.discount_type,
            "discount_value": str(receipt.discount_value),
            "discount_amount": str(receipt.discount_amount),
            "payments": [
                {"method": payment.payment_method, "amount": str(payment.amount)}
                for payment in refund_payment_models
            ],
            "items": [
                {"sale_item": item.sale_item_id, "qty": item.qty, "amount": str(item.amount)}
                for item in refund_item_models
            ],
        },
    )
    return refund


@transaction.atomic
def cancel_receipt(*, receipt, actor, reason="", idempotency_key=None):
    require_store_permission(actor, receipt.store, "pos.cancel.create")
    if idempotency_key:
        existing = ReceiptCancellation.objects.filter(idempotency_key=idempotency_key).first()
        if existing:
            return existing

    receipt = SaleReceipt.objects.select_for_update().get(pk=receipt.pk)
    if receipt.status == SaleReceipt.Status.CANCELLED:
        raise AlreadyProcessedError('Чек уже отменен.')
    if receipt.status == SaleReceipt.Status.REFUNDED:
        raise AlreadyProcessedError('Чек уже возвращен.')

    sale_items = SaleItem.objects.select_for_update().filter(receipt=receipt)
    for item in sale_items:
        variant = item.variant
        variant.on_hand_qty += item.qty
        variant.save(update_fields=["on_hand_qty"])
        record_stock_movement(
            variant=variant,
            store=receipt.store,
            warehouse=receipt.store.warehouse,
            delta=item.qty,
            reason="cancellation",
            ref_type="ReceiptCancellation",
            ref_id=receipt.id,
            created_by=actor,
        )

    cancellation = ReceiptCancellation.objects.create(
        receipt=receipt,
        created_by=actor,
        reason=reason,
        idempotency_key=idempotency_key,
    )

    receipt.status = SaleReceipt.Status.CANCELLED
    receipt.save(update_fields=["status"])

    log_action(actor, "receipt.cancel", receipt, after={"status": receipt.status})
    return cancellation
