from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, redirect, render

from accounts.services import require_permission, user_has_permission
from core.models import Business, Store
from core.services import create_store, update_store
from core.utils import build_page_window, get_user_businesses, paginate_queryset


class StoreCreateForm(forms.Form):
    business = forms.ModelChoiceField(queryset=Business.objects.none())
    name = forms.CharField(max_length=255)
    address = forms.CharField(required=False)
    timezone = forms.CharField(required=False)
    is_active = forms.BooleanField(required=False, initial=True)

    def __init__(self, *args, **kwargs):
        businesses = kwargs.pop("businesses")
        super().__init__(*args, **kwargs)
        self.fields["business"].queryset = businesses


class StoreUpdateForm(forms.Form):
    name = forms.CharField(max_length=255)
    address = forms.CharField(required=False)
    timezone = forms.CharField(required=False)
    is_active = forms.BooleanField(required=False)


def _manageable_businesses(user):
    businesses = get_user_businesses(user)
    if getattr(user, "is_superuser", False):
        return list(businesses)
    return [b for b in businesses if user_has_permission(user, b, "stores.manage")]


@login_required
def store_list(request):
    businesses = _manageable_businesses(request.user)
    if not businesses and not getattr(request.user, "is_superuser", False):
        return render(request, "stores/denied.html")

    business_id = request.GET.get("business_id")
    selected_business = None
    stores = Store.objects.filter(business__in=businesses).select_related("business", "warehouse")
    if business_id:
        selected_business = get_object_or_404(Business, pk=business_id)
        if selected_business not in businesses:
            return render(request, "stores/denied.html")
        stores = stores.filter(business=selected_business)

    page_obj, page_size, page_sizes, query_params = paginate_queryset(request, stores)
    page_numbers = build_page_window(page_obj)

    return render(
        request,
        "stores/list.html",
        {
            "businesses": businesses,
            "selected_business": selected_business,
            "stores": page_obj,
            "page_obj": page_obj,
            "page_size": page_size,
            "page_sizes": page_sizes,
            "page_numbers": page_numbers,
            "query_params": query_params,
        },
    )


@login_required
def store_create(request):
    businesses = _manageable_businesses(request.user)
    if not businesses and not getattr(request.user, "is_superuser", False):
        return render(request, "stores/denied.html")

    form = StoreCreateForm(data=request.POST or None, businesses=Business.objects.filter(id__in=[b.id for b in businesses]))
    if request.method == "POST" and form.is_valid():
        business = form.cleaned_data["business"]
        require_permission(request.user, business, "stores.manage")
        store, _warehouse = create_store(
            business=business,
            name=form.cleaned_data["name"],
            address=form.cleaned_data.get("address", ""),
            timezone=form.cleaned_data.get("timezone", ""),
            actor=request.user,
        )
        if not form.cleaned_data.get("is_active", True):
            update_store(store=store, is_active=False, actor=request.user)
        messages.success(request, "Store created")
        return redirect("stores:list")

    return render(request, "stores/form.html", {"form": form, "mode": "create"})


@login_required
def store_edit(request, store_id):
    store = get_object_or_404(Store, pk=store_id)
    require_permission(request.user, store.business, "stores.manage")

    form = StoreUpdateForm(data=request.POST or None, initial={
        "name": store.name,
        "address": store.address,
        "timezone": store.timezone,
        "is_active": store.is_active,
    })

    if request.method == "POST" and form.is_valid():
        update_store(
            store=store,
            name=form.cleaned_data.get("name"),
            address=form.cleaned_data.get("address"),
            timezone=form.cleaned_data.get("timezone"),
            is_active=form.cleaned_data.get("is_active"),
            actor=request.user,
        )
        messages.success(request, "Store updated")
        return redirect("stores:list")

    return render(
        request,
        "stores/form.html",
        {
            "form": form,
            "mode": "edit",
            "store": store,
            "warehouse": getattr(store, "warehouse", None),
        },
    )
