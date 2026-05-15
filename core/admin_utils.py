from accounts.services import user_has_permission
from core.models import Business


def get_user_businesses(user):
    if getattr(user, "is_superuser", False):
        return Business.objects.all()
    return Business.objects.filter(employees__user=user, employees__is_active=True).distinct()


def resolve_business(obj):
    if obj is None:
        return None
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
    return None


class BusinessScopedAdminMixin:
    required_permission = None
    business_field = None

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        if getattr(request.user, "is_superuser", False):
            return qs
        businesses = get_user_businesses(request.user)
        if not self.business_field:
            return qs
        return qs.filter(**{f"{self.business_field}__in": businesses})

    def _has_permission(self, request, obj=None):
        if getattr(request.user, "is_superuser", False):
            return True
        if not self.required_permission:
            return True
        if obj is not None:
            business = resolve_business(obj)
            if not business:
                return False
            return user_has_permission(request.user, business, self.required_permission)
        businesses = get_user_businesses(request.user)
        return any(user_has_permission(request.user, business, self.required_permission) for business in businesses)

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
