from django.urls import path

from . import views


app_name = "accounts"

urlpatterns = [
    path("login/", views.login_view, name="login"),
    path("login/two-factor/", views.writer_two_factor_verify, name="writer_two_factor_verify"),
    path("login/two-factor/resend/", views.resend_writer_two_factor_code, name="resend_writer_two_factor_code"),
    path("admin/login/", views.admin_login_view, name="admin_login"),
    path("register/", views.register_client, name="register_client"),
    path("register/writer/", views.register_writer, name="register_writer"),
    path("verify/<uidb64>/<token>/", views.verify_email, name="verify_email"),
    path("verify/pending/", views.verification_pending, name="verification_pending"),
    path("verify/resend/", views.resend_verification, name="resend_verification"),
    path("profile/", views.profile, name="profile"),
    path("settings/email/", views.request_email_change, name="request_email_change"),
    path("settings/email/confirm/", views.confirm_email_change, name="confirm_email_change"),
    path("settings/email/resend/", views.resend_email_change_code, name="resend_email_change_code"),
    path("settings/phone/", views.request_phone_change, name="request_phone_change"),
    path("settings/phone/confirm/", views.confirm_phone_change, name="confirm_phone_change"),
    path("settings/phone/resend/", views.resend_phone_change_code, name="resend_phone_change_code"),
    path("settings/password/", views.change_password, name="change_password"),
    path("settings/security/", views.writer_security, name="writer_security"),
    path("close-account/", views.close_account, name="close_account"),
    path("manage/users/", views.user_management, name="user_management"),
    path("manage/clients/", views.client_list, name="client_list"),
    path("manage/writers/", views.writer_list, name="writer_list"),
    path("manage/writers/new/", views.writer_create, name="writer_create"),
    path("manage/activity/", views.activity, name="activity"),
    path("manage/users/<int:user_id>/", views.user_detail, name="user_detail"),
    path("manage/users/<int:user_id>/edit/", views.user_edit, name="user_edit"),
    path("manage/writers/<int:user_id>/delete/", views.writer_delete, name="writer_delete"),
    path("manage/users/<int:user_id>/approve-writer/", views.approve_writer, name="approve_writer"),
    path("manage/users/<int:user_id>/status/<str:status>/", views.set_account_status, name="set_account_status"),
    path("manage/users/<int:user_id>/password-reset/", views.send_password_reset, name="send_password_reset"),
    path("logout/", views.logout_view, name="logout"),
    path("password-reset/", views.AccountPasswordResetView.as_view(), name="password_reset"),
    path("password-reset/done/", views.AccountPasswordResetDoneView.as_view(), name="password_reset_done"),
    path("password-reset/<uidb64>/<token>/", views.AccountPasswordResetConfirmView.as_view(), name="password_reset_confirm"),
    path("password-reset/complete/", views.AccountPasswordResetCompleteView.as_view(), name="password_reset_complete"),
]
