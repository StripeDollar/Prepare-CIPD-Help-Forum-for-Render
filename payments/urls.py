from django.urls import path

from . import views


app_name = "payments"

urlpatterns = [
    path("", views.payment_list, name="list"),
    path("reports/", views.report, name="report"),
    path("writer-payouts/", views.writer_payout_history, name="writer_payout_history"),
    path("writer-payouts/manage/", views.writer_payout_admin_list, name="writer_payout_admin_list"),
    path("writer-payouts/manage/<int:payout_id>/", views.writer_payout_manage, name="writer_payout_manage"),
    path("checkout/<str:order_number>/", views.checkout, name="checkout"),
    path("paystack/callback/<int:payment_id>/", views.paystack_callback, name="paystack_callback"),
    path("<int:payment_id>/", views.payment_detail, name="detail"),
    path("<int:payment_id>/refund/", views.refund, name="refund"),
    path("<int:payment_id>/receipt/", views.receipt, name="receipt"),
    path("<int:payment_id>/invoice/", views.invoice, name="invoice"),
    path("webhooks/stripe/", views.stripe_webhook, name="stripe_webhook"),
    path("webhooks/paystack/", views.paystack_webhook, name="paystack_webhook"),
]
