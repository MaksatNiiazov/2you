from django import forms
from django.contrib import admin
from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Count, Prefetch
from unfold.admin import ModelAdmin
from accounts.models import EmployeeProfile, Permission, Role, RolePermission, UserRole
from accounts.permissions import PERMISSION_GROUPS, PERMISSIONS, OwnershipMode, ReportScope
from accounts.services import (
    assign_user_role,
    clear_employee_cashier_pin,
    create_employee_profile,
    create_role,
    create_user_account,
    get_role_permissions,
    remove_user_role,
    seed_roles,
    set_employee_cashier_pin,
    set_employee_stores,
    set_user_roles,
    set_role_permissions,
    seed_permissions,
    update_employee_profile,
    update_role,
    user_has_permission,
)
from core.admin_utils import BusinessScopedAdminMixin
from core.models import Store
from core.utils import get_accessible_stores, get_user_businesses


ROLE_GROUP_TITLES = {
    "pos": "Касса",
    "warehouse": "Склад и инвентаризация",
    "catalog": "Каталог и ценники",
    "purchasing": "Поступления",
    "reports": "Отчёты",
    "notifications": "Уведомления",
    "administration": "Управление доступом",
}


def _build_admin_permission_groups():
    groups = []
    field_definitions = {}
    mapped_codes = set()
    for group in PERMISSION_GROUPS:
        capabilities = []
        group_fields = []
        for capability in group["capabilities"]:
            cap_field = f"cap__{group['key']}__{capability['key']}"
            cap_codes = tuple(capability.get("permission_codes", ()))
            mapped_codes.update(cap_codes)
            group_fields.append(cap_field)
            field_definitions[cap_field] = forms.BooleanField(
                label=capability["title"],
                help_text=capability.get("description", ""),
                required=False,
            )
            actions = []
            for action in capability.get("actions", ()):
                action_field = f"act__{group['key']}__{capability['key']}__{action['key']}"
                mapped_codes.add(action["permission_code"])
                group_fields.append(action_field)
                field_definitions[action_field] = forms.BooleanField(
                    label=action["title"],
                    required=False,
                )
                actions.append({**action, "field": action_field})
            capabilities.append({
                **capability,
                "field": cap_field,
                "actions": actions,
            })
        groups.append({
            "key": group["key"],
            "title": ROLE_GROUP_TITLES.get(group["key"], group["title"]),
            "fields": tuple(group_fields),
            "capabilities": capabilities,
        })

    # Keep permissions not yet represented by a capability visible, including the
    # legacy full-catalog grant, rather than silently dropping them when a role is saved.
    remaining_codes = sorted(set(PERMISSIONS) - mapped_codes - {"reports.scope.all_stores"})
    if remaining_codes:
        compatibility_fields = []
        compatibility_capabilities = []
        compatibility_labels = {
            "catalog.product.manage": "Полное управление товарами",
        }
        for index, code in enumerate(remaining_codes):
            field_name = f"cap__compat__permission_{index}"
            compatibility_fields.append(field_name)
            field_definitions[field_name] = forms.BooleanField(
                label=compatibility_labels.get(code, code),
                help_text=(
                    "Совместимое право на управление товарами и вариантами."
                    if code == "catalog.product.manage"
                    else "Дополнительное системное разрешение."
                ),
                required=False,
            )
            compatibility_capabilities.append({
                "field": field_name,
                "permission_codes": (code,),
                "actions": [],
            })
        groups.append({
            "key": "compat",
            "title": "Дополнительные возможности",
            "fields": tuple(compatibility_fields),
            "capabilities": compatibility_capabilities,
        })
    return groups, field_definitions


ROLE_PERMISSION_GROUPS, _ROLE_PERMISSION_FIELDS = _build_admin_permission_groups()


class RoleAdminFormBase(forms.ModelForm):
    class Media:
        css = {"all": ("accounts/role_admin.css",)}
        js = ("accounts/role_admin.js",)

    class Meta:
        model = Role
        fields = ("business", "name", "description", "is_active", "ownership_mode", "report_scope")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.admin_request = getattr(type(self), "admin_request", None)
        field_labels = {
            "business": ("Бизнес", None),
            "name": ("Название роли", None),
            "description": ("Описание", None),
            "is_active": ("Роль активна", None),
            "ownership_mode": (
                "Доступ к товарам",
                "Определяет, какие товары сотрудник увидит по умолчанию.",
            ),
            "report_scope": (
                "Область отчетов",
                "Доступ к данным текущего магазина или всех магазинов бизнеса.",
            ),
        }
        for field_name, (label, help_text) in field_labels.items():
            if field_name in self.fields:
                self.fields[field_name].label = label
                if help_text:
                    self.fields[field_name].help_text = help_text
        selected_codes = set(get_role_permissions(self.instance)) if self.instance.pk else set()
        if self.instance.pk and self.instance.can_assign_product_owner:
            selected_codes.add("catalog.owner.assign")
        for group in ROLE_PERMISSION_GROUPS:
            for capability in group["capabilities"]:
                codes = set(capability.get("permission_codes", ()))
                self.fields[capability["field"]].initial = bool(codes.intersection(selected_codes))
                for action in capability.get("actions", ()):
                    self.fields[action["field"]].initial = action["permission_code"] in selected_codes

    def selected_permission_codes(self):
        codes = set()
        for group in ROLE_PERMISSION_GROUPS:
            for capability in group["capabilities"]:
                if self.cleaned_data.get(capability["field"]):
                    codes.update(capability.get("permission_codes", ()))
                for action in capability.get("actions", ()):
                    if self.cleaned_data.get(action["field"]):
                        codes.add(action["permission_code"])
        if self.cleaned_data.get("report_scope") == ReportScope.ALL_STORES:
            codes.add("reports.scope.all_stores")
        return sorted(codes)

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("report_scope") == ReportScope.ALL_STORES and self.admin_request:
            user = self.admin_request.user
            business = cleaned.get("business") or self.instance.business
            if (
                not user.is_superuser
                and business
                and not user_has_permission(user, business, "reports.scope.all_stores")
            ):
                self.add_error("report_scope", "Недостаточно прав для доступа к отчётам всех магазинов.")
        return cleaned


RoleAdminForm = type(
    "RoleAdminForm",
    (RoleAdminFormBase,),
    {"__module__": __name__, **_ROLE_PERMISSION_FIELDS},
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
    required_permission = "roles.manage"
    business_field = "business"
    form = RoleAdminForm
    list_display = ("name", "business_name", "permission_count", "assigned_count", "system_role", "role_active")
    list_display_links = ("name",)
    list_filter = ("business", "is_system", "is_active", "report_scope")
    search_fields = ("name", "description", "business__name")
    ordering = ("business__name", "name")
    list_per_page = 25
    show_full_result_count = False

    fieldsets = (
        ("Основное", {"fields": ("business", "name", "description", "is_active")}),
        ("Ограничения данных", {
            "fields": ("ownership_mode", "report_scope"),
            "description": "Эти настройки ограничивают данные, доступные сотрудникам с ролью.",
        }),
    )

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(
            _permission_count=Count("role_permissions", distinct=True),
            _assigned_count=Count("user_roles", distinct=True),
        )

    @admin.display(description="Возможностей", ordering="_permission_count")
    def permission_count(self, obj):
        return obj._permission_count

    @admin.display(description="Сотрудников", ordering="_assigned_count")
    def assigned_count(self, obj):
        return obj._assigned_count

    @admin.display(description="Бизнес", ordering="business__name")
    def business_name(self, obj):
        return obj.business.name

    @admin.display(boolean=True, description="Системная роль")
    def system_role(self, obj):
        return obj.is_system

    @admin.display(boolean=True, description="Активна")
    def role_active(self, obj):
        return obj.is_active

    def get_fieldsets(self, request, obj=None):
        groups = tuple(
            (
                group["title"],
                {
                    "fields": group["fields"],
                    "description": "Выберите возможности, которые нужны сотруднику в этой роли.",
                },
            )
            for group in ROLE_PERMISSION_GROUPS
        )
        return (*self.fieldsets, *groups)

    def get_form(self, request, obj=None, **kwargs):
        base_form = super().get_form(request, obj, **kwargs)
        # Bind request context to a per-request form subclass, avoiding shared
        # mutable class state between concurrent admin requests.
        return type(
            "RoleAdminFormForRequest",
            (base_form,),
            {"admin_request": request, "__module__": __name__},
        )

    def get_readonly_fields(self, request, obj=None):
        fields = list(super().get_readonly_fields(request, obj))
        if obj is not None:
            fields.append("business")
        return tuple(dict.fromkeys(fields))

    def save_model(self, request, obj, form, change):
        permission_codes = form.selected_permission_codes()
        role_values = {
            "name": form.cleaned_data["name"],
            "description": form.cleaned_data.get("description", ""),
            "is_active": form.cleaned_data.get("is_active", True),
            "ownership_mode": form.cleaned_data["ownership_mode"],
            "can_assign_product_owner": "catalog.owner.assign" in permission_codes,
            "report_scope": form.cleaned_data["report_scope"],
        }
        if not change:
            role = create_role(
                business=form.cleaned_data["business"],
                **role_values,
                actor=request.user,
            )
            obj.pk = role.pk
        else:
            update_role(role=obj, **role_values, actor=request.user)

    def save_related(self, request, form, formsets, change):
        super().save_related(request, form, formsets, change)
        seed_permissions(actor=request.user)
        set_role_permissions(
            role=form.instance,
            permissions=Permission.objects.filter(code__in=form.selected_permission_codes()),
            actor=request.user,
        )

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(UserRole)
class UserRoleAdmin(BusinessScopedAdminMixin, ModelAdmin):
    required_permission = "users.manage"
    business_field = "business"
    list_display = ("user_display", "role_display", "business_display")
    list_filter = ("business", "role")
    search_fields = ("user__username", "user__first_name", "user__last_name", "role__name")
    ordering = ("business__name", "user__last_name", "user__first_name")
    list_per_page = 50
    show_full_result_count = False

    @admin.display(description="Сотрудник", ordering="user__username")
    def user_display(self, obj):
        return obj.user.get_full_name() or obj.user.get_username()

    @admin.display(description="Роль", ordering="role__name")
    def role_display(self, obj):
        return obj.role.name

    @admin.display(description="Бизнес", ordering="business__name")
    def business_display(self, obj):
        return obj.business.name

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
    required_permission = "employees.manage"
    business_field = "business"
    list_display = (
        "employee_name", "business_name", "default_store_name", "assigned_roles",
        "store_access", "pin_configured", "employee_active",
    )
    list_filter = ("business", "is_active")
    search_fields = ("user__username", "user__first_name", "user__last_name", "user__email", "business__name")
    ordering = ("business__name", "user__last_name", "user__first_name")
    list_per_page = 50
    show_full_result_count = False

    def get_queryset(self, request):
        return super().get_queryset(request).select_related(
            "user", "business", "default_store"
        ).prefetch_related(
            "stores",
            Prefetch("user__user_roles", queryset=UserRole.objects.select_related("role", "business")),
        )

    @admin.display(description="Роли")
    def assigned_roles(self, obj):
        roles = [
            membership.role.name
            for membership in obj.user.user_roles.all()
            if membership.business_id == obj.business_id
        ]
        return ", ".join(sorted(set(roles))) or "—"

    @admin.display(description="Сотрудник", ordering="user__username")
    def employee_name(self, obj):
        return obj.user.get_full_name() or obj.user.get_username()

    @admin.display(description="Бизнес", ordering="business__name")
    def business_name(self, obj):
        return obj.business.name

    @admin.display(description="Магазин по умолчанию", ordering="default_store__name")
    def default_store_name(self, obj):
        return obj.default_store.name if obj.default_store else "—"

    @admin.display(description="Доступ к магазинам")
    def store_access(self, obj):
        stores = list(obj.stores.all())
        if not stores:
            return "Все магазины бизнеса"
        names = [store.name for store in stores[:3]]
        if len(stores) > 3:
            names.append(f"+{len(stores) - 3}")
        return ", ".join(names)

    @admin.display(boolean=True, description="PIN настроен")
    def pin_configured(self, obj):
        return bool(obj.cashier_pin_hash)

    @admin.display(boolean=True, description="Активен")
    def employee_active(self, obj):
        return obj.is_active

    def get_form(self, request, obj=None, **kwargs):
        form_class = super().get_form(request, obj, **kwargs)
        form_class.admin_request = request
        return form_class

    def get_fields(self, request, obj=None):
        if obj is None:
            return (
                "business", "username", "first_name", "last_name", "email", "password",
                "cashier_pin", "default_store", "stores", "roles", "telegram_chat_id", "is_active",
            )
        return (
            "id", "user", "business", "default_store", "stores", "roles",
            "telegram_chat_id", "is_active", "cashier_pin", "remove_cashier_pin",
        )

    def get_readonly_fields(self, request, obj=None):
        fields = list(super().get_readonly_fields(request, obj))
        if obj is not None:
            fields.extend(("user", "business"))
        return tuple(dict.fromkeys(fields))

    def save_model(self, request, obj, form, change):
        if not change:
            with transaction.atomic():
                business = form.cleaned_data["business"]
                user = create_user_account(
                    username=form.cleaned_data["username"],
                    email=form.cleaned_data.get("email", ""),
                    password=form.cleaned_data.get("password") or None,
                    first_name=form.cleaned_data.get("first_name", ""),
                    last_name=form.cleaned_data.get("last_name", ""),
                    actor=request.user,
                )
                profile = create_employee_profile(
                    user=user,
                    business=business,
                    default_store=form.cleaned_data["default_store"],
                    telegram_chat_id=form.cleaned_data.get("telegram_chat_id", ""),
                    is_active=form.cleaned_data.get("is_active", True),
                    actor=request.user,
                )
                stores = list(form.cleaned_data["stores"])
                if not stores:
                    stores = [profile.default_store]
                set_employee_stores(profile=profile, stores=stores, actor=request.user)

                selected_roles = list(form.cleaned_data.get("roles", ()))
                cashier_role = Role.objects.filter(
                    business=business,
                    name="Cashier",
                    is_active=True,
                    is_archived=False,
                ).first()
                if cashier_role is None:
                    cashier_role = seed_roles(business=business, actor=request.user)["Cashier"]
                if not selected_roles:
                    selected_roles = [cashier_role]
                set_user_roles(user=user, business=business, roles=selected_roles, actor=request.user)
                if form.cleaned_data.get("cashier_pin"):
                    set_employee_cashier_pin(
                        profile=profile,
                        pin=form.cleaned_data["cashier_pin"],
                        actor=request.user,
                    )
                obj.pk = profile.pk
                obj.user = user
                obj.business = business
                obj.default_store = profile.default_store
        else:
            with transaction.atomic():
                update_employee_profile(
                    profile=obj,
                    default_store=form.cleaned_data.get("default_store"),
                    stores=form.cleaned_data["stores"],
                    telegram_chat_id=form.cleaned_data.get("telegram_chat_id"),
                    is_active=form.cleaned_data.get("is_active"),
                    actor=request.user,
                )
                set_user_roles(
                    user=obj.user,
                    business=obj.business,
                    roles=form.cleaned_data.get("roles", ()),
                    actor=request.user,
                )
                if form.cleaned_data.get("cashier_pin"):
                    set_employee_cashier_pin(
                        profile=obj,
                        pin=form.cleaned_data["cashier_pin"],
                        actor=request.user,
                    )
                elif form.cleaned_data.get("remove_cashier_pin"):
                    clear_employee_cashier_pin(profile=obj, actor=request.user)

    def has_delete_permission(self, request, obj=None):
        return False


class EmployeeProfileAdminForm(forms.ModelForm):
    username = forms.CharField(label="Логин", max_length=150, required=False)
    first_name = forms.CharField(label="Имя", max_length=150, required=False)
    last_name = forms.CharField(label="Фамилия", max_length=150, required=False)
    email = forms.EmailField(label="Электронная почта", required=False)
    password = forms.CharField(
        label="Пароль для входа",
        required=False,
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}, render_value=False),
        help_text="Укажите пароль или PIN ниже — только один из способов входа.",
    )
    cashier_pin = forms.CharField(
        label="PIN кассира",
        required=False,
        widget=forms.PasswordInput(
            attrs={"inputmode": "numeric", "autocomplete": "new-password", "maxlength": "8"},
            render_value=False,
        ),
        help_text="Альтернатива паролю: 4–8 цифр для входа через выбор кассира. Хранится только хеш.",
    )
    remove_cashier_pin = forms.BooleanField(label="Удалить текущий PIN", required=False)
    stores = forms.ModelMultipleChoiceField(
        label="Доступные магазины",
        queryset=Store.objects.none(),
        required=True,
    )
    roles = forms.ModelMultipleChoiceField(
        label="Роли",
        queryset=Role.objects.none(),
        required=False,
        help_text="Если оставить пустым при создании, будет назначена стандартная роль кассира.",
    )

    class Meta:
        model = EmployeeProfile
        fields = ("business", "default_store", "telegram_chat_id", "is_active")
        labels = {
            "business": "Бизнес",
            "default_store": "Магазин по умолчанию",
            "telegram_chat_id": "Telegram Chat ID",
            "is_active": "Сотрудник активен",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        request = getattr(type(self), "admin_request", None)
        if request is None:
            return

        businesses = get_user_businesses(request.user)
        if not request.user.is_superuser:
            from accounts.services import user_has_permission
            allowed_ids = [
                business.pk for business in businesses
                if user_has_permission(request.user, business, "employees.manage")
            ]
            businesses = businesses.filter(pk__in=allowed_ids)
        if "business" in self.fields:
            self.fields["business"].queryset = businesses

        business = self.instance.business if self.instance.pk else None
        submitted_business = self.data.get("business") if self.is_bound else None
        if submitted_business:
            business = businesses.filter(pk=submitted_business).first()
        if business is None and not self.instance.pk and businesses.count() == 1:
            business = businesses.first()
            self.initial.setdefault("business", business.pk)

        accessible_store_ids = get_accessible_stores(request.user).values("pk")
        stores = Store.objects.filter(
            business=business,
            is_active=True,
            business__is_active=True,
            pk__in=accessible_store_ids,
        ) if business else Store.objects.none()
        self.fields["default_store"].queryset = stores
        self.fields["stores"].queryset = stores
        self.fields["default_store"].required = True
        self.fields["roles"].queryset = Role.objects.filter(
            business=business,
            is_active=True,
            is_archived=False,
        ) if business else Role.objects.none()

        if self.instance.pk:
            self.initial["stores"] = self.instance.stores.values_list("pk", flat=True)
            self.initial["roles"] = self.instance.user.user_roles.filter(
                business=self.instance.business
            ).values_list("role_id", flat=True)
            for field_name in ("username", "first_name", "last_name", "email", "password"):
                self.fields[field_name].widget = forms.HiddenInput()
            self.fields["cashier_pin"].help_text = "Оставьте пустым, если PIN менять не нужно."
        else:
            self.fields["username"].required = True
            cashier_role = self.fields["roles"].queryset.filter(name="Cashier").first()
            if cashier_role:
                self.initial["roles"] = [cashier_role.pk]
            if stores.count() == 1:
                only_store = stores.first()
                self.initial.setdefault("default_store", only_store.pk)
                self.initial.setdefault("stores", [only_store.pk])

    def clean(self):
        cleaned = super().clean()
        if not self.instance.pk:
            username = cleaned.get("username")
            if username and get_user_model().objects.filter(username=username).exists():
                self.add_error("username", "Пользователь с таким логином уже существует.")
            password = cleaned.get("password")
            pin = cleaned.get("cashier_pin")
            if not password and not pin:
                self.add_error("password", "Укажите пароль или PIN — один из способов входа обязателен.")
            elif password and pin:
                self.add_error("cashier_pin", "Выберите только один способ входа: пароль или PIN.")
            if password:
                candidate = get_user_model()(
                    username=username or "",
                    email=cleaned.get("email", ""),
                    first_name=cleaned.get("first_name", ""),
                    last_name=cleaned.get("last_name", ""),
                )
                try:
                    validate_password(password, candidate)
                except ValidationError as exc:
                    self.add_error("password", exc)

        pin = cleaned.get("cashier_pin")
        if pin:
            from accounts.services import validate_cashier_pin
            try:
                validate_cashier_pin(pin)
            except ValueError as exc:
                self.add_error("cashier_pin", str(exc))
        if cleaned.get("remove_cashier_pin") and pin:
            self.add_error("cashier_pin", "Укажите новый PIN или выберите удаление текущего PIN.")

        default_store = cleaned.get("default_store")
        stores = list(cleaned.get("stores") or ())
        if default_store and stores and default_store not in stores:
            self.add_error("default_store", "Магазин по умолчанию должен быть в списке доступных магазинов.")
        return cleaned


EmployeeProfileAdmin.form = EmployeeProfileAdminForm

