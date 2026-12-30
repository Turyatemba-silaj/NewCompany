
import re

from functools import lru_cache
from zoneinfo import (
    ZoneInfo,
    ZoneInfoNotFoundError,
    available_timezones,
)

from enterprise.configuration_unicode_policy import (
    is_configuration_text,
)

from django.core.exceptions import ValidationError

from enterprise.configuration_models import (
    ConfigurationDefinition,
)


class ConfigurationValidationError(ValidationError):
    pass


SUPPORTED_TYPES = frozenset({
    "boolean",
    "integer",
    "string",
    "choice",
})


def require(condition, message):

    if not condition:
        raise ConfigurationValidationError(message)


@lru_cache(maxsize=1)
def exact_timezone_catalogue():
    return frozenset(available_timezones())


def validate_configuration_key(key):

    require(
        type(key) is str,
        "Configuration key must be a string.",
    )

    require(
        1 <= len(key) <= 150,
        "Invalid configuration key length.",
    )

    require(
        re.fullmatch(
            r"[a-z][a-z0-9_]*(?:[.][a-z][a-z0-9_]*)+",
            key,
        ) is not None,
        "Invalid configuration key.",
    )

    return key


def validate_configuration_rules(value_type, rules):

    require(
        type(value_type) is str
        and value_type in SUPPORTED_TYPES,
        "Unsupported configuration value type.",
    )

    require(
        type(rules) is dict,
        "Validation rules must be an object.",
    )

    if value_type == "boolean":

        require(
            not rules,
            "Boolean rules must be empty.",
        )

    elif value_type == "integer":

        require(
            set(rules) == {"min", "max"},
            "Integer rules require min and max.",
        )

        minimum = rules["min"]
        maximum = rules["max"]

        require(
            type(minimum) is int
            and type(maximum) is int,
            "Integer bounds must be integers.",
        )

        require(
            -(2**63) <= minimum <= maximum <= 2**63 - 1,
            "Invalid integer bounds.",
        )

    elif value_type == "string":

        require(
            set(rules) == {"max_length"},
            "String rules require max_length.",
        )

        require(
            type(rules["max_length"]) is int
            and 1 <= rules["max_length"] <= 4096,
            "Invalid string length rule.",
        )

    elif value_type == "choice":

        require(
            set(rules) == {"choices"},
            "Choice rules require choices.",
        )

        choices = rules["choices"]

        require(
            type(choices) is list
            and 1 <= len(choices) <= 100,
            "Invalid choices list.",
        )

        require(
            all(
                is_configuration_text(choice, 150)
                for choice in choices
            ),
            "Invalid choice entry.",
        )

        require(
            len(choices) == len(set(choices)),
            "Duplicate choices are prohibited.",
        )

    return True


def validate_configuration_value(
    *,
    key,
    value_type,
    value,
    rules,
):

    validate_configuration_key(key)

    validate_configuration_rules(
        value_type,
        rules,
    )

    if value_type == "boolean":

        require(
            type(value) is bool,
            "Expected a Boolean value.",
        )

    elif value_type == "integer":

        require(
            type(value) is int,
            "Expected an integer value.",
        )

        require(
            rules["min"] <= value <= rules["max"],
            "Integer value outside permitted range.",
        )

    elif value_type == "string":

        require(
            type(value) is str,
            "Expected a string value.",
        )

        require(
            1 <= len(value) <= rules["max_length"],
            "Invalid string length.",
        )

        require(
            is_configuration_text(value, rules["max_length"]),
            "Invalid string characters.",
        )

    elif value_type == "choice":

        require(
            type(value) is str
            and value in rules["choices"],
            "Value is not an allowed choice.",
        )

    if key == "organization.timezone":

        require(
            value_type == "string",
            "Timezone must be a string.",
        )

        require(
            value in exact_timezone_catalogue(),
            "Invalid or unavailable IANA timezone.",
        )

        try:
            ZoneInfo(value)

        except (
            ZoneInfoNotFoundError,
            ValueError,
            TypeError,
        ):
            raise ConfigurationValidationError(
                "Invalid or unavailable IANA timezone."
            )

    return value


def validate_configuration_definition(definition):

    require(
        isinstance(
            definition,
            ConfigurationDefinition,
        ),
        "Invalid configuration definition.",
    )

    validate_configuration_key(definition.key)

    require(
        type(definition.schema_version) is int
        and definition.schema_version >= 1,
        "Invalid schema version.",
    )

    for flag in (
        definition.allow_organization_override,
        definition.allow_branch_override,
        definition.is_security_critical,
        definition.is_active,
    ):

        require(
            type(flag) is bool,
            "Invalid configuration flag.",
        )

    require(
        not definition.allow_branch_override
        or definition.allow_organization_override,
        "Branch overrides require organization overrides.",
    )

    require(
        not definition.is_security_critical
        or (
            not definition.allow_organization_override
            and not definition.allow_branch_override
        ),
        "Security-critical overrides are prohibited.",
    )

    validate_configuration_value(
        key=definition.key,
        value_type=definition.value_type,
        value=definition.default_value,
        rules=definition.validation_rules,
    )

    return True


def validate_configuration_override(
    *,
    definition,
    value,
    scope,
):

    validate_configuration_definition(definition)

    require(
        definition.is_active,
        "Configuration definition is inactive.",
    )

    require(
        type(scope) is str
        and scope in ("organization", "branch"),
        "Invalid configuration scope.",
    )

    require(
        not definition.is_security_critical,
        "Security-critical overrides are prohibited.",
    )

    if scope == "organization":

        require(
            definition.allow_organization_override,
            "Organization override is prohibited.",
        )

    elif scope == "branch":

        require(
            definition.allow_branch_override
            and definition.allow_organization_override,
            "Branch override is prohibited.",
        )

    return validate_configuration_value(
        key=definition.key,
        value_type=definition.value_type,
        value=value,
        rules=definition.validation_rules,
    )
