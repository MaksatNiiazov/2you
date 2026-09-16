"""Read-only reporting projections. Refunds are recognized on their event date."""
from collections import defaultdict
from decimal import Decimal

from pos.models import RefundItem, RefundPayment, SaleItem, SalePayment, SaleReceipt


def dated(queryset, field, start=None, end=None):
    if start:
        queryset = queryset.filter(**{f"{field}__date__gte": start})
    if end:
        queryset = queryset.filter(**{f"{field}__date__lte": end})
    return queryset


def payment_ledger(store, start=None, end=None):
    sales = dated(SalePayment.objects.filter(receipt__store=store).exclude(
        receipt__status=SaleReceipt.Status.CANCELLED
    ).select_related("receipt__store"), "receipt__created_at", start, end)
    refunds = dated(RefundPayment.objects.filter(refund__receipt__store=store).exclude(
        refund__receipt__status=SaleReceipt.Status.CANCELLED
    ).select_related("refund__receipt__store"), "refund__created_at", start, end)
    entries = [(p.receipt, p.payment_method, p.amount, p.receipt.created_at) for p in sales]
    entries.extend((p.refund.receipt, p.payment_method, -p.amount, p.refund.created_at) for p in refunds)
    entries.sort(key=lambda entry: (entry[3], entry[0].pk))
    totals = defaultdict(lambda: Decimal("0"))
    labels = dict(SalePayment.PaymentMethod.choices)
    rows = []
    for receipt, method, amount, occurred_at in entries:
        totals[method] += amount
        rows.append([receipt.pk, receipt.store.name, labels.get(method, method), amount, occurred_at])
    return rows, dict(totals)


def profit_ledger(store, start=None, end=None):
    items = dated(SaleItem.objects.filter(receipt__store=store).exclude(
        receipt__status=SaleReceipt.Status.CANCELLED
    ).select_related("receipt", "variant__product"), "receipt__created_at", start, end)
    refunds = dated(RefundItem.objects.filter(refund__receipt__store=store).exclude(
        refund__receipt__status=SaleReceipt.Status.CANCELLED
    ).select_related("sale_item__variant__product", "refund"), "refund__created_at", start, end)
    events = [(item, item.qty, item.line_total) for item in items]
    events.extend((r.sale_item, -r.qty, -r.amount) for r in refunds)
    rows, total, unknown = [], Decimal("0"), 0
    for item, qty, revenue in events:
        cost = item.unit_cost
        profit = revenue - cost * qty if cost is not None else None
        if profit is None:
            unknown += 1
        else:
            total += profit
        rows.append([item.receipt_id, item.variant.product.name, qty,
                     revenue / qty if qty else Decimal("0"),
                     cost if cost is not None else "Неизвестно",
                     profit if profit is not None else "Неизвестно"])
    return rows, total, unknown
