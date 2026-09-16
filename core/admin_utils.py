from accounts.services import user_has_permission
from core.models import Business
from core.utils import get_accessible_stores, get_user_businesses


def resolve_business(obj):
    if obj is None:
        return None
    if isinstance(obj, Business):
        return obj
    if hasattr(obj, "business"):
        return obj.business
    if hasattr(obj, "store"):
        return obj.store.business
    if hasattr(obj, "warehouse"):
        return obj.warehouse.store.business
    if hasattr(obj, "receipt"):
        return obj.receipt.store.business
    if hasattr(obj, "refund"):
        return obj.refund.receipt.store.business
    if hasattr(obj, "shipment"):
        return obj.shipment.store.business
    if hasattr(obj, "session"):
        return obj.session.store.business
    if hasattr(obj, "variant"):
        return obj.variant.store.business
    if hasattr(obj, "writeoff"):
        return obj.writeoff.store.business
    if hasattr(obj, "transfer"):
        return obj.transfer.source_store.business
    if hasattr(obj, "source_store"):
        return obj.source_store.business
    if hasattr(obj, "destination_store"):
        return obj.destination_store.business
    for relation in ("product", "image_set", "role"):
        if getattr(obj, relation, None) is not None:
            return resolve_business(getattr(obj, relation))
    return None


def _business_lookup(model, seen=()):
    if model is Business:
        return "pk"
    if model in seen:
        return None
    fields = {field.name: field for field in model._meta.fields}
    if "business" in fields:
        return "business"
    for name in ("store", "product", "image_set", "role", "warehouse", "receipt", "refund", "shipment", "session", "variant", "writeoff", "transfer", "source_store", "destination_store"):
        field = fields.get(name)
        if field is not None and field.is_relation:
            lookup = _business_lookup(field.related_model, (*seen, model))
            if lookup:
                return f"{name}__{lookup}"
    return None


class BusinessScopedAdminMixin:
    required_permission = None
    business_field = None

    def _allowed_businesses(self, request):
        businesses = get_user_businesses(request.user)
        if not self.required_permission:
            return businesses
        allowed = [business.pk for business in businesses if user_has_permission(request.user, business, self.required_permission)]
        return businesses.filter(pk__in=allowed)

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        businesses = self._allowed_businesses(request)
        if not self.business_field:
            return qs.none()
        return qs.filter(**{f"{self.business_field}__in": businesses})

    def _has_permission(self, request, obj=None):
        businesses = self._allowed_businesses(request)
        if obj is not None:
            business = resolve_business(obj)
            if not business:
                return False
            return businesses.filter(pk=business.pk).exists()
        return businesses.exists()

    def _scope_related_queryset(self, request, queryset):
        from django.contrib.auth import get_user_model
        from core.models import Store

        businesses = self._allowed_businesses(request)
        match = getattr(request, "resolver_match", None)
        object_id = getattr(match, "kwargs", {}).get("object_id")
        if object_id:
            try:
                obj = self.get_queryset(request).filter(pk=object_id).first()
            except (TypeError, ValueError):
                obj = None
            business = resolve_business(obj)
            businesses = businesses.filter(pk=business.pk) if business else businesses.none()
        elif request.method == "POST" and request.POST.get("business"):
            try:
                businesses = businesses.filter(pk=int(request.POST["business"]))
            except (TypeError, ValueError):
                businesses = businesses.none()

        model = queryset.model
        if model is get_user_model():
            return queryset.filter(is_active=True, employee_profiles__business__in=businesses, employee_profiles__is_active=True).distinct()
        lookup = _business_lookup(model)
        if lookup:
            queryset = queryset.filter(**{f"{lookup}__in": businesses})
        if model is Store:
            queryset = queryset.filter(pk__in=get_accessible_stores(request.user))
        return queryset

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        field = super().formfield_for_foreignkey(db_field, request, **kwargs)
        if field is not None and field.queryset is not None:
            field.queryset = self._scope_related_queryset(request, field.queryset)
        return field

    def formfield_for_manytomany(self, db_field, request, **kwargs):
        field = super().formfield_for_manytomany(db_field, request, **kwargs)
        if field is not None and field.queryset is not None:
            field.queryset = self._scope_related_queryset(request, field.queryset)
        return field

    def has_view_permission(self, request, obj=None):
        return self._has_permission(request, obj)

    def has_add_permission(self, request):
        return self._has_permission(request, None)

    def has_change_permission(self, request, obj=None):
        return self._has_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        return self._has_permission(request, obj)

    def get_readonly_fields(self, request, obj=None):
        fields = list(super().get_readonly_fields(request, obj))
        if "id" not in fields:
            fields.insert(0, "id")
        return fields
