
from django.core.exceptions import PermissionDenied
from django.db import transaction

from webroaster.models import Employee, Salary
from webroaster.scoped_attendance_views import lock_scope
from enterprise.authorization import authorize


def require_organization(user, organization_id):
    if not getattr(user, "is_authenticated", False):
        raise PermissionDenied("Authentication required.")

    if (
        isinstance(organization_id, bool)
        or not isinstance(organization_id, int)
        or organization_id <= 0
    ):
        raise PermissionDenied("Explicit organization required.")


@transaction.atomic
def scoped_employee_queryset(*, user, organization_id):
    require_organization(user, organization_id)

    lock_scope(
        user,
        organization_id,
        ("webroaster.view_employee",),
    )

    return list(
        Employee.objects.filter(
            organization_id=organization_id
        ).values(
            "pk",
            "employee_number",
            "organization_id",
        ).order_by("pk")
    )


@transaction.atomic
def scoped_salary_records(*, user, organization_id):
    require_organization(user, organization_id)

    lock_scope(
        user,
        organization_id,
        (
            "webroaster.view_employee",
            "webroaster.view_salary",
        ),
    )

    # Materialize inside the authorized transaction.
    return list(
        Salary.objects.filter(
            employee__organization_id=organization_id
        ).values(
            "pk",
            "employee_id",
            "basic_salary",
        ).order_by("pk")
    )


@transaction.atomic
def synchronize_existing_salaries(
    *,
    user,
    organization_id,
    salary_ids,
):
    require_organization(user, organization_id)

    permissions = (
        "webroaster.view_employee",
        "webroaster.view_salary",
        "webroaster.change_salary",
    )

    lock_scope(
        user,
        organization_id,
        permissions,
    )

    ids = tuple(salary_ids)

    if (
        not ids
        or len(ids) > 500
        or any(
            isinstance(pk, bool)
            or not isinstance(pk, int)
            or pk <= 0
            for pk in ids
        )
        or len(set(ids)) != len(ids)
    ):
        raise PermissionDenied("Invalid salary selection.")

    salaries = list(
        Salary.objects.select_for_update()
        .filter(
            pk__in=ids,
            employee__organization_id=organization_id,
        )
        .order_by("pk")
    )

    if len(salaries) != len(ids):
        raise PermissionDenied("Salary selection outside scope.")

    # Financial recovery is deliberately not executed here.
    # This operation returns a scoped calculation preview.
    results = []

    for salary in salaries:
        salary.update_basic_salary()

        results.append({
            "salary_id": salary.pk,
            "employee_id": salary.employee_id,
            "basic_salary": str(salary.basic_salary),
        })

    for permission in permissions:
        if not authorize(
            user=user,
            organization_id=organization_id,
            permission=permission,
        ).allowed:
            raise PermissionDenied("Authorization changed.")

    # Roll back any model-side writes during preview.
    transaction.set_rollback(True)

    return results


@transaction.atomic
def scoped_payroll_preview(*, user, organization_id, start_date, end_date):
    """Preview basic and overtime earnings without modifying salary or recovery records."""
    from datetime import date
    from django.core.exceptions import ValidationError
    from django.db.models import Count, F
    from banking.models import SalaryForPeriod
    from banking.payroll_workflow import period_matches
    from webroaster.models import Attendance
    from webroaster.historical_payroll_services import (
        historical_attendance_rows, payable_dates_by_employee,
    )

    require_organization(user, organization_id)
    lock_scope(user, organization_id, ("webroaster.view_employee", "webroaster.view_salary"))
    if (type(start_date) is not date or type(end_date) is not date
            or start_date > end_date or (end_date - start_date).days > 30):
        raise ValidationError("Select a valid payroll period of up to 31 days.")
    dates = payable_dates_by_employee(historical_attendance_rows(
        organization_id=organization_id, start_date=start_date, end_date=end_date,
    ))
    pending = dict(Attendance.objects.filter(
        employee__organization_id=organization_id,
        attended_guard__organization_id=organization_id,
        scheduled_guard__organization_id=organization_id,
        employee_id=F("attended_guard_id"),
        present=True, verification_status="pending",
        date__range=(start_date, end_date),
    ).values("employee_id").annotate(count=Count("date", distinct=True)).values_list("employee_id", "count"))
    output = {}
    for salary in SalaryForPeriod.objects.filter(
        employee__organization_id=organization_id,
    ).select_related("employee").order_by("pk"):
        employee = salary.employee
        wage = salary.is_attendance_paid_employee()
        fixed = employee.uses_fixed_monthly_salary
        verified_days = len(dates.get(employee.pk, ()))
        row = {
            "pay_basis": "Daily wage" if wage else "Fixed monthly" if fixed else "Not configured",
            "verified_attendance_days": verified_days,
            "payable_days": verified_days if wage else 0,
            "pending_attendance_days": pending.get(employee.pk, 0),
            "daily_rate": salary.daily_rate if wage else None,
            "preview_basic_salary": None,
            "preview_overtime": None,
            "preview_warning": "",
        }
        if employee.hire_date and employee.hire_date > end_date:
            row["preview_warning"] = "Employee hired after selected period"
        elif (employee.role == "supervisor" and employee.supervisor_pay_basis_effective_from
              and start_date < employee.supervisor_pay_basis_effective_from):
            row["preview_warning"] = "Selected period predates current pay profile; historical review required"
        elif not (wage or fixed):
            row["preview_warning"] = "Pay basis not configured"
        elif not period_matches(salary, start_date, end_date) or (fixed and salary.pay_period != "monthly"):
            row["preview_warning"] = "Selected dates do not match employee pay frequency"
        else:
            salary.run_dates = (start_date, end_date)
            salary.run_shifts = row["payable_days"]
            salary.update_basic_salary()
            row["preview_basic_salary"] = salary.basic_salary
            row["preview_overtime"] = salary.overtime_pay
            if wage and row["pending_attendance_days"]:
                row["preview_warning"] = "Pending attendance excluded; Operations must verify valid records"
        output[salary.pk] = row
    return output
