from audit.models import AuditLog, StockMovement


def log_action(actor, action, entity, before=None, after=None, metadata=None, business=None):
    entity_type = getattr(entity, "_meta", None)
    if entity_type is not None:
        entity_type = entity._meta.label
        entity_id = str(entity.pk)
    else:
        entity_type = str(entity)
        entity_id = ""

    business_id = getattr(entity, "business_id", None)
    if business is not None:
        business_id = business.pk
    elif business_id is None and hasattr(entity, "_meta"):
        # Operations usually belong to a business through a store/document.
        from core.admin_utils import resolve_business
        resolved = resolve_business(entity)
        business_id = resolved.pk if resolved else None

    AuditLog.objects.create(
        actor=actor,
        business_id=business_id,
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        before=before,
        after=after,
        metadata=metadata,
    )


def record_stock_movement(*, variant, store, warehouse, delta, reason, ref_type="", ref_id="", created_by=None):
    return StockMovement.objects.create(
        variant=variant,
        store=store,
        warehouse=warehouse,
        delta=delta,
        reason=reason,
        ref_type=ref_type,
        ref_id=str(ref_id) if ref_id is not None else "",
        created_by=created_by,
    )
