from dataclasses import dataclass

from django.core.exceptions import PermissionDenied

from enterprise.models import (
    WorkflowInstance,
    WorkflowTransition,
)

from enterprise.authorization import (
    active_user,
    valid_identifier,
)

from enterprise.role_services import (
    available_role_permissions,
)

from enterprise.scoped_queries import eligible_grants

from enterprise.separation_of_duties import (
    evaluate_action,
    permission_actions,
    static_conflicts,
)

from django.db.models import Q


ACTION_PERMISSIONS = {
    "submit": "submit_workflow",
    "verify": "verify_workflow",
    "review": "review_workflow",
    "approve": "approve_workflow",
    "reject": "reject_workflow",
    "authorize": "authorize_workflow",
    "disburse": "disburse_workflow",
    "cancel": "cancel_workflow",
}


@dataclass(frozen=True)
class WorkflowAuthorizationDecision:
    allowed: bool
    reason: str
    instance_id: int | None = None
    transition_id: int | None = None
    grant_id: int | None = None
    revision: int | None = None
    preliminary_passed: bool = False


def deny(reason, **kwargs):
    return WorkflowAuthorizationDecision(
        allowed=False,
        reason=reason,
        **kwargs,
    )


def scoped_grants_for_instance(
    actor,
    instance,
    permission,
):

    grants = eligible_grants(
        actor,
        "enterprise." + permission.codename,
    ).filter(
        organization_id=instance.organization_id,
    )

    if instance.branch_id is None:
        grants = grants.filter(branch__isnull=True)
    else:
        grants = grants.filter(
            Q(branch__isnull=True)
            | Q(branch_id=instance.branch_id)
        )

    if instance.department_id is None:
        grants = grants.filter(department__isnull=True)
    else:
        grants = grants.filter(
            Q(department__isnull=True)
            | Q(department_id=instance.department_id)
        )

    return grants


def authorize_workflow_action(
    *,
    user,
    instance_id,
    action,
    expected_revision,
    comments="",
):

    actor = active_user(user)

    if actor is None:
        return deny("INACTIVE_OR_UNAUTHENTICATED_USER")

    if not valid_identifier(instance_id):
        return deny("INVALID_WORKFLOW_INSTANCE")

    if not valid_identifier(expected_revision):
        return deny("INVALID_REVISION")

    if not isinstance(action, str):
        return deny("INVALID_ACTION")

    if action not in ACTION_PERMISSIONS:
        return deny("UNSUPPORTED_WORKFLOW_ACTION")

    if not isinstance(comments, str):
        return deny("INVALID_COMMENTS")

    if len(comments) > 10000:
        return deny("COMMENTS_TOO_LONG")

    instance = (
        WorkflowInstance.objects.select_related(
            "policy",
            "content_type",
            "organization",
            "branch",
            "department",
            "current_stage",
            "current_stage__responsible_role",
            "current_stage__required_permission",
            "current_stage__required_permission__content_type",
        )
        .filter(pk=instance_id)
        .first()
    )

    if instance is None:
        return deny("WORKFLOW_NOT_FOUND")

    if instance.status != "active":
        return deny("WORKFLOW_NOT_ACTIVE")

    if instance.revision != expected_revision:
        return deny("STALE_WORKFLOW_REVISION")

    policy = instance.policy
    stage = instance.current_stage

    if policy.status not in ("published", "retired"):
        return deny("INVALID_WORKFLOW_POLICY")

    if policy.organization_id != instance.organization_id:
        return deny("POLICY_ORGANIZATION_MISMATCH")

    if policy.target_model_id != instance.content_type_id:
        return deny("POLICY_TARGET_MISMATCH")

    if not instance.organization.is_active:
        return deny("INACTIVE_ORGANIZATION")

    if instance.branch_id is not None:
        if (
            not instance.branch.is_active
            or instance.branch.organization_id
            != instance.organization_id
        ):
            return deny("INVALID_BRANCH_SCOPE")

    if instance.department_id is not None:
        if (
            not instance.department.is_active
            or instance.department.organization_id
            != instance.organization_id
        ):
            return deny("INVALID_DEPARTMENT_SCOPE")

    if stage is None:
        return deny("MISSING_WORKFLOW_STAGE")

    if stage.policy_id != policy.pk:
        return deny("INVALID_WORKFLOW_STAGE")

    target_model = instance.content_type.model_class()

    if target_model is None:
        return deny("INVALID_TARGET_MODEL")

    if not target_model._base_manager.filter(
        pk=instance.object_id
    ).exists():
        return deny("WORKFLOW_TARGET_NOT_FOUND")

    transition = (
        WorkflowTransition.objects.select_related(
            "to_stage"
        )
        .filter(
            policy_id=policy.pk,
            from_stage_id=stage.pk,
            action=action,
        )
        .first()
    )

    if transition is None:
        return deny("TRANSITION_NOT_PERMITTED")

    if transition.outcome == "continue":

        if transition.to_stage is None:
            return deny("MISSING_DESTINATION_STAGE")

        if transition.to_stage.policy_id != policy.pk:
            return deny("INVALID_DESTINATION_POLICY")

        if transition.to_stage.sequence <= stage.sequence:
            return deny("INVALID_TRANSITION_SEQUENCE")

    elif transition.outcome in (
        "completed", "rejected", "cancelled"
    ):

        if transition.to_stage_id is not None:
            return deny("INVALID_TERMINAL_TRANSITION")

    else:
        return deny("INVALID_TRANSITION_OUTCOME")

    if action == "reject":
        if transition.outcome != "rejected":
            return deny("INVALID_REJECTION_OUTCOME")

    elif transition.outcome == "rejected":
        return deny("REJECTION_ACTION_REQUIRED")

    if action == "cancel":
        if transition.outcome != "cancelled":
            return deny("INVALID_CANCELLATION_OUTCOME")

    elif transition.outcome == "cancelled":
        return deny("CANCELLATION_ACTION_REQUIRED")

    if (
        stage.require_comments
        or transition.require_comments
        or action in ("reject", "cancel")
    ) and not comments.strip():
        return deny("COMMENTS_REQUIRED")

    responsible_role = stage.responsible_role

    if not responsible_role.is_active:
        return deny("RESPONSIBLE_ROLE_INACTIVE")

    permission = stage.required_permission

    if (
        permission.content_type.app_label != "enterprise"
        or permission.content_type.model != "workflowinstance"
    ):
        return deny("INVALID_STAGE_PERMISSION")

    if permission.codename != ACTION_PERMISSIONS[action]:
        return deny("ACTION_PERMISSION_MISMATCH")

    if not available_role_permissions().filter(
        pk=permission.pk
    ).exists():
        return deny("PROTECTED_WORKFLOW_PERMISSION")

    if not responsible_role.permissions.filter(
        pk=permission.pk
    ).exists():
        return deny("ROLE_PERMISSION_MISSING")

    grants = scoped_grants_for_instance(
        actor,
        instance,
        permission,
    ).filter(
        role_id=responsible_role.group_id,
    )

    grant_id = grants.order_by("pk").values_list(
        "pk", flat=True
    ).first()

    if grant_id is None:
        return deny("NO_MATCHING_STAGE_ROLE_GRANT")

    # Recheck financial conflicts across currently
    # effective grants, including direct ORM changes.

    from enterprise.models import UserScopeGrant
    from django.contrib.auth.models import Permission
    from django.db.models.functions import Now
    from django.db.models import F

    effective = UserScopeGrant.objects.filter(
        user_id=actor.pk,
        user__is_active=True,
        organization_id=instance.organization_id,
        organization__is_active=True,
        is_active=True,
        revoked_at__isnull=True,
        revoked_by__isnull=True,
        valid_from__lte=Now(),
        role__enterprise_role__is_active=True,
    ).filter(
        Q(valid_until__isnull=True)
        | Q(valid_until__gt=Now())
    ).filter(
        Q(branch__isnull=True)
        | Q(
            branch__is_active=True,
            branch__organization_id=F("organization_id"),
        )
    ).filter(
        Q(department__isnull=True)
        | Q(
            department__is_active=True,
            department__organization_id=F("organization_id"),
        )
    )

    if instance.branch_id is None:
        effective = effective.filter(branch__isnull=True)
    else:
        effective = effective.filter(
            Q(branch__isnull=True)
            | Q(branch_id=instance.branch_id)
        )

    if instance.department_id is None:
        effective = effective.filter(department__isnull=True)
    else:
        effective = effective.filter(
            Q(department__isnull=True)
            | Q(department_id=instance.department_id)
        )

    permission_ids = effective.values_list(
        "role__enterprise_role__permissions__pk",
        flat=True,
    )

    permissions = Permission.objects.filter(
        pk__in=permission_ids
    ).select_related("content_type")

    if static_conflicts(permission_actions(permissions)):
        return deny("CONFLICTING_EFFECTIVE_AUTHORITIES")

    sod = evaluate_action(
        actor=actor,
        action=action,
        requested_by_id=instance.requested_by_id,
        prevent_self_approval=True,
        require_distinct_actor=True,
    )

    if not sod.allowed:
        return deny("SEPARATION_OF_DUTIES_VIOLATION")

    # SECURITY INTERLOCK:
    # Trusted target ownership, employee identity mapping,
    # complete audit history, financial limits, delegation
    # and atomic execution are not yet integrated.
    #
    # Never authorize execution from preliminary checks.

    return deny(
        "WORKFLOW_SECURITY_DEPENDENCIES_PENDING",
        instance_id=instance.pk,
        transition_id=transition.pk,
        grant_id=grant_id,
        revision=instance.revision,
        preliminary_passed=True,
    )


def require_workflow_authorization(**kwargs):

    decision = authorize_workflow_action(**kwargs)

    if not decision.allowed:
        raise PermissionDenied(
            "Workflow authorization denied."
        )

    return decision
