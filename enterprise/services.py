from datetime import timedelta

from django.core.exceptions import ValidationError, PermissionDenied
from django.db import transaction
from django.utils import timezone

from enterprise.models import (
    Branch,
    Department,
    EmployeeAssignment,
)
from webroaster.models import Employee


@transaction.atomic
def assign_employee(
    *,
    employee_id,
    branch_id,
    department_id,
    effective_date,
    actor,
    reason,
):

    if not actor.is_authenticated or not actor.is_active:
        raise PermissionDenied

    if not actor.is_superuser:
        raise PermissionDenied

    reason = (reason or "").strip()

    if not reason:
        raise ValidationError(
            "An assignment or transfer reason is required."
        )

    if effective_date > timezone.localdate():
        raise ValidationError(
            "Future-dated assignments are not yet supported."
        )

    employee = Employee.objects.select_for_update().get(
        pk=employee_id
    )

    branch = Branch.objects.select_related(
        "organization"
    ).get(pk=branch_id)

    department = Department.objects.select_related(
        "organization"
    ).get(pk=department_id)

    if not branch.is_active:
        raise ValidationError("The selected branch is inactive.")

    if not department.is_active:
        raise ValidationError("The selected department is inactive.")

    if not branch.organization.is_active:
        raise ValidationError("The organization is inactive.")

    if branch.organization_id != department.organization_id:
        raise ValidationError(
            "Branch and department belong to different organizations."
        )

    assignments = EmployeeAssignment.objects.filter(
        employee=employee
    )

    current = assignments.filter(
        is_current=True
    ).first()

    if current:

        if current.branch.organization_id != branch.organization_id:
            raise ValidationError(
                "Cross-organization transfers are not supported."
            )

        if (
            current.branch_id == branch.pk
            and current.department_id == department.pk
        ):
            raise ValidationError(
                "Employee is already assigned to this branch and department."
            )

        if effective_date <= current.start_date:
            raise ValidationError(
                "Transfer date must follow the current assignment start date."
            )

    if assignments.filter(
        is_current=False,
        end_date__gte=effective_date
    ).exists():
        raise ValidationError(
            "The proposed assignment overlaps historical records."
        )

    if current:

        current.end_date = effective_date - timedelta(days=1)
        current.is_current = False

        current.full_clean()

        current.save(
            update_fields=[
                "end_date",
                "is_current",
                "updated_at",
            ]
        )

    assignment = EmployeeAssignment(
        employee=employee,
        branch=branch,
        department=department,
        start_date=effective_date,
        is_current=True,
        assignment_reason=reason,
        assigned_by=actor,
    )

    assignment.full_clean()
    assignment.save()

    return assignment
