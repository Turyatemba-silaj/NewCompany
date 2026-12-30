
import csv
from datetime import date

from django.apps import apps
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import HttpResponse, JsonResponse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_POST, require_safe

from enterprise.authorization import authorize

from webroaster.secure_attendance_services import (
    verify_scoped_attendance,
)

from webroaster.historical_payroll_services import (
    historical_attendance_counts,
    historical_attendance_rows,
    payable_dates_by_employee,
)


def lock_scope(user, organization_id, permissions):

    if not transaction.get_connection().in_atomic_block:
        raise RuntimeError("Transaction required.")

    User = get_user_model()

    actor = User.objects.select_for_update().filter(
        pk=user.pk,
        is_active=True,
        is_staff=True,
    ).first()

    if actor is None:
        raise PermissionDenied("Active staff account required.")

    Role = apps.get_model("enterprise", "EnterpriseRole")
    Grant = apps.get_model("enterprise", "UserScopeGrant")
    Organization = apps.get_model("enterprise", "Organization")

    role_ids = Grant.objects.filter(
        user_id=actor.pk,
        organization_id=organization_id,
    ).values_list("role_id", flat=True)

    list(
        Role.objects.select_for_update().filter(
            group_id__in=role_ids
        ).order_by("pk")
    )

    list(
        Grant.objects.select_for_update().filter(
            user_id=actor.pk,
            organization_id=organization_id,
        ).order_by("pk")
    )

    organization = Organization.objects.select_for_update().filter(
        pk=organization_id,
        is_active=True,
    ).first()

    if organization is None:
        raise PermissionDenied("Organization unavailable.")

    for permission in permissions:

        decision = authorize(
            user=actor,
            permission=permission,
            organization_id=organization_id,
        )

        if not decision.allowed:
            raise PermissionDenied(
                "Organization-specific permission required."
            )

    return actor


@never_cache
@login_required
@csrf_protect
@require_POST
@transaction.atomic
def verify_attendance(request, organization_id, attendance_id):

    permissions = (
        "webroaster.view_attendance",
        "webroaster.change_attendance",
    )

    actor = lock_scope(
        request.user,
        organization_id,
        permissions,
    )

    try:
        attendance = verify_scoped_attendance(
            user=actor,
            organization_id=organization_id,
            attendance_id=attendance_id,
        )
    except ValidationError:
        transaction.set_rollback(True)

        return JsonResponse({
            "status": "rejected",
            "message": "Attendance validation failed.",
        }, status=400)

    return JsonResponse({
        "status": "verified",
        "attendance_id": attendance.pk,
        "organization_id": organization_id,
        "verified_at": attendance.verified_at.isoformat(),
    })


def csv_safe(value):

    if isinstance(value, str) and value.lstrip().startswith(
        ("=", "+", "-", "@", "\t", "\r", "\n")
    ):
        return "'" + value

    return value


@never_cache
@login_required
@require_safe
@transaction.atomic
def historical_hr_report(request, organization_id):

    actor = lock_scope(
        request.user,
        organization_id,
        (
            "webroaster.view_employee",
            "webroaster.view_attendance",
        ),
    )

    today = timezone.localdate()

    try:
        start = date.fromisoformat(
            request.GET.get(
                "from",
                today.replace(day=1).isoformat(),
            )
        )

        end = date.fromisoformat(
            request.GET.get("to", today.isoformat())
        )

    except ValueError:

        return JsonResponse({
            "error": "Invalid report dates."
        }, status=400)

    if start > end or (end - start).days > 366:

        return JsonResponse({
            "error": "Invalid or excessive reporting period."
        }, status=400)

    Employee = apps.get_model("webroaster", "Employee")

    counts = historical_attendance_counts(
        organization_id=organization_id,
        start_date=start,
        end_date=end,
    )

    payable = payable_dates_by_employee(historical_attendance_rows(
        organization_id=organization_id, start_date=start, end_date=end,
    ))
    employees = Employee.objects.filter(
        organization_id=organization_id,
        pk__in=counts.keys(),
    ).order_by("employee_number", "pk")

    rows = []

    for employee in employees:

        scheduled, worked, replacement, missed = counts[employee.pk]

        rows.append({
            "employee_id": employee.pk,
            "employee_number": employee.employee_number,
            "employee_name": (
                employee.first_name + " " + employee.last_name
            ),
            "verified_scheduled_shifts": scheduled,
            "verified_worked_shifts": worked,
            "verified_worked_days": len(payable.get(employee.pk, ())),
            "replacement_shifts": replacement,
            "verified_missed_shifts": missed,
        })

    totals = {
        "scheduled": sum(
            row["verified_scheduled_shifts"] for row in rows
        ),
        "worked": sum(
            row["verified_worked_shifts"] for row in rows
        ),
        "worked_days": sum(row["verified_worked_days"] for row in rows),
        "replacement": sum(
            row["replacement_shifts"] for row in rows
        ),
        "missed": sum(
            row["verified_missed_shifts"] for row in rows
        ),
    }

    if request.GET.get("export") == "csv":

        response = HttpResponse(
            content_type="text/csv; charset=utf-8"
        )

        response["Content-Disposition"] = (
            'attachment; filename="historical-attendance.csv"'
        )

        writer = csv.writer(response)

        writer.writerow([
            "Employee number",
            "Employee name",
            "Verified scheduled shifts",
            "Verified worked shifts",
            "Distinct verified worked days",
            "Replacement shifts",
            "Verified missed shifts",
        ])

        for row in rows:

            writer.writerow([
                csv_safe(row["employee_number"]),
                csv_safe(row["employee_name"]),
                row["verified_scheduled_shifts"],
                row["verified_worked_shifts"],
                row["verified_worked_days"],
                row["replacement_shifts"],
                row["verified_missed_shifts"],
            ])

    else:

        response = JsonResponse({
            "organization_id": organization_id,
            "from": start.isoformat(),
            "to": end.isoformat(),
            "totals": totals,
            "employees": rows,
        })

    response["Cache-Control"] = "private, no-store"

    return response
