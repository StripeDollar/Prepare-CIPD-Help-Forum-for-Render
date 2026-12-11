from django.urls import path

from . import views


app_name = "catalog"

urlpatterns = [
    path("manage/levels/", views.admin_levels, name="admin_levels"),
    path("manage/levels/<int:pk>/edit/", views.admin_level_edit, name="admin_level_edit"),
    path("manage/levels/<int:pk>/toggle-active/", views.admin_level_toggle_active, name="admin_level_toggle_active"),
    path("manage/levels/<int:pk>/delete/", views.admin_level_delete, name="admin_level_delete"),
    path("manage/units/", views.admin_units, name="admin_units"),
    path("manage/units/<int:pk>/edit/", views.admin_unit_edit, name="admin_unit_edit"),
    path("manage/units/<int:pk>/toggle-active/", views.admin_unit_toggle_active, name="admin_unit_toggle_active"),
    path("manage/units/<int:pk>/delete/", views.admin_unit_delete, name="admin_unit_delete"),
    path("", views.course_list, name="list"),
    path("<slug:provider>/level-<int:number>/", views.course_level_by_slug, name="level_detail"),
    path("<str:provider>/", views.course_provider, name="provider"),
    path("level/<int:pk>/", views.legacy_course_level_redirect, name="legacy_level_detail"),
]
