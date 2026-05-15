from django.urls import path

from . import rbac_views

app_name = "rbac"

urlpatterns = [
    path("roles/", rbac_views.role_list, name="role_list"),
    path("roles/create/", rbac_views.role_create_view, name="role_create"),
    path("roles/<int:role_id>/edit/", rbac_views.role_edit_view, name="role_edit"),
    path("roles/<int:role_id>/duplicate/", rbac_views.role_duplicate_view, name="role_duplicate"),
    path("roles/<int:role_id>/archive/", rbac_views.role_archive_view, name="role_archive"),
    path("users/roles/", rbac_views.user_roles_list, name="user_roles_list"),
    path("users/roles/<int:profile_id>/", rbac_views.user_roles_edit, name="user_roles_edit"),
]
