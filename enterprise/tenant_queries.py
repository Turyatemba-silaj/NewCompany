"""Organization-scoped business query foundation."""

from django.apps import apps
from django.core.exceptions import PermissionDenied
from django.db.models import Subquery

from enterprise.authorization import (
    require_scoped_permission,
)
from enterprise.scoped_queries import eligible_grants


SUPPORTED_MODELS = frozenset({
    "webroaster.asset",
    "webroaster.client",
    "webroaster.position",
    "webroaster.supplier",
    "banking.account",
})

SUPPORTED_ACTIONS = frozenset({
    "view",
    "add",
    "change",
    "delete",
})


def validate_model(model):
    label = model._meta.label_lower

    if label not in SUPPORTED_MODELS:
        raise PermissionDenied(
            "Unsupported tenant business model."
        )

    if apps.get_model(label) is not model:
        raise PermissionDenied(
            "Invalid tenant model."
        )

    field = model._meta.get_field("organization")

    if (
        not field.many_to_one
        or field.related_model._meta.label_lower
        != "enterprise.organization"
    ):
        raise PermissionDenied(
            "Invalid organization ownership."
        )

    return model


def permission_for(model, action):
    validate_model(model)

    if action not in SUPPORTED_ACTIONS:
        raise PermissionDenied(
            "Unsupported tenant action."
        )

    return (
        f"{model._meta.app_label}."
        f"{action}_{model._meta.model_name}"
    )


def scoped_business_queryset(
    *, user, model, action="view"
):
    permission = permission_for(model, action)

    grants = eligible_grants(
        user,
        permission,
    ).filter(
        branch__isnull=True,
        department__isnull=True,
    )

    organizations = grants.values(
        "organization_id"
    )

    return (
        model._base_manager.using("default")
        .filter(
            organization_id__in=Subquery(
                organizations
            ),
            organization__is_active=True,
        )
    )


def require_business_permission(
    *, user, model, action, organization_id
):
    permission = permission_for(model, action)

    return require_scoped_permission(
        user=user,
        permission=permission,
        organization_id=organization_id,
    )


def get_scoped_business_object(
    *, user, model, pk, action="view"
):
    if type(pk) is not int or pk <= 0:
        raise PermissionDenied(
            "Business record unavailable."
        )

    instance = scoped_business_queryset(
        user=user,
        model=model,
        action=action,
    ).filter(pk=pk).first()

    if instance is None:
        raise PermissionDenied(
            "Business record unavailable."
        )

    return instance
