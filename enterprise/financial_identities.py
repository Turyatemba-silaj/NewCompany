from dataclasses import dataclass

from django.core.exceptions import PermissionDenied
from django.utils import timezone

from enterprise.models import EmployeeIdentity

from enterprise.identity_services import (
    valid_identifier,
    lock_identity_users,
    lock_identity_employee,
    validate_resolved_identity,
)

from enterprise.workflow_locks import (
    require_locking_transaction,
)


MAX_FINANCIAL_IDENTITIES = 16


class FinancialIdentityDenied(PermissionDenied):
    pass


@dataclass(frozen=True)
class VerifiedFinancialIdentity:
    identity_id: int
    employee_id: int
    user_id: int


def deny():
    raise FinancialIdentityDenied(
        "Financial identity verification failed."
    )


def normalize_identifiers(values):
    if type(values) not in (tuple, list):
        deny()

    if len(values) > MAX_FINANCIAL_IDENTITIES:
        deny()

    if any(
        not valid_identifier(value)
        for value in values
    ):
        deny()

    return tuple(sorted(set(values)))


def resolve_locked_financial_identities(
    *,
    user_ids=(),
    employee_ids=(),
):
    require_locking_transaction()

    requested_users = normalize_identifiers(
        user_ids
    )

    requested_employees = normalize_identifiers(
        employee_ids
    )

    if not requested_users and not requested_employees:
        deny()

    from django.db.models import Q

    references = list(
        EmployeeIdentity.objects.using("default")
        .filter(
            Q(user_id__in=requested_users)
            | Q(employee_id__in=requested_employees)
        )
        .order_by("pk")
        .values("pk", "user_id", "employee_id")
    )

    if not references:
        deny()

    if len(references) > MAX_FINANCIAL_IDENTITIES:
        deny()

    reference_users = {
        row["user_id"]
        for row in references
    }

    reference_employees = {
        row["employee_id"]
        for row in references
    }

    if not set(requested_users).issubset(
        reference_users
    ):
        deny()

    if not set(requested_employees).issubset(
        reference_employees
    ):
        deny()

    if len(reference_users) != len(references):
        deny()

    if len(reference_employees) != len(references):
        deny()

    # Acquire every user lock before employee locks.

    users = lock_identity_users(
        *sorted(reference_users)
    )

    employees = {}

    for employee_id in sorted(reference_employees):
        employees[employee_id] = (
            lock_identity_employee(employee_id)
        )

    # Acquire identity locks in primary-key order.

    results = []

    for reference in references:

        identity = (
            EmployeeIdentity.objects.using("default")
            .select_for_update()
            .filter(pk=reference["pk"])
            .first()
        )

        if identity is None:
            deny()

        if identity.user_id != reference["user_id"]:
            deny()

        if (
            identity.employee_id
            != reference["employee_id"]
        ):
            deny()

        user = users[identity.user_id]
        employee = employees[identity.employee_id]

        if not user.is_active:
            deny()

        if employee.status != "active":
            deny()

        if not identity.is_active:
            deny()

        if identity.verified_by_id is None:
            deny()

        if identity.verified_at is None:
            deny()

        if identity.verified_at > timezone.now():
            deny()

        if identity.revoked_by_id is not None:
            deny()

        if identity.revoked_at is not None:
            deny()

        if identity.revocation_reason:
            deny()

        identity.user = user
        identity.employee = employee

        validate_resolved_identity(identity)

        results.append(
            VerifiedFinancialIdentity(
                identity_id=identity.pk,
                employee_id=identity.employee_id,
                user_id=identity.user_id,
            )
        )

    return tuple(results)


def require_independent_financial_actor(
    *,
    actor,
    protected_identities,
):
    require_locking_transaction()

    if type(actor) is not VerifiedFinancialIdentity:
        deny()

    if type(protected_identities) not in (tuple, list):
        deny()

    if not protected_identities:
        deny()

    if len(protected_identities) > MAX_FINANCIAL_IDENTITIES:
        deny()

    for identity in (actor, *protected_identities):

        if type(identity) is not VerifiedFinancialIdentity:
            deny()

        if not all(
            valid_identifier(value)
            for value in (
                identity.identity_id,
                identity.employee_id,
                identity.user_id,
            )
        ):
            deny()

    # This is a structural independence check only.
    # The caller must supply identities obtained from
    # the trusted resolver in the current transaction.

    for identity in protected_identities:

        if actor.identity_id == identity.identity_id:
            deny()

        if actor.employee_id == identity.employee_id:
            deny()

        if actor.user_id == identity.user_id:
            deny()

    return True
