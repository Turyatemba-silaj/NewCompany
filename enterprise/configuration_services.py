
from django.db import transaction

from enterprise.models import (
    ConfigurationDefinition,
    OrganizationConfiguration,
    BranchConfiguration,
    ConfigurationChangeLog,
)

from enterprise.configuration_security import (
    ConfigurationSecurityError,
    apply_configuration_transaction_limits,
    lock_configuration_administrator,
    validate_change_reason,
    validate_expected_version,
)

from enterprise.configuration_validation import (
    validate_configuration_override,
)

from enterprise.configuration_revisions import (
    resolve_locked_configuration_revision,
    require_expected_configuration_revision,
)


class ConfigurationChangeError(ConfigurationSecurityError):
    pass


def require(condition, message):

    if not condition:
        raise ConfigurationChangeError(message)


@transaction.atomic
def change_configuration(
    *,
    actor_id,
    key,
    organization_id,
    expected_version,
    reason,
    action,
    branch_id=None,
    value=None,
):

    require(
        type(action) is str
        and action in ("create", "update", "reset"),
        "Unsupported configuration action.",
    )

    validate_change_reason(reason)
    validate_expected_version(expected_version)

    apply_configuration_transaction_limits()

    actor = lock_configuration_administrator(
        actor_id=actor_id,
    )

    current = resolve_locked_configuration_revision(
        key=key,
        organization_id=organization_id,
        branch_id=branch_id,
    )

    next_version = require_expected_configuration_revision(
        current=current,
        expected_version=expected_version,
    )

    definition = ConfigurationDefinition.objects.get(
        pk=current.definition_id,
    )

    if branch_id is None:

        model = OrganizationConfiguration

        selector = {
            "organization_id": current.organization_id,
            "definition_id": current.definition_id,
        }

        scope = "organization"

    else:

        model = BranchConfiguration

        selector = {
            "branch_id": current.branch_id,
            "definition_id": current.definition_id,
        }

        scope = "branch"

    if action == "create":

        require(
            not current.has_override,
            "Configuration override already exists.",
        )

    else:

        require(
            current.has_override,
            "Configuration override does not exist.",
        )

    if action == "reset":

        require(
            value is None,
            "Reset must not supply an override value.",
        )

        deleted, _ = model.objects.filter(
            **selector,
            version=current.revision,
        ).delete()

        require(
            deleted == 1,
            "Unexpected configuration deletion result.",
        )

        new_value = None

    else:

        validate_configuration_override(
            definition=definition,
            value=value,
            scope=scope,
        )

        if action == "create":

            record = model(
                **selector,
                value=value,
                version=next_version,
                definition_version=current.definition_version,
                updated_by=actor,
            )

            record.full_clean()
            record.save(force_insert=True)

        else:

            require(
                not (
                    type(value) is type(current.override_value)
                    and value == current.override_value
                ),
                "Configuration value is unchanged.",
            )

            record = model.objects.get(**selector)

            require(
                record.version == current.revision,
                "Configuration revision mismatch.",
            )

            record.value = value
            record.version = next_version
            record.definition_version = current.definition_version
            record.updated_by = actor

            record.full_clean()
            record.save()

        new_value = value

    ConfigurationChangeLog.objects.create(
        organization_id=current.organization_id,
        branch_id=current.branch_id,
        definition_id=current.definition_id,
        action=action,
        previous_value=current.override_value,
        new_value=new_value,
        previous_version=current.revision,
        new_version=next_version,
        definition_version=current.definition_version,
        changed_by=actor,
        reason=reason,
    )

    result = resolve_locked_configuration_revision(
        key=key,
        organization_id=organization_id,
        branch_id=branch_id,
    )

    require(
        result.revision == next_version,
        "Persisted configuration revision mismatch.",
    )

    require(
        result.has_override == (action != "reset"),
        "Persisted configuration state mismatch.",
    )

    require(
        type(result.override_value) is type(new_value)
        and result.override_value == new_value,
        "Persisted configuration value mismatch.",
    )

    return result
