"""Transactional organization-scoped business write services."""

from collections.abc import Mapping

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction

from enterprise.models import (
    Organization,
    EnterpriseRole,
    UserScopeGrant,
)

from enterprise.tenant_queries import (
    validate_model,
    require_business_permission,
)


WRITABLE_FIELDS = {
    "webroaster.asset": frozenset({
        "asset_type",
        "asset_name",
        "asset_number",
        "make",
        "model",
        "engine_number",
        "chassis_number",
        "number_plate",
        "police_number",
        "color",
        "size",
        "condition",
        "storage_location",
        "quantity",
        "notes",
    }),

    "webroaster.client": frozenset({
        "client_name",
        "contact_person",
        "phone_number",
        "email",
        "address",
    }),

    "webroaster.position": frozenset({
        "position_title",
        "department",
        "grade_level",
        "salary_range_min",
        "salary_range_max",
        "description",
    }),

    "webroaster.supplier": frozenset({
        "supplier_name",
        "contact_person",
        "phone_number",
        "email",
        "address",
        "tax_identification_number",
        "bank_name",
        "bank_account_name",
        "bank_account_number",
        "status",
        "due_diligence_notes",
    }),

    "banking.account": frozenset({
        "name",
        "number",
        "currency",
    }),
}


def _positive_identifier(value):

    if type(value) is not int or value <= 0:
        raise PermissionDenied("Invalid business identifier.")

    return value


def _validate_values(model, values):

    validate_model(model)

    if not isinstance(values, Mapping) or not values:
        raise PermissionDenied("Invalid business field values.")

    allowed = WRITABLE_FIELDS[model._meta.label_lower]

    result = {}

    for name, value in values.items():

        if not isinstance(name, str) or name not in allowed:
            raise PermissionDenied(
                "Unauthorized business field."
            )

        field = model._meta.get_field(name)

        if (
            not field.concrete
            or field.primary_key
            or field.is_relation
            or not field.editable
        ):
            raise PermissionDenied(
                "Protected business field."
            )

        if value is None and not field.null:
            raise ValidationError({
                name: "This field cannot be null."
            })

        result[name] = value

    return result


def _lock_authorization(
    *,
    user,
    model,
    action,
    organization_id,
):

    organization_id = _positive_identifier(
        organization_id
    )

    if not getattr(user, "is_authenticated", False):
        raise PermissionDenied("Authentication required.")

    user_id = _positive_identifier(user.pk)

    User = get_user_model()

    actor = (
        User._base_manager.using("default")
        .select_for_update()
        .filter(pk=user_id, is_active=True)
        .first()
    )

    if actor is None:
        raise PermissionDenied("Inactive or invalid actor.")

    grants = UserScopeGrant.objects.using("default").filter(
        user_id=actor.pk,
        organization_id=organization_id,
        branch__isnull=True,
        department__isnull=True,
        is_active=True,
        revoked_at__isnull=True,
    )

    group_ids = list(
        grants.values_list(
            "role_id",
            flat=True,
        ).distinct()
    )

    if not group_ids:
        raise PermissionDenied("No organization grant.")

    # Lock roles in deterministic primary-key order.
    list(
        EnterpriseRole.objects.using("default")
        .select_for_update()
        .filter(group_id__in=group_ids)
        .order_by("pk")
    )

    # Coordinate with grant revocation.
    list(
        grants.select_for_update().order_by("pk")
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

    # Payroll workflow authorization is intentionally separate
    # from generic business-record CRUD permissions.
    from django.apps import apps

    payroll_run_model = apps.get_model(
        "webroaster", "PayrollRun"
    )

    if model is payroll_run_model:

        if action != "change":
            raise PermissionDenied(
                "Unsupported payroll authorization action."
            )

        if not actor.is_staff:
            raise PermissionDenied(
                "Active payroll staff required."
            )

        from enterprise.authorization import authorize

        decision = authorize(
            user=actor,
            permission="webroaster.change_payrollrun",
            organization_id=organization.pk,
        )

        if not decision.allowed:
            raise PermissionDenied(
                "Payroll transaction authorization denied."
            )

    else:
        require_business_permission(
            user=actor,
            model=model,
            action=action,
            organization_id=organization.pk,
        )

    return actor, organization


def _locked_business_record(
    *,
    model,
    organization_id,
    pk,
):

    pk = _positive_identifier(pk)

    instance = (
        model._base_manager.using("default")
        .select_for_update()
        .filter(
            pk=pk,
            organization_id=organization_id,
        )
        .first()
    )

    if instance is None:
        raise PermissionDenied(
            "Business record unavailable."
        )

    return instance


@transaction.atomic(using="default")
def create_business_record(
    *,
    user,
    model,
    organization_id,
    values,
):

    values = _validate_values(model, values)

    actor, organization = _lock_authorization(
        user=user,
        model=model,
        action="add",
        organization_id=organization_id,
    )

    instance = model(
        organization_id=organization.pk,
        **values,
    )

    instance.full_clean()

    require_business_permission(
        user=actor,
        model=model,
        action="add",
        organization_id=organization.pk,
    )

    instance.save(
        using="default",
        force_insert=True,
    )

    instance.refresh_from_db(using="default")

    if instance.organization_id != organization.pk:
        raise PermissionDenied(
            "Business ownership integrity violation."
        )

    return instance.pk


@transaction.atomic(using="default")
def update_business_record(
    *,
    user,
    model,
    organization_id,
    pk,
    values,
):

    values = _validate_values(model, values)

    actor, organization = _lock_authorization(
        user=user,
        model=model,
        action="change",
        organization_id=organization_id,
    )

    instance = _locked_business_record(
        model=model,
        organization_id=organization.pk,
        pk=pk,
    )

    for name, value in values.items():
        setattr(instance, name, value)

    instance.full_clean()

    require_business_permission(
        user=actor,
        model=model,
        action="change",
        organization_id=organization.pk,
    )

    update_fields = set(values)

    for field in model._meta.concrete_fields:

        if getattr(field, "auto_now", False):
            update_fields.add(field.name)

    instance.save(
        using="default",
        update_fields=sorted(update_fields),
    )

    instance.refresh_from_db(using="default")

    if instance.organization_id != organization.pk:
        raise PermissionDenied(
            "Business ownership integrity violation."
        )

    return instance.pk


@transaction.atomic(using="default")
def delete_business_record(
    *,
    user,
    model,
    organization_id,
    pk,
):

    validate_model(model)

    _positive_identifier(pk)

    _lock_authorization(
        user=user,
        model=model,
        action="delete",
        organization_id=organization_id,
    )

    _locked_business_record(
        model=model,
        organization_id=organization_id,
        pk=pk,
    )

    # Physical deletion is deliberately prohibited
    # until historical dependency policies are approved.
    raise PermissionDenied(
        "Physical business deletion is not enabled."
    )


