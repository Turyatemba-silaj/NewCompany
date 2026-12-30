
from dataclasses import dataclass

from enterprise.models import (
    Organization,
    Branch,
    ConfigurationCategory,
    ConfigurationDefinition,
    OrganizationConfiguration,
    BranchConfiguration,
    ConfigurationChangeLog,
)

from enterprise.configuration_security import (
    ConfigurationSecurityError,
    require_configuration_transaction,
    validate_identifier,
    validate_expected_version,
)

from enterprise.configuration_validation import (
    validate_configuration_key,
    validate_configuration_definition,
    validate_configuration_override,
)

from enterprise.configuration_baseline import (
    validate_critical_configuration,
)


class ConfigurationRevisionError(ConfigurationSecurityError):
    pass


def require(condition, message):

    if not condition:
        raise ConfigurationRevisionError(message)


@dataclass(frozen=True, slots=True)
class ConfigurationRevision:

    organization_id: int
    branch_id: int | None
    definition_id: int
    definition_version: int
    revision: int
    has_override: bool
    override_value: bool | int | str | None


def lock_configuration_scope(
    *,
    organization_id,
    branch_id=None,
):

    require_configuration_transaction()

    validate_identifier(organization_id)

    if branch_id is not None:
        validate_identifier(branch_id)

    organization = (
        Organization.objects
        .select_for_update()
        .filter(
            pk=organization_id,
            is_active=True,
        )
        .first()
    )

    require(
        organization is not None,
        "Active organization unavailable.",
    )

    branch = None

    if branch_id is not None:

        branch = (
            Branch.objects
            .select_for_update()
            .filter(
                pk=branch_id,
                organization_id=organization.pk,
                is_active=True,
            )
            .first()
        )

        require(
            branch is not None,
            "Active branch unavailable in organization.",
        )

    return organization, branch


def lock_configuration_definition(*, key):

    require_configuration_transaction()

    validate_configuration_key(key)

    definition = (
        ConfigurationDefinition.objects
        .select_for_update()
        .filter(key=key)
        .first()
    )

    require(
        definition is not None,
        "Configuration definition unavailable.",
    )

    category = (
        ConfigurationCategory.objects
        .select_for_update()
        .filter(pk=definition.category_id)
        .first()
    )

    require(
        category is not None and category.is_active,
        "Configuration category unavailable.",
    )

    definition.category = category

    validate_critical_configuration(definition)

    require(
        definition.is_active,
        "Configuration definition is inactive.",
    )

    require(
        not definition.is_security_critical,
        "Security-critical configuration cannot be modified.",
    )

    return definition


def resolve_locked_configuration_revision(
    *,
    key,
    organization_id,
    branch_id=None,
):

    require_configuration_transaction()

    organization, branch = lock_configuration_scope(
        organization_id=organization_id,
        branch_id=branch_id,
    )

    definition = lock_configuration_definition(
        key=key,
    )

    if branch is None:

        require(
            definition.allow_organization_override,
            "Organization override prohibited.",
        )

        override = (
            OrganizationConfiguration.objects
            .select_for_update()
            .filter(
                organization_id=organization.pk,
                definition_id=definition.pk,
            )
            .first()
        )

        scope = "organization"

    else:

        require(
            definition.allow_organization_override
            and definition.allow_branch_override,
            "Branch override prohibited.",
        )

        override = (
            BranchConfiguration.objects
            .select_for_update()
            .filter(
                branch_id=branch.pk,
                definition_id=definition.pk,
            )
            .first()
        )

        scope = "branch"

    history = (
        ConfigurationChangeLog.objects
        .filter(
            organization_id=organization.pk,
            branch_id=branch.pk if branch else None,
            definition_id=definition.pk,
        )
        .order_by("-new_version", "-pk")
        .first()
    )

    revision = 0

    if history is None:

        require(
            override is None,
            "Configuration override has no audit history.",
        )

    else:

        revision = history.new_version

        require(
            type(revision) is int
            and 1 <= revision <= 2147483647,
            "Invalid configuration history revision.",
        )

        require(
            history.previous_version == revision - 1,
            "Invalid configuration revision progression.",
        )

        require(
            history.definition_version
            == definition.schema_version,
            "Configuration history schema mismatch.",
        )

        if history.action == "reset":

            require(
                override is None,
                "Reset configuration still has an override.",
            )

            require(
                history.new_value is None,
                "Invalid reset audit value.",
            )

        else:

            require(
                history.action in ("create", "update"),
                "Unknown configuration history action.",
            )

            require(
                override is not None,
                "Configuration override is missing.",
            )

            require(
                override.version == revision,
                "Configuration revision mismatch.",
            )

            require(
                override.definition_version
                == definition.schema_version,
                "Configuration override schema mismatch.",
            )

            validate_configuration_override(
                definition=definition,
                value=override.value,
                scope=scope,
            )

            require(
                type(override.value)
                is type(history.new_value)
                and override.value == history.new_value,
                "Configuration audit value mismatch.",
            )

    return ConfigurationRevision(
        organization_id=organization.pk,
        branch_id=branch.pk if branch else None,
        definition_id=definition.pk,
        definition_version=definition.schema_version,
        revision=revision,
        has_override=override is not None,
        override_value=(
            override.value if override is not None else None
        ),
    )


def require_expected_configuration_revision(
    *,
    current,
    expected_version,
):

    require_configuration_transaction()

    validate_expected_version(expected_version)

    require(
        isinstance(current, ConfigurationRevision),
        "Invalid configuration revision context.",
    )

    require(
        current.revision == expected_version,
        "Configuration changed. Reload before retrying.",
    )

    return current.revision + 1
