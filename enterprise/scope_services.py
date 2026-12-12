from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from enterprise.models import (
    Organization,
    Branch,
    Department,
    EnterpriseRole,
    UserScopeGrant,
)

from enterprise.role_services import (
    require_role_administrator,
    validate_reason,
    available_role_permissions,
)

from webroaster.models import AccessChangeLog
from django.contrib.auth.models import Permission

from enterprise.separation_of_duties import (
    permission_actions,
    static_conflicts,
    validate_role_permissions,
    SeparationOfDutiesViolation,
)


def grant_snapshot(grant):

    return {
        "grant_id": grant.pk,
        "user_id": grant.user_id,
        "role_id": grant.role_id,
        "organization_id": grant.organization_id,
        "branch_id": grant.branch_id,
        "department_id": grant.department_id,
        "valid_from": grant.valid_from.isoformat(),
        "valid_until": (
            grant.valid_until.isoformat()
            if grant.valid_until else None
        ),
        "is_active": grant.is_active,
        "granted_by": grant.granted_by_id,
        "grant_reason": grant.grant_reason,
        "revoked_by": grant.revoked_by_id,
        "revoked_at": (
            grant.revoked_at.isoformat()
            if grant.revoked_at else None
        ),
        "revocation_reason": grant.revocation_reason,
    }


def validate_scope(
    organization,
    branch,
    department
):

    if not organization.is_active:
        raise ValidationError(
            "Organization is inactive."
        )

    if branch is not None:

        if not branch.is_active:
            raise ValidationError(
                "Branch is inactive."
            )

        if branch.organization_id != organization.pk:
            raise ValidationError(
                "Branch belongs to another organization."
            )

    if department is not None:

        if not department.is_active:
            raise ValidationError(
                "Department is inactive."
            )

        if department.organization_id != organization.pk:
            raise ValidationError(
                "Department belongs to another organization."
            )


def validate_period(valid_from, valid_until):

    if not valid_from or timezone.is_naive(valid_from):
        raise ValidationError(
            "A timezone-aware start date is required."
        )

    if valid_until is not None:

        if timezone.is_naive(valid_until):
            raise ValidationError(
                "Expiry must be timezone-aware."
            )

        if valid_until <= valid_from:
            raise ValidationError(
                "Expiry must follow the start date."
            )

        if valid_until <= timezone.now():
            raise ValidationError(
                "Cannot issue an expired access grant."
            )


def validate_role(role):

    role.full_clean()

    if not role.is_active:
        raise ValidationError(
            "Cannot assign an inactive enterprise role."
        )

    permissions = set(
        role.permissions.values_list("pk", flat=True)
    )

    if not permissions:
        raise ValidationError(
            "Role has no configured permissions."
        )

    permitted = set(
        available_role_permissions().filter(
            pk__in=permissions
        ).values_list("pk", flat=True)
    )

    if permissions != permitted:
        raise ValidationError(
            "Role contains protected permissions."
        )


def overlapping_grants(
    user,
    organization,
    branch,
    department,
    valid_from,
    valid_until
):

    grants = UserScopeGrant.objects.filter(
        user=user,
        organization=organization,
        is_active=True
    ).filter(
        Q(valid_until__isnull=True)
        | Q(valid_until__gt=valid_from)
    )

    if valid_until is not None:
        grants = grants.filter(
            valid_from__lt=valid_until
        )

    if branch is not None:
        grants = grants.filter(
            Q(branch__isnull=True)
            | Q(branch=branch)
        )

    if department is not None:
        grants = grants.filter(
            Q(department__isnull=True)
            | Q(department=department)
        )

    return grants


def validate_conflicts(role, grants):

    selected_permissions = list(
        role.permissions.select_related("content_type")
    )

    try:
        validate_role_permissions(selected_permissions)
    except SeparationOfDutiesViolation as exc:
        raise ValidationError(str(exc)) from exc

    selected_actions = permission_actions(
        selected_permissions
    )

    existing_permission_ids = grants.values_list(
        "role__enterprise_role__permissions__pk",
        flat=True,
    )

    existing_permissions = Permission.objects.filter(
        pk__in=existing_permission_ids
    ).select_related("content_type")

    existing_actions = permission_actions(
        existing_permissions
    )

    conflicts = static_conflicts(
        selected_actions | existing_actions
    )

    if conflicts:
        details = "; ".join(
            " / ".join(pair)
            for pair in conflicts
        )

        raise ValidationError(
            "Conflicting workflow authorities within "
            "overlapping access scopes: " + details
        )


@transaction.atomic
def issue_access_grant(
    *,
    actor,
    user_id,
    role_id,
    organization_id,
    branch_id=None,
    department_id=None,
    valid_from=None,
    valid_until=None,
    reason
):

    actor = require_role_administrator(actor)
    reason = validate_reason(reason)

    user = get_user_model().objects.select_for_update().get(
        pk=user_id
    )

    if not user.is_active:
        raise ValidationError(
            "Cannot grant access to an inactive user."
        )

    if user.pk == actor.pk:
        raise ValidationError(
            "Self-assignment of access is prohibited."
        )

    role = EnterpriseRole.objects.select_for_update().get(
        pk=role_id
    )

    validate_role(role)

    organization = Organization.objects.get(
        pk=organization_id
    )

    branch = (
        Branch.objects.get(pk=branch_id)
        if branch_id is not None else None
    )

    department = (
        Department.objects.get(pk=department_id)
        if department_id is not None else None
    )

    validate_scope(
        organization,
        branch,
        department
    )

    if valid_from is None:
        valid_from = timezone.now()

    validate_period(
        valid_from,
        valid_until
    )

    overlapping = overlapping_grants(
        user,
        organization,
        branch,
        department,
        valid_from,
        valid_until
    )

    if overlapping.filter(
        role=role.group
    ).exists():

        raise ValidationError(
            "An overlapping grant already exists "
            "for this role."
        )

    validate_conflicts(
        role,
        overlapping
    )

    grant = UserScopeGrant(
        user=user,
        role=role.group,
        organization=organization,
        branch=branch,
        department=department,
        valid_from=valid_from,
        valid_until=valid_until,
        is_active=True,
        granted_by=actor,
        grant_reason=reason
    )

    grant.full_clean()
    grant.save()

    AccessChangeLog.objects.create(
        actor=actor,
        affected_user=user,
        affected_group=role.group,
        action="enterprise_grant_issue",
        previous_values={},
        new_values=grant_snapshot(grant)
    )

    return grant


@transaction.atomic
def revoke_access_grant(
    *,
    actor,
    grant_id,
    reason
):

    actor = require_role_administrator(actor)
    reason = validate_reason(reason)

    user_id = UserScopeGrant.objects.values_list(
        "user_id",
        flat=True
    ).get(pk=grant_id)

    get_user_model().objects.select_for_update().get(
        pk=user_id
    )

    grant = UserScopeGrant.objects.select_for_update().get(
        pk=grant_id
    )

    if not grant.is_active:
        raise ValidationError(
            "Access grant has already been revoked."
        )

    previous = grant_snapshot(grant)

    grant.is_active = False
    grant.revoked_by = actor
    grant.revoked_at = timezone.now()
    grant.revocation_reason = reason

    grant.full_clean()

    grant.save(
        update_fields=[
            "is_active",
            "revoked_by",
            "revoked_at",
            "revocation_reason",
            "updated_at"
        ]
    )

    AccessChangeLog.objects.create(
        actor=actor,
        affected_user=grant.user,
        affected_group=grant.role,
        action="enterprise_grant_revoke",
        previous_values=previous,
        new_values=grant_snapshot(grant)
    )

    return grant
