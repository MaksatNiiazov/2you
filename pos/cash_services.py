"""Cash drawer reconciliation. A reset changes only the opening balance."""
from collections import defaultdict
from datetime import datetime, time, timedelta
from decimal import Decimal

from django.db import transaction
from django.db.models import Count, F, Sum
from django.db.models.functions import TruncDate
from django.utils import timezone

from audit.services import log_action
from core.permissions import require_store_permission, user_has_store_permission
from .models import CashDrawer, CashReset, RefundPayment, SalePayment, SaleReceipt

DAY = timedelta(days=1)


def _midnight(day):
    return timezone.make_aware(datetime.combine(day, time.min))


def _flows(store, start, end, *, cashier=None, cash_by_day=False):
    """Payment totals on event dates. A later cancellation reverses the original tender."""
    totals = defaultdict(Decimal)
    sources = (
        (SalePayment, "receipt", "receipt__cashier", 1),
        (RefundPayment, "refund", "refund__created_by", -1),
        (SalePayment, "receipt__cancellation", "receipt__cancellation__created_by", -1),
    )
    for model, event, user_field, sign in sources:
        timestamp = event + "__created_at"
        filters = {timestamp + "__lt": _midnight(end)}
        if start:
            filters[timestamp + "__gte"] = _midnight(start)
        if cashier:
            filters[user_field] = cashier
        store_field = "refund__receipt__store" if model is RefundPayment else "receipt__store"
        payments = model.objects.filter(**filters, **{store_field: store})
        group = "payment_method"
        if cash_by_day:
            payments = payments.filter(payment_method="cash").annotate(day=TruncDate(timestamp))
            group = "day"
        for row in payments.values(group).annotate(amount_sum=Sum("amount")):
            totals[row[group]] += sign * row["amount_sum"]
    return totals


def _opening(store, day):
    last_reset = CashReset.objects.filter(store=store, day__lte=day).order_by("-day").first()
    if last_reset and last_reset.day == day:
        return Decimal(0), last_reset
    start = last_reset.day if last_reset else None
    return _flows(store, start, day)["cash"], None


def _apply_due(drawer, today):
    # The caller holds the drawer lock. Catch up after quiet days in one batch of queries.
    first = drawer.next_reset
    if not first or first > today:
        return
    store = drawer.store
    opening, _ = _opening(store, first - DAY)
    changes = _flows(store, first - DAY, today, cash_by_day=True)
    day = first
    while day <= today:
        amount = opening + changes[day - DAY]
        reset = CashReset.objects.create(store=store, day=day, opening_before_reset=amount)
        log_action(None, "pos.cash.reset", reset, business=store.business,
                   before={"cash": str(amount)}, after={"cash": "0"},
                   metadata={"store": store.pk, "day": day.isoformat()})
        opening = Decimal(0)
        day += DAY
    drawer.next_reset = day
    drawer.save(update_fields=["next_reset", "updated_at"])


def sync_cash_drawer(store):
    today = timezone.localdate()
    pending = CashDrawer.objects.filter(store=store, next_reset__lte=today)
    if pending.exists():
        with transaction.atomic():
            # Claim the due row with a conditional write, including on SQLite
            # where select_for_update alone does not serialize two open tabs.
            if pending.update(next_reset=F("next_reset")):
                _apply_due(pending.get(), today)


@transaction.atomic
def set_auto_reset(*, store, actor, enabled):
    require_store_permission(actor, store, "admin.access")
    require_store_permission(actor, store, "pos.history.view_all")
    drawer, _ = CashDrawer.objects.select_for_update().get_or_create(store=store)
    today = timezone.localdate()
    _apply_due(drawer, today)
    previous = drawer.next_reset is not None
    if previous == enabled:
        return
    drawer.next_reset = today + DAY if enabled else None
    drawer.save(update_fields=["next_reset", "updated_at"])
    log_action(actor, "pos.cash.auto_reset", drawer, business=store.business,
               before={"enabled": previous}, after={"enabled": enabled},
               metadata={"store": store.pk, "effective_from": (today + DAY).isoformat()})


def cash_summary(*, store, day, actor):
    all_cashiers = user_has_store_permission(actor, store, "pos.history.view_all")
    if not all_cashiers:
        require_store_permission(actor, store, "pos.history.view")
    sync_cash_drawer(store)
    flows = _flows(store, day, day + DAY, cashier=None if all_cashiers else actor)
    receipts = SaleReceipt.objects.filter(
        store=store, created_at__gte=_midnight(day), created_at__lt=_midnight(day + DAY),
    ).exclude(cancellation__created_at__lt=_midnight(day + DAY))
    if not all_cashiers:
        receipts = receipts.filter(cashier=actor)
    sales = receipts.aggregate(count=Count("pk"), amount=Sum("total_amount"))
    result = {
        "count": sales["count"],
        "average": sales["amount"] / sales["count"] if sales["count"] else Decimal(0),
        "cash": flows["cash"], "card": flows["card"], "qr": flows["online"],
        "amounts": (flows["cash"], flows["card"], flows["online"]),
        "total": sum(flows.values()), "all_cashiers": all_cashiers,
    }
    if all_cashiers:
        opening, reset = _opening(store, day)
        result.update(
            opening=opening, expected=opening + flows["cash"], reset=reset,
            auto_reset=CashDrawer.objects.filter(store=store, next_reset__isnull=False).exists(),
            can_configure=user_has_store_permission(actor, store, "admin.access"),
        )
    return result


@transaction.atomic
def initialize_daily_cash(*, store):
    """One-time admin rollout for a store that collected its cash every night."""
    drawer, created = CashDrawer.objects.select_for_update().get_or_create(store=store)
    if not created:
        raise ValueError("Cash drawer already configured. Existing settings were preserved.")
    today = timezone.localdate()
    first = SaleReceipt.objects.filter(store=store).order_by("created_at").values_list("created_at", flat=True).first()
    drawer.next_reset = timezone.localdate(first) + DAY if first else today + DAY
    drawer.save(update_fields=["next_reset", "updated_at"])
    log_action(None, "pos.cash.initialize_daily", drawer, business=store.business,
               after={"enabled": True, "first_reset": drawer.next_reset.isoformat()},
               metadata={"store": store.pk, "source": "historical_daily_opening"})
    _apply_due(drawer, today)
    return drawer
