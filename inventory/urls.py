from django.urls import path

from . import views

app_name = "inventory"

urlpatterns = [
    path("", views.store_select, name="store_select"),
    path("store/<int:store_id>/", views.session_list, name="list"),
    path("store/<int:store_id>/start/", views.start_session_view, name="start"),
    path("store/<int:store_id>/session/<int:session_id>/", views.session_detail, name="detail"),
    path(
        "store/<int:store_id>/session/<int:session_id>/lookup/",
        views.session_lookup,
        name="lookup",
    ),
    path("store/<int:store_id>/session/<int:session_id>/scan/", views.scan_view, name="scan"),
    path("store/<int:store_id>/session/<int:session_id>/submit/", views.submit_view, name="submit"),
    path("store/<int:store_id>/session/<int:session_id>/accept/", views.accept_view, name="accept"),
    path("store/<int:store_id>/session/<int:session_id>/reject/", views.reject_view, name="reject"),
]
