from django.urls import path

from . import views


app_name = "dashboard"

urlpatterns = [
    path("", views.dashboard, name="home"),
    path("admin/", views.admin_dashboard, name="admin"),
    path("writer/", views.writer_dashboard, name="writer"),
    path("client/", views.client_dashboard, name="client"),
]

