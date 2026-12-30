"""Tenant-scoped bank-transfer payroll payment UI. Never sends money to a provider."""

import hashlib
import re
from decimal import Decimal

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_safe, require_POST

from enterprise.authorization import authorize
from enterprise.models import Organization
from enterprise.scoped_queries import eligible_grants
from webroaster.scoped_attendance_views import lock_scope

from .models import Account, PayrollWorkflow, PayrollPaymentBatch
from .payment_batch_services import generate_payment_batch
from .payment_execution_services import (
    authorize_payment_batch, export_payment_batch, record_batch_submission,
    reconcile_payment_batch, settle_payment_batch,
)

FINANCIAL_ROLES = ("Finance Officer", "Head of Finance", "Cashier")
READ = (
    "webroaster.view_payrollrun", "banking.view_account",
    "banking.view_payrollpaymentbatch", "banking.view_payrollpaymentbatchline",
)
GENERATE = READ + ("banking.add_payrollpaymentbatch", "banking.add_payrollpaymentbatchline")
CHANGE = READ + ("banking.change_payrollpaymentbatch", "banking.add_payrollbatchevent")
SUBMIT = CHANGE + ("banking.add_payrollpaymentattempt",)
RECONCILE = CHANGE + (
    "banking.view_statement", "banking.view_entry", "banking.change_entry",
    "banking.change_payrollpaymentattempt", "banking.add_payrollbankreconciliation",
)
SETTLE = READ + (
    "webroaster.change_payrollrun", "banking.view_payrollbankreconciliation",
    "banking.view_statement", "banking.view_entry", "banking.add_payrollpayment",
    "banking.add_payrollpaymentline", "banking.add_payrollbatchevent",
)
# Role, valid states, scope permissions, exact posted fields.
ACTIONS = {
    "authorize": ("Head of Finance", ("generated",), CHANGE, ("reason", "destinations_verified")),
    "export": ("Cashier", ("authorized",), CHANGE, ()),
    "submit": ("Cashier", ("exported",), SUBMIT, ("provider_reference",)),
    "reconcile": ("Finance Officer", ("submitted", "partial"), RECONCILE, ()),
    "settle": ("Head of Finance", ("reconciled",), SETTLE, ("reason",)),
}


def staff(user):
    return bool(user.is_authenticated and user.is_active and user.is_staff)


def has_role(user, *roles):
    # No superuser shortcut: explicit financial role AND effective tenant grants.
    return staff(user) and user.groups.filter(name__in=roles).exists()


def permitted(user, organization_id, permissions):
    return all(authorize(user=user, organization_id=organization_id, permission=p).allowed
               for p in permissions)


def organizations_for(user):
    if not has_role(user, *FINANCIAL_ROLES):
        return Organization.objects.none()
    organizations = Organization.objects.filter(is_active=True)
    for perm in READ:
        grants = eligible_grants(user, perm).filter(branch__isnull=True, department__isnull=True)
        organizations = organizations.filter(pk__in=grants.values("organization_id"))
    return organizations.order_by("name", "pk")


def navigation_visible(user, organization_id=None):
    qs = organizations_for(user)
    if organization_id is not None:
        qs = qs.filter(pk=organization_id)
    return qs.exists()


def demand_role(user, *roles):
    if not has_role(user, *roles):
        raise PermissionDenied("Explicit financial role required.")


def positive(value):
    if not isinstance(value, str) or not value.isascii() or not value.isdecimal() or not 1 <= len(value) <= 18 or int(value) <= 0:
        raise PermissionDenied("Invalid payment identifier.")
    return int(value)


def valid_pk(pk):
    if type(pk) is not int or not 0 < pk < 10**18:
        raise PermissionDenied("Payment resource unavailable.")


def exact_fields(request, expected):
    if (request.GET or request.FILES or request.content_type != "application/x-www-form-urlencoded"
            or set(request.POST) - {"csrfmiddlewaretoken"} != set(expected)
            or any(len(values) != 1 for _, values in request.POST.lists())):
        raise PermissionDenied("Unexpected or duplicated payment fields.")


def scoped_actor(user, organization_id, permissions, *roles):
    demand_role(user, *roles)
    actor = lock_scope(user, organization_id, permissions)
    demand_role(actor, *roles)
    return actor


def owned_batches(organization_id):
    return PayrollPaymentBatch.objects.filter(
        organization_id=organization_id, account__organization_id=organization_id,
        account__currency="UGX", currency="UGX", workflow__run__organization_id=organization_id,
        workflow__run__period__organization_id=organization_id,
    )


def owned_batch(user, pk, permissions=READ, roles=FINANCIAL_ROLES):
    valid_pk(pk)
    demand_role(user, *roles)
    owner = PayrollPaymentBatch.objects.filter(pk=pk).values_list("organization_id", flat=True).first()
    if not owner:
        raise PermissionDenied("Payment batch unavailable.")
    actor = scoped_actor(user, owner, permissions, *roles)
    batch = owned_batches(owner).select_related("account", "workflow__run__period", "generated_by", "authorized_by").filter(pk=pk).first()
    if batch is None:
        raise PermissionDenied("Payment batch unavailable.")
    return actor, batch


def verified_lines(batch):
    lines = list(batch.lines.select_related("snapshot__salary__employee", "employee").order_by("pk"))
    run = batch.workflow.run
    if (not lines or len(lines) != batch.employee_count or sum((l.amount for l in lines), Decimal("0")) != batch.total_amount
            or batch.total_amount != run.total_net
            or {l.snapshot_id for l in lines} != set(batch.workflow.lines.values_list("pk", flat=True))
            or {l.snapshot.salary_id for l in lines} != set(run.salaries.values_list("pk", flat=True))
            or any(l.employee.organization_id != batch.organization_id
                   or l.snapshot.salary.employee_id != l.employee_id
                   or l.snapshot.workflow_id != batch.workflow_id or l.payment_method != "bank_transfer"
                   or l.amount != l.snapshot.net or l.amount <= 0 for l in lines)):
        raise PermissionDenied("Payment batch evidence unavailable.")
    return lines


def action_flags(actor, batch):
    flags = {}
    for action, (role, states, perms, _) in ACTIONS.items():
        flags[action] = (
            batch.workflow.stage == "approved" and batch.workflow.run.status == "approved"
            and batch.status in states and has_role(actor, role) and permitted(actor, batch.organization_id, perms)
            and actor.pk != batch.generated_by_id
            and (action not in {"export", "submit", "reconcile"} or actor.pk != batch.authorized_by_id)
        )
    return flags


def workspace_url(org_id):
    return reverse("banking:payment_batches") + "?organization_id=" + str(org_id)


@never_cache
@login_required
@require_safe
@transaction.atomic
def workspace(request):
    demand_role(request.user, *FINANCIAL_ROLES)
    if set(request.GET) - {"organization_id", "page", "run_page"} or any(len(v) != 1 for _, v in request.GET.lists()):
        raise PermissionDenied("Unexpected query fields.")
    orgs = organizations_for(request.user)
    if not orgs.exists():
        raise PermissionDenied("No payment batch organization scope.")
    selected = None
    page = None
    run_page = None
    accounts = []
    can_generate = False
    if "organization_id" in request.GET:
        org_id = positive(request.GET["organization_id"])
        selected = orgs.filter(pk=org_id).first()
        if selected is None:
            raise PermissionDenied("Payment organization unavailable.")
        actor = scoped_actor(request.user, org_id, READ, *FINANCIAL_ROLES)
        batches = owned_batches(org_id).select_related("workflow__run__period", "account", "organization").order_by("-pk")
        page = Paginator(batches, 25).get_page(request.GET.get("page", 1))
        can_generate = has_role(actor, "Finance Officer") and permitted(actor, org_id, GENERATE)
        if can_generate:
            ready = PayrollWorkflow.objects.filter(
                run__organization_id=org_id, run__period__organization_id=org_id,
                stage="approved", run__status="approved", payment_batch__isnull=True,
            ).select_related("run__period").order_by("-pk")
            run_page = Paginator(ready, 25).get_page(request.GET.get("run_page", 1))
            accounts = list(Account.objects.filter(organization_id=org_id, currency="UGX").order_by("name", "pk"))
    return render(request, "banking/payment_batch_workspace.html", {
        "orgs": orgs, "selected": selected, "page": page, "run_page": run_page,
        "accounts": accounts, "can_generate": can_generate, "active_model": "payroll",
    })


def reject_operation(request, return_url):
    # Do not expose raw exception / SQL text or sensitive account data.
    return render(request, "banking/payment_batch_error.html", {"return_url": return_url, "active_model":"payroll"}, status=409)


@never_cache
@login_required
@csrf_protect
@require_POST
@transaction.atomic
def generate(request, workflow_id):
    exact_fields(request, ("account_id",))
    valid_pk(workflow_id)
    demand_role(request.user, "Finance Officer")
    owner = PayrollWorkflow.objects.filter(pk=workflow_id).values_list("run__organization_id", flat=True).first()
    if not owner:
        raise PermissionDenied("Payroll unavailable.")
    actor = scoped_actor(request.user, owner, GENERATE, "Finance Officer")
    account_id = positive(request.POST["account_id"])
    try:
        with transaction.atomic():
            batch = generate_payment_batch(user=actor, organization_id=owner, workflow_id=workflow_id, account_id=account_id)
    except (ValidationError, IntegrityError):
        return reject_operation(request, workspace_url(owner))
    return redirect("banking:payment_batch_detail", pk=batch.pk)


@never_cache
@login_required
@require_safe
@transaction.atomic
def detail(request, pk):
    actor, batch = owned_batch(request.user, pk)
    lines = verified_lines(batch)
    flags = action_flags(actor, batch)
    # Full destination data is available only to an independent authorizer at
    # the generated stage, not to general list viewers or sidebar users.
    rows = []
    for line in lines:
        attempt = line.attempts.order_by("-attempt_number").first()
        rows.append({
            "reference": line.reference, "employee_number": line.employee_number,
            "employee_name": line.employee_name, "amount": line.amount,
            "provider": line.destination_provider, "destination_name": line.destination_name if flags["authorize"] else "",
            "destination_number": line.destination_number if flags["authorize"] else "••••" + line.destination_number[-4:],
            "status": attempt.status if attempt else "not submitted",
        })
    return render(request, "banking/payment_batch_detail.html", {
        "batch": batch, "rows": rows, "flags": flags, "paid": batch.workflow.stage == "paid" and batch.workflow.run.status == "paid",
        "history": batch.events.select_related("actor").order_by("-pk")[:100],
        "confirmed_count": sum(row["status"] == "confirmed" for row in rows),
        "active_model": "payroll",
    })


@never_cache
@login_required
@csrf_protect
@require_POST
@transaction.atomic
def perform(request, pk, action):
    if action not in ACTIONS:
        raise PermissionDenied("Unsupported payment operation.")
    role, states, permissions, fields = ACTIONS[action]
    exact_fields(request, fields)
    actor, batch = owned_batch(request.user, pk, permissions, (role,))
    return_url = reverse("banking:payment_batch_detail", kwargs={"pk": pk})
    # Use the service for every mutation; this UI never writes financial models.
    # Authorization is rechecked inside the service, including independent actors.
    params = {"user": actor, "organization_id": batch.organization_id, "batch_id": pk}
    try:
        with transaction.atomic():
            if action == "authorize":
                if request.POST["destinations_verified"] != "yes":
                    raise ValidationError("Independent destination verification required.")
                authorize_payment_batch(**params, reason=request.POST["reason"], destinations_verified=True)
            elif action == "export":
                payload = export_payment_batch(**params)
                content = payload["content"]
                filename = payload["filename"]
                if (not isinstance(content, bytes) or not re.fullmatch(r"S360-PB-[0-9]+-[0-9]+\.csv", filename)
                        or hashlib.sha256(content).hexdigest() != payload["sha256"]):
                    raise ValidationError("Invalid export evidence.")
                response = HttpResponse(content, content_type="text/csv; charset=utf-8")
                response["Content-Disposition"] = 'attachment; filename="' + filename + '"'
                response["X-Content-Type-Options"] = "nosniff"
                response["X-Payment-Export-SHA256"] = payload["sha256"]
                return response
            elif action == "submit":
                record_batch_submission(**params, provider_reference=request.POST["provider_reference"])
            elif action == "reconcile":
                result = reconcile_payment_batch(**params)
                messages.info(request, "Bank reconciliation: {} confirmed, {} outstanding. Review the line statuses.".format(
                    result["confirmed_count"], batch.employee_count-result["confirmed_count"]))
            elif action == "settle":
                settle_payment_batch(**params, reason=request.POST["reason"])
    except (ValidationError, IntegrityError):
        return reject_operation(request, return_url)
    return redirect("banking:payment_batch_detail", pk=pk)
