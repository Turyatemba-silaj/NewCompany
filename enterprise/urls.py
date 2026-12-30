from django.urls import path
from . import views

app_name = "enterprise"

urlpatterns = [
    path("employee-assignments/", views.employee_assignments, name="employee_assignments"),
    path("", views.dashboard, name="dashboard"),

    path(
        "<str:section>/",
        views.manage_records,
        name="records"
    ),

    path(
        "<str:section>/add/",
        views.edit_record,
        name="add"
    ),

    path(
        "<str:section>/<int:pk>/edit/",
        views.edit_record,
        name="edit"
    ),
]


# SECURE360 centralized settings
from django.urls import path as settings_path
from enterprise.settings_center import settings_center

urlpatterns = [
    settings_path(
        "settings/",
        settings_center,
        name="settings_center",
    ),
] + urlpatterns
