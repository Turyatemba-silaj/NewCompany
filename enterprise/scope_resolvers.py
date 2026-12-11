from dataclasses import dataclass

from django.core.exceptions import PermissionDenied

from enterprise.models import (
    Organization,
    Branch,
    Department,
    EmployeeAssignment,
)


@dataclass(frozen=True)
class OrganizationalScope:

    organization_id: int
    branch_id: int | None = None
    department_id: int | None = None

    def as_kwargs(self):

        return {
            "organization_id": self.organization_id,
            "branch_id": self.branch_id,
            "department_id": self.department_id,
        }


def validate_identifier(value):

    if type(value) is not int or value <= 0:
        raise PermissionDenied(
            "Invalid organizational identifier."
        )

    return value


def resolve_organization_scope(organization_id):

    validate_identifier(organization_id)

    organization = Organization.objects.filter(
        pk=organization_id,
        is_active=True
    ).first()

    if organization is None:
        raise PermissionDenied(
            "Organizational scope unavailable."
        )

    return OrganizationalScope(
        organization_id=organization.pk
    )


def resolve_branch_scope(branch_id):

    validate_identifier(branch_id)

    branch = Branch.objects.filter(
        pk=branch_id,
        is_active=True,
        organization__is_active=True
    ).first()

    if branch is None:
        raise PermissionDenied(
            "Branch scope unavailable."
        )

    return OrganizationalScope(
        organization_id=branch.organization_id,
        branch_id=branch.pk
    )


def resolve_department_scope(department_id):

    validate_identifier(department_id)

    department = Department.objects.filter(
        pk=department_id,
        is_active=True,
        organization__is_active=True
    ).first()

    if department is None:
        raise PermissionDenied(
            "Department scope unavailable."
        )

    return OrganizationalScope(
        organization_id=department.organization_id,
        department_id=department.pk
    )


def resolve_employee_scope(employee_id):

    validate_identifier(employee_id)

    assignments = list(
        EmployeeAssignment.objects.filter(
            employee_id=employee_id,
            is_current=True,
            end_date__isnull=True,
            branch__is_active=True,
            department__is_active=True,
            branch__organization__is_active=True,
            department__organization__is_active=True
        ).select_related(
            "branch",
            "department"
        )[:2]
    )

    if len(assignments) != 1:
        raise PermissionDenied(
            "Employee organizational scope unavailable."
        )

    assignment = assignments[0]

    if (
        assignment.branch.organization_id
        != assignment.department.organization_id
    ):
        raise PermissionDenied(
            "Inconsistent employee organizational scope."
        )

    from django.utils import timezone

    if assignment.start_date > timezone.localdate():
        raise PermissionDenied(
            "Employee assignment is not yet effective."
        )

    return OrganizationalScope(
        organization_id=assignment.branch.organization_id,
        branch_id=assignment.branch_id,
        department_id=assignment.department_id
    )
