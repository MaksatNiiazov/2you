from django.conf import settings
from django.contrib.auth import login, logout
from django.contrib.auth.forms import AuthenticationForm
from django.shortcuts import redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from accounts.services import authenticate_cashier_for_store, get_cashiers_for_store
from core.models import Store
from pos.services import close_open_cash_desks_on_logout


def login_view(request):
    if getattr(request.user, "is_authenticated", False):
        return redirect(settings.LOGIN_REDIRECT_URL)

    next_url = (
        request.POST.get("next")
        or request.GET.get("next")
        or settings.LOGIN_REDIRECT_URL
    )

    pin_login = request.method == "POST" and request.POST.get("login_method") == "pin"
    form = AuthenticationForm(request, data=request.POST if request.method == "POST" and not pin_login else None)

    login_store_options = []
    stores = Store.objects.filter(
        is_active=True,
        business__is_active=True,
    ).select_related("business").order_by("name", "id")
    for store in stores:
        cashiers = get_cashiers_for_store(store)
        if cashiers:
            login_store_options.append({"store": store, "cashiers": cashiers})

    selected_store_id = request.POST.get("store_id") or request.GET.get("store_id") or ""
    if not selected_store_id and len(login_store_options) == 1:
        selected_store_id = str(login_store_options[0]["store"].pk)
    selected_option = next(
        (
            option for option in login_store_options
            if str(option["store"].pk) == str(selected_store_id)
        ),
        None,
    )
    selected_store = selected_option["store"] if selected_option else None
    cashiers = selected_option["cashiers"] if selected_option else []
    selected_profile_id = request.POST.get("profile_id", "")
    pin_error = ""

    if pin_login:
        if selected_store and selected_profile_id:
            user = authenticate_cashier_for_store(
                profile_id=selected_profile_id,
                store=selected_store,
                pin=request.POST.get("cashier_pin", ""),
            )
            if user is not None:
                if not url_has_allowed_host_and_scheme(
                    next_url,
                    allowed_hosts={request.get_host()},
                    require_https=request.is_secure(),
                ):
                    next_url = settings.LOGIN_REDIRECT_URL
                login(request, user, backend="django.contrib.auth.backends.ModelBackend")
                request.session["active_store_id"] = selected_store.pk
                request.session["pin_authenticated_user_id"] = user.pk
                return redirect(next_url)
            pin_error = "Не удалось войти. Проверьте имя и PIN или обратитесь к администратору."

    if request.method == "POST" and not pin_login and form.is_valid():
        user = form.get_user()
        request.session.pop("pin_authenticated_user_id", None)
        login(request, user)
        if not url_has_allowed_host_and_scheme(
            next_url,
            allowed_hosts={request.get_host()},
            require_https=request.is_secure(),
        ):
            next_url = settings.LOGIN_REDIRECT_URL
        return redirect(next_url)

    return render(
        request,
        "accounts/login.html",
        {
            "form": form,
            "next": next_url,
            "login_store_options": login_store_options,
            "selected_store": selected_store,
            "selected_store_id": selected_store_id if selected_store else "",
            "cashiers": cashiers,
            "selected_profile_id": selected_profile_id,
            "pin_error": pin_error,
        },
    )


@require_POST
def logout_view(request):
    if getattr(request.user, "is_authenticated", False):
        close_open_cash_desks_on_logout(actor=request.user)
    logout(request)
    return redirect("login")
