from abc import ABC, abstractmethod
from dataclasses import dataclass
from types import MappingProxyType

from django.apps import apps
from django.core.exceptions import PermissionDenied

from enterprise.workflow_authorization import (
    ACTION_PERMISSIONS,
)


class HandlerConfigurationError(Exception):
    pass


class HandlerUnavailable(PermissionDenied):
    pass


@dataclass(frozen=True)
class HandlerIdentity:

    app_label: str
    model_name: str


class TrustedBusinessHandler(ABC):

    @abstractmethod
    def resolve_locked_target(self, *, instance):
        raise NotImplementedError

    @abstractmethod
    def validate_target_scope(self, *, instance, target):
        raise NotImplementedError

    @abstractmethod
    def resolve_subject_user(self, *, instance, target):
        raise NotImplementedError

    @abstractmethod
    def extract_business_data(self, *, instance, target):
        raise NotImplementedError

    @abstractmethod
    def validate_action(
        self, *, actor, instance, target, action
    ):
        raise NotImplementedError

    @abstractmethod
    def apply_action(
        self, *, actor, instance, target,
        action, comments
    ):
        raise NotImplementedError


@dataclass(frozen=True)
class HandlerRegistration:

    app_label: str
    model_name: str
    actions: frozenset
    handler_class: type

    @property
    def identity(self):

        return HandlerIdentity(
            self.app_label,
            self.model_name,
        )


ALLOWED_TARGET_MODELS = frozenset({
    HandlerIdentity("webroaster", "advance"),
    HandlerIdentity("webroaster", "payrollrun"),
    HandlerIdentity("webroaster", "leave"),
    HandlerIdentity("webroaster", "budget"),
    HandlerIdentity("webroaster", "expense"),
    HandlerIdentity(
        "webroaster", "procurementrequisition"
    ),
    HandlerIdentity(
        "webroaster", "supplierpayment"
    ),
})


def validate_registration(registration):

    if type(registration) is not HandlerRegistration:
        raise HandlerConfigurationError(
            "INVALID_HANDLER_REGISTRATION"
        )

    if (
        type(registration.app_label) is not str
        or type(registration.model_name) is not str
    ):
        raise HandlerConfigurationError(
            "INVALID_HANDLER_IDENTITY"
        )

    if registration.identity not in ALLOWED_TARGET_MODELS:
        raise HandlerConfigurationError(
            "UNAPPROVED_BUSINESS_MODEL"
        )

    try:
        model = apps.get_model(
            registration.app_label,
            registration.model_name,
        )

    except LookupError:
        raise HandlerConfigurationError(
            "BUSINESS_MODEL_NOT_INSTALLED"
        ) from None

    if (
        model._meta.app_label != registration.app_label
        or model._meta.model_name != registration.model_name
        or model._meta.proxy
        or model._meta.abstract
    ):
        raise HandlerConfigurationError(
            "INVALID_BUSINESS_MODEL"
        )

    if (
        type(registration.actions) is not frozenset
        or not registration.actions
    ):
        raise HandlerConfigurationError(
            "INVALID_HANDLER_ACTIONS"
        )

    if not registration.actions.issubset(
        ACTION_PERMISSIONS.keys()
    ):
        raise HandlerConfigurationError(
            "UNSUPPORTED_HANDLER_ACTION"
        )

    handler = registration.handler_class

    if (
        not isinstance(handler, type)
        or not issubclass(handler, TrustedBusinessHandler)
        or handler is TrustedBusinessHandler
        or bool(getattr(handler, "__abstractmethods__", ()))
    ):
        raise HandlerConfigurationError(
            "INVALID_HANDLER_IMPLEMENTATION"
        )

    return registration


def build_handler_registry(registrations):

    registry = {}

    for registration in registrations:

        registration = validate_registration(
            registration
        )

        identity = registration.identity

        if identity in registry:
            raise HandlerConfigurationError(
                "DUPLICATE_HANDLER_REGISTRATION"
            )

        registry[identity] = registration

    return MappingProxyType(registry)


# Only reviewed, tested source-code registrations
# may be added here. No database or HTTP registration.
#
# Production execution remains disabled.

HANDLER_REGISTRY = build_handler_registry(())


def resolve_registration(
    *, app_label, model_name, action
):

    if (
        type(app_label) is not str
        or type(model_name) is not str
        or type(action) is not str
    ):
        raise HandlerUnavailable(
            "Business handler unavailable."
        )

    identity = HandlerIdentity(
        app_label,
        model_name,
    )

    registration = HANDLER_REGISTRY.get(identity)

    if registration is None:
        raise HandlerUnavailable(
            "Business handler unavailable."
        )

    if action not in registration.actions:
        raise HandlerUnavailable(
            "Business handler unavailable."
        )

    return registration


def registered_handler_count():

    return len(HANDLER_REGISTRY)
