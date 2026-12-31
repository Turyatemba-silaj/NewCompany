from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction

from enterprise.models import EnterpriseRole

from enterprise.configuration_permissions import (
    PERMISSION_REGISTRY,
)

from enterprise.separation_of_duties import (
    validate_role_permissions,
    SeparationOfDutiesViolation,
)
from webroaster.models import AccessChangeLog


ROLE_PREFIX = "SECURE360 | "

ALLOWED_APPS = {
    "webroaster",
    "banking",
    "enterprise",
}

PROTECTED_MODELS = {
    "platformauthority", "tenantadministrator", "tenantsubscription",
    "saasplan", "saasaccount", "saasterm", "saasinvoice", "saasreceipt",
    "saasautomationpolicy", "saaspaymentattempt", "saasbillingnotice",
    "fieldsitepolicy", "fielddevice", "fieldsubject", "fieldcapture", "fieldreconciliation", "fielddisposition",
    "localizationcountry", "localizationcurrency", "tenantlocalization", "tenantstatutoryrule", "tenantexchangerate",
    "workflowexecutionrecord",
    "employeeidentity",
    "enterpriserole",
    "userscopegrant",
    "accesschangelog",
    "auditlog",
    "workflowaction",
    "workflowpolicy",
    "workflowstage",
    "workflowtransition",
    "workflowinstance",
    "branchconfiguration",
    "configurationcategory",
    "configurationchangelog",
    "configurationdefinition",
    "organizationconfiguration",
}


def require_role_administrator(actor):

    if not actor.is_authenticated or not actor.pk:
        raise PermissionDenied("Authentication required.")

    administrator = get_user_model().objects.filter(
        pk=actor.pk,
        is_active=True,
        is_staff=True,
        is_superuser=True
    ).first()

    if administrator is None:
        raise PermissionDenied(
            "Only active system superusers may configure roles."
        )

    return administrator


def validate_reason(reason):

    reason = (reason or "").strip()

    if not reason:
        raise ValidationError(
            "A reason for the access change is required."
        )

    return reason


WORKFLOW_ACTION_ALLOWLIST = frozenset({
    "submit_workflow",
    "verify_workflow",
    "review_workflow",
    "approve_workflow",
    "reject_workflow",
    "authorize_workflow",
    "disburse_workflow",
    "cancel_workflow",
    "audit_workflow",
})

RESTRICTED_WORKFLOW_PERMISSIONS = frozenset({
    "delegate_workflow",
    "configure_workflow",
    "publish_workflow",
})

WORKFLOW_PROTECTED_MODELS = frozenset({
    "workflowpolicy",
    "workflowstage",
    "workflowtransition",
    "workflowinstance",
})


def available_role_permissions():
    from django.db.models import Q

    ordinary_permissions = (
        Q(content_type__app_label__in=ALLOWED_APPS)
        & ~Q(content_type__model__in=PROTECTED_MODELS)
        & ~Q(
            content_type__app_label="enterprise",
            content_type__model__in=WORKFLOW_PROTECTED_MODELS,
        )
    )

    workflow_permissions = Q(
        content_type__app_label="enterprise",
        content_type__model="workflowinstance",
        codename__in=WORKFLOW_ACTION_ALLOWLIST,
    )

    return (
        Permission.objects.filter(
            ordinary_permissions | workflow_permissions
        )
        .exclude(
            content_type__app_label="enterprise",
            codename__in=tuple(PERMISSION_REGISTRY),
        )
        .select_related("content_type")
        .order_by(
            "content_type__app_label",
            "content_type__model",
            "codename",
        )
    )


def is_configurable_permission(permission):
    if not isinstance(permission, Permission):
        return False

    if not permission.pk:
        return False

    return available_role_permissions().filter(
        pk=permission.pk
    ).exists()



def role_snapshot(role):

    permissions = role.permissions.select_related(
        "content_type"
    ).order_by(
        "content_type__app_label",
        "codename"
    )

    return {
        "role_id": role.pk,
        "group_id": role.group_id,
        "display_name": role.display_name,
        "description": role.description,
        "is_active": role.is_active,
        "permissions": [
            {
                "id": permission.pk,
                "app": permission.content_type.app_label,
                "model": permission.content_type.model,
                "codename": permission.codename,
            }
            for permission in permissions
        ],
    }


def write_role_audit(
    *,
    actor,
    role,
    action,
    previous,
    reason
):

    current = role_snapshot(role)
    current["reason"] = reason

    AccessChangeLog.objects.create(
        actor=actor,
        affected_group=role.group,
        action=action,
        previous_values=previous,
        new_values=current
    )


@transaction.atomic
def create_enterprise_role(
    *,
    actor,
    name,
    description="",
    reason
):

    actor = require_role_administrator(actor)
    reason = validate_reason(reason)

    name = (name or "").strip()

    if not name or len(name) > 135:
        raise ValidationError("Invalid role name.")

    if "|" in name:
        raise ValidationError(
            "Role names cannot contain the pipe character."
        )

    if EnterpriseRole.objects.filter(
        display_name__iexact=name
    ).exists():
        raise ValidationError("Role already exists.")

    group_name = ROLE_PREFIX + name

    if Group.objects.filter(
        name__iexact=group_name
    ).exists():
        raise ValidationError("Role group already exists.")

    group = Group.objects.create(name=group_name)

    role = EnterpriseRole(
        group=group,
        display_name=name,
        description=description,
        is_active=False
    )

    role.full_clean()
    role.save()

    write_role_audit(
        actor=actor,
        role=role,
        action="enterprise_role_create",
        previous={},
        reason=reason
    )

    return role


@transaction.atomic
def configure_role_permissions(
    *,
    actor,
    role_id,
    permission_ids,
    reason
):

    actor = require_role_administrator(actor)
    reason = validate_reason(reason)

    role = EnterpriseRole.objects.select_for_update().get(
        pk=role_id
    )

    role.full_clean()

    if role.is_active:
        raise ValidationError(
            "Deactivate the role before changing permissions."
        )

    try:
        requested_ids = {
            int(value) for value in permission_ids
        }
    except (TypeError, ValueError):
        raise ValidationError("Invalid permission selection.")

    permissions = list(
        available_role_permissions().filter(
            pk__in=requested_ids
        )
    )

    if {p.pk for p in permissions} != requested_ids:
        raise ValidationError(
            "One or more permissions are invalid or protected."
        )

    try:
        validate_role_permissions(permissions)
    except SeparationOfDutiesViolation as exc:
        raise ValidationError(str(exc)) from exc

    previous = role_snapshot(role)

    from enterprise.models import UserScopeGrant
    from django.db.models import Q
    from django.utils import timezone

    existing_ids = set(
        role.permissions.values_list("pk", flat=True)
    )

    if existing_ids != requested_ids:
        outstanding = UserScopeGrant.objects.filter(
            role_id=role.group_id,
            is_active=True,
        ).filter(
            Q(valid_until__isnull=True)
            | Q(valid_until__gt=timezone.now())
        )

        if outstanding.exists():
            raise ValidationError(
                "Revoke outstanding access grants before "
                "changing role permissions."
            )

    role.permissions.set(permissions)

    role.full_clean()

    write_role_audit(
        actor=actor,
        role=role,
        action="enterprise_role_permissions",
        previous=previous,
        reason=reason
    )

    return role


@transaction.atomic
def deactivate_enterprise_role(
    *,
    actor,
    role_id,
    reason
):

    actor = require_role_administrator(actor)
    reason = validate_reason(reason)

    role = EnterpriseRole.objects.select_for_update().get(
        pk=role_id
    )

    previous = role_snapshot(role)

    role.is_active = False

    role.save(
        update_fields=["is_active", "updated_at"]
    )

    write_role_audit(
        actor=actor,
        role=role,
        action="enterprise_role_deactivate",
        previous=previous,
        reason=reason
    )

    return role



# SECURE360 HR.7d.3:
# Protected enterprise role activation.

@transaction.atomic
def activate_enterprise_role(
    *,
    actor,
    role_id,
    reason
):
    actor = require_role_administrator(actor)
    reason = validate_reason(reason)

    if type(role_id) is not int or role_id <= 0:
        raise ValidationError("Invalid enterprise role.")

    if len(reason) > 4000:
        raise ValidationError(
            "Provide a reason of 1 to 4000 characters."
        )

    role = (
        EnterpriseRole.objects
        .select_for_update()
        .get(pk=role_id)
    )

    group = (
        Group.objects
        .select_for_update()
        .get(pk=role.group_id)
    )

    role.full_clean()

    if role.is_active:
        raise ValidationError(
            "Enterprise role is already active."
        )

    if group.name != ROLE_PREFIX + role.display_name:
        raise ValidationError(
            "Invalid dedicated enterprise role group."
        )

    if group.permissions.exists():
        raise ValidationError(
            "Enterprise groups cannot have global permissions."
        )

    if group.user_set.exists():
        raise ValidationError(
            "Enterprise groups cannot have direct memberships."
        )

    permissions = list(
        role.permissions.select_related("content_type")
    )

    if not permissions:
        raise ValidationError(
            "Configure role permissions before activation."
        )

    permission_ids = {
        permission.pk
        for permission in permissions
    }

    allowed_ids = set(
        available_role_permissions()
        .filter(pk__in=permission_ids)
        .values_list("pk", flat=True)
    )

    if permission_ids != allowed_ids:
        raise ValidationError(
            "Role contains invalid or protected permissions."
        )

    try:
        validate_role_permissions(permissions)
    except SeparationOfDutiesViolation as exc:
        raise ValidationError(str(exc)) from exc

    from enterprise.models import UserScopeGrant

    # Do not silently reactivate historical access grants.
    if UserScopeGrant.objects.filter(
        role_id=role.group_id,
        is_active=True
    ).exists():
        raise ValidationError(
            "Revoke outstanding access grants before "
            "activating the enterprise role."
        )

    previous = role_snapshot(role)

    role.is_active = True

    role.full_clean()

    role.save(
        update_fields=["is_active", "updated_at"]
    )

    write_role_audit(
        actor=actor,
        role=role,
        action="enterprise_role_activate",
        previous=previous,
        reason=reason
    )

    return role
