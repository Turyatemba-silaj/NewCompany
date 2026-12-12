from dataclasses import dataclass

from django.apps import apps
from django.core.exceptions import PermissionDenied
from django.db import models

from enterprise.models import WorkflowInstance
from enterprise.authorization import valid_identifier
from enterprise.workflow_handlers import (
    HandlerIdentity,
    ALLOWED_TARGET_MODELS,
    resolve_registration,
)


class TargetResolutionDenied(PermissionDenied):
    pass


@dataclass(frozen=True)
class ResolvedBusinessTarget:

    instance_id: int
    policy_id: int
    organization_id: int
    branch_id: int | None
    department_id: int | None
    content_type_id: int
    object_id: int
    revision: int
    identity: HandlerIdentity
    target: models.Model


def deny():

    raise TargetResolutionDenied(
        "Business target unavailable."
    )


def validate_target_model(*, app_label, model_name):

    if (
        type(app_label) is not str
        or type(model_name) is not str
    ):
        deny()

    identity = HandlerIdentity(
        app_label,
        model_name,
    )

    if identity not in ALLOWED_TARGET_MODELS:
        deny()

    try:
        model = apps.get_model(
            app_label,
            model_name,
        )

    except LookupError:
        deny()

    meta = model._meta

    if (
        meta.app_label != app_label
        or meta.model_name != model_name
        or meta.proxy
        or meta.abstract
        or not meta.managed
    ):
        deny()

    if not isinstance(
        meta.pk, models.IntegerField
    ):
        deny()

    return model


def validate_persisted_instance(instance):

    if type(instance) is not WorkflowInstance:
        deny()

    if not valid_identifier(instance.pk):
        deny()

    if not valid_identifier(instance.object_id):
        deny()

    if not valid_identifier(instance.revision):
        deny()

    if instance.status != "active":
        deny()

    if instance.completed_at is not None:
        deny()

    if instance.policy.status not in (
        "published", "retired"
    ):
        deny()

    if (
        instance.policy.organization_id
        != instance.organization_id
    ):
        deny()

    if (
        instance.policy.target_model_id
        != instance.content_type_id
    ):
        deny()

    if not instance.organization.is_active:
        deny()

    if instance.branch_id is not None:

        if (
            not instance.branch.is_active
            or instance.branch.organization_id
            != instance.organization_id
        ):
            deny()

    if instance.department_id is not None:

        if (
            not instance.department.is_active
            or instance.department.organization_id
            != instance.organization_id
        ):
            deny()

    if instance.current_stage_id is None:
        deny()

    if (
        instance.current_stage.policy_id
        != instance.policy_id
    ):
        deny()


def _load_persisted_instance(*, instance_id):

    if not valid_identifier(instance_id):
        deny()

    instance = (
        WorkflowInstance.objects
        .using("default")
        .select_related(
            "policy",
            "content_type",
            "organization",
            "branch",
            "department",
            "current_stage",
        )
        .filter(pk=instance_id)
        .first()
    )

    if instance is None:
        deny()

    validate_persisted_instance(instance)

    return instance


def _resolve_target_record(*, instance, model):

    if (
        model._meta.app_label
        != instance.content_type.app_label
        or model._meta.model_name
        != instance.content_type.model
    ):
        deny()

    target = (
        model._base_manager
        .using("default")
        .filter(pk=instance.object_id)
        .first()
    )

    if target is None:
        deny()

    if type(target) is not model:
        deny()

    if target.pk != instance.object_id:
        deny()

    return target


def resolve_business_target(
    *, instance_id, action
):
    """
    Internal read-only resolution foundation.

    This is not an authorization service.
    Never expose directly through HTTP or API views.

    Target ownership, row locking, beneficiary
    validation and execution authorization remain
    separate mandatory security controls.
    """

    instance = _load_persisted_instance(
        instance_id=instance_id
    )

    identity = HandlerIdentity(
        instance.content_type.app_label,
        instance.content_type.model,
    )

    model = validate_target_model(
        app_label=identity.app_label,
        model_name=identity.model_name,
    )

    # Unregistered models and actions remain denied.
    resolve_registration(
        app_label=identity.app_label,
        model_name=identity.model_name,
        action=action,
    )

    target = _resolve_target_record(
        instance=instance,
        model=model,
    )

    return ResolvedBusinessTarget(
        instance_id=instance.pk,
        policy_id=instance.policy_id,
        organization_id=instance.organization_id,
        branch_id=instance.branch_id,
        department_id=instance.department_id,
        content_type_id=instance.content_type_id,
        object_id=instance.object_id,
        revision=instance.revision,
        identity=identity,
        target=target,
    )
