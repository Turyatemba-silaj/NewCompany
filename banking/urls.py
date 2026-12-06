from django.urls import path

from . import payroll_workflow, views

app_name = "banking"

urlpatterns = [
    path("", views.index, name="index"),
    path("account/", views.account, name="account"),
    path("upload/", views.upload, name="upload"),
    path("payroll/workflow/", payroll_workflow.index, name="workflow"),
    path("payroll/workflow/<int:pk>/", payroll_workflow.detail, name="workflow_detail"),
    path("payroll/workflow/<int:pk>/reconciliation/", payroll_workflow.reconciliation, name="workflow_reconciliation"),
    path("payroll/workflow/<int:pk>/action/", payroll_workflow.action, name="workflow_action"),
    path("payroll/", views.payroll, name="payroll"),
    path("payroll/<int:pk>/export/", views.payroll_export, name="payroll_export"),
    path("entries/<int:pk>/", views.match, name="match"),
    path("<int:pk>/", views.detail, name="detail"),
    path("<int:pk>/action/", views.action, name="action"),
]
