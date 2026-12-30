
from django.core.exceptions import PermissionDenied
from django.http import JsonResponse
from django.views.decorators.http import require_safe
from django.views.decorators.cache import never_cache
from django.db import transaction

from webroaster.scoped_operational_services import (
    scoped_employee_queryset,
    scoped_salary_records,
    scoped_payroll_preview,
)
from webroaster.scoped_attendance_views import (
    historical_hr_report,
)


def requested_organization(request):
    raw = request.GET.get("organization_id", "")

    if not raw.isascii() or not raw.isdecimal():
        raise PermissionDenied(
            "Explicit organization_id required."
        )

    if len(raw) > 18:
        raise PermissionDenied("Invalid organization.")

    organization_id = int(raw)

    if organization_id <= 0:
        raise PermissionDenied("Invalid organization.")

    return organization_id


def private_response(payload):
    response = JsonResponse(payload)

    response["Cache-Control"] = "private, no-store"

    return response


@never_cache
@require_safe
@transaction.atomic
def scoped_hr_interface(request):
    recovery_response = ar2a_hr_access(request)
    if recovery_response is not None:
        return recovery_response
    organization_id = requested_organization(request)

    report_type = request.GET.get("report", "staff")

    if report_type == "attendance":
        return historical_hr_report(
            request,
            organization_id,
        )

    if report_type != "staff":
        raise PermissionDenied(
            "This report requires separate scoped integration."
        )

    rows = scoped_employee_queryset(
        user=request.user,
        organization_id=organization_id,
    )

    from webroaster.hris_reporting import wants_html, render_workforce
    if wants_html(request):
        return render_workforce(request, organization_id, rows)

    return private_response({
        "organization_id": organization_id,
        "employees": rows,
    })


@never_cache
@require_safe
@transaction.atomic
def scoped_salary_interface(request):
    from django.shortcuts import render
    from django.urls import reverse
    from django.http import HttpResponseRedirect
    from enterprise.models import Organization
    from enterprise.authorization import authorize

    if (
        not request.user.is_authenticated
        or not request.user.is_active
        or not request.user.is_staff
    ):
        raise PermissionDenied(
            "Active staff authentication required."
        )

    required_permissions = (
        "webroaster.view_employee",
        "webroaster.view_salary",
    )

    authorized = []

    for organization in Organization.objects.filter(
        is_active=True
    ).order_by("name", "pk"):

        if all(
            authorize(
                user=request.user,
                organization_id=organization.pk,
                permission=permission,
            ).allowed
            for permission in required_permissions
        ):
            authorized.append(organization)

    if not authorized:
        raise PermissionDenied(
            "No authorized payroll organization."
        )

    authorized_ids = {
        organization.pk
        for organization in authorized
    }

    raw = request.GET.get("organization_id")

    if raw is None:
        if len(authorized) == 1:
            query = request.GET.copy()
            query["organization_id"] = str(authorized[0].pk)
            response = HttpResponseRedirect(request.path + "?" + query.urlencode())
        else:
            response = render(
                request,
                "webroaster/scoped_payroll_dashboard.html",
                {
                    "organizations": authorized,
                    "selected_organization": None,
                    "salaries": [],
                    "selection_required": True,
                },
            )

        response["Cache-Control"] = "private, no-store"
        return response

    organization_id = requested_organization(request)

    if organization_id not in authorized_ids:
        raise PermissionDenied(
            "Payroll organization outside authorized scope."
        )

    rows = scoped_salary_records(
        user=request.user,
        organization_id=organization_id,
    )

    selected = next(
        organization
        for organization in authorized
        if organization.pk == organization_id
    )

    from datetime import date
    from calendar import monthrange
    from django.utils import timezone
    from django.core.exceptions import ValidationError
    from django.http import HttpResponseBadRequest

    today = timezone.localdate()
    try:
        if any(len(request.GET.getlist(key)) > 1 for key in ("organization_id", "from", "to")):
            raise ValueError("Ambiguous payroll period")
        start = date.fromisoformat((request.GET.get("from") or today.replace(day=1).isoformat()))
        end = date.fromisoformat((request.GET.get("to") or today.replace(day=monthrange(today.year, today.month)[1]).isoformat()))
        preview = scoped_payroll_preview(
            user=request.user, organization_id=organization_id,
            start_date=start, end_date=end,
        )
    except (ValueError, ValidationError):
        response = HttpResponseBadRequest("Select valid payroll dates (maximum 31 days).")
        response["Cache-Control"] = "private, no-store"
        return response

    if set(preview) != {row["pk"] for row in rows}:
        raise PermissionDenied("Payroll salary membership changed. Reload the register.")
    for row in rows:
        row.update(preview[row["pk"]])

    if request.GET.get("format") == "json":
        return private_response({
            "organization_id": organization_id,
            "salaries": rows,
            "processing_performed": False,
            "preview_from": start.isoformat(),
            "preview_to": end.isoformat(),
        })

    from webroaster.models import Employee

    employees = {
        employee.pk: employee
        for employee in Employee.objects.filter(
            organization_id=organization_id,
            pk__in=[
                row["employee_id"] for row in rows
            ],
        )
    }

    for row in rows:
        employee = employees.get(row["employee_id"])

        row["employee_number"] = (
            employee.employee_number
            if employee else ""
        )

        row["employee_name"] = (
            str(employee) if employee else ""
        )

    response = render(
        request,
        "webroaster/scoped_payroll_dashboard.html",
        {
            "organizations": authorized,
            "selected_organization": selected,
            "salaries": rows,
            "salary_count": len(rows),
            "payroll_ui": _payroll_ui_summary(request.user, organization_id, rows, start, end),
            "period_start": start,
            "period_end": end,
            "selection_required": False,
        },
    )

    response["Cache-Control"] = "private, no-store"
    return response



# AR2A_SCOPED_HR_RECOVERY

def ar2a_hr_access(request):
    """Resolve HR navigation without granting authority."""

    from django.contrib.auth.views import redirect_to_login
    from django.http import HttpResponse
    from django.shortcuts import redirect
    from django.utils.html import format_html, format_html_join
    from enterprise.authorization import authorize
    from enterprise.models import Organization

    user = request.user

    if not user.is_authenticated:
        return redirect_to_login(request.get_full_path())

    if not user.is_active:
        raise PermissionDenied("Account unavailable.")

    supplied = request.GET.getlist("organization_id")

    if len(supplied) > 1:
        raise PermissionDenied("Ambiguous organization.")

    # Explicit scope remains subject to the original
    # downstream authorization and locking services.
    if supplied:
        return None

    # Do not infer scope for other HR report types.
    # Their permissions must be integrated separately.
    if request.GET.get("report", "staff") != "staff":
        raise PermissionDenied(
            "Explicit organization required for this report."
        )

    permitted = []

    for organization in Organization.objects.filter(
        is_active=True
    ).order_by("pk"):

        decision = authorize(
            user=user,
            organization_id=organization.pk,
            permission="webroaster.view_employee",
        )

        if decision.allowed:
            permitted.append(organization)

    if not permitted:
        raise PermissionDenied(
            "No authorized HR organization available."
        )

    def destination(organization):
        query = request.GET.copy()
        query["organization_id"] = str(organization.pk)
        return request.path + "?" + query.urlencode()

    if len(permitted) == 1:
        response = redirect(destination(permitted[0]))
        response["Cache-Control"] = "private, no-store"
        return response

    links = format_html_join(
        "",
        '<li><a href="{}">{}</a></li>',
        (
            (destination(organization), organization.name)
            for organization in permitted
        ),
    )

    content = format_html(
        '<!doctype html><html lang="en">'
        '<head><meta charset="utf-8">'
        '<meta name="viewport" '
        'content="width=device-width, initial-scale=1">'
        '<title>SECURE360 - Select organization</title>'
        '</head><body><main>'
        '<h1>SECURE360 Human Resources</h1>'
        '<h2>Select your organization</h2>'
        '<p>Choose an organization you are authorized '
        'to access.</p><ul>{}</ul>'
        '</main></body></html>',
        links,
    )

    response = HttpResponse(content)
    response["Cache-Control"] = "private, no-store"
    return response


# HR.PAYROLL.UI.1 — presentation-only dashboard context.
def _payroll_ui_summary(user, organization_id, rows, start, end):
    """Aggregate already-authorized payroll rows and optional scoped read-only cards.

    Never process salaries, calculate a payroll run, write records or grant access.
    Optional financial panels require their existing organization permissions and
    are limited to the exact employee membership returned by scoped_salary_records.
    """
    from decimal import Decimal, InvalidOperation
    from django.db.models import Q, Sum
    from enterprise.authorization import authorize
    from enterprise.scoped_queries import eligible_grants
    from webroaster.models import Advance, PayrollDeduction

    def decimal_value(value):
        try:
            converted = Decimal(str(value))
        except (InvalidOperation, TypeError, ValueError):
            return None
        return converted if converted.is_finite() else None

    summary = {
        "preview_earnings": Decimal("0.00"), "payable_days": 0, "not_previewed": 0,
        "can_advances": False, "advance_count": 0, "pending_advances": 0,
        "outstanding_advances": Decimal("0.00"), "advance_rows": [],
        "can_deductions": False, "loan_total": Decimal("0.00"),
        "medical_total": Decimal("0.00"), "deduction_rows": [], "deduction_count": 0,
    }
    employee_ids = {row["employee_id"] for row in rows}
    for row in rows:
        days = decimal_value(row.get("payable_days"))
        if days is not None and days >= 0 and days == days.to_integral_value():
            summary["payable_days"] += int(days)
        basic = decimal_value(row.get("preview_basic_salary"))
        overtime = decimal_value(row.get("preview_overtime"))
        if row.get("preview_warning") or basic is None or overtime is None:
            summary["not_previewed"] += 1
        else:
            # Display aggregation only; not a gross/net payroll computation.
            summary["preview_earnings"] += basic + overtime

    def scoped(model):
        # Restrict to the already authorized salary membership AND the selected
        # employee organization. Reconcile a direct owner too when present.
        queryset = model.objects.filter(
            employee_id__in=employee_ids,
            employee__organization_id=organization_id,
        )
        if any(field.attname == "organization_id" for field in model._meta.concrete_fields):
            queryset = queryset.filter(organization_id=organization_id)
        return queryset.select_related("employee")

    def organization_permission(permission):
        if not authorize(user=user, organization_id=organization_id, permission=permission).allowed:
            return False
        # Require an effective organization-wide grant for these organization-level
        # summaries. A branch/department-only grant never exposes other departments.
        grants = eligible_grants(user, permission)
        constraints = {"organization_id": organization_id, "branch_id__isnull": True,
                       "department_id__isnull": True}
        if any(field.attname == "site_id" for field in grants.model._meta.concrete_fields):
            constraints["site_id__isnull"] = True
        return grants.filter(**constraints).exists()

    if organization_permission("webroaster.view_advance"):
        advance_qs = scoped(Advance)
        summary["can_advances"] = True
        summary["advance_count"] = advance_qs.count()
        summary["pending_advances"] = advance_qs.filter(approval_status="pending").count()
        summary["advance_rows"] = list(advance_qs.order_by("-created_at", "-pk")[:8])
        # Use the existing model's outstanding_balance property, not a new recovery rule.
        summary["outstanding_advances"] = sum((
            advance.outstanding_balance
            for advance in advance_qs.filter(status="disbursed", request_type="salary_advance").iterator()
        ), Decimal("0.00"))

    if organization_permission("webroaster.view_payrolldeduction"):
        deduction_qs = scoped(PayrollDeduction).filter(
            status="active", start_date__lte=end,
        ).filter(Q(end_date__isnull=True) | Q(end_date__gte=start))
        summary["can_deductions"] = True
        summary["deduction_count"] = deduction_qs.count()
        summary["deduction_rows"] = list(deduction_qs.order_by(
            "employee__employee_number", "category", "pk",
        )[:8])
        # These are active scheduled instalment amounts, not actual paid deductions.
        totals = {item["category"]: item["total"] for item in deduction_qs.values("category").annotate(total=Sum("amount"))}
        summary["loan_total"] = totals.get("loan") or Decimal("0.00")
        summary["medical_total"] = totals.get("medical") or Decimal("0.00")
    return summary
