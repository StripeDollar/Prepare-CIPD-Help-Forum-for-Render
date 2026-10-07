from django.urls import path

from . import views


app_name = "communications"

urlpatterns = [
    path("", views.conversation_list, name="list"),
    path("notifications/", views.notification_list, name="notifications"),
    path("new/", views.conversation_start, name="start"),
    path("quote/", views.quote_request, name="quote_request"),
    path("quote/manage/", views.quote_request_list, name="quote_request_list"),
    path("quote/manage/<int:quote_id>/", views.quote_request_manage, name="quote_request_manage"),
    path("contact/manage/", views.contact_request_list, name="contact_request_list"),
    path("contact/manage/<int:contact_id>/", views.contact_request_manage, name="contact_request_manage"),
    path("complaints/", views.complaint_list, name="complaint_list"),
    path("complaints/new/", views.complaint_create, name="complaint_create"),
    path("complaints/order/<str:order_number>/", views.complaint_create, name="complaint_create_for_order"),
    path("complaints/manage/", views.complaint_admin_list, name="complaint_admin_list"),
    path("complaints/manage/<int:complaint_id>/", views.complaint_manage, name="complaint_manage"),
    path("<int:conversation_id>/", views.conversation_detail, name="detail"),
    path("<int:conversation_id>/poll/", views.conversation_poll, name="poll"),
    path("<int:conversation_id>/typing/", views.set_typing, name="set_typing"),
    path("attachment/<int:message_id>/", views.message_attachment, name="attachment"),
]
