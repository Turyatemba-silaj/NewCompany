"""
SECURE360 trusted business beneficiary resolution.

Internal transaction-bound security foundation.

This module does not authorize workflow actions,
register execution handlers or execute payments.
"""

from dataclasses import dataclass

from django.core.exceptions import PermissionDenied

from enterprise.business_ownership import (
    ValidatedBusinessOwnership,
    _lock_ownership_context,
    _validate_locked_ownership_context,
)

from enterprise.historical_scope import (
    validate_employee_identifier,
)

from enterprise.identity_services import (
    resolve_locked_identity,
)


from enterprise.workflow_locks import (
    require_locking_transaction,
)


class BusinessBeneficiaryDenied(PermissionDenied):
    pass


def deny():

    raise BusinessBeneficiaryDenied(
        "Verified business beneficiary unavailable."
    )


@dataclass(frozen=True)
class TrustedBusinessBeneficiary:

    instance_id: int
    employee_id: int
    user_id: int
    identity_id: int
    revision: int
    ownership: ValidatedBusinessOwnership


def resolve_locked_business_beneficiary(
    *, instance_id, expected_revision
):

    require_locking_transaction()

    validate_employee_identifier(instance_id)
    validate_employee_identifier(expected_revision)

    # Lock order:
    # workflow -> business record -> user -> employee
    # -> identity -> historical assignment -> scope.

    instance, target, employee_id, created_at = (
        _lock_ownership_context(
            instance_id=instance_id,
            expected_revision=expected_revision,
        )
    )

    # Resolve verified identity before historical scope.
    identity = resolve_locked_identity(
        employee_id=employee_id,
    )

    if identity.employee_id != employee_id:
        deny()

    if not identity.is_active:
        deny()

    validate_employee_identifier(identity.pk)
    validate_employee_identifier(identity.user_id)

    # The workflow, target and employee rows are
    # already locked within this transaction.

    ownership = _validate_locked_ownership_context(
        instance=instance,
        target=target,
        employee_id=employee_id,
        created_at=created_at,
    )

    if type(ownership) is not ValidatedBusinessOwnership:
        deny()

    if ownership.instance_id != instance.pk:
        deny()

    if ownership.object_id != target.pk:
        deny()

    if ownership.content_type_id != instance.content_type_id:
        deny()

    if ownership.employee_id != identity.employee_id:
        deny()

    if ownership.created_at != created_at:
        deny()

    if ownership.revision != expected_revision:
        deny()

    if ownership.scope.employee_id != employee_id:
        deny()

    return TrustedBusinessBeneficiary(
        instance_id=instance.pk,
        employee_id=employee_id,
        user_id=identity.user_id,
        identity_id=identity.pk,
        revision=instance.revision,
        ownership=ownership,
    )
