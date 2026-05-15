from django.urls import path

from . import store_views

app_name = "stores"

urlpatterns = [
    path("", store_views.store_list, name="list"),
    path("create/", store_views.store_create, name="create"),
    path("<int:store_id>/edit/", store_views.store_edit, name="edit"),
]
