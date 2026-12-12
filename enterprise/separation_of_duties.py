from dataclasses import dataclass
from itertools import combinations

from django.core.exceptions import PermissionDenied
from django.contrib.auth import get_user_model


class SeparationOfDutiesViolation(PermissionDenied):
    pass


PERMISSION_ACTIONS = {
    ("enterprise", "workflowinstance", "submit_workflow"): "submit",
    ("enterprise", "workflowinstance", "verify_workflow"): "verify",
    ("enterprise", "workflowinstance", "review_workflow"): "review",
    ("enterprise", "workflowinstance", "approve_workflow"): "approve",
    ("enterprise", "workflowinstance", "reject_workflow"): "reject",
    ("enterprise", "workflowinstance", "authorize_workflow"): "authorize",
    ("enterprise", "workflowinstance", "disburse_workflow"): "disburse",
    ("enterprise", "workflowinstance", "cancel_workflow"): "cancel",
    ("enterprise", "workflowinstance", "audit_workflow"): "audit",

    ("webroaster", "advance", "verify_advance"): "verify",
    ("webroaster", "advance", "approve_advance"): "approve",
    ("webroaster", "advance", "pay_advance"): "disburse",
}


FINANCIAL_CONTROL_ACTIONS = frozenset({
    "verify",
    "approve",
    "authorize",
    "disburse",
})


STATIC_CONFLICTS = frozenset(
    frozenset(pair)
    for pair in combinations(
        sorted(FINANCIAL_CONTROL_ACTIONS),
        2,
    )
)


DYNAMIC_CONFLICTS = STATIC_CONFLICTS | frozenset({
    frozenset(("submit", "verify")),
    frozenset(("submit", "review")),
    frozenset(("submit", "approve")),
    frozenset(("submit", "reject")),
    frozenset(("submit", "authorize")),
    frozenset(("submit", "disburse")),
    frozenset(("verify", "reject")),
    frozenset(("review", "approve")),
    frozenset(("review", "authorize")),
    frozenset(("review", "disburse")),
})


INDEPENDENT_ACTIONS = frozenset({
    "verify",
    "review",
    "approve",
    "reject",
    "authorize",
    "disburse",
})


VALID_ACTIONS = frozenset(
    PERMISSION_ACTIONS.values()
)


@dataclass(frozen=True)
class SoDDecision:
    allowed: bool
    reason: str


@dataclass(frozen=True)
class HistoricalAction:
    actor_id: int
    action: str
    delegated_from_id: int | None = None


def valid_id(value):
    return type(value) is int and value > 0


def permission_actions(permissions):
    actions = set()

    for permission in permissions:
        identity = (
            permission.content_type.app_label,
            permission.content_type.model,
            permission.codename,
        )

        action = PERMISSION_ACTIONS.get(identity)

        if action:
            actions.add(action)

    return actions


def static_conflicts(actions):
    actions = set(actions)

    return sorted(
        tuple(sorted(pair))
        for pair in STATIC_CONFLICTS
        if pair.issubset(actions)
    )


def validate_role_permissions(permissions):
    conflicts = static_conflicts(
        permission_actions(permissions)
    )

    if conflicts:
        details = "; ".join(
            " / ".join(pair)
            for pair in conflicts
        )

        raise SeparationOfDutiesViolation(
            "Conflicting role permissions: " + details
        )


def scopes_overlap(
    first_organization_id,
    first_branch_id,
    first_department_id,
    second_organization_id,
    second_branch_id,
    second_department_id,
):
    if not valid_id(first_organization_id):
        raise SeparationOfDutiesViolation(
            "Invalid first organization."
        )

    if not valid_id(second_organization_id):
        raise SeparationOfDutiesViolation(
            "Invalid second organization."
        )

    for value in (
        first_branch_id,
        first_department_id,
        second_branch_id,
        second_department_id,
    ):
        if value is not None and not valid_id(value):
            raise SeparationOfDutiesViolation(
                "Invalid organizational scope."
            )

    if first_organization_id != second_organization_id:
        return False

    branch_overlap = (
        first_branch_id is None
        or second_branch_id is None
        or first_branch_id == second_branch_id
    )

    department_overlap = (
        first_department_id is None
        or second_department_id is None
        or first_department_id == second_department_id
    )

    return branch_overlap and department_overlap


def evaluate_action(
    *,
    actor,
    action,
    requested_by_id,
    subject_user_id=None,
    history=(),
    prevent_self_approval=True,
    require_distinct_actor=True,
    delegated_from_id=None,
):
    if not getattr(actor, "is_authenticated", False):
        return SoDDecision(False, "Authentication required.")

    if not valid_id(getattr(actor, "pk", None)):
        return SoDDecision(False, "Invalid actor.")

    if not get_user_model().objects.filter(
        pk=actor.pk,
        is_active=True,
    ).exists():
        return SoDDecision(False, "Inactive or missing actor.")

    if action not in VALID_ACTIONS:
        return SoDDecision(False, "Unknown workflow action.")

    if not valid_id(requested_by_id):
        return SoDDecision(False, "Invalid requester.")

    if subject_user_id is not None:
        if not valid_id(subject_user_id):
            return SoDDecision(False, "Invalid beneficiary.")

    principals = {actor.pk}

    if delegated_from_id is not None:
        if not valid_id(delegated_from_id):
            return SoDDecision(False, "Invalid delegation.")

        if delegated_from_id == actor.pk:
            return SoDDecision(False, "Self-delegation denied.")

        if not get_user_model().objects.filter(
            pk=delegated_from_id,
            is_active=True,
        ).exists():
            return SoDDecision(False, "Inactive delegator.")

        principals.add(delegated_from_id)

    protected_people = {requested_by_id}

    if subject_user_id is not None:
        protected_people.add(subject_user_id)

    if action in INDEPENDENT_ACTIONS:
        if prevent_self_approval or action in FINANCIAL_CONTROL_ACTIONS:
            if principals.intersection(protected_people):
                return SoDDecision(
                    False,
                    "Self-approval or beneficiary conflict.",
                )

    for event in history:
        if not isinstance(event, HistoricalAction):
            return SoDDecision(False, "Invalid workflow history.")

        if not valid_id(event.actor_id):
            return SoDDecision(False, "Invalid historical actor.")

        if event.action not in VALID_ACTIONS:
            return SoDDecision(False, "Invalid historical action.")

        previous_principals = {event.actor_id}

        if event.delegated_from_id is not None:
            if not valid_id(event.delegated_from_id):
                return SoDDecision(False, "Invalid historical delegation.")

            previous_principals.add(
                event.delegated_from_id
            )

        if not principals.intersection(previous_principals):
            continue

        pair = frozenset((action, event.action))

        if pair in DYNAMIC_CONFLICTS:
            return SoDDecision(
                False,
                "Conflicting historical workflow action.",
            )

        if require_distinct_actor:
            if (
                action in INDEPENDENT_ACTIONS
                and event.action in INDEPENDENT_ACTIONS
            ):
                return SoDDecision(
                    False,
                    "An independent workflow actor is required.",
                )

    return SoDDecision(
        True,
        "Separation of duties checks passed.",
    )


def require_separation_of_duties(**kwargs):
    decision = evaluate_action(**kwargs)

    if not decision.allowed:
        raise SeparationOfDutiesViolation(
            decision.reason
        )

    return decision
