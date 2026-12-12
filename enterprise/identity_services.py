"""SECURE360 transactional employee identity services."""

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connections, transaction
from django.db.models import Q
from django.utils import timezone

from enterprise.models import EmployeeIdentity
from enterprise.workflow_locks import require_locking_transaction
from webroaster.models import Employee, AccessChangeLog


class IdentityDenied(PermissionDenied):
    pass


def deny():
    raise IdentityDenied("Employee identity unavailable.")


def valid_identifier(value):
    return (
        type(value) is int
        and 0 < value <= 9223372036854775807
    )


def validate_reason(reason):

    if not isinstance(reason, str):
        raise ValidationError("A reason is required.")

    reason = reason.strip()

    if not reason or len(reason) > 4000:
        raise ValidationError(
            "Provide a reason of 1 to 4000 characters."
        )

    return reason


def validate_identity_administrator(actor):

    require_locking_transaction()

    actor_id = identity_actor_id(actor)

    users = lock_identity_users(actor_id)

    return validate_locked_administrator(
        users[actor_id]
    )


def identity_snapshot(identity):

    if identity is None:
        return {}

    return {
        "identity_id": identity.pk,
        "employee_id": identity.employee_id,
        "user_id": identity.user_id,
        "is_active": identity.is_active,
        "verified_by_id": identity.verified_by_id,
        "verified_at": (
            identity.verified_at.isoformat()
            if identity.verified_at else None
        ),
        "verification_reason": identity.verification_reason,
        "revoked_by_id": identity.revoked_by_id,
        "revoked_at": (
            identity.revoked_at.isoformat()
            if identity.revoked_at else None
        ),
        "revocation_reason": identity.revocation_reason,
    }


def write_identity_audit(
    *, actor, identity, action, previous
):

    require_locking_transaction()

    AccessChangeLog.objects.using("default").create(
        actor=actor,
        affected_user_id=identity.user_id,
        action=action,
        previous_values=previous,
        new_values=identity_snapshot(identity),
    )


@transaction.atomic(using="default")
def verify_employee_identity(
    *, actor, employee_id, user_id, reason
):

    require_locking_transaction()

    actor_id = identity_actor_id(actor)
    reason = validate_reason(reason)

    if not valid_identifier(employee_id):
        deny()

    if not valid_identifier(user_id):
        deny()

    if actor_id == user_id:
        deny()

    users = lock_identity_users(
        actor_id,
        user_id,
    )

    administrator = validate_locked_administrator(
        users[actor_id]
    )

    user = users[user_id]

    if not user.is_active:
        deny()

    employee = lock_identity_employee(employee_id)

    if employee.status != "active":
        deny()

    existing = list(
        EmployeeIdentity.objects.using("default")
        .select_for_update()
        .filter(
            Q(employee_id=employee_id)
            | Q(user_id=user_id)
        )
        .order_by("pk")
    )

    if existing:
        raise ValidationError(
            "An identity relationship already exists."
        )

    identity = EmployeeIdentity(
        employee=employee,
        user=user,
        is_active=True,
        verified_by=administrator,
        verified_at=timezone.now(),
        verification_reason=reason,
    )

    identity.save(using="default")

    write_identity_audit(
        actor=administrator,
        identity=identity,
        action="verify_employee_identity",
        previous={},
    )

    return identity


@transaction.atomic(using="default")
def revoke_employee_identity(
    *, actor, identity_id, reason
):

    require_locking_transaction()

    actor_id = identity_actor_id(actor)
    reason = validate_reason(reason)

    if not valid_identifier(identity_id):
        deny()

    reference = (
        EmployeeIdentity.objects.using("default")
        .filter(pk=identity_id)
        .values(
            "employee_id",
            "user_id",
        )
        .first()
    )

    if reference is None:
        deny()

    users = lock_identity_users(
        actor_id,
        reference["user_id"],
    )

    administrator = validate_locked_administrator(
        users[actor_id]
    )

    employee = lock_identity_employee(
        reference["employee_id"]
    )

    identity = (
        EmployeeIdentity.objects.using("default")
        .select_for_update()
        .filter(pk=identity_id)
        .first()
    )

    if identity is None:
        deny()

    if identity.employee_id != employee.pk:
        deny()

    if identity.user_id != reference["user_id"]:
        deny()

    if not identity.is_active or identity.revoked_at:
        raise ValidationError(
            "Identity is not active."
        )

    previous = identity_snapshot(identity)

    identity.is_active = False
    identity.revoked_by = administrator
    identity.revoked_at = timezone.now()
    identity.revocation_reason = reason

    identity.save(using="default")

    write_identity_audit(
        actor=administrator,
        identity=identity,
        action="revoke_employee_identity",
        previous=previous,
    )

    return identity


def verified_identities():

    now = timezone.now()

    return (
        EmployeeIdentity.objects.using("default")
        .select_related("employee", "user")
        .filter(
            is_active=True,
            verified_by__isnull=False,
            verified_at__isnull=False,
            verified_at__lte=now,
            revoked_by__isnull=True,
            revoked_at__isnull=True,
            employee__status="active",
            user__is_active=True,
        )
        .exclude(verification_reason="")
    )


def validate_resolved_identity(identity):

    if identity is None:
        deny()

    if not identity.verification_reason.strip():
        deny()

    if identity.verified_by_id == identity.user_id:
        deny()

    return identity


def resolve_verified_employee(*, user):

    if not getattr(user, "is_authenticated", False):
        deny()

    user_id = getattr(user, "pk", None)

    if not valid_identifier(user_id):
        deny()

    identity = verified_identities().filter(
        user_id=user_id
    ).first()

    return validate_resolved_identity(identity).employee


def resolve_verified_user(*, employee_id):

    if not valid_identifier(employee_id):
        deny()

    identity = verified_identities().filter(
        employee_id=employee_id
    ).first()

    return validate_resolved_identity(identity).user


# SECURE360: Deterministic identity locking.


def identity_actor_id(actor):

    if not getattr(actor, "is_authenticated", False):
        deny()

    actor_id = getattr(actor, "pk", None)

    if not valid_identifier(actor_id):
        deny()

    return actor_id


def lock_identity_users(*user_ids):

    require_locking_transaction()

    if not user_ids:
        deny()

    if any(
        not valid_identifier(value)
        for value in user_ids
    ):
        deny()

    ordered_ids = sorted(set(user_ids))

    locked = {}

    for user_id in ordered_ids:

        user = (
            get_user_model().objects.using("default")
            .select_for_update()
            .filter(pk=user_id)
            .first()
        )

        if user is None:
            deny()

        locked[user_id] = user

    return locked


def validate_locked_administrator(administrator):

    require_locking_transaction()

    if not (
        administrator.is_active
        and administrator.is_staff
        and administrator.is_superuser
    ):
        deny()

    return administrator


def lock_identity_employee(employee_id):

    require_locking_transaction()

    if not valid_identifier(employee_id):
        deny()

    employee = (
        Employee.objects.using("default")
        .select_for_update()
        .filter(pk=employee_id)
        .first()
    )

    if employee is None:
        deny()

    return employee


def resolve_locked_identity(
    *, employee_id=None, user_id=None
):

    require_locking_transaction()

    if (employee_id is None) == (user_id is None):
        deny()

    if employee_id is not None:

        if not valid_identifier(employee_id):
            deny()

        lookup = {"employee_id": employee_id}

    else:

        if not valid_identifier(user_id):
            deny()

        lookup = {"user_id": user_id}

    reference = (
        EmployeeIdentity.objects.using("default")
        .filter(**lookup)
        .values(
            "pk",
            "employee_id",
            "user_id",
        )
        .first()
    )

    if reference is None:
        deny()

    users = lock_identity_users(
        reference["user_id"]
    )

    user = users[reference["user_id"]]

    employee = lock_identity_employee(
        reference["employee_id"]
    )

    identity = (
        EmployeeIdentity.objects.using("default")
        .select_for_update()
        .filter(pk=reference["pk"])
        .first()
    )

    if identity is None:
        deny()

    if identity.employee_id != employee.pk:
        deny()

    if identity.user_id != user.pk:
        deny()

    if not user.is_active:
        deny()

    if employee.status != "active":
        deny()

    if not identity.is_active:
        deny()

    if identity.verified_by_id is None:
        deny()

    if identity.verified_at is None:
        deny()

    if identity.verified_at > timezone.now():
        deny()

    if identity.revoked_by_id is not None:
        deny()

    if identity.revoked_at is not None:
        deny()

    if identity.revocation_reason:
        deny()

    validate_resolved_identity(identity)

    identity.employee = employee
    identity.user = user

    return identity


def resolve_locked_employee(*, user):

    require_locking_transaction()

    user_id = identity_actor_id(user)

    return resolve_locked_identity(
        user_id=user_id
    ).employee


def resolve_locked_user(*, employee_id):

    require_locking_transaction()

    return resolve_locked_identity(
        employee_id=employee_id
    ).user
