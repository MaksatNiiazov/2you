from datetime import timedelta

from django.contrib.auth.hashers import check_password, make_password
from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from audit.services import log_action
from core.exceptions import PermissionDenied
from accounts.permissions import (
    OwnershipMode,
    PERMISSIONS,
    PERMISSION_ALIASES,
    ROLE_PRESETS,
    ReportScope,
)
from .models import EmployeeProfile, Permission, Role, RolePermission, UserRole


OWNERSHIP_MODE_PRIORITY = (
    OwnershipMode.NO_OWNERSHIP_FILTER,
    OwnershipMode.ALL_PRODUCTS,
    OwnershipMode.OWNED_ONLY,
)
_permission_cache_generation = 0


def invalidate_permission_cache():
    """Invalidate request-local permission snapshots after an RBAC write."""
    global _permission_cache_generation
    _permission_cache_generation += 1


def expand_permission_codes(permission_code):
    code = (permission_code or "").strip()
    if not code:
        return tuple()
    aliased = PERMISSION_ALIASES.get(code)
    if aliased:
        return tuple(dict.fromkeys(aliased))
    return (code,)


def normalize_permission_codes(permission_codes):
    codes = {code for code in permission_codes if code}

    if "catalog.purchase_price.edit" in codes:
        codes.add("catalog.purchase_price.view")
    if "catalog.owner.assign" in codes:
        codes.add("catalog.owner.view")

    return sorted(codes)


def get_role_permissions(role):
    return tuple(
        role.role_permissions.select_related("permission")
        .order_by("permission__code")
        .values_list("permission__code", flat=True)
    )


def _has_active_membership(user, business):
    from core.models import Business

    if not getattr(user, "is_authenticated", False) or not getattr(user, "is_active", False):
        return False
    if not business:
        return False
    if getattr(user, "is_superuser", False):
        return Business.objects.filter(pk=business.pk, is_active=True).exists()
    return EmployeeProfile.objects.filter(
        user=user,
        business_id=business.pk,
        business__is_active=True,
        is_active=True,
    ).exists()


def _active_roles_qs(user, business):
    if not _has_active_membership(user, business):
        return Role.objects.none()
    return Role.objects.filter(
        business=business,
        user_roles__user=user,
        user_roles__business=business,
        is_active=True,
        is_archived=False,
    )


def get_user_effective_permission_codes(user, business):
    cache = getattr(user, "_effective_permission_codes_cache", None)
    if cache is None:
        cache = {}
        user._effective_permission_codes_cache = cache
    cached = cache.get(business.pk)
    if cached and cached[0] == _permission_cache_generation:
        return set(cached[1])

    if not _has_active_membership(user, business):
        result = frozenset()
    elif getattr(user, "is_superuser", False):
        result = frozenset(PERMISSIONS.keys())
    else:
        result = frozenset(
            Permission.objects.filter(
                is_active=True,
                role_permissions__role__business=business,
                role_permissions__role__is_active=True,
                role_permissions__role__is_archived=False,
                role_permissions__role__user_roles__user=user,
                role_permissions__role__user_roles__business=business,
            ).values_list("code", flat=True).distinct()
        )
    cache[business.pk] = (_permission_cache_generation, result)
    return set(result)


def user_has_permission(user, business, permission_code):
    candidate_codes = expand_permission_codes(permission_code)
    if not candidate_codes:
        return False
    effective_codes = get_user_effective_permission_codes(user, business)
    return bool(effective_codes) and (
        getattr(user, "is_superuser", False)
        or any(code in effective_codes for code in candidate_codes)
    )


def users_with_permission(business, permission_code):
    User = get_user_model()
    from core.models import Business
    if not business or not Business.objects.filter(pk=business.pk, is_active=True).exists():
        return User.objects.none()
    superusers = User.objects.filter(is_superuser=True, is_active=True)
    candidate_codes = expand_permission_codes(permission_code)
    if not candidate_codes:
        return superusers
    role_users = User.objects.filter(
        is_active=True,
        employee_profiles__business=business,
        employee_profiles__is_active=True,
        user_roles__business=business,
        user_roles__role__business=business,
        user_roles__role__is_active=True,
        user_roles__role__is_archived=False,
        user_roles__role__role_permissions__permission__code__in=candidate_codes,
        user_roles__role__role_permissions__permission__is_active=True,
    )
    return (superusers | role_users).distinct()


def require_permission(user, business, permission_code):
    if not user_has_permission(user, business, permission_code):
        raise PermissionDenied(f"Missing permission: {permission_code}")


def get_user_role_policy(user, business):
    if not _has_active_membership(user, business):
        return {
            "ownership_mode": OwnershipMode.OWNED_ONLY,
            "can_view_product_owner": False,
            "can_assign_product_owner": False,
            "report_scope": ReportScope.STORE_ONLY,
        }
    if getattr(user, "is_superuser", False):
        return {
            "ownership_mode": OwnershipMode.NO_OWNERSHIP_FILTER,
            "can_view_product_owner": True,
            "can_assign_product_owner": True,
            "report_scope": ReportScope.ALL_STORES,
        }

    roles = list(_active_roles_qs(user, business).only("ownership_mode", "can_assign_product_owner", "report_scope"))
    ownership_values = {role.ownership_mode for role in roles}
    ownership_mode = OwnershipMode.OWNED_ONLY
    for mode in OWNERSHIP_MODE_PRIORITY:
        if mode in ownership_values:
            ownership_mode = mode
            break

    can_assign_owner = any(role.can_assign_product_owner for role in roles) or user_has_permission(
        user,
        business,
        "catalog.owner.assign",
    )
    can_view_owner = can_assign_owner or user_has_permission(
        user,
        business,
        "catalog.owner.view",
    )
    report_scope = (
        ReportScope.ALL_STORES
        if any(role.report_scope == ReportScope.ALL_STORES for role in roles)
        or user_has_permission(user, business, "reports.scope.all_stores")
        else ReportScope.STORE_ONLY
    )
    return {
        "ownership_mode": ownership_mode,
        "can_view_product_owner": can_view_owner,
        "can_assign_product_owner": can_assign_owner,
        "report_scope": report_scope,
    }


def can_assign_product_owner(user, business):
    return bool(get_user_role_policy(user, business)["can_assign_product_owner"])


def can_view_all_reports(user, business):
    return get_user_role_policy(user, business)["report_scope"] == ReportScope.ALL_STORES


def can_manage_roles(user, business):
    return user_has_permission(user, business, "roles.manage")


def can_assign_roles(user, business):
    return user_has_permission(user, business, "admin.access") or user_has_permission(
        user,
        business,
        "roles.manage",
    )


def apply_product_ownership_scope(queryset, *, user, business, product_field="product"):
    if not _has_active_membership(user, business):
        return queryset.none()
    if getattr(user, "is_superuser", False):
        return queryset
    policy = get_user_role_policy(user, business)
    mode = policy["ownership_mode"]
    if mode in (OwnershipMode.ALL_PRODUCTS, OwnershipMode.NO_OWNERSHIP_FILTER):
        return queryset

    owner_lookup = f"{product_field}__owner_admin" if product_field else "owner_admin"
    condition = Q(**{owner_lookup: user})
    if user_has_permission(user, business, "admin.access"):
        condition |= Q(**{f"{owner_lookup}__isnull": True})
    return queryset.filter(condition)


@transaction.atomic
def seed_permissions(*, actor=None):
    created = []
    for code, (module, action) in PERMISSIONS.items():
        permission, was_created = Permission.objects.get_or_create(
            code=code,
            defaults={
                "module": module,
                "action": action,
                "description": code.replace(".", " ").title(),
            },
        )
        if not was_created:
            updated = False
            if permission.module != module:
                permission.module = module
                updated = True
            if permission.action != action:
                permission.action = action
                updated = True
            if updated:
                permission.save(update_fields=["module", "action", "updated_at"])
        else:
            created.append(permission)
    return created


@transaction.atomic
def seed_roles(*, business, actor=None):
    seed_permissions(actor=actor)
    roles = {}
    for role_name, preset in ROLE_PRESETS.items():
        role, _ = Role.objects.get_or_create(
            business=business,
            name=role_name,
            defaults={
                "description": "",
                "is_system": bool(preset.get("is_system")),
                "is_active": True,
                "is_archived": False,
                "ownership_mode": preset.get("ownership_mode", OwnershipMode.OWNED_ONLY),
                "can_assign_product_owner": bool(preset.get("can_assign_product_owner")),
                "report_scope": preset.get("report_scope", ReportScope.STORE_ONLY),
            },
        )
        roles[role_name] = role
        update_role(
            role=role,
            description=role.description,
            is_system=bool(preset.get("is_system")),
            is_active=True,
            is_archived=False,
            ownership_mode=preset.get("ownership_mode", OwnershipMode.OWNED_ONLY),
            can_assign_product_owner=bool(preset.get("can_assign_product_owner")),
            report_scope=preset.get("report_scope", ReportScope.STORE_ONLY),
            actor=actor,
        )
        permissions = Permission.objects.filter(code__in=normalize_permission_codes(preset.get("permissions", ())))
        set_role_permissions(role=role, permissions=permissions, actor=actor)
    return roles


def _normalize_role_name(name):
    return " ".join((name or "").split()).strip()


def _next_duplicated_role_name(role):
    base = f"{role.name} (copy)"
    if not Role.objects.filter(business=role.business, name=base).exists():
        return base
    idx = 2
    while True:
        candidate = f"{role.name} (copy {idx})"
        if not Role.objects.filter(business=role.business, name=candidate).exists():
            return candidate
        idx += 1


@transaction.atomic
def create_role(
    *,
    business,
    name,
    description="",
    is_system=False,
    is_active=True,
    is_archived=False,
    ownership_mode=OwnershipMode.OWNED_ONLY,
    can_assign_product_owner=False,
    report_scope=ReportScope.STORE_ONLY,
    actor=None,
):
    role_name = _normalize_role_name(name)
    if not role_name:
        raise ValueError("Название роли обязательно.")
    role = Role.objects.create(
        business=business,
        name=role_name,
        description=(description or "").strip(),
        is_system=bool(is_system),
        is_active=bool(is_active),
        is_archived=bool(is_archived),
        ownership_mode=ownership_mode,
        can_assign_product_owner=bool(can_assign_product_owner),
        report_scope=report_scope,
    )
    log_action(
        actor,
        "role.create",
        role,
        after={
            "name": role.name,
            "ownership_mode": role.ownership_mode,
            "can_assign_product_owner": role.can_assign_product_owner,
            "report_scope": role.report_scope,
            "is_system": role.is_system,
            "is_active": role.is_active,
            "is_archived": role.is_archived,
        },
    )
    return role


@transaction.atomic
def update_role(
    *,
    role,
    name=None,
    description=None,
    is_system=None,
    is_active=None,
    is_archived=None,
    ownership_mode=None,
    can_assign_product_owner=None,
    report_scope=None,
    actor=None,
    skip_log=False,
):
    role = Role.objects.select_for_update().get(pk=role.pk)
    before = {
        "name": role.name,
        "description": role.description,
        "is_system": role.is_system,
        "is_active": role.is_active,
        "is_archived": role.is_archived,
        "ownership_mode": role.ownership_mode,
        "can_assign_product_owner": role.can_assign_product_owner,
        "report_scope": role.report_scope,
    }
    changed = []
    if name is not None:
        role_name = _normalize_role_name(name)
        if not role_name:
            raise ValueError("Название роли обязательно.")
        if role.name != role_name:
            role.name = role_name
            changed.append("name")
    if description is not None and role.description != (description or "").strip():
        role.description = (description or "").strip()
        changed.append("description")
    if is_system is not None and role.is_system != bool(is_system):
        role.is_system = bool(is_system)
        changed.append("is_system")
    if is_active is not None and role.is_active != bool(is_active):
        role.is_active = bool(is_active)
        changed.append("is_active")
    if is_archived is not None and role.is_archived != bool(is_archived):
        role.is_archived = bool(is_archived)
        changed.append("is_archived")
    if ownership_mode is not None and role.ownership_mode != ownership_mode:
        role.ownership_mode = ownership_mode
        changed.append("ownership_mode")
    if (
        can_assign_product_owner is not None
        and role.can_assign_product_owner != bool(can_assign_product_owner)
    ):
        role.can_assign_product_owner = bool(can_assign_product_owner)
        changed.append("can_assign_product_owner")
    if report_scope is not None and role.report_scope != report_scope:
        role.report_scope = report_scope
        changed.append("report_scope")

    if role.is_archived and role.is_active:
        role.is_active = False
        if "is_active" not in changed:
            changed.append("is_active")

    if changed:
        role.save(update_fields=changed + ["updated_at"])
        invalidate_permission_cache()
        if not skip_log:
            log_action(
                actor,
                "role.update",
                role,
                before=before,
                after={
                    "name": role.name,
                    "description": role.description,
                    "is_system": role.is_system,
                    "is_active": role.is_active,
                    "is_archived": role.is_archived,
                    "ownership_mode": role.ownership_mode,
                    "can_assign_product_owner": role.can_assign_product_owner,
                    "report_scope": role.report_scope,
                },
            )
    return role


@transaction.atomic
def duplicate_role(*, role, actor=None):
    duplicate = create_role(
        business=role.business,
        name=_next_duplicated_role_name(role),
        description=role.description,
        is_system=False,
        is_active=True,
        is_archived=False,
        ownership_mode=role.ownership_mode,
        can_assign_product_owner=role.can_assign_product_owner,
        report_scope=role.report_scope,
        actor=actor,
    )
    permission_codes = get_role_permissions(role)
    permissions = Permission.objects.filter(code__in=permission_codes)
    set_role_permissions(role=duplicate, permissions=permissions, actor=actor)
    return duplicate


@transaction.atomic
def archive_role(*, role, actor=None):
    role = Role.objects.select_for_update().get(pk=role.pk)
    if role.is_system:
        raise ValueError("Системную роль нельзя архивировать.")
    return update_role(
        role=role,
        is_archived=True,
        is_active=False,
        actor=actor,
    )


@transaction.atomic
def set_role_permissions(*, role, permissions, actor=None, skip_log=False):
    role = Role.objects.select_for_update().get(pk=role.pk)
    if hasattr(permissions, "values_list"):
        permission_codes = list(permissions.values_list("code", flat=True))
    else:
        permission_codes = []
        for perm in permissions:
            if hasattr(perm, "code"):
                permission_codes.append(perm.code)
            else:
                permission_codes.append(str(perm))

    normalized_codes = normalize_permission_codes(permission_codes)
    perms = list(Permission.objects.filter(code__in=normalized_codes, is_active=True))
    if {perm.code for perm in perms} != set(normalized_codes):
        raise ValueError("Unknown or inactive permission.")
    before_codes = list(
        RolePermission.objects.filter(role=role).values_list("permission__code", flat=True)
    )
    RolePermission.objects.filter(role=role).delete()
    if normalized_codes:
        RolePermission.objects.bulk_create(
            [RolePermission(role=role, permission=perm) for perm in perms],
            ignore_conflicts=True,
        )
    invalidate_permission_cache()

    if not skip_log:
        log_action(
            actor,
            "role.permissions.update",
            role,
            before={"permissions": sorted(before_codes)},
            after={"permissions": sorted(normalized_codes)},
            metadata={
                "added": sorted(set(normalized_codes) - set(before_codes)),
                "removed": sorted(set(before_codes) - set(normalized_codes)),
            },
        )


def _require_employee_membership(user, business):
    # Inactive employee assignments may be maintained, but cannot grant access.
    if not EmployeeProfile.objects.select_for_update().filter(user=user, business=business).exists():
        raise ValueError("User must be an employee of this business.")


@transaction.atomic
def assign_user_role(*, user, role, business, actor=None):
    _require_employee_membership(user, business)
    role = Role.objects.select_for_update().get(pk=role.pk)
    if role.business_id != business.id:
        raise ValueError("Роль принадлежит другому бизнесу.")
    if role.is_archived or not role.is_active:
        raise ValueError("Нельзя назначить архивную или неактивную роль.")
    user_role, created = UserRole.objects.get_or_create(user=user, role=role, business=business)
    if created:
        invalidate_permission_cache()
    log_action(
        actor,
        "user.role.assign",
        user_role,
        after={"role": role.name, "role_id": role.id, "user_id": user.id},
    )
    return user_role


@transaction.atomic
def remove_user_role(*, user_role, actor=None):
    user_role = UserRole.objects.select_for_update().get(pk=user_role.pk)
    log_action(
        actor,
        "user.role.remove",
        user_role,
        before={"role": user_role.role.name, "role_id": user_role.role_id, "user_id": user_role.user_id},
    )
    user_role.delete()
    invalidate_permission_cache()


def _validate_employee_store(business, store):
    from core.models import Store
    if store is not None and not Store.objects.filter(
        pk=store.pk, business=business, is_active=True, business__is_active=True
    ).exists():
        raise ValueError("Store must be active and belong to the employee's business.")


@transaction.atomic
def create_employee_profile(*, user, business, default_store=None, telegram_chat_id="", is_active=True, actor=None):
    _validate_employee_store(business, default_store)
    profile = EmployeeProfile.objects.create(
        user=user,
        business=business,
        default_store=default_store,
        telegram_chat_id=telegram_chat_id,
        is_active=is_active,
    )
    invalidate_permission_cache()
    from core.utils import invalidate_store_access_cache
    invalidate_store_access_cache()
    log_action(actor, "employee.create", profile, after={"user": str(user)})
    return profile


_UNSET = object()


@transaction.atomic
def update_employee_profile(*, profile, default_store=_UNSET, stores=_UNSET, telegram_chat_id=None, is_active=None, actor=None):
    profile = EmployeeProfile.objects.select_for_update().get(pk=profile.pk)
    before = {
        "default_store": profile.default_store_id,
        "telegram_chat_id": profile.telegram_chat_id,
        "is_active": profile.is_active,
    }
    if default_store is not _UNSET:
        _validate_employee_store(profile.business, default_store)
        if stores is _UNSET and default_store is not None and profile.stores.exists() and not profile.stores.filter(pk=default_store.pk).exists():
            raise ValueError("Default store must be assigned to the employee.")
        profile.default_store = default_store
    if telegram_chat_id is not None:
        profile.telegram_chat_id = telegram_chat_id
    if is_active is not None:
        profile.is_active = is_active
    profile.save(update_fields=["default_store", "telegram_chat_id", "is_active"])
    invalidate_permission_cache()
    from core.utils import invalidate_store_access_cache
    invalidate_store_access_cache()
    if stores is not _UNSET:
        set_employee_stores(profile=profile, stores=stores, actor=actor)
    log_action(actor, "employee.update", profile, before=before, after={"default_store": profile.default_store_id, "telegram_chat_id": profile.telegram_chat_id, "is_active": profile.is_active})
    return profile


CASHIER_PIN_MIN_LENGTH = 4
CASHIER_PIN_MAX_LENGTH = 8
CASHIER_PIN_MAX_ATTEMPTS = 5
CASHIER_PIN_LOCKOUT = timedelta(minutes=15)


def validate_cashier_pin(pin):
    pin = str(pin or "")
    if not pin.isascii() or not pin.isdigit() or not CASHIER_PIN_MIN_LENGTH <= len(pin) <= CASHIER_PIN_MAX_LENGTH:
        raise ValueError("PIN должен содержать от 4 до 8 цифр.")
    return pin


@transaction.atomic
def set_employee_cashier_pin(*, profile, pin, actor):
    require_permission(actor, profile.business, "employees.manage")
    profile = EmployeeProfile.objects.select_for_update().get(pk=profile.pk)
    profile.cashier_pin_hash = make_password(validate_cashier_pin(pin))
    profile.cashier_pin_failed_attempts = 0
    profile.cashier_pin_locked_until = None
    profile.save(update_fields=[
        "cashier_pin_hash",
        "cashier_pin_failed_attempts",
        "cashier_pin_locked_until",
        "updated_at",
    ])
    log_action(
        actor,
        "employee.cashier_pin.set",
        profile,
        after={"cashier_pin_configured": True},
        business=profile.business,
    )
    return profile


@transaction.atomic
def clear_employee_cashier_pin(*, profile, actor):
    require_permission(actor, profile.business, "employees.manage")
    profile = EmployeeProfile.objects.select_for_update().get(pk=profile.pk)
    was_configured = bool(profile.cashier_pin_hash)
    profile.cashier_pin_hash = ""
    profile.cashier_pin_failed_attempts = 0
    profile.cashier_pin_locked_until = None
    profile.save(update_fields=[
        "cashier_pin_hash",
        "cashier_pin_failed_attempts",
        "cashier_pin_locked_until",
        "updated_at",
    ])
    if was_configured:
        log_action(
            actor,
            "employee.cashier_pin.clear",
            profile,
            before={"cashier_pin_configured": True},
            after={"cashier_pin_configured": False},
            business=profile.business,
        )
    return profile


def get_cashiers_for_store(store):
    from core.permissions import user_has_store_permission

    profiles = (
        EmployeeProfile.objects.filter(
            business=store.business,
            is_active=True,
            user__is_active=True,
        )
        .exclude(cashier_pin_hash="")
        .select_related("user")
        .order_by("user__first_name", "user__last_name", "user__username")
    )
    eligible = []
    for profile in profiles:
        user = profile.user
        if not user_has_store_permission(user, store, "pos.cashdesk.open"):
            continue
        if not user_has_store_permission(user, store, "pos.sale.create"):
            continue
        eligible.append(profile)
    return eligible


@transaction.atomic
def authenticate_cashier_for_store(*, profile_id, store, pin, actor=None):
    from core.permissions import user_has_store_permission
    from core.utils import get_accessible_stores

    profile = (
        EmployeeProfile.objects.select_for_update()
        .select_related("user")
        .filter(pk=profile_id, business=store.business, is_active=True, user__is_active=True)
        .first()
    )
    if profile is None or not profile.cashier_pin_hash:
        return None

    now = timezone.now()
    if profile.cashier_pin_locked_until and profile.cashier_pin_locked_until > now:
        return None

    user = profile.user
    if not get_accessible_stores(user).filter(pk=store.pk).exists():
        return None
    if not user_has_store_permission(user, store, "pos.cashdesk.open"):
        return None
    if not user_has_store_permission(user, store, "pos.sale.create"):
        return None

    pin_matches = False
    try:
        pin_matches = check_password(validate_cashier_pin(pin), profile.cashier_pin_hash)
    except ValueError:
        pass

    if not pin_matches:
        profile.cashier_pin_failed_attempts += 1
        fields = ["cashier_pin_failed_attempts", "updated_at"]
        if profile.cashier_pin_failed_attempts >= CASHIER_PIN_MAX_ATTEMPTS:
            profile.cashier_pin_locked_until = now + CASHIER_PIN_LOCKOUT
            fields.append("cashier_pin_locked_until")
            log_action(
                actor,
                "employee.cashier_pin.locked",
                profile,
                after={"locked_until": profile.cashier_pin_locked_until.isoformat()},
                business=profile.business,
            )
        profile.save(update_fields=fields)
        return None

    if profile.cashier_pin_failed_attempts or profile.cashier_pin_locked_until:
        profile.cashier_pin_failed_attempts = 0
        profile.cashier_pin_locked_until = None
        profile.save(update_fields=["cashier_pin_failed_attempts", "cashier_pin_locked_until", "updated_at"])
    return user


@transaction.atomic
def create_user_account(
    *,
    username,
    email,
    password,
    first_name="",
    last_name="",
    is_active=True,
    actor=None,
):
    User = get_user_model()
    if password == "":
        raise ValueError("Password must be non-empty or None for a PIN-only account.")
    if password is not None:
        validate_password(password, User(username=username, email=email, first_name=first_name, last_name=last_name))
    user = User.objects.create_user(username=username, email=email, password=password)
    user.first_name = first_name
    user.last_name = last_name
    user.is_active = is_active
    user.save(update_fields=["first_name", "last_name", "is_active"])
    log_action(actor, "user.create", user, after={"username": username})
    return user


@transaction.atomic
def bootstrap_first_superuser(*, username, email, password, first_name="", last_name=""):
    """Create the initial admin account once, before any superuser exists."""
    User = get_user_model()
    if User.objects.filter(is_superuser=True).exists():
        raise ValueError("A superuser already exists; initial admin bootstrap is disabled.")
    user = create_user_account(
        username=username,
        email=email,
        password=password,
        first_name=first_name,
        last_name=last_name,
        actor=None,
    )
    user.is_staff = True
    user.is_superuser = True
    user.save(update_fields=["is_staff", "is_superuser"])
    log_action(user, "user.superuser.bootstrap", user, after={"username": username})
    return user


@transaction.atomic
def update_user_account(*, user, email=None, first_name=None, last_name=None, is_active=None, actor=None):
    before = {
        "email": user.email,
        "first_name": user.first_name,
        "last_name": user.last_name,
        "is_active": user.is_active,
    }
    if email is not None:
        user.email = email
    if first_name is not None:
        user.first_name = first_name
    if last_name is not None:
        user.last_name = last_name
    if is_active is not None:
        user.is_active = is_active
    user.save(update_fields=["email", "first_name", "last_name", "is_active"])
    if before["is_active"] != user.is_active:
        invalidate_permission_cache()
        from core.utils import invalidate_store_access_cache
        invalidate_store_access_cache()
    log_action(actor, "user.update", user, before=before, after={"email": user.email})
    return user


@transaction.atomic
def set_user_roles(*, user, business, roles, actor=None):
    _require_employee_membership(user, business)
    roles = list(roles)
    role_ids = [role.id for role in roles]
    if None in role_ids:
        raise ValueError("Roles must be saved before assignment.")
    roles = list(Role.objects.select_for_update().filter(pk__in=role_ids))
    if len(roles) != len(set(role_ids)):
        raise ValueError("Unknown role.")
    if Role.objects.filter(id__in=role_ids).exclude(business=business).exists():
        raise ValueError("Список ролей содержит роли другого бизнеса.")
    if Role.objects.filter(id__in=role_ids, business=business, is_archived=True).exists():
        raise ValueError("Нельзя назначить архивную роль.")

    if Role.objects.filter(id__in=role_ids, business=business, is_active=False).exists():
        raise ValueError("Cannot assign an inactive role.")

    before_ids = list(
        UserRole.objects.filter(user=user, business=business).values_list("role_id", flat=True)
    )
    UserRole.objects.filter(user=user, business=business).delete()
    UserRole.objects.bulk_create(
        [UserRole(user=user, role=role, business=business) for role in roles],
        ignore_conflicts=True,
    )
    invalidate_permission_cache()
    after_ids = sorted(role_ids)
    log_action(
        actor,
        "user.roles.set",
        user,
        before={"role_ids": sorted(before_ids)},
        after={"role_ids": after_ids},
        metadata={
            "business_id": business.id,
            "added": sorted(set(after_ids) - set(before_ids)),
            "removed": sorted(set(before_ids) - set(after_ids)),
        },
        business=business,
    )


@transaction.atomic
def set_employee_stores(*, profile, stores, actor=None):
    profile = EmployeeProfile.objects.select_for_update().get(pk=profile.pk)
    stores = list(stores)
    for store in stores:
        _validate_employee_store(profile.business, store)
    if profile.default_store_id:
        _validate_employee_store(profile.business, profile.default_store)
        if stores and profile.default_store_id not in {store.pk for store in stores}:
            raise ValueError("Default store must be assigned to the employee.")
    before_ids = list(profile.stores.values_list("pk", flat=True))
    profile.stores.set(stores)
    from core.utils import invalidate_store_access_cache
    invalidate_store_access_cache()
    log_action(actor, "employee.stores.set", profile, before={"store_ids": before_ids}, after={"store_ids": sorted(store.pk for store in stores)})


@transaction.atomic
def set_user_password(*, user, password, actor=None):
    validate_password(password, user)
    user.set_password(password)
    user.save(update_fields=["password"])
    log_action(actor, "user.password.set", user, after={"user_id": user.id})
