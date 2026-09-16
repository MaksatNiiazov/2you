from django.shortcuts import redirect
from django.urls import reverse

from core.utils import get_accessible_stores


class ActiveStoreMiddleware:
    session_key = "active_store_id"

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.active_store = None
        user = request.user
        if not getattr(user, "is_authenticated", False):
            return self.get_response(request)

        path = request.path
        if path.startswith("/admin/") or path.startswith("/static/") or path.startswith("/media/"):
            return self.get_response(request)

        select_url = reverse("core:store_select")
        if path in (select_url, reverse("login"), reverse("logout"), "/health/"):
            return self.get_response(request)

        active_store = None
        store_id = request.session.get(self.session_key)
        if store_id:
            try:
                store_id = int(store_id)
            except (TypeError, ValueError, OverflowError):
                store_id = None
            active_store = get_accessible_stores(user).filter(id=store_id).first()
            if active_store is None:
                request.session.pop(self.session_key, None)

        if active_store is None:
            stores = get_accessible_stores(user)
            store_count = stores.count()
            if store_count == 1:
                active_store = stores.first()
                request.session[self.session_key] = active_store.id
            elif store_count == 0:
                return self.get_response(request)
            else:
                return redirect(select_url)

        request.active_store = active_store
        return self.get_response(request)
