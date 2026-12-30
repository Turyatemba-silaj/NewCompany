from dataclasses import dataclass

from django.core.exceptions import PermissionDenied

from webroaster.models import Advance

from enterprise.authorization import active_user

from enterprise.financial_state_resolution import (
    valid_identifier,
    validate_locked_financial_transition,
)

from enterprise.workflow_authorization import (
    authorize_workflow_action,
)

from enterprise.workflow_execution import (
    lock_workflow_instance,
    validate_locked_instance,
    WorkflowExecutionError,
)

from enterprise.workflow_locks import (
    require_locking_transaction,
)


FINANCIAL_ACTIONS = frozenset({
    "verify",
    "approve",
    "reject",
    "authorize",
    "disburse",
})


class FinancialAuthorizationDenied(PermissionDenied):
    pass


@dataclass(frozen=True)
class FinancialAuthorizationDecision:
    allowed: bool
    reason: str
    instance_id: int | None = None
    advance_id: int | None = None
    revision: int | None = None
    preliminary_passed: bool = False


def deny(reason, **kwargs):
    return FinancialAuthorizationDecision(
        allowed=False,
        reason=reason,
        **kwargs,
    )


def validate_financial_request(
    *,
    instance_id,
    expected_revision,
    action,
    comments,
):
    if not valid_identifier(instance_id):
        raise FinancialAuthorizationDenied(
            "INVALID_WORKFLOW_IDENTIFIER"
        )

    if not valid_identifier(expected_revision):
        raise FinancialAuthorizationDenied(
            "INVALID_WORKFLOW_REVISION"
        )

    if (
        type(action) is not str
        or action not in FINANCIAL_ACTIONS
    ):
        raise FinancialAuthorizationDenied(
            "UNSUPPORTED_FINANCIAL_ACTION"
        )

    if type(comments) is not str or len(comments) > 1000:
        raise FinancialAuthorizationDenied(
            "INVALID_FINANCIAL_COMMENTS"
        )

    if action == "reject" and not comments.strip():
        raise FinancialAuthorizationDenied(
            "REJECTION_REASON_REQUIRED"
        )


def authorize_financial_transition(
    *,
    user,
    instance_id,
    expected_revision,
    action,
    comments="",
):
    require_locking_transaction()

    actor = active_user(user)

    if actor is None:
        return deny(
            "INACTIVE_OR_UNAUTHENTICATED_USER"
        )

    try:
        validate_financial_request(
            instance_id=instance_id,
            expected_revision=expected_revision,
            action=action,
            comments=comments,
        )

        instance = lock_workflow_instance(
            instance_id
        )

        validate_locked_instance(
            instance,
            expected_revision,
        )

    except (
        FinancialAuthorizationDenied,
        WorkflowExecutionError,
    ):
        return deny(
            "INVALID_FINANCIAL_WORKFLOW_REQUEST"
        )

    if instance._state.db != "default":
        return deny(
            "INVALID_WORKFLOW_DATABASE"
        )

    content_type = instance.content_type

    if (
        content_type.app_label != "webroaster"
        or content_type.model != "advance"
        or content_type.model_class() is not Advance
    ):
        return deny(
            "INVALID_FINANCIAL_TARGET_MODEL"
        )

    central = authorize_workflow_action(
        user=actor,
        instance_id=instance.pk,
        expected_revision=expected_revision,
        action=action,
        comments=comments,
    )

    # Only the explicitly recognized preliminary
    # interlock result may proceed to further checks.
    # Unexpected authorization results fail closed.

    if (
        central.allowed
        or not central.preliminary_passed
        or central.reason
        != "WORKFLOW_SECURITY_DEPENDENCIES_PENDING"
    ):
        return deny(
            "CENTRAL_AUTHORIZATION_NOT_READY"
        )

    if (
        central.instance_id != instance.pk
        or central.revision != expected_revision
        or not valid_identifier(central.grant_id)
        or not valid_identifier(central.transition_id)
    ):
        return deny(
            "CENTRAL_AUTHORIZATION_CONTEXT_MISMATCH"
        )

    try:
        resolved, transition = (
            validate_locked_financial_transition(
                advance_id=instance.object_id,
                action=action,
                comments=comments,
            )
        )

    except PermissionDenied:
        return deny(
            "INVALID_PERSISTED_FINANCIAL_TRANSITION"
        )

    if (
        resolved.advance_id != instance.object_id
        or resolved.employee_id
        != instance.subject_employee_id
        or transition.previous_state is not resolved.state
        or transition.action != action
    ):
        return deny(
            "FINANCIAL_CONTEXT_MISMATCH"
        )

    # SECURITY INTERLOCK:
    #
    # Verified actor and beneficiary identity,
    # historical organizational ownership,
    # complete trusted execution history,
    # authorization dependency locks,
    # financial limits and payment evidence
    # remain mandatory before execution.
    #
    # Never return allowed=True at this stage.

    return deny(
        "FINANCIAL_SECURITY_DEPENDENCIES_PENDING",
        instance_id=instance.pk,
        advance_id=resolved.advance_id,
        revision=instance.revision,
        preliminary_passed=True,
    )


def require_financial_authorization(**kwargs):
    decision = authorize_financial_transition(
        **kwargs
    )

    if not decision.allowed:
        raise FinancialAuthorizationDenied(
            "Financial authorization unavailable."
        )

    return decision


def require_recovery_authorization(**kwargs):
    require_locking_transaction()

    # A calculated deduction is not proof of repayment.
    # Recovery execution remains disabled until trusted
    # settlement evidence and approved recovery terms
    # have been integrated.

    raise FinancialAuthorizationDenied(
        "RECOVERY_SECURITY_DEPENDENCIES_PENDING"
    )
