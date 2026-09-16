from django.urls import path

from . import views

app_name = "core"

urlpatterns = [
    path("health/", views.health, name="health"),
    path("", views.home, name="home"),
    path("select-store/", views.store_select, name="store_select"),
    path("settings/", views.administration, name="administration"),
]
