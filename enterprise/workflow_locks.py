from dataclasses import replace

from django.db import connections
from django.core.exceptions import PermissionDenied

from enterprise.authorization import valid_identifier

from enterprise.workflow_authorization import (
    ACTION_PERMISSIONS,
)

from enterprise.workflow_execution import (
    lock_workflow_instance,
    validate_locked_instance,
)

from enterprise.workflow_targets import (
    resolve_business_target,
    validate_target_model,
)


class BusinessLockDenied(PermissionDenied):
    pass


def require_locking_transaction():

    connection = connections["default"]

    if not connection.in_atomic_block:
        raise BusinessLockDenied(
            "ACTIVE_TRANSACTION_REQUIRED"
        )

    if not connection.features.supports_transactions:
        raise BusinessLockDenied(
            "TRANSACTIONS_NOT_SUPPORTED"
        )

    if not connection.features.has_select_for_update:
        raise BusinessLockDenied(
            "ROW_LOCKING_NOT_SUPPORTED"
        )

    if connection.needs_rollback:
        raise BusinessLockDenied(
            "TRANSACTION_REQUIRES_ROLLBACK"
        )

    return connection


def lock_business_target(
    *,
    instance_id,
    action,
    expected_revision,
):
    """
    Internal transaction-bound locking service.

    Lock order:
        1. Workflow instance.
        2. Business target.

    The caller must maintain the transaction
    throughout validation and execution.

    This service does not authorize or execute
    business actions.
    """

    require_locking_transaction()

    if not valid_identifier(instance_id):
        raise BusinessLockDenied(
            "INVALID_WORKFLOW_IDENTIFIER"
        )

    if not valid_identifier(expected_revision):
        raise BusinessLockDenied(
            "INVALID_WORKFLOW_REVISION"
        )

    if (
        type(action) is not str
        or action not in ACTION_PERMISSIONS
    ):
        raise BusinessLockDenied(
            "INVALID_WORKFLOW_ACTION"
        )

    instance = lock_workflow_instance(
        instance_id
    )

    if instance._state.db != "default":
        raise BusinessLockDenied(
            "INVALID_WORKFLOW_DATABASE"
        )

    validate_locked_instance(
        instance,
        expected_revision,
    )

    resolved = resolve_business_target(
        instance_id=instance_id,
        action=action,
    )

    if (
        resolved.instance_id != instance.pk
        or resolved.revision != instance.revision
        or resolved.policy_id != instance.policy_id
        or resolved.content_type_id != instance.content_type_id
        or resolved.object_id != instance.object_id
        or resolved.organization_id != instance.organization_id
        or resolved.branch_id != instance.branch_id
        or resolved.department_id != instance.department_id
    ):
        raise BusinessLockDenied(
            "WORKFLOW_TARGET_CHANGED"
        )

    model = validate_target_model(
        app_label=resolved.identity.app_label,
        model_name=resolved.identity.model_name,
    )

    target = (
        model._base_manager
        .using("default")
        .select_for_update()
        .filter(pk=resolved.object_id)
        .first()
    )

    if target is None:
        raise BusinessLockDenied(
            "BUSINESS_TARGET_NOT_FOUND"
        )

    if (
        type(target) is not model
        or target.pk != resolved.object_id
        or target._state.db != "default"
    ):
        raise BusinessLockDenied(
            "BUSINESS_TARGET_IDENTITY_MISMATCH"
        )

    return replace(
        resolved,
        target=target,
    )
