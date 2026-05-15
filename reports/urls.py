from django.urls import path

from . import views

app_name = "reports"

urlpatterns = [
    path("", views.report_home, name="home"),
    path("daily-cash/", views.daily_cash_report, name="daily_cash"),
    path("monthly-sales/", views.monthly_sales_report, name="monthly_sales"),
    path("weekday-sales/", views.weekday_sales_report, name="weekday_sales"),
    path("daily-dynamics/", views.daily_sales_dynamics_report, name="daily_dynamics"),
    path("profit/", views.profit_report, name="profit"),
    path("inventory/", views.inventory_report, name="inventory"),
    path("payments/", views.payment_report, name="payment"),
]
