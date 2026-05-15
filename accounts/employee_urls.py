from django.urls import path

from . import employee_views

app_name = "employees"

urlpatterns = [
    path("", employee_views.employee_list, name="list"),
    path("create/", employee_views.employee_create, name="create"),
    path("<int:profile_id>/edit/", employee_views.employee_edit, name="edit"),
]
