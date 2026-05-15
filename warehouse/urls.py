from django.urls import path

from . import views

app_name = "warehouse"

urlpatterns = [
    path("", views.store_select, name="store_select"),
    path("store/<int:store_id>/", views.warehouse_home, name="home"),
    path("store/<int:store_id>/stock/", views.stock_overview, name="stock"),
    path("store/<int:store_id>/movements/", views.stock_movements, name="movements"),
    path("store/<int:store_id>/writeoffs/", views.writeoffs, name="writeoffs"),
    path("store/<int:store_id>/transfers/", views.transfers, name="transfers"),
    path("store/<int:store_id>/lookup/", views.variant_lookup, name="lookup"),
]
