from django.contrib import admin
from django.urls import include, path
from accounts import auth_views
from django.conf import settings
from django.conf.urls.static import static

urlpatterns = [
    path("", include(("core.urls", "core"), namespace="core")),
    path("settings/", include(("accounts.rbac_urls", "rbac"), namespace="rbac")),
    path("login/", auth_views.login_view, name="login"),
    path("logout/", auth_views.logout_view, name="logout"),
    path("admin/", admin.site.urls),
    path("pos/", include(("pos.urls", "pos"), namespace="pos")),
    path("inventory/", include(("inventory.urls", "inventory"), namespace="inventory")),
    path("purchasing/", include(("purchasing.urls", "purchasing"), namespace="purchasing")),
    path("reports/", include(("reports.urls", "reports"), namespace="reports")),
    path("catalog/", include(("catalog.urls", "catalog"), namespace="catalog")),
    path("warehouse/", include(("warehouse.urls", "warehouse"), namespace="warehouse")),
    path("stores/", include(("core.store_urls", "stores"), namespace="stores")),
    path("employees/", include(("accounts.employee_urls", "employees"), namespace="employees")),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
