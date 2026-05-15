from django.urls import path

from . import views

app_name = "purchasing"

urlpatterns = [
    path("", views.store_select, name="store_select"),
    path("store/<int:store_id>/", views.shipment_list, name="list"),
    path("store/<int:store_id>/create/", views.shipment_create, name="create"),
    path("store/<int:store_id>/shipment/<int:shipment_id>/", views.shipment_detail, name="detail"),
    path(
        "store/<int:store_id>/shipment/<int:shipment_id>/lookup/",
        views.shipment_lookup,
        name="lookup",
    ),
    path("store/<int:store_id>/shipment/<int:shipment_id>/add-line/", views.add_line, name="add_line"),
    path(
        "store/<int:store_id>/shipment/<int:shipment_id>/line/<int:line_id>/update/",
        views.update_line,
        name="update_line",
    ),
    path(
        "store/<int:store_id>/shipment/<int:shipment_id>/line/<int:line_id>/delete/",
        views.delete_line,
        name="delete_line",
    ),
    path(
        "store/<int:store_id>/shipment/<int:shipment_id>/create-product/",
        views.shipment_create_product,
        name="create_product",
    ),
    path(
        "store/<int:store_id>/shipment/<int:shipment_id>/create-variant/",
        views.shipment_create_variant,
        name="create_variant",
    ),
    path("store/<int:store_id>/shipment/<int:shipment_id>/confirm/", views.confirm_view, name="confirm"),
]
