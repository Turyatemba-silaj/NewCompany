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
