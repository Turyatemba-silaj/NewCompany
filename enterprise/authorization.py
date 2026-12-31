from dataclasses import dataclass

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db.models import Q
from django.db.models.functions import Now
from enterprise.role_services import available_role_permissions

from enterprise.configuration_permissions import (
    get_permission as get_configuration_permission,
    is_scope_classified,
)

from django.utils import timezone

from enterprise.models import (
    Organization,
    Branch,
    Department,
    UserScopeGrant,
)


@dataclass(frozen=True)
class AuthorizationDecision:

    allowed: bool
    reason: str
    grant_id: int | None = None


def deny(reason):

    return AuthorizationDecision(
        allowed=False,
        reason=reason
    )


def allow(grant_id):

    return AuthorizationDecision(
        allowed=True,
        reason="ACCESS_GRANTED",
        grant_id=grant_id
    )


def active_user(user):

    if not getattr(user, "is_authenticated", False):
        return None

    if not getattr(user, "pk", None):
        return None

    return get_user_model().objects.filter(
        pk=user.pk,
        is_active=True
    ).first()


def valid_identifier(value):

    return (
        type(value) is int
        and value > 0
    )


def authorize(
    *,
    user,
    permission,
    organization_id,
    branch_id=None,
    department_id=None
):

    actor = active_user(user)

    if actor is None:
        return deny("INACTIVE_OR_UNAUTHENTICATED_USER")

    if not isinstance(permission, str):
        return deny("INVALID_PERMISSION")

    parts = permission.split(".")

    if len(parts) != 2:
        return deny("INVALID_PERMISSION")

    app_label, codename = parts

    if not app_label or not codename:
        return deny("INVALID_PERMISSION")

    if app_label not in {
        "webroaster",
        "banking",
        "enterprise"
    }:
        return deny("UNSUPPORTED_PERMISSION_APP")

    # Configuration permissions are protected and inactive.
    # Scope classification never grants authority.
    configuration_spec = get_configuration_permission(permission)

    if configuration_spec is not None:

        if configuration_spec.authority_type == "platform":
            return deny("PLATFORM_AUTHORITY_REQUIRED")

        if department_id is not None:
            return deny("CONFIGURATION_DEPARTMENT_SCOPE_FORBIDDEN")

        if not valid_identifier(organization_id):
            return deny("CONFIGURATION_ORGANIZATION_REQUIRED")

        if branch_id is not None and not valid_identifier(branch_id):
            return deny("CONFIGURATION_INVALID_BRANCH")

        configuration_scope = (
            "branch" if branch_id is not None
            else "organization"
        )

        if not is_scope_classified(
            permission,
            configuration_scope
        ):
            return deny("CONFIGURATION_SCOPE_NOT_ALLOWED")

        # No tenant configuration authority is active yet.
        return deny("CONFIGURATION_PERMISSION_DISABLED")

    if not valid_identifier(organization_id):
        return deny("ORGANIZATION_REQUIRED")

    if not Organization.objects.filter(
        pk=organization_id,
        is_active=True
    ).exists():
        return deny("INVALID_OR_INACTIVE_ORGANIZATION")

    if branch_id is not None:

        if not valid_identifier(branch_id):
            return deny("INVALID_BRANCH")

        if not Branch.objects.filter(
            pk=branch_id,
            organization_id=organization_id,
            is_active=True
        ).exists():
            return deny("INVALID_OR_INACTIVE_BRANCH")

    if department_id is not None:

        if not valid_identifier(department_id):
            return deny("INVALID_DEPARTMENT")

        if not Department.objects.filter(
            pk=department_id,
            organization_id=organization_id,
            is_active=True
        ).exists():
            return deny("INVALID_OR_INACTIVE_DEPARTMENT")

    permission_ids = list(
        available_role_permissions().filter(
            content_type__app_label=app_label,
            codename=codename,
        ).values_list("pk", "content_type__model")[:2]
    )

    if len(permission_ids) != 1:
        return deny(
            "INVALID_PROTECTED_OR_AMBIGUOUS_PERMISSION"
        )

    permission_id, permission_model = permission_ids[0]

    from enterprise.saas_services import permits, module_for_permission
    if not permits(organization_id, module_for_permission(app_label, permission_model, codename)):
        return deny("SUBSCRIPTION_MODULE_UNAVAILABLE")

    grants = UserScopeGrant.objects.filter(
        user_id=actor.pk,
        user__is_active=True,
        organization_id=organization_id,
        organization__is_active=True,
        is_active=True,
        revoked_at__isnull=True,
        revoked_by__isnull=True,
        valid_from__lte=Now(),
        role__name__startswith="SECURE360 | ",
        role__enterprise_role__is_active=True,
        role__enterprise_role__permissions__pk=permission_id
    ).filter(
        Q(valid_until__isnull=True)
        | Q(valid_until__gt=Now())
    )

    grants = grants.filter(
        Q(branch__isnull=True)
        | Q(
            branch__is_active=True,
            branch__organization_id=organization_id
        )
    ).filter(
        Q(department__isnull=True)
        | Q(
            department__is_active=True,
            department__organization_id=organization_id
        )
    )

    if branch_id is None:

        grants = grants.filter(
            branch__isnull=True
        )

    else:

        grants = grants.filter(
            Q(branch__isnull=True)
            | Q(branch_id=branch_id)
        )

    if department_id is None:

        grants = grants.filter(
            department__isnull=True
        )

    else:

        grants = grants.filter(
            Q(department__isnull=True)
            | Q(department_id=department_id)
        )

    grants = grants.exclude(
        role__permissions__isnull=False
    ).exclude(
        role__user__isnull=False
    )

    grant_id = grants.order_by(
        "pk"
    ).values_list(
        "pk",
        flat=True
    ).first()

    if grant_id is None:
        return deny("NO_MATCHING_AUTHORIZED_GRANT")

    return allow(grant_id)


def has_scoped_permission(
    *,
    user,
    permission,
    organization_id,
    branch_id=None,
    department_id=None
):

    return authorize(
        user=user,
        permission=permission,
        organization_id=organization_id,
        branch_id=branch_id,
        department_id=department_id
    ).allowed


def require_scoped_permission(
    *,
    user,
    permission,
    organization_id,
    branch_id=None,
    department_id=None
):

    decision = authorize(
        user=user,
        permission=permission,
        organization_id=organization_id,
        branch_id=branch_id,
        department_id=department_id
    )

    if not decision.allowed:
        raise PermissionDenied(
            "You are not authorized to perform this action."
        )

    return decision
