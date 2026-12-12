"""
SECURE360 authoritative business ownership foundation.

Internal transaction-bound validation only.

This module does not grant workflow authorization,
register execution handlers or execute financial actions.
"""

from dataclasses import dataclass
from datetime import datetime
from types import MappingProxyType

from django.core.exceptions import PermissionDenied
from django.utils import timezone

from enterprise.models import WorkflowInstance

from enterprise.historical_scope import (
    HistoricalOrganizationalScope,
    resolve_locked_historical_scope,
    validate_employee_identifier,
)

from enterprise.workflow_locks import (
    require_locking_transaction,
)

from enterprise.workflow_execution import (
    lock_workflow_instance,
    validate_locked_instance,
)

from webroaster.models import Advance, Leave


class BusinessOwnershipDenied(PermissionDenied):
    pass


OWNERSHIP_MODELS = MappingProxyType({
    ("webroaster", "advance"): Advance,
    ("webroaster", "leave"): Leave,
})


def deny():

    raise BusinessOwnershipDenied(
        "Authoritative business ownership unavailable."
    )


@dataclass(frozen=True)
class ValidatedBusinessOwnership:

    instance_id: int
    content_type_id: int
    object_id: int
    employee_id: int
    created_at: datetime
    revision: int
    scope: HistoricalOrganizationalScope


def resolve_ownership_model(content_type):

    identity = (
        content_type.app_label,
        content_type.model,
    )

    model = OWNERSHIP_MODELS.get(identity)

    if model is None:
        deny()

    if content_type.model_class() is not model:
        deny()

    return model


def validate_business_timestamp(value):

    if not isinstance(value, datetime):
        deny()

    if timezone.is_naive(value):
        deny()

    if value > timezone.now():
        deny()

    return value


def validate_workflow_scope(*, instance, scope):

    if type(instance) is not WorkflowInstance:
        deny()

    if type(scope) is not HistoricalOrganizationalScope:
        deny()

    if instance.subject_employee_id != scope.employee_id:
        deny()

    if instance.organization_id != scope.organization_id:
        deny()

    if instance.branch_id != scope.branch_id:
        deny()

    if instance.department_id != scope.department_id:
        deny()


def _lock_ownership_context(
    *, instance_id, expected_revision
):

    require_locking_transaction()

    validate_employee_identifier(instance_id)
    validate_employee_identifier(expected_revision)

    instance = lock_workflow_instance(instance_id)

    validate_locked_instance(
        instance,
        expected_revision,
    )

    if instance._state.db != "default":
        deny()

    if instance.policy.status not in (
        "published", "retired"
    ):
        deny()

    if (
        instance.policy.organization_id
        != instance.organization_id
    ):
        deny()

    if (
        instance.policy.target_model_id
        != instance.content_type_id
    ):
        deny()

    model = resolve_ownership_model(
        instance.content_type
    )

    validate_employee_identifier(instance.object_id)

    target = (
        model._base_manager.using("default")
        .select_for_update()
        .filter(pk=instance.object_id)
        .first()
    )

    if target is None:
        deny()

    if type(target) is not model:
        deny()

    if target.pk != instance.object_id:
        deny()

    if target._state.db != "default":
        deny()

    employee_id = validate_employee_identifier(
        target.employee_id
    )

    created_at = validate_business_timestamp(
        target.created_at
    )

    if instance.subject_employee_id != employee_id:
        deny()


    return instance, target, employee_id, created_at



def _validate_locked_ownership_context(
    *, instance, target, employee_id, created_at
):

    require_locking_transaction()

    scope = resolve_locked_historical_scope(
        employee_id=employee_id,
        effective_date=created_at,
    )

    validate_workflow_scope(
        instance=instance,
        scope=scope,
    )

    return ValidatedBusinessOwnership(
        instance_id=instance.pk,
        content_type_id=instance.content_type_id,
        object_id=target.pk,
        employee_id=employee_id,
        created_at=created_at,
        revision=instance.revision,
        scope=scope,
    )

def resolve_locked_business_ownership(
    *, instance_id, expected_revision
):

    instance, target, employee_id, created_at = (
        _lock_ownership_context(
            instance_id=instance_id,
            expected_revision=expected_revision,
        )
    )

    return _validate_locked_ownership_context(
        instance=instance,
        target=target,
        employee_id=employee_id,
        created_at=created_at,
    )

