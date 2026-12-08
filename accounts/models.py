from django.conf import settings
from django.db import models

from accounts.permissions import OwnershipMode, ReportScope
from core.models import Business, Store, TimeStampedModel


class Permission(TimeStampedModel):
    code = models.CharField(max_length=100, unique=True)
    module = models.CharField(max_length=50)
    action = models.CharField(max_length=50)
    description = models.CharField(max_length=255, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        verbose_name = "Разрешение"
        verbose_name_plural = "Разрешения"

    def __str__(self):
        return self.code


class Role(TimeStampedModel):
    business = models.ForeignKey(Business, on_delete=models.PROTECT, related_name="roles")
    name = models.CharField(max_length=100)
    description = models.CharField(max_length=255, blank=True)
    is_system = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    is_archived = models.BooleanField(default=False)
    ownership_mode = models.CharField(
        max_length=32,
        choices=OwnershipMode.CHOICES,
        default=OwnershipMode.OWNED_ONLY,
    )
    can_assign_product_owner = models.BooleanField(default=False)
    report_scope = models.CharField(
        max_length=16,
        choices=ReportScope.CHOICES,
        default=ReportScope.STORE_ONLY,
    )

    class Meta:
        unique_together = ("business", "name")
        verbose_name = "Роль"
        verbose_name_plural = "Роли"

    def __str__(self):
        return f"{self.business.name} - {self.name}"


class RolePermission(TimeStampedModel):
    role = models.ForeignKey(Role, on_delete=models.CASCADE, related_name="role_permissions")
    permission = models.ForeignKey(Permission, on_delete=models.CASCADE, related_name="role_permissions")

    class Meta:
        unique_together = ("role", "permission")
        verbose_name = "Разрешение роли"
        verbose_name_plural = "Разрешения ролей"


class UserRole(TimeStampedModel):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="user_roles")
    role = models.ForeignKey(Role, on_delete=models.CASCADE, related_name="user_roles")
    business = models.ForeignKey(Business, on_delete=models.PROTECT, related_name="user_roles")

    class Meta:
        unique_together = ("user", "role", "business")
        verbose_name = "Роль пользователя"
        verbose_name_plural = "Роли пользователей"


class EmployeeProfile(TimeStampedModel):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="employee_profiles")
    business = models.ForeignKey(Business, on_delete=models.PROTECT, related_name="employees")
    default_store = models.ForeignKey(Store, on_delete=models.PROTECT, null=True, blank=True, related_name="employees")
    stores = models.ManyToManyField(Store, related_name="employee_store_access", blank=True)
    telegram_chat_id = models.CharField(max_length=100, blank=True)
    cashier_pin_hash = models.CharField(max_length=128, blank=True)
    cashier_pin_failed_attempts = models.PositiveSmallIntegerField(default=0)
    cashier_pin_locked_until = models.DateTimeField(null=True, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        unique_together = ("user", "business")
        verbose_name = "Профиль сотрудника"
        verbose_name_plural = "Профили сотрудников"

    def __str__(self):
        return f"{self.user} @ {self.business.name}"
