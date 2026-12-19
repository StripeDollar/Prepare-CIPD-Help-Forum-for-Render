from django.urls import path

from . import views


app_name = "orders"

urlpatterns = [
    path("", views.order_list, name="list"),
    path("new/", views.order_create, name="create"),
    path("admin/new/", views.admin_order_create, name="admin_create"),
    path("settings/pricing/", views.pricing_settings, name="pricing_settings"),
    path("quote/", views.quote_calculator, name="quote"),
    path("bids/", views.bid_admin_list, name="bids"),
    path("bids/<int:bid_id>/decline/", views.bid_decline, name="bid_decline"),
    path("my-bids/", views.my_bids, name="my_bids"),
    path("my-bids/<int:bid_id>/withdraw/", views.bid_withdraw, name="bid_withdraw"),
    path("time-requests/", views.time_request_list, name="time_requests"),
    path("time-requests/<int:request_id>/decide/", views.time_request_decide, name="time_request_decide"),
    path("time-requests/<int:request_id>/answer/", views.time_request_answer, name="time_request_answer"),
    path("<str:order_number>/", views.order_detail, name="detail"),
    path("<str:order_number>/more-time/", views.request_extension, name="request_extension"),
    path("<str:order_number>/edit/", views.admin_order_edit, name="edit"),
    path("<str:order_number>/confirm-external-payment/", views.confirm_external_payment, name="confirm_external_payment"),
    path("<str:order_number>/client-edit/", views.client_order_edit, name="client_edit"),
    path("<str:order_number>/assign/", views.assign_order, name="assign"),
    path("<str:order_number>/bid/", views.submit_order_bid, name="submit_bid"),
    path("<str:order_number>/take/", views.take_order, name="take"),
    path("<str:order_number>/accept/", views.accept_assignment, name="accept_assignment"),
    path("<str:order_number>/decline/", views.decline_order, name="decline"),
    path("<str:order_number>/revision/take/", views.take_revision, name="take_revision"),
    path("<str:order_number>/status/", views.update_order_status, name="update_status"),
    path("<str:order_number>/approve-submission/", views.approve_submission, name="approve_submission"),
    path("<str:order_number>/process-revision/", views.process_revision, name="process_revision"),
    path("<str:order_number>/cancel/", views.cancel_order, name="cancel"),
    path("<str:order_number>/client-cancel/", views.client_cancel_order, name="client_cancel"),
    path("<str:order_number>/admin-delete/", views.admin_delete_order, name="admin_delete"),
    path("<str:order_number>/submit/", views.upload_submission, name="upload_submission"),
    path("<str:order_number>/attachments/new/", views.upload_client_attachment, name="upload_client_attachment"),
    path("<str:order_number>/attachments/<int:attachment_id>/preview/", views.preview_attachment, name="preview_attachment"),
    path("<str:order_number>/attachments/<int:attachment_id>/download/", views.download_attachment, name="download_attachment"),
    path("<str:order_number>/revision/", views.request_revision, name="revision"),
    path("<str:order_number>/revision/", views.request_revision, name="request_revision"),
    path("<str:order_number>/delete/", views.delete_draft_order, name="delete_draft"),
]
