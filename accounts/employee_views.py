from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render

from accounts.models import EmployeeProfile, Role
from accounts.services import (
    can_assign_roles,
    create_employee_profile,
    create_user_account,
    clear_employee_cashier_pin,
    require_permission,
    set_employee_cashier_pin,
    set_employee_stores,
    set_user_password,
    set_user_roles,
    update_employee_profile,
    update_user_account,
    validate_cashier_pin,
    user_has_permission,
)
from core.models import Business, Store
from core.utils import build_page_window, get_user_businesses, paginate_queryset


class EmployeeCreateForm(forms.Form):
    business = forms.ModelChoiceField(queryset=Business.objects.none())
    username = forms.CharField(max_length=150)
    email = forms.EmailField(required=False)
    first_name = forms.CharField(max_length=150, required=False)
    last_name = forms.CharField(max_length=150, required=False)
    password = forms.CharField(widget=forms.PasswordInput)
    password_confirm = forms.CharField(widget=forms.PasswordInput)
    cashier_pin = forms.CharField(
        required=False,
        label="PIN кассира",
        widget=forms.PasswordInput(attrs={"inputmode": "numeric", "autocomplete": "new-password", "maxlength": "8"}),
        help_text="От 4 до 8 цифр. Без PIN сотрудник не появится в списке открытия смены.",
    )
    is_active = forms.BooleanField(required=False, initial=True)
    default_store = forms.ModelChoiceField(queryset=Store.objects.none(), required=False)
    roles = forms.ModelMultipleChoiceField(queryset=Role.objects.none(), required=False)
    stores = forms.ModelMultipleChoiceField(queryset=Store.objects.none(), required=False)
    telegram_chat_id = forms.CharField(max_length=100, required=False)

    def __init__(self, *args, **kwargs):
        businesses = kwargs.pop("businesses")
        business = kwargs.pop("business", None)
        allow_role_assignment = kwargs.pop("allow_role_assignment", True)
        super().__init__(*args, **kwargs)
        self.fields["business"].queryset = businesses
        if business:
            self.fields["default_store"].queryset = Store.objects.filter(business=business, is_active=True)
            self.fields["stores"].queryset = Store.objects.filter(business=business, is_active=True)
            if "roles" in self.fields:
                self.fields["roles"].queryset = Role.objects.filter(
                    business=business,
                    is_active=True,
                    is_archived=False,
                )
        if not allow_role_assignment:
            self.fields.pop("roles", None)

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("password") != cleaned.get("password_confirm"):
            self.add_error("password_confirm", "Passwords do not match")
        _validate_cashier_pin_field(self, cleaned)
        if cleaned.get("username") and get_user_model().objects.filter(username=cleaned["username"]).exists():
            self.add_error("username", "Username already exists")
        _validate_employee_form(self, cleaned)
        return cleaned


class EmployeeUpdateForm(forms.Form):
    email = forms.EmailField(required=False)
    first_name = forms.CharField(max_length=150, required=False)
    last_name = forms.CharField(max_length=150, required=False)
    password = forms.CharField(widget=forms.PasswordInput, required=False)
    password_confirm = forms.CharField(widget=forms.PasswordInput, required=False)
    cashier_pin = forms.CharField(
        required=False,
        label="Новый PIN кассира",
        widget=forms.PasswordInput(attrs={"inputmode": "numeric", "autocomplete": "new-password", "maxlength": "8"}),
        help_text="Оставьте пустым, чтобы не менять PIN. От 4 до 8 цифр.",
    )
    remove_cashier_pin = forms.BooleanField(required=False, label="Удалить PIN кассира")
    is_active = forms.BooleanField(required=False)
    default_store = forms.ModelChoiceField(queryset=Store.objects.none(), required=False)
    roles = forms.ModelMultipleChoiceField(queryset=Role.objects.none(), required=False)
    stores = forms.ModelMultipleChoiceField(queryset=Store.objects.none(), required=False)
    telegram_chat_id = forms.CharField(max_length=100, required=False)

    def __init__(self, *args, **kwargs):
        business = kwargs.pop("business")
        self.user = kwargs.pop("user", None)
        allow_role_assignment = kwargs.pop("allow_role_assignment", True)
        super().__init__(*args, **kwargs)
        self.fields["default_store"].queryset = Store.objects.filter(business=business, is_active=True)
        self.fields["stores"].queryset = Store.objects.filter(business=business, is_active=True)
        if "roles" in self.fields:
            self.fields["roles"].queryset = Role.objects.filter(
                business=business,
                is_active=True,
                is_archived=False,
            )
        if not allow_role_assignment:
            self.fields.pop("roles", None)

    def clean(self):
        cleaned = super().clean()
        password = cleaned.get("password")
        confirm = cleaned.get("password_confirm")
        if password or confirm:
            if password != confirm:
                self.add_error("password_confirm", "Passwords do not match")
        _validate_cashier_pin_field(self, cleaned)
        _validate_employee_form(self, cleaned)
        return cleaned


def _validate_employee_form(form, cleaned):
    stores = cleaned.get("stores")
    default_store = cleaned.get("default_store")
    if default_store and stores and default_store not in stores:
        form.add_error("default_store", "Default store must be assigned to the employee.")
    if cleaned.get("password"):
        current_user = getattr(form, "user", None)
        candidate = get_user_model()(
            username=cleaned.get("username", getattr(current_user, "username", "")),
            email=cleaned.get("email", ""),
            first_name=cleaned.get("first_name", ""),
            last_name=cleaned.get("last_name", ""),
        )
        try:
            validate_password(cleaned["password"], candidate)
        except ValidationError as exc:
            form.add_error("password", exc)


def _validate_cashier_pin_field(form, cleaned):
    pin = cleaned.get("cashier_pin")
    if pin:
        try:
            validate_cashier_pin(pin)
        except ValueError as exc:
            form.add_error("cashier_pin", str(exc))
    if cleaned.get("remove_cashier_pin") and pin:
        form.add_error("cashier_pin", "Укажите новый PIN или выберите удаление, но не оба действия.")


def _manageable_businesses(user):
    businesses = get_user_businesses(user)
    if getattr(user, "is_superuser", False):
        return list(businesses)
    return [b for b in businesses if user_has_permission(user, b, "employees.manage")]


@login_required
def employee_list(request):
    businesses = _manageable_businesses(request.user)
    if not businesses and not getattr(request.user, "is_superuser", False):
        return render(request, "employees/denied.html")

    business_id = request.GET.get("business_id")
    selected_business = None
    profiles = EmployeeProfile.objects.filter(business__in=businesses).select_related("user", "business", "default_store").prefetch_related("stores", "user__user_roles__role")
    if business_id:
        selected_business = get_object_or_404(Business, pk=business_id)
        if selected_business not in businesses:
            return render(request, "employees/denied.html")
        profiles = profiles.filter(business=selected_business)

    page_obj, page_size, page_sizes, query_params = paginate_queryset(request, profiles)
    page_numbers = build_page_window(page_obj)
    for profile in page_obj:
        profile.role_names = [
            user_role.role.name
            for user_role in profile.user.user_roles.all()
            if user_role.business_id == profile.business_id
        ]
        profile.store_names = [store.name for store in profile.stores.all()]

    return render(
        request,
        "employees/list.html",
        {
            "businesses": businesses,
            "selected_business": selected_business,
            "profiles": page_obj,
            "page_obj": page_obj,
            "page_size": page_size,
            "page_sizes": page_sizes,
            "page_numbers": page_numbers,
            "query_params": query_params,
        },
    )


@login_required
@transaction.atomic
def employee_create(request):
    businesses = _manageable_businesses(request.user)
    if not businesses and not getattr(request.user, "is_superuser", False):
        return render(request, "employees/denied.html")

    business = None
    if request.method == "POST":
        business_id = request.POST.get("business")
        business = next((b for b in businesses if str(b.pk) == business_id), None)
    else:
        business_id = request.GET.get("business_id")
        business = next((b for b in businesses if str(b.pk) == business_id), None) if business_id else (businesses[0] if businesses else None)

    form = EmployeeCreateForm(
        data=request.POST or None,
        businesses=Business.objects.filter(id__in=[b.id for b in businesses]),
        business=business,
        allow_role_assignment=(
            getattr(request.user, "is_superuser", False)
            or (business and can_assign_roles(request.user, business))
        ),
    )

    if request.method == "POST" and form.is_valid():
        business = form.cleaned_data["business"]
        require_permission(request.user, business, "employees.manage")
        user = create_user_account(
            username=form.cleaned_data["username"],
            email=form.cleaned_data.get("email", ""),
            password=form.cleaned_data["password"],
            first_name=form.cleaned_data.get("first_name", ""),
            last_name=form.cleaned_data.get("last_name", ""),
            is_active=form.cleaned_data.get("is_active", True),
            actor=request.user,
        )
        profile = create_employee_profile(
            user=user,
            business=business,
            default_store=form.cleaned_data.get("default_store"),
            telegram_chat_id=form.cleaned_data.get("telegram_chat_id", ""),
            is_active=form.cleaned_data.get("is_active", True),
            actor=request.user,
        )
        if form.cleaned_data.get("cashier_pin"):
            set_employee_cashier_pin(
                profile=profile,
                pin=form.cleaned_data["cashier_pin"],
                actor=request.user,
            )
        if getattr(request.user, "is_superuser", False) or can_assign_roles(request.user, business):
            set_user_roles(user=user, business=business, roles=form.cleaned_data.get("roles", []), actor=request.user)
        set_employee_stores(profile=profile, stores=form.cleaned_data.get("stores", []), actor=request.user)
        messages.success(request, "Employee created")
        return redirect("employees:list")

    return render(request, "employees/form.html", {"form": form, "mode": "create"})


@login_required
@transaction.atomic
def employee_edit(request, profile_id):
    profile = get_object_or_404(EmployeeProfile, pk=profile_id)
    require_permission(request.user, profile.business, "employees.manage")

    initial = {
        "email": profile.user.email,
        "first_name": profile.user.first_name,
        "last_name": profile.user.last_name,
        "is_active": profile.is_active,
        "default_store": profile.default_store_id,
        "roles": Role.objects.filter(user_roles__user=profile.user, user_roles__business=profile.business),
        "stores": profile.stores.all(),
        "telegram_chat_id": profile.telegram_chat_id,
    }

    can_set_roles = getattr(request.user, "is_superuser", False) or can_assign_roles(request.user, profile.business)
    if not can_set_roles:
        initial.pop("roles", None)
    form = EmployeeUpdateForm(
        data=request.POST or None,
        initial=initial,
        business=profile.business,
        user=profile.user,
        allow_role_assignment=can_set_roles,
    )
    form.fields["cashier_pin"].help_text = (
        "PIN уже настроен. Оставьте поле пустым, чтобы его сохранить; введите новый для смены."
        if profile.cashier_pin_hash
        else "PIN не настроен. Введите от 4 до 8 цифр, чтобы сотрудник появился в списке открытия смены."
    )

    if request.method == "POST" and form.is_valid():
        update_user_account(
            user=profile.user,
            email=form.cleaned_data.get("email"),
            first_name=form.cleaned_data.get("first_name"),
            last_name=form.cleaned_data.get("last_name"),
            is_active=form.cleaned_data.get("is_active"),
            actor=request.user,
        )
        if form.cleaned_data.get("password"):
            set_user_password(user=profile.user, password=form.cleaned_data["password"], actor=request.user)
        update_employee_profile(
            profile=profile,
            default_store=form.cleaned_data.get("default_store"),
            stores=form.cleaned_data.get("stores", []),
            telegram_chat_id=form.cleaned_data.get("telegram_chat_id"),
            is_active=form.cleaned_data.get("is_active"),
            actor=request.user,
        )
        if form.cleaned_data.get("cashier_pin"):
            set_employee_cashier_pin(
                profile=profile,
                pin=form.cleaned_data["cashier_pin"],
                actor=request.user,
            )
        elif form.cleaned_data.get("remove_cashier_pin"):
            clear_employee_cashier_pin(profile=profile, actor=request.user)
        if can_set_roles:
            set_user_roles(
                user=profile.user,
                business=profile.business,
                roles=form.cleaned_data.get("roles", []),
                actor=request.user,
            )
        messages.success(request, "Employee updated")
        return redirect("employees:list")

    return render(
        request,
        "employees/form.html",
        {
            "form": form,
            "mode": "edit",
            "profile": profile,
        },
    )
