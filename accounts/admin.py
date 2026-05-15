from django import forms
from django.contrib import admin
from unfold.admin import ModelAdmin
from accounts.models import EmployeeProfile, Permission, Role, RolePermission, UserRole
from accounts.services import (
    assign_user_role,
    create_employee_profile,
    create_role,
    remove_user_role,
    set_role_permissions,
    update_employee_profile,
    update_role,
)
from core.admin_utils import BusinessScopedAdminMixin


class RoleAdminForm(forms.ModelForm):
    permissions = forms.ModelMultipleChoiceField(
        queryset=Permission.objects.all(),
        required=False,
    )

    class Meta:
        model = Role
        fields = ("business", "name", "is_active", "permissions")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk:
            self.fields["permissions"].initial = Permission.objects.filter(
                role_permissions__role=self.instance
            )


@admin.register(Permission)
class PermissionAdmin(ModelAdmin):
    list_display = ("id", "code", "module", "action", "is_active")
    search_fields = ("id", "code", "module", "action")
    readonly_fields = ("id",)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(RolePermission)
class RolePermissionAdmin(BusinessScopedAdminMixin, ModelAdmin):
    required_permission = "users.manage"
    business_field = "role__business"
    list_display = ("id", "role", "permission")
    list_filter = ("role__business",)
    search_fields = ("id", "role__name", "permission__code")
    readonly_fields = ("role", "permission", "created_at", "updated_at")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Role)
class RoleAdmin(BusinessScopedAdminMixin, ModelAdmin):
    required_permission = "users.manage"
    business_field = "business"
    form = RoleAdminForm
    list_display = ("id", "name", "business", "is_active")
    list_filter = ("business", "is_active")
    search_fields = ("id", "name")

    def save_model(self, request, obj, form, change):
        if not change:
            role = create_role(
                business=form.cleaned_data["business"],
                name=form.cleaned_data["name"],
                is_active=form.cleaned_data.get("is_active", True),
                actor=request.user,
            )
            obj.pk = role.pk
        else:
            update_role(
                role=obj,
                name=form.cleaned_data.get("name"),
                is_active=form.cleaned_data.get("is_active"),
                actor=request.user,
            )

    def save_related(self, request, form, formsets, change):
        super().save_related(request, form, formsets, change)
        set_role_permissions(
            role=form.instance,
            permissions=form.cleaned_data.get("permissions", []),
            actor=request.user,
        )

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(UserRole)
class UserRoleAdmin(BusinessScopedAdminMixin, ModelAdmin):
    required_permission = "users.manage"
    business_field = "business"
    list_display = ("id", "user", "role", "business")
    list_filter = ("business", "role")

    def save_model(self, request, obj, form, change):
        assign_user_role(
            user=form.cleaned_data["user"],
            role=form.cleaned_data["role"],
            business=form.cleaned_data["business"],
            actor=request.user,
        )
        obj.pk = obj.pk or UserRole.objects.filter(
            user=form.cleaned_data["user"],
            role=form.cleaned_data["role"],
            business=form.cleaned_data["business"],
        ).values_list("id", flat=True).first()

    def delete_model(self, request, obj):
        remove_user_role(user_role=obj, actor=request.user)

    def delete_queryset(self, request, queryset):
        for obj in queryset:
            remove_user_role(user_role=obj, actor=request.user)


@admin.register(EmployeeProfile)
class EmployeeProfileAdmin(BusinessScopedAdminMixin, ModelAdmin):
    required_permission = "users.manage"
    business_field = "business"
    exclude = ("stores",)
    list_display = ("id", "user", "business", "default_store", "is_active")
    list_filter = ("business", "is_active")
    search_fields = ("id", "user__username", "user__email")

    def save_model(self, request, obj, form, change):
        if not change:
            profile = create_employee_profile(
                user=form.cleaned_data["user"],
                business=form.cleaned_data["business"],
                default_store=form.cleaned_data.get("default_store"),
                telegram_chat_id=form.cleaned_data.get("telegram_chat_id", ""),
                is_active=form.cleaned_data.get("is_active", True),
                actor=request.user,
            )
            obj.pk = profile.pk
        else:
            update_employee_profile(
                profile=obj,
                default_store=form.cleaned_data.get("default_store"),
                telegram_chat_id=form.cleaned_data.get("telegram_chat_id"),
                is_active=form.cleaned_data.get("is_active"),
                actor=request.user,
            )

    def has_delete_permission(self, request, obj=None):
        return False

