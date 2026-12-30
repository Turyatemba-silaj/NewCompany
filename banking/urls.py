from . import tenant_reconciliation
from . import tenant_workflows

from django.urls import path

from . import tenant_views
from . import payroll_workflow
from . import payment_batch_views

app_name = "banking"

urlpatterns = [
    path("payroll/payment-batches/", payment_batch_views.workspace, name="payment_batches"),
    path("payroll/payment-batches/generate/<int:workflow_id>/", payment_batch_views.generate, name="payment_batch_generate"),
    path("payroll/payment-batches/<int:pk>/", payment_batch_views.detail, name="payment_batch_detail"),
    path("payroll/payment-batches/<int:pk>/action/<str:action>/", payment_batch_views.perform, name="payment_batch_action"),

    path(
        "",
        tenant_views.index,
        name="index",
    ),

    path(
        "account/",
        tenant_views.account,
        name="account",
    ),

    path(
        "account/<int:pk>/",
        tenant_views.account_detail,
        name="account_detail",
    ),

    path(
        "account/<int:pk>/edit/",
        tenant_views.account,
        name="account_update",
    ),

    path(
        "upload/",
        tenant_workflows.upload,
        name="upload",
    ),

    path(
        "payroll/workflow/",
        tenant_views.restricted_workflow,
        name="workflow",
    ),

    path(
        "payroll/workflow/<int:pk>/",
        payroll_workflow.fin13e_detail,
        name="workflow_detail",
    ),

    path(
        "payroll/workflow/<int:pk>/reconciliation/",
        payroll_workflow.fin13e_reconciliation,
        name="workflow_reconciliation",
    ),

    path(
        "payroll/workflow/<int:pk>/action/",
        payroll_workflow.fin13e_action,
        name="workflow_action",
    ),

    path(
        "payroll/",
        tenant_views.restricted_workflow,
        name="payroll",
    ),

    path(
        "payroll/<int:pk>/export/",
        tenant_views.restricted_workflow,
        name="payroll_export",
    ),

    path(
        "entries/<int:pk>/",
        tenant_reconciliation.match,
        name="match",
    ),

    path(
        "<int:pk>/",
        tenant_views.detail,
        name="detail",
    ),

    path(
        "<int:pk>/action/",
        tenant_reconciliation.action,
        name="action",
    ),
]
