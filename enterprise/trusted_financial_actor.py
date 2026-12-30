"""Transaction-bound financial actor foundation."""

from dataclasses import dataclass

from django.core.exceptions import PermissionDenied

from enterprise.financial_identities import (
    resolve_locked_financial_identities,
)

from enterprise.financial_permission_locks import (
    lock_financial_permission,
)

from enterprise.workflow_locks import (
    require_locking_transaction,
)


@dataclass(frozen=True, slots=True)
class FinancialActorContext:
    user_id: int
    employee_id: int
    identity_id: int
    organization_id: int
    permission: str
    grant_id: int


def resolve_financial_actor(
    *,
    user,
    organization_id,
    permission,
):
    connection = require_locking_transaction()

    if connection.vendor != "postgresql":
        raise PermissionDenied(
            "PostgreSQL transaction required."
        )

    if not getattr(user, "is_authenticated", False):
        raise PermissionDenied(
            "Authentication required."
        )

    user_id = getattr(user, "pk", None)

    if type(user_id) is not int or user_id <= 0:
        raise PermissionDenied(
            "Invalid financial actor."
        )

    if (
        type(organization_id) is not int
        or organization_id <= 0
    ):
        raise PermissionDenied(
            "Organization required."
        )

    identities = resolve_locked_financial_identities(
        user_ids=(user_id,),
    )

    if len(identities) != 1:
        raise PermissionDenied(
            "Financial identity unavailable."
        )

    identity = identities[0]

    if identity.user_id != user_id:
        raise PermissionDenied(
            "Financial identity mismatch."
        )

    decision = lock_financial_permission(
        user=user,
        permission=permission,
        organization_id=organization_id,
    )

    if not decision.allowed or not decision.grant_id:
        raise PermissionDenied(
            "Financial authorization denied."
        )

    return FinancialActorContext(
        user_id=identity.user_id,
        employee_id=identity.employee_id,
        identity_id=identity.identity_id,
        organization_id=organization_id,
        permission=permission,
        grant_id=decision.grant_id,
    )
