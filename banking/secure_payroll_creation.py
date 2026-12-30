
from datetime import date

from django.core.exceptions import (
    PermissionDenied,
    ValidationError,
)
from django.db import transaction

from enterprise.authorization import authorize
from enterprise.models import Organization

from webroaster.models import (
    PayrollPeriod,
    PayrollRun,
)

from banking.models import PayrollWorkflow

from banking.payroll_workflow import (
    HR_PAYROLL_ROLE,
    allowed,
    calculate,
    event,
    locked_salaries,
)


def require_permission(user, permission, organization_id):

    decision = authorize(
        user=user,
        permission=permission,
        organization_id=organization_id,
    )

    if not decision.allowed:
        raise PermissionDenied(
            "Organization payroll permission denied."
        )


@transaction.atomic
def create_scoped_payroll(
    *,
    user,
    organization_id,
    name,
    start,
    end,
    salary_ids,
):

    if not user.is_authenticated:
        raise PermissionDenied("Authentication required.")

    from django.contrib.auth import get_user_model
    User = get_user_model()

    actor = User.objects.select_for_update().get(
        pk=user.pk
    )

    if not actor.is_active or not actor.is_staff:
        raise PermissionDenied("Active staff required.")

    if not allowed(actor, HR_PAYROLL_ROLE):
        raise PermissionDenied("Human Resources payroll preparer required.")

    # Lock the authorization records before
    # checking the scoped permissions.

    from enterprise.models import (
        EnterpriseRole,
        UserScopeGrant,
    )

    grants = UserScopeGrant.objects.filter(
        user_id=actor.pk
    )

    group_ids = list(
        grants.values_list("role_id", flat=True)
    )

    list(
        EnterpriseRole.objects.select_for_update()
        .filter(group_id__in=group_ids)
        .order_by("pk")
    )

    list(
        grants.select_for_update().order_by("pk")
    )

    organization = (
        Organization.objects.select_for_update()
        .get(pk=organization_id)
    )

    permissions = (
        "webroaster.add_payrollrun",
        "webroaster.view_payrollrun",
        "webroaster.add_payrollperiod",
        "webroaster.view_payrollperiod",
        "webroaster.view_salary",
        "webroaster.view_employee",
    )

    for permission in permissions:
        require_permission(
            actor, permission, organization.pk
        )

    if (
        not isinstance(start, date)
        or not isinstance(end, date)
        or start > end
    ):
        raise ValidationError("Invalid payroll dates.")

    name = str(name or "").strip()

    if not name or len(name) > 120:
        raise ValidationError("Invalid payroll period name.")

    try:
        ids = [int(value) for value in salary_ids]
    except (TypeError, ValueError):
        raise ValidationError("Invalid salary selection.")

    if (
        not ids
        or any(value <= 0 for value in ids)
        or len(ids) != len(set(ids))
    ):
        raise ValidationError(
            "Select unique, valid salary records."
        )

    # Reject unowned or cross-organization
    # salaries before performing calculation.

    from webroaster.models import Salary

    eligible = set(
        Salary.objects.filter(
            pk__in=ids,
            employee__organization_id=organization.pk,
        ).values_list("pk", flat=True)
    )

    if eligible != set(ids):
        raise PermissionDenied(
            "Invalid organization salary selection."
        )

    salaries = locked_salaries(sorted(ids))

    if len(salaries) != len(ids):
        raise ValidationError(
            "Selected salary records changed."
        )

    if any(
        salary.employee.organization_id != organization.pk
        for salary in salaries
    ):
        raise PermissionDenied(
            "Cross-organization salary selection."
        )

    if PayrollRun.objects.filter(
        organization_id=organization.pk,
        period__start_date__lte=end,
        period__end_date__gte=start,
    ).exists():
        raise ValidationError(
            "An overlapping payroll run already exists."
        )

    period, created = PayrollPeriod.objects.get_or_create(
        organization_id=organization.pk,
        start_date=start,
        end_date=end,
        defaults={"name": name},
    )

    if period.status in {"approved", "paid", "locked"}:
        raise ValidationError("Approved, paid or locked payroll periods cannot be changed.")

    run = PayrollRun.objects.create(
        organization_id=organization.pk,
        period=period,
        status="calculated",
    )

    run.salaries.set(ids)

    workflow = PayrollWorkflow.objects.create(
        run=run,
        period_start=start,
        period_end=end,
        stage="calculated",
    )

    calculate(workflow, salaries)

    run.refresh_from_db()

    lines = list(workflow.lines.all())

    if {line.salary_id for line in lines} != set(ids):
        raise ValidationError(
            "Payroll snapshot membership mismatch."
        )

    if (
        sum(line.gross for line in lines)
        != run.total_gross
        or sum(line.deductions for line in lines)
        != run.total_deductions
        or sum(line.net for line in lines)
        != run.total_net
    ):
        raise ValidationError(
            "Payroll totals reconciliation failed."
        )

    for permission in permissions:
        require_permission(
            actor, permission, organization.pk
        )

    event(
        workflow,
        actor,
        "calculate",
        "Organization-scoped payroll creation.",
    )

    return workflow
