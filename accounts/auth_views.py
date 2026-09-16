from django.conf import settings
from django.contrib.auth import login, logout
from django.contrib.auth.forms import AuthenticationForm
from django.shortcuts import redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from pos.services import close_open_cash_desks_on_logout


def login_view(request):
    if getattr(request.user, "is_authenticated", False):
        return redirect(settings.LOGIN_REDIRECT_URL)

    next_url = (
        request.POST.get("next")
        or request.GET.get("next")
        or settings.LOGIN_REDIRECT_URL
    )

    form = AuthenticationForm(request, data=request.POST or None)

    if request.method == "POST" and form.is_valid():
        user = form.get_user()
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
        },
    )


@require_POST
def logout_view(request):
    if getattr(request.user, "is_authenticated", False):
        close_open_cash_desks_on_logout(actor=request.user)
    logout(request)
    return redirect("login")
