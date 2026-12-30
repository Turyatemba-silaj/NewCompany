
from dataclasses import dataclass
from types import MappingProxyType

from django.core.exceptions import ValidationError

from enterprise.configuration_validation import (
    validate_configuration_definition,
)


class ConfigurationBaselineError(ValidationError):
    """The trusted configuration baseline has been violated."""


@dataclass(frozen=True, slots=True)
class CriticalConfigurationPolicy:

    category: str
    value_type: str
    default_value: bool | int
    rules: tuple
    schema_version: int = 1


_BOOLEAN_KEYS = (
    "attendance.verification_required",
    "biometric.device_authentication_required",
    "finance.payment_reference_required",
    "finance.payroll_approval_required",
    "finance.verified_attendance_required",
    "hr.employee_verification_required",
    "hr.transfer_approval_required",
    "integration.encrypted_transport_required",
    "security.audit_logging_required",
    "security.idempotency_required",
    "security.scope_enforcement_required",
    "workflow.distinct_actors_required",
    "workflow.prevent_self_approval",
)


CRITICAL_CONFIGURATION_BASELINE = MappingProxyType({
    **{
        key: CriticalConfigurationPolicy(
            category=key.split(".", 1)[0],
            value_type="boolean",
            default_value=True,
            rules=(),
        )
        for key in _BOOLEAN_KEYS
    },
    "security.session_timeout_minutes":
        CriticalConfigurationPolicy(
            category="security",
            value_type="integer",
            default_value=30,
            rules=(("min", 5), ("max", 120)),
        ),
})


def require(condition, message):

    if not condition:
        raise ConfigurationBaselineError(message)


def validate_critical_configuration(definition):

    validate_configuration_definition(definition)

    key = definition.key

    policy = CRITICAL_CONFIGURATION_BASELINE.get(key)

    if policy is None:

        require(
            not definition.is_security_critical,
            "Unregistered critical configuration: " + key,
        )

        return True

    require(
        definition.is_security_critical is True,
        "Mandatory security classification weakened: " + key,
    )

    require(
        definition.allow_organization_override is False,
        "Critical organization override forbidden: " + key,
    )

    require(
        definition.allow_branch_override is False,
        "Critical branch override forbidden: " + key,
    )

    require(
        definition.category.code == policy.category,
        "Critical configuration category mismatch: " + key,
    )

    require(
        definition.category.is_active is True,
        "Critical configuration category inactive: " + key,
    )

    require(
        definition.value_type == policy.value_type,
        "Critical configuration type mismatch: " + key,
    )

    require(
        type(definition.default_value)
        is type(policy.default_value),
        "Critical configuration default type mismatch: " + key,
    )

    require(
        definition.default_value == policy.default_value,
        "Critical configuration default weakened: " + key,
    )

    require(
        definition.validation_rules == dict(policy.rules),
        "Critical configuration rules changed: " + key,
    )

    require(
        definition.schema_version == policy.schema_version,
        "Critical configuration schema changed: " + key,
    )

    return True


def validate_configuration_baseline(definitions):

    rows = tuple(definitions)

    keys = [definition.key for definition in rows]

    require(
        len(keys) == len(set(keys)),
        "Duplicate configuration definitions.",
    )

    missing = (
        set(CRITICAL_CONFIGURATION_BASELINE)
        - set(keys)
    )

    require(
        not missing,
        "Missing critical definitions: "
        + ", ".join(sorted(missing)),
    )

    for definition in rows:

        validate_critical_configuration(definition)

    return True
