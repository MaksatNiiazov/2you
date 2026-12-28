from django.urls import path

from . import views

app_name = "pos"

urlpatterns = [
    path("", views.store_select, name="store_select"),
    path("history/", views.history_store_select, name="history_store_select"),
    path("history/<int:store_id>/", views.history, name="history"),
    path("history/<int:store_id>/auto-reset/", views.change_cash_reset, name="cash_reset"),
    path("store/<int:store_id>/", views.pos_home, name="home"),
    path("store/<int:store_id>/current-cash/", views.current_cash, name="current_cash"),
    path("store/<int:store_id>/lookup/", views.variant_lookup, name="lookup"),
    path("store/<int:store_id>/add/", views.add_to_cart, name="add"),
    path("store/<int:store_id>/clear/", views.clear_cart, name="clear"),
    path("store/<int:store_id>/cart/update/", views.update_cart, name="cart_update"),
    path("store/<int:store_id>/checkout/", views.checkout, name="checkout"),
    path("store/<int:store_id>/cashdesk/open/", views.open_cashdesk_view, name="open_cashdesk"),
    path("store/<int:store_id>/cashdesk/close/", views.close_cashdesk_view, name="close_cashdesk"),
    path("store/<int:store_id>/receipt/lookup/", views.receipt_lookup, name="receipt_lookup"),
    path("store/<int:store_id>/receipt/<int:receipt_id>/", views.receipt_detail, name="receipt"),
    path("store/<int:store_id>/receipt/<int:receipt_id>/refund/", views.refund_receipt, name="refund"),
    path("store/<int:store_id>/receipt/<int:receipt_id>/cancel/", views.cancel_receipt_view, name="cancel"),
]
