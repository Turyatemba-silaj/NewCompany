from dataclasses import dataclass

from django.core.exceptions import PermissionDenied
from django.db import connection, transaction

from enterprise.models import WorkflowInstance

from enterprise.authorization import (
    active_user,
    valid_identifier,
)

from enterprise.workflow_authorization import (
    ACTION_PERMISSIONS,
    authorize_workflow_action,
)


class WorkflowExecutionError(Exception):
    pass


class WorkflowNotFound(WorkflowExecutionError):
    pass


class WorkflowRevisionConflict(WorkflowExecutionError):
    pass


class WorkflowStateConflict(WorkflowExecutionError):
    pass


class WorkflowExecutionUnavailable(WorkflowExecutionError):
    pass


class WorkflowExecutionDenied(PermissionDenied):

    def __init__(self, reason):
        self.reason = reason
        super().__init__("Workflow execution denied.")


@dataclass(frozen=True)
class WorkflowExecutionResult:

    executed: bool
    instance_id: int
    previous_revision: int
    current_revision: int
    status: str


def validate_execution_request(
    *,
    instance_id,
    action,
    expected_revision,
    comments,
):

    if not valid_identifier(instance_id):
        raise WorkflowExecutionError(
            "INVALID_WORKFLOW_INSTANCE"
        )

    if not valid_identifier(expected_revision):
        raise WorkflowExecutionError(
            "INVALID_WORKFLOW_REVISION"
        )

    if (
        not isinstance(action, str)
        or action not in ACTION_PERMISSIONS
    ):
        raise WorkflowExecutionError(
            "INVALID_WORKFLOW_ACTION"
        )

    if not isinstance(comments, str):
        raise WorkflowExecutionError(
            "INVALID_COMMENTS"
        )

    if len(comments) > 10000:
        raise WorkflowExecutionError(
            "COMMENTS_TOO_LONG"
        )


def lock_workflow_instance(instance_id):

    if not connection.in_atomic_block:
        raise WorkflowExecutionError(
            "ATOMIC_TRANSACTION_REQUIRED"
        )

    if not connection.features.has_select_for_update:
        raise WorkflowExecutionUnavailable(
            "DATABASE_ROW_LOCKING_UNAVAILABLE"
        )

    instance = (
        WorkflowInstance.objects
        .select_for_update()
        .filter(pk=instance_id)
        .first()
    )

    if instance is None:
        raise WorkflowNotFound(
            "WORKFLOW_NOT_FOUND"
        )

    return instance


def validate_locked_instance(
    instance,
    expected_revision,
):

    if instance.status != "active":
        raise WorkflowStateConflict(
            "WORKFLOW_NOT_ACTIVE"
        )

    if instance.revision != expected_revision:
        raise WorkflowRevisionConflict(
            "STALE_WORKFLOW_REVISION"
        )

    if instance.current_stage_id is None:
        raise WorkflowStateConflict(
            "MISSING_WORKFLOW_STAGE"
        )


@transaction.atomic
def execute_workflow_action(
    *,
    user,
    instance_id,
    action,
    expected_revision,
    comments="",
):

    actor = active_user(user)

    if actor is None:
        raise WorkflowExecutionDenied(
            "INACTIVE_OR_UNAUTHENTICATED_USER"
        )

    validate_execution_request(
        instance_id=instance_id,
        action=action,
        expected_revision=expected_revision,
        comments=comments,
    )

    instance = lock_workflow_instance(
        instance_id
    )

    validate_locked_instance(
        instance,
        expected_revision,
    )

    # Revalidate authorization after acquiring
    # the workflow instance row lock.

    decision = authorize_workflow_action(
        user=actor,
        instance_id=instance.pk,
        action=action,
        expected_revision=expected_revision,
        comments=comments,
    )

    if not decision.allowed:
        raise WorkflowExecutionDenied(
            decision.reason
        )

    # SECURITY INTERLOCK:
    #
    # Business handlers, trusted audit history,
    # beneficiary mapping, financial thresholds,
    # idempotency records and authorization-state
    # locking must be integrated before execution.
    #
    # Never execute a business transaction merely
    # because preliminary authorization succeeded.

    raise WorkflowExecutionUnavailable(
        "TRANSACTIONAL_EXECUTION_DEPENDENCIES_PENDING"
    )
