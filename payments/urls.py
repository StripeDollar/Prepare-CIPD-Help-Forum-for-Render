from django.urls import path

from . import views


app_name = "payments"

urlpatterns = [
    path("", views.payment_list, name="list"),
    path("reports/", views.report, name="report"),
    path("writer-payouts/", views.writer_payout_history, name="writer_payout_history"),
    path("writer-payouts/manage/", views.writer_payout_admin_list, name="writer_payout_admin_list"),
    path("writer-payouts/manage/<int:payout_id>/", views.writer_payout_manage, name="writer_payout_manage"),
    path("invoices/", views.invoice_list, name="invoice_list"),
    path("invoices/business-details/", views.invoice_business_profile, name="invoice_business_profile"),
    path("invoices/new/", views.invoice_create, name="invoice_create"),
    path("invoices/<int:invoice_id>/", views.invoice_detail, name="invoice_detail"),
    path("invoices/<int:invoice_id>/edit/", views.invoice_edit, name="invoice_edit"),
    path("invoices/<int:invoice_id>/pdf/", views.invoice_pdf, name="invoice_pdf"),
    path("invoices/<int:invoice_id>/email/", views.invoice_email, name="invoice_email"),
    path("checkout/<str:order_number>/", views.checkout, name="checkout"),
    path("paystack/callback/<int:payment_id>/", views.paystack_callback, name="paystack_callback"),
    path("<int:payment_id>/", views.payment_detail, name="detail"),
    path("<int:payment_id>/refund/", views.refund, name="refund"),
    path("<int:payment_id>/receipt/", views.receipt, name="receipt"),
    path("<int:payment_id>/invoice/", views.invoice, name="invoice"),
    path("webhooks/stripe/", views.stripe_webhook, name="stripe_webhook"),
    path("webhooks/paystack/", views.paystack_webhook, name="paystack_webhook"),
]
