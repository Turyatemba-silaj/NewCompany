"""Transaction-bound financial permission locking foundation."""

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied

from enterprise.models import (
    EnterpriseRole,
    Organization,
    UserScopeGrant,
)

from enterprise.authorization import (
    require_scoped_permission,
)

from enterprise.workflow_locks import (
    require_locking_transaction,
)


def lock_financial_permission(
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
        raise PermissionDenied("Invalid actor.")

    if (
        type(organization_id) is not int
        or organization_id <= 0
    ):
        raise PermissionDenied(
            "Invalid organization."
        )

    User = get_user_model()

    actor = (
        User._base_manager.using("default")
        .select_for_update()
        .filter(pk=user_id, is_active=True)
        .first()
    )

    if actor is None:
        raise PermissionDenied(
            "Inactive financial actor."
        )

    grants = UserScopeGrant.objects.using(
        "default"
    ).filter(
        user_id=actor.pk,
        organization_id=organization_id,
        branch__isnull=True,
        department__isnull=True,
        is_active=True,
        revoked_at__isnull=True,
        revoked_by__isnull=True,
    )

    group_ids = list(
        grants.values_list(
            "role_id", flat=True
        ).distinct()
    )

    if not group_ids:
        raise PermissionDenied(
            "Organization authorization unavailable."
        )

    roles = list(
        EnterpriseRole.objects.using("default")
        .select_for_update()
        .filter(group_id__in=group_ids)
        .order_by("pk")
    )

    if not roles:
        raise PermissionDenied(
            "Financial role unavailable."
        )

    locked_group_ids = [
        role.group_id for role in roles
    ]

    locked_grants = list(
        grants.filter(
            role_id__in=locked_group_ids
        ).select_for_update().order_by("pk")
    )

    if not locked_grants:
        raise PermissionDenied(
            "Financial grant unavailable."
        )

    organization = (
        Organization.objects.using("default")
        .select_for_update()
        .filter(
            pk=organization_id,
            is_active=True,
        )
        .first()
    )

    if organization is None:
        raise PermissionDenied(
            "Organization unavailable."
        )

    decision = require_scoped_permission(
        user=actor,
        permission=permission,
        organization_id=organization.pk,
    )

    locked_grant_ids = {
        grant.pk for grant in locked_grants
    }

    if (
        not decision.allowed
        or decision.grant_id not in locked_grant_ids
    ):
        raise PermissionDenied(
            "Locked authorization mismatch."
        )

    return decision
