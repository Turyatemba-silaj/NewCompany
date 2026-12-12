"""
SECURE360 historical organizational scope resolution.

Internal read-only resolution foundation.
This module does not grant authorization or execute
business transactions.
"""

from dataclasses import dataclass
from datetime import date, datetime

from django.core.exceptions import PermissionDenied
from django.db.models import Q
from django.utils import timezone

from enterprise.models import EmployeeAssignment
from enterprise.scope_resolvers import OrganizationalScope


class HistoricalScopeDenied(PermissionDenied):
    pass


def deny():

    raise HistoricalScopeDenied(
        "Historical organizational scope unavailable."
    )


@dataclass(frozen=True)
class HistoricalOrganizationalScope:

    employee_id: int
    assignment_id: int
    organization_id: int
    branch_id: int
    department_id: int
    effective_date: date
    assignment_start: date
    assignment_end: date | None

    def as_scope(self):

        return OrganizationalScope(
            organization_id=self.organization_id,
            branch_id=self.branch_id,
            department_id=self.department_id,
        )

    def as_kwargs(self):

        return self.as_scope().as_kwargs()


def validate_employee_identifier(value):

    if (
        type(value) is not int
        or value <= 0
        or value > 9223372036854775807
    ):
        deny()

    return value


def normalize_effective_date(value):

    if isinstance(value, datetime):

        if timezone.is_naive(value):
            deny()

        value = timezone.localdate(
            value,
            timezone.get_default_timezone(),
        )

    elif type(value) is not date:

        deny()

    if value > timezone.localdate(
        timezone=timezone.get_default_timezone()
    ):
        deny()

    return value


def historical_assignment_queryset(
    *, employee_id, effective_date
):

    employee_id = validate_employee_identifier(
        employee_id
    )

    effective_date = normalize_effective_date(
        effective_date
    )

    return (
        EmployeeAssignment.objects.using("default")
        .filter(
            employee_id=employee_id,
            start_date__lte=effective_date,
        )
        .filter(
            Q(end_date__isnull=True)
            | Q(end_date__gte=effective_date)
        )
        .order_by("start_date", "pk")
    )


def validate_historical_assignment(
    *, assignment, employee_id, effective_date
):

    if type(assignment) is not EmployeeAssignment:
        deny()

    if assignment.pk is None:
        deny()

    if assignment.employee_id != employee_id:
        deny()

    if assignment.start_date > effective_date:
        deny()

    if assignment.end_date is not None:

        if assignment.end_date < assignment.start_date:
            deny()

        if assignment.end_date < effective_date:
            deny()

    if assignment.is_current:

        if assignment.end_date is not None:
            deny()

    elif assignment.end_date is None:

        deny()

    if (
        assignment.branch.organization_id
        != assignment.department.organization_id
    ):
        deny()

    return HistoricalOrganizationalScope(
        employee_id=assignment.employee_id,
        assignment_id=assignment.pk,
        organization_id=assignment.branch.organization_id,
        branch_id=assignment.branch_id,
        department_id=assignment.department_id,
        effective_date=effective_date,
        assignment_start=assignment.start_date,
        assignment_end=assignment.end_date,
    )


def resolve_historical_employee_scope(
    *, employee_id, effective_date
):

    employee_id = validate_employee_identifier(
        employee_id
    )

    effective_date = normalize_effective_date(
        effective_date
    )

    assignments = list(
        historical_assignment_queryset(
            employee_id=employee_id,
            effective_date=effective_date,
        ).select_related(
            "branch",
            "department",
        )[:2]
    )

    # Reject both missing and ambiguous assignments.
    if len(assignments) != 1:
        deny()

    return validate_historical_assignment(
        assignment=assignments[0],
        employee_id=employee_id,
        effective_date=effective_date,
    )


# SECURE360 transaction-bound historical scope.

from enterprise.models import (
    Organization,
    Branch,
    Department,
)

from enterprise.workflow_locks import (
    require_locking_transaction,
)

from enterprise.identity_services import (
    lock_identity_employee,
)


def lock_scope_record(model, record_id):
    """
    Protect organizational reference records using
    PostgreSQL shared row locks.

    Concurrent readers may proceed while conflicting
    updates and deletions remain blocked.

    The caller must retain the surrounding transaction.
    """

    connection = require_locking_transaction()

    validate_employee_identifier(record_id)

    if model not in (
        Organization,
        Branch,
        Department,
    ):
        deny()

    if connection.vendor != "postgresql":
        deny()

    table = connection.ops.quote_name(
        model._meta.db_table
    )

    column = connection.ops.quote_name(
        model._meta.pk.column
    )

    with connection.cursor() as cursor:

        cursor.execute(
            f"SELECT {column} FROM {table} "
            f"WHERE {column} = %s FOR SHARE",
            [record_id],
        )

        row = cursor.fetchone()

    if row is None or row[0] != record_id:
        deny()

    record = (
        model.objects.using("default")
        .filter(pk=record_id)
        .first()
    )

    if record is None:
        deny()

    return record


def _resolve_locked_historical_scope(
    *, employee_id, effective_date, require_active
):

    require_locking_transaction()

    employee_id = validate_employee_identifier(
        employee_id
    )

    effective_date = normalize_effective_date(
        effective_date
    )

    # Synchronize with the employee transfer service.
    employee = lock_identity_employee(employee_id)

    # Do not filter out inactive organizational units:
    # historical ownership must remain identifiable.

    assignments = list(
        historical_assignment_queryset(
            employee_id=employee.pk,
            effective_date=effective_date,
        )
        .select_for_update()
        [:2]
    )

    if len(assignments) != 1:
        deny()

    assignment = assignments[0]

    branch = lock_scope_record(
        Branch,
        assignment.branch_id,
    )

    department = lock_scope_record(
        Department,
        assignment.department_id,
    )

    if branch.organization_id != department.organization_id:
        deny()

    organization = lock_scope_record(
        Organization,
        branch.organization_id,
    )

    if organization.pk != branch.organization_id:
        deny()

    # Use the freshly locked organizational records.

    if require_active and not (
        branch.is_active
        and department.is_active
        and organization.is_active
    ):
        deny()

    assignment.branch = branch
    assignment.department = department

    return validate_historical_assignment(
        assignment=assignment,
        employee_id=employee.pk,
        effective_date=effective_date,
    )


def resolve_locked_historical_scope(
    *, employee_id, effective_date
):

    return _resolve_locked_historical_scope(
        employee_id=employee_id,
        effective_date=effective_date,
        require_active=False,
    )


def require_active_historical_scope(
    *, employee_id, effective_date
):

    return _resolve_locked_historical_scope(
        employee_id=employee_id,
        effective_date=effective_date,
        require_active=True,
    )
