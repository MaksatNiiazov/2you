from django.core.exceptions import PermissionDenied as DjangoPermissionDenied


class DomainError(Exception):
    """Base class for domain-level errors."""


class PermissionDenied(DomainError, DjangoPermissionDenied):
    pass


class BusinessMismatchError(DomainError):
    pass


class InsufficientStockError(DomainError):
    pass


class CashDeskClosedError(DomainError):
    pass


class InventorySessionStateError(DomainError):
    pass


class AlreadyProcessedError(DomainError):
    pass


class NotFoundError(DomainError):
    pass


class ConflictError(DomainError):
    pass
