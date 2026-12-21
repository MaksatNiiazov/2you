from django.urls import path

from . import views

app_name = "catalog"

urlpatterns = [
    path("price-check/", views.price_check, name="price_check"),
    path("", views.catalog_home, name="home"),
    path("list/", views.catalog_list, name="list"),
    path("products/new/", views.product_create, name="product_create"),
    path("store/<int:store_id>/products/<int:product_id>/", views.product_detail, name="product_detail"),
    path("store/<int:store_id>/products/<int:product_id>/delete/", views.product_delete, name="product_delete"),
    path("store/<int:store_id>/products/<int:product_id>/edit/", views.product_edit, name="product_edit"),
    path("price-tags/", views.price_tags_select, name="price_tags_select"),
    path("price-tags/<int:store_id>/", views.price_tags, name="price_tags"),
    path("price-tags/<int:store_id>/print/", views.price_tags_print, name="price_tags_print"),
    path("price-tags/<int:store_id>/bulk/", views.price_tags_bulk_set, name="price_tags_bulk"),
    path("price-tags/<int:store_id>/print/log/", views.price_tags_print_log, name="price_tags_print_log"),
    path("price-tags/<int:store_id>/lookup/", views.price_tags_lookup, name="price_tags_lookup"),
    path("price-tags/<int:store_id>/preview-data/", views.price_tags_preview_data, name="price_tags_preview_data"),
]
