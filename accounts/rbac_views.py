from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, redirect, render

from accounts.models import EmployeeProfile, Permission, Role
from accounts.permissions import OwnershipMode, PERMISSION_GROUPS, ReportScope
from accounts.services import (
    archive_role,
    can_assign_roles,
    can_manage_roles,
    create_role,
    duplicate_role,
    get_role_permissions,
    get_user_effective_permission_codes,
    seed_permissions,
    get_user_role_policy,
    set_role_permissions,
    set_user_roles,
    update_role,
    user_has_permission,
)
from core.models import Business
from core.utils import build_page_window, get_user_businesses, paginate_queryset


def _permission_groups_for_form():
    groups = []
    for group in PERMISSION_GROUPS:
        capabilities = []
        for capability in group["capabilities"]:
            cap_field = f"cap__{group['key']}__{capability['key']}"
            actions = []
            for action in capability.get("actions", []):
                action_field = f"act__{group['key']}__{capability['key']}__{action['key']}"
                actions.append({**action, "field": action_field})
            capabilities.append({**capability, "field": cap_field, "actions": actions})
        groups.append({**group, "capabilities": capabilities})
    return groups


def _permissions_for_selected_fields(groups, cleaned_data):
    codes = set()
    for group in groups:
        for capability in group["capabilities"]:
            if cleaned_data.get(capability["field"]):
                codes.update(capability.get("permission_codes", ()))
            for action in capability.get("actions", []):
                if cleaned_data.get(action["field"]):
                    codes.add(action["permission_code"])
    return sorted(codes)


def _role_summary(role, permission_codes):
    chips = []
    if "reports.view" in permission_codes:
        chips.append("Reports")
    if "reports.export" in permission_codes:
        chips.append("Export")
    if "catalog.purchase_price.view" in permission_codes:
        chips.append("Purchase Price View")
    if "catalog.purchase_price.edit" in permission_codes:
        chips.append("Purchase Price Edit")
    if "catalog.owner.view" in permission_codes:
        chips.append("Owner View")
    if "warehouse.writeoff" in permission_codes:
        chips.append("Write-off")
    if "warehouse.transfer" in permission_codes:
        chips.append("Transfer")
    if "purchasing.shipment.confirm" in permission_codes:
        chips.append("Confirm Shipments")
    if "pos.discount.apply" in permission_codes:
        chips.append("Discounts")
    if "pos.refund.full" in permission_codes:
        chips.append("Full Refund")
    elif "pos.refund.partial" in permission_codes:
        chips.append("Partial Refund")
    if role.report_scope == ReportScope.ALL_STORES:
        chips.append("All Stores Reports")
    if role.ownership_mode == OwnershipMode.ALL_PRODUCTS:
        chips.append("All Products Ownership")
    elif role.ownership_mode == OwnershipMode.NO_OWNERSHIP_FILTER:
        chips.append("No Ownership Filter")
    else:
        chips.append("Owned Only")
    if role.can_assign_product_owner:
        chips.append("Can Assign Owner")
    return chips


def _effective_preview(user, business):
    permission_codes = sorted(get_user_effective_permission_codes(user, business))
    policy = get_user_role_policy(user, business)
    active_capabilities = []
    for group in PERMISSION_GROUPS:
        for capability in group["capabilities"]:
            cap_codes = set(capability.get("permission_codes", ()))
            action_codes = {action["permission_code"] for action in capability.get("actions", ())}
            if cap_codes.intersection(permission_codes) or action_codes.intersection(permission_codes):
                active_capabilities.append(capability["title"])
    return {
        "permission_codes": permission_codes,
        "policy": policy,
        "capabilities": active_capabilities,
    }


def _policy_from_roles(roles, permission_codes):
    roles = list(roles)
    permission_codes = set(permission_codes or ())
    ownership_mode = OwnershipMode.OWNED_ONLY
    for mode in (
        OwnershipMode.NO_OWNERSHIP_FILTER,
        OwnershipMode.ALL_PRODUCTS,
        OwnershipMode.OWNED_ONLY,
    ):
        if any(role.ownership_mode == mode for role in roles):
            ownership_mode = mode
            break
    report_scope = (
        ReportScope.ALL_STORES
        if any(role.report_scope == ReportScope.ALL_STORES for role in roles)
        or "reports.scope.all_stores" in permission_codes
        else ReportScope.STORE_ONLY
    )
    can_assign_product_owner = any(role.can_assign_product_owner for role in roles) or (
        "catalog.owner.assign" in permission_codes
    )
    can_view_product_owner = can_assign_product_owner or (
        "catalog.owner.view" in permission_codes
    )
    return {
        "ownership_mode": ownership_mode,
        "can_view_product_owner": can_view_product_owner,
        "can_assign_product_owner": can_assign_product_owner,
        "report_scope": report_scope,
    }


def _manageable_businesses(user):
    businesses = list(get_user_businesses(user))
    if getattr(user, "is_superuser", False):
        return businesses
    return [business for business in businesses if can_manage_roles(user, business)]


def _assignable_businesses(user):
    businesses = list(get_user_businesses(user))
    if getattr(user, "is_superuser", False):
        return businesses
    return [business for business in businesses if can_assign_roles(user, business)]


def _resolve_selected_business(request, businesses, key="business_id"):
    if not businesses:
        return None
    business_map = {business.id: business for business in businesses}
    raw = request.GET.get(key) or request.POST.get(key)
    if raw and raw.isdigit():
        selected = business_map.get(int(raw))
        if selected:
            return selected
    active_store = getattr(request, "active_store", None)
    if active_store and active_store.business_id in business_map:
        return business_map[active_store.business_id]
    return businesses[0]


def _ensure_manageable_business(user, business):
    if not business:
        return False
    return getattr(user, "is_superuser", False) or can_manage_roles(user, business)


def _ensure_assignable_business(user, business):
    if not business:
        return False
    return getattr(user, "is_superuser", False) or can_assign_roles(user, business)


class RoleEditorForm(forms.Form):
    business = forms.ModelChoiceField(queryset=Business.objects.none(), required=False)
    name = forms.CharField(max_length=100)
    description = forms.CharField(max_length=255, required=False)
    ownership_mode = forms.ChoiceField(choices=OwnershipMode.CHOICES, widget=forms.RadioSelect)
    can_view_product_owner = forms.BooleanField(required=False)
    can_assign_product_owner = forms.BooleanField(required=False)
    report_scope = forms.ChoiceField(choices=ReportScope.CHOICES)

    def __init__(
        self,
        *args,
        businesses,
        selected_business=None,
        role=None,
        allow_business_select=False,
        allow_all_stores_scope=False,
        **kwargs,
    ):
        super().__init__(*args, **kwargs)
        self.groups = _permission_groups_for_form()
        self.role = role
        self.allow_all_stores_scope = allow_all_stores_scope

        self.fields["business"].queryset = businesses
        self.fields["business"].initial = selected_business
        if not allow_business_select:
            self.fields["business"].widget = forms.HiddenInput()
        self.fields["ownership_mode"].initial = OwnershipMode.OWNED_ONLY
        self.fields["report_scope"].initial = ReportScope.STORE_ONLY

        selected_codes = set()
        if role:
            self.fields["name"].initial = role.name
            self.fields["description"].initial = role.description
            self.fields["ownership_mode"].initial = role.ownership_mode
            self.fields["can_assign_product_owner"].initial = role.can_assign_product_owner
            self.fields["report_scope"].initial = role.report_scope
            selected_codes = set(get_role_permissions(role))
            assign_from_permissions = "catalog.owner.assign" in selected_codes
            self.fields["can_assign_product_owner"].initial = (
                role.can_assign_product_owner or assign_from_permissions
            )
            self.fields["can_view_product_owner"].initial = (
                "catalog.owner.view" in selected_codes
                or assign_from_permissions
                or self.fields["can_assign_product_owner"].initial
            )

        for group in self.groups:
            for capability in group["capabilities"]:
                base_checked = bool(set(capability.get("permission_codes", ())).intersection(selected_codes))
                self.fields[capability["field"]] = forms.BooleanField(
                    required=False,
                    initial=base_checked,
                    label=capability["title"],
                )
                for action in capability.get("actions", []):
                    self.fields[action["field"]] = forms.BooleanField(
                        required=False,
                        initial=action["permission_code"] in selected_codes,
                        label=action["title"],
                    )

    def clean(self):
        cleaned = super().clean()
        if not self.allow_all_stores_scope and cleaned.get("report_scope") == ReportScope.ALL_STORES:
            self.add_error("report_scope", "Недостаточно прав для scope 'Все магазины'.")
        if cleaned.get("can_assign_product_owner"):
            cleaned["can_view_product_owner"] = True
        return cleaned

    def cleaned_permission_codes(self):
        if not self.is_valid():
            return []
        codes = set(_permissions_for_selected_fields(self.groups, self.cleaned_data))
        if self.cleaned_data.get("can_view_product_owner"):
            codes.add("catalog.owner.view")
        if self.cleaned_data.get("can_assign_product_owner"):
            codes.add("catalog.owner.assign")
        return sorted(codes)


class UserRolesForm(forms.Form):
    roles = forms.ModelMultipleChoiceField(queryset=Role.objects.none(), required=False)

    def __init__(self, *args, business, initial_roles=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["roles"].queryset = Role.objects.filter(
            business=business,
            is_active=True,
            is_archived=False,
        ).order_by("is_system", "name")
        self.fields["roles"].initial = initial_roles or []


@login_required
def role_list(request):
    seed_permissions(actor=request.user)
    businesses = _manageable_businesses(request.user)
    if not businesses:
        return render(request, "employees/denied.html")

    selected_business = _resolve_selected_business(request, businesses)
    roles_qs = (
        Role.objects.filter(business=selected_business, is_archived=False)
        .prefetch_related("role_permissions__permission")
        .order_by("-is_system", "name")
    )
    rows = []
    for role in roles_qs:
        codes = set(role.role_permissions.values_list("permission__code", flat=True))
        rows.append(
            {
                "role": role,
                "permission_count": len(codes),
                "summary_chips": _role_summary(role, codes),
                "assigned_count": role.user_roles.count(),
            }
        )

    return render(
        request,
        "rbac/roles_list.html",
        {
            "businesses": businesses,
            "selected_business": selected_business,
            "rows": rows,
        },
    )


@login_required
def role_create_view(request):
    seed_permissions(actor=request.user)
    businesses = _manageable_businesses(request.user)
    if not businesses:
        return render(request, "employees/denied.html")
    selected_business = _resolve_selected_business(request, businesses)
    if not selected_business:
        return render(request, "employees/denied.html")

    allow_all_scope = getattr(request.user, "is_superuser", False) or user_has_permission(
        request.user,
        selected_business,
        "reports.scope.all_stores",
    )
    form = RoleEditorForm(
        data=request.POST or None,
        businesses=Business.objects.filter(id__in=[item.id for item in businesses]),
        selected_business=selected_business,
        allow_business_select=True,
        allow_all_stores_scope=allow_all_scope,
    )
    if request.method == "POST" and form.is_valid():
        business = form.cleaned_data["business"]
        if not _ensure_manageable_business(request.user, business):
            return render(request, "employees/denied.html")
        role = create_role(
            business=business,
            name=form.cleaned_data["name"],
            description=form.cleaned_data.get("description", ""),
            ownership_mode=form.cleaned_data.get("ownership_mode") or OwnershipMode.OWNED_ONLY,
            can_assign_product_owner=form.cleaned_data.get("can_assign_product_owner", False),
            report_scope=form.cleaned_data.get("report_scope") or ReportScope.STORE_ONLY,
            actor=request.user,
        )
        permissions = Permission.objects.filter(code__in=form.cleaned_permission_codes())
        set_role_permissions(role=role, permissions=permissions, actor=request.user)
        messages.success(request, "Роль создана.")
        return redirect(f"{request.path}?business_id={business.id}")

    return render(
        request,
        "rbac/role_form.html",
        {
            "mode": "create",
            "form": form,
            "groups": form.groups,
            "selected_business": selected_business,
        },
    )


@login_required
def role_edit_view(request, role_id):
    seed_permissions(actor=request.user)
    role = get_object_or_404(Role.objects.select_related("business"), pk=role_id)
    if not _ensure_manageable_business(request.user, role.business):
        return render(request, "employees/denied.html")

    allow_all_scope = getattr(request.user, "is_superuser", False) or user_has_permission(
        request.user,
        role.business,
        "reports.scope.all_stores",
    )
    form = RoleEditorForm(
        data=request.POST or None,
        businesses=Business.objects.filter(id=role.business_id),
        selected_business=role.business,
        role=role,
        allow_business_select=False,
        allow_all_stores_scope=allow_all_scope,
    )
    if request.method == "POST" and form.is_valid():
        update_role(
            role=role,
            name=form.cleaned_data["name"],
            description=form.cleaned_data.get("description", ""),
            ownership_mode=form.cleaned_data.get("ownership_mode") or OwnershipMode.OWNED_ONLY,
            can_assign_product_owner=form.cleaned_data.get("can_assign_product_owner", False),
            report_scope=form.cleaned_data.get("report_scope") or ReportScope.STORE_ONLY,
            actor=request.user,
        )
        permissions = Permission.objects.filter(code__in=form.cleaned_permission_codes())
        set_role_permissions(role=role, permissions=permissions, actor=request.user)
        messages.success(request, "Роль обновлена.")
        return redirect(f"/settings/roles/?business_id={role.business_id}")

    return render(
        request,
        "rbac/role_form.html",
        {
            "mode": "edit",
            "form": form,
            "groups": form.groups,
            "role": role,
            "selected_business": role.business,
        },
    )


@login_required
def role_duplicate_view(request, role_id):
    role = get_object_or_404(Role.objects.select_related("business"), pk=role_id)
    if not _ensure_manageable_business(request.user, role.business):
        return render(request, "employees/denied.html")
    if request.method != "POST":
        return redirect(f"/settings/roles/?business_id={role.business_id}")
    copy_role = duplicate_role(role=role, actor=request.user)
    messages.success(request, "Роль продублирована.")
    return redirect("rbac:role_edit", role_id=copy_role.id)


@login_required
def role_archive_view(request, role_id):
    role = get_object_or_404(Role.objects.select_related("business"), pk=role_id)
    if not _ensure_manageable_business(request.user, role.business):
        return render(request, "employees/denied.html")
    if request.method != "POST":
        return redirect(f"/settings/roles/?business_id={role.business_id}")
    try:
        archive_role(role=role, actor=request.user)
    except ValueError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Роль архивирована.")
    return redirect(f"/settings/roles/?business_id={role.business_id}")


@login_required
def user_roles_list(request):
    businesses = _assignable_businesses(request.user)
    if not businesses:
        return render(request, "employees/denied.html")

    selected_business = _resolve_selected_business(request, businesses)
    profiles = EmployeeProfile.objects.filter(business=selected_business).select_related(
        "user",
        "default_store",
        "business",
    )
    page_obj, page_size, page_sizes, query_params = paginate_queryset(request, profiles)
    page_numbers = build_page_window(page_obj)

    rows = []
    for profile in page_obj:
        roles = Role.objects.filter(
            user_roles__user=profile.user,
            user_roles__business=selected_business,
        ).order_by("-is_system", "name")
        rows.append(
            {
                "profile": profile,
                "roles": roles,
                "effective": _effective_preview(profile.user, selected_business),
            }
        )

    return render(
        request,
        "rbac/user_roles_list.html",
        {
            "businesses": businesses,
            "selected_business": selected_business,
            "rows": rows,
            "page_obj": page_obj,
            "page_size": page_size,
            "page_sizes": page_sizes,
            "page_numbers": page_numbers,
            "query_params": query_params,
        },
    )


@login_required
def user_roles_edit(request, profile_id):
    profile = get_object_or_404(EmployeeProfile.objects.select_related("user", "business"), pk=profile_id)
    if not _ensure_assignable_business(request.user, profile.business):
        return render(request, "employees/denied.html")

    current_roles = Role.objects.filter(
        user_roles__user=profile.user,
        user_roles__business=profile.business,
    )
    form = UserRolesForm(
        data=request.POST or None,
        business=profile.business,
        initial_roles=current_roles,
    )

    if request.method == "POST" and form.is_valid():
        set_user_roles(
            user=profile.user,
            business=profile.business,
            roles=form.cleaned_data["roles"],
            actor=request.user,
        )
        messages.success(request, "Роли пользователя обновлены.")
        return redirect("rbac:user_roles_edit", profile_id=profile.id)

    if form.is_bound and form.is_valid():
        preview_roles = list(form.cleaned_data["roles"])
        preview_role_ids = [role.id for role in preview_roles]
        preview_codes = sorted(
            Permission.objects.filter(
                role_permissions__role_id__in=preview_role_ids,
                is_active=True,
            )
            .values_list("code", flat=True)
            .distinct()
        )
        preview = {
            "permission_codes": preview_codes,
            "policy": _policy_from_roles(preview_roles, preview_codes),
            "capabilities": [
                capability["title"]
                for group in PERMISSION_GROUPS
                for capability in group["capabilities"]
                if set(capability.get("permission_codes", ())).intersection(preview_codes)
                or {
                    action["permission_code"]
                    for action in capability.get("actions", ())
                }.intersection(preview_codes)
            ],
        }
    else:
        preview = _effective_preview(profile.user, profile.business)

    return render(
        request,
        "rbac/user_roles_form.html",
        {
            "form": form,
            "profile": profile,
            "preview": preview,
        },
    )
