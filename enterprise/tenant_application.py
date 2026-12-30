"""Application boundary for organization-owned business records."""

import re

from django import forms
from django.apps import apps
from django.core.exceptions import PermissionDenied
from django.db.models import Subquery

from enterprise.models import Organization
from enterprise.scoped_queries import eligible_grants

from enterprise.tenant_queries import (
    validate_model,
    permission_for,
    scoped_business_queryset,
    require_business_permission,
    get_scoped_business_object,
)

from enterprise.tenant_writes import (
    WRITABLE_FIELDS,
    create_business_record,
    update_business_record,
)


PROTECTED_MODELS = {
    "assets": "webroaster.Asset",
    "clients": "webroaster.Client",
    "positions": "webroaster.Position",
    "suppliers": "webroaster.Supplier",
    "bank-accounts": "banking.Account",
}


def protected_model(model_name):
    label = PROTECTED_MODELS.get(model_name)

    if label is None:
        raise PermissionDenied(
            "Unsupported business resource."
        )

    return validate_model(apps.get_model(label))


def positive_identifier(value):
    if type(value) is int and value > 0:
        return value

    if (
        isinstance(value, str)
        and re.fullmatch(r"[1-9][0-9]{0,18}", value)
    ):
        identifier = int(value)

        if identifier <= 9223372036854775807:
            return identifier

    raise PermissionDenied(
        "Invalid organization or record identifier."
    )


def authorized_organizations(*, user, model, action):
    permission = permission_for(model, action)

    grants = eligible_grants(
        user,
        permission,
    ).filter(
        branch__isnull=True,
        department__isnull=True,
    )

    return Organization.objects.using("default").filter(
        is_active=True,
        pk__in=Subquery(
            grants.values("organization_id")
        ),
    ).order_by("pk")


def resolve_organization(
    *, user, model, action, organization_id
):
    organization_id = positive_identifier(
        organization_id
    )

    require_business_permission(
        user=user,
        model=model,
        action=action,
        organization_id=organization_id,
    )

    return organization_id


def application_queryset(
    *, user, model, organization_id=None
):
    queryset = scoped_business_queryset(
        user=user,
        model=model,
        action="view",
    )

    if organization_id is not None:
        organization_id = resolve_organization(
            user=user,
            model=model,
            action="view",
            organization_id=organization_id,
        )

        queryset = queryset.filter(
            organization_id=organization_id
        )

    return queryset


def application_object(
    *, user, model, pk, action="view"
):
    return get_scoped_business_object(
        user=user,
        model=model,
        pk=positive_identifier(pk),
        action=action,
    )


def business_form(
    *, user, model, action, data=None, instance=None
):
    validate_model(model)

    if action not in {"add", "change"}:
        raise PermissionDenied(
            "Unsupported form operation."
        )

    if action == "change":
        if instance is None:
            raise PermissionDenied(
                "Business record required."
            )

        instance = application_object(
            user=user,
            model=model,
            pk=instance.pk,
            action="view",
        )

        require_business_permission(
            user=user,
            model=model,
            action="change",
            organization_id=instance.organization_id,
        )

    elif instance is not None:
        raise PermissionDenied(
            "Unexpected existing record."
        )

    allowed = WRITABLE_FIELDS[
        model._meta.label_lower
    ]

    field_names = [
        field.name
        for field in model._meta.fields
        if field.name in allowed
    ]

    FormClass = forms.modelform_factory(
        model,
        fields=field_names,
    )

    form = FormClass(
        data=data,
        instance=instance,
    )

    if action == "add":
        form.fields["tenant_organization"] = (
            forms.ModelChoiceField(
                queryset=authorized_organizations(
                    user=user,
                    model=model,
                    action="add",
                ),
                label="Organization",
                required=True,
            )
        )

    return form


def submit_business_form(
    *, user, model, action, form, pk=None
):
    validate_model(model)

    if form._meta.model is not model:
        raise PermissionDenied(
            "Invalid business form."
        )

    if not form.is_bound or not form.is_valid():
        raise forms.ValidationError(
            "Business form validation failed."
        )

    allowed = WRITABLE_FIELDS[
        model._meta.label_lower
    ]

    values = {
        name: value
        for name, value in form.cleaned_data.items()
        if name in allowed
    }

    if action == "add":
        organization = form.cleaned_data.get(
            "tenant_organization"
        )

        if organization is None:
            raise PermissionDenied(
                "Organization selection required."
            )

        organization_id = resolve_organization(
            user=user,
            model=model,
            action="add",
            organization_id=organization.pk,
        )

        return create_business_record(
            user=user,
            model=model,
            organization_id=organization_id,
            values=values,
        )

    if action == "change":
        instance = application_object(
            user=user,
            model=model,
            pk=pk,
            action="view",
        )

        return update_business_record(
            user=user,
            model=model,
            organization_id=instance.organization_id,
            pk=instance.pk,
            values=values,
        )

    raise PermissionDenied(
        "Unsupported business operation."
    )


def reject_physical_deletion():
    raise PermissionDenied(
        "Physical deletion is disabled for "
        "organization-owned business records."
    )
