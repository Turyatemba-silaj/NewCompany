
from dataclasses import dataclass

from enterprise.models import (
    Organization,
    Branch,
    ConfigurationDefinition,
    OrganizationConfiguration,
    BranchConfiguration,
)

from enterprise.configuration_validation import (
    ConfigurationValidationError,
    validate_configuration_key,
    validate_configuration_definition,
    validate_configuration_override,
)

from enterprise.configuration_baseline import (
    validate_critical_configuration,
)


class ConfigurationResolutionError(
    ConfigurationValidationError
):
    pass


@dataclass(frozen=True, slots=True)
class EffectiveConfiguration:

    key: str
    value: bool | int | str
    source: str
    organization_id: int
    branch_id: int | None
    definition_id: int
    definition_version: int
    override_version: int | None


def require(condition, message):

    if not condition:
        raise ConfigurationResolutionError(message)


def validate_identifier(value):

    require(
        type(value) is int
        and 1 <= value <= 2**63 - 1,
        "Invalid organizational identifier.",
    )

    return value


def resolve_organizational_context(
    *,
    organization_id,
    branch_id=None,
):

    validate_identifier(organization_id)

    if branch_id is not None:
        validate_identifier(branch_id)

    organization = Organization.objects.filter(
        pk=organization_id,
        is_active=True,
    ).first()

    require(
        organization is not None,
        "Organization unavailable.",
    )

    branch = None

    if branch_id is not None:

        branch = Branch.objects.filter(
            pk=branch_id,
            organization_id=organization_id,
            is_active=True,
        ).first()

        require(
            branch is not None,
            "Branch unavailable within organization.",
        )

    return organization, branch


def validate_stored_override(
    *,
    definition,
    override,
    scope,
):

    require(
        override.definition_id == definition.pk,
        "Configuration definition mismatch.",
    )

    require(
        type(override.version) is int
        and override.version >= 1,
        "Invalid override version.",
    )

    require(
        override.definition_version
        == definition.schema_version,
        "Outdated configuration override.",
    )

    return validate_configuration_override(
        definition=definition,
        value=override.value,
        scope=scope,
    )


def _resolve_configuration_snapshot(
    *,
    key,
    organization_id,
    branch_id=None,
):
    """
    Internal read-only configuration resolver.

    Callers must independently authorize the
    requested organizational scope.
    """

    validate_configuration_key(key)

    organization, branch = resolve_organizational_context(
        organization_id=organization_id,
        branch_id=branch_id,
    )

    definition = (
        ConfigurationDefinition.objects
        .select_related("category")
        .filter(key=key)
        .first()
    )

    require(
        definition is not None,
        "Unknown configuration definition.",
    )

    validate_critical_configuration(definition)

    require(
        definition.is_active,
        "Configuration definition is inactive.",
    )

    require(
        definition.category.is_active,
        "Configuration category is inactive.",
    )

    value = definition.default_value
    source = "default"
    override_version = None

    organization_override = (
        OrganizationConfiguration.objects
        .filter(
            organization_id=organization.pk,
            definition_id=definition.pk,
        )
        .first()
    )

    if organization_override is not None:

        value = validate_stored_override(
            definition=definition,
            override=organization_override,
            scope="organization",
        )

        source = "organization"
        override_version = organization_override.version

    if branch is not None:

        branch_override = (
            BranchConfiguration.objects
            .filter(
                branch_id=branch.pk,
                definition_id=definition.pk,
            )
            .first()
        )

        if branch_override is not None:

            value = validate_stored_override(
                definition=definition,
                override=branch_override,
                scope="branch",
            )

            source = "branch"
            override_version = branch_override.version

    return EffectiveConfiguration(
        key=definition.key,
        value=value,
        source=source,
        organization_id=organization.pk,
        branch_id=branch.pk if branch else None,
        definition_id=definition.pk,
        definition_version=definition.schema_version,
        override_version=override_version,
    )



def _resolve_configuration_legacy(
    *,
    key,
    organization_id,
    branch_id=None,
) -> EffectiveConfiguration:
    """Resolve configuration from one consistent database snapshot.

    This internal resolver does not authorize the calling user.
    Callers remain responsible for organizational access control.
    """

    from django.db import connections, transaction

    conn = connections["default"]

    if conn.vendor != "postgresql":
        raise ConfigurationResolutionError(
            "Consistent configuration resolution requires PostgreSQL."
        )

    def resolve_snapshot():
        return _resolve_configuration_snapshot(
            key=key,
            organization_id=organization_id,
            branch_id=branch_id,
        )

    if conn.in_atomic_block:

        if conn.needs_rollback:
            raise ConfigurationResolutionError(
                "Configuration transaction requires rollback."
            )

        with conn.cursor() as cursor:
            cursor.execute("SHOW transaction_isolation")
            isolation = cursor.fetchone()[0]

        if isolation not in (
            "repeatable read",
            "serializable",
        ):
            raise ConfigurationResolutionError(
                "Configuration resolution requires a consistent "
                "transaction snapshot."
            )

        return resolve_snapshot()

    if not conn.get_autocommit():
        raise ConfigurationResolutionError(
            "Configuration resolution requires a managed transaction."
        )

    with transaction.atomic(using="default"):

        with conn.cursor() as cursor:
            cursor.execute(
                "SET TRANSACTION ISOLATION LEVEL "
                "REPEATABLE READ READ ONLY"
            )

        return resolve_snapshot()



def _resolve_configuration_single_statement(
    *,
    key,
    organization_id,
    branch_id=None,
):
    """Read all configuration inputs from one SQL snapshot."""

    import json

    from django.db import connections
    from enterprise.models import ConfigurationCategory

    validate_configuration_key(key)
    validate_identifier(organization_id)

    if branch_id is not None:
        validate_identifier(branch_id)

    conn = connections["default"]

    sql = """
        SELECT
            org.id,
            br.id,
            to_jsonb(d)::text,
            to_jsonb(c)::text,
            to_jsonb(oc)::text,
            to_jsonb(bc)::text
        FROM (
            SELECT
                %s::bigint AS organization_id,
                %s::bigint AS branch_id,
                %s::text AS configuration_key
        ) AS request

        LEFT JOIN public.enterprise_organization AS org
            ON org.id = request.organization_id
            AND org.is_active IS TRUE

        LEFT JOIN public.enterprise_branch AS br
            ON br.id = request.branch_id
            AND br.organization_id = org.id
            AND br.is_active IS TRUE

        LEFT JOIN public.enterprise_configurationdefinition AS d
            ON d.key = request.configuration_key

        LEFT JOIN public.enterprise_configurationcategory AS c
            ON c.id = d.category_id

        LEFT JOIN public.enterprise_organizationconfiguration AS oc
            ON oc.organization_id = org.id
            AND oc.definition_id = d.id

        LEFT JOIN public.enterprise_branchconfiguration AS bc
            ON bc.branch_id = br.id
            AND bc.definition_id = d.id
    """

    with conn.cursor() as cursor:

        cursor.execute(
            sql,
            [organization_id, branch_id, key],
        )

        rows = cursor.fetchmany(2)

    require(
        len(rows) == 1,
        "Invalid configuration snapshot cardinality.",
    )

    (
        resolved_org,
        resolved_branch,
        definition_json,
        category_json,
        organization_json,
        branch_json,
    ) = rows[0]

    require(
        resolved_org is not None,
        "Organization unavailable.",
    )

    if branch_id is not None:

        require(
            resolved_branch is not None,
            "Branch unavailable within organization.",
        )

    require(
        definition_json is not None,
        "Unknown configuration definition.",
    )

    require(
        category_json is not None,
        "Configuration category unavailable.",
    )

    d = json.loads(definition_json)
    c = json.loads(category_json)

    require(
        d["category_id"] == c["id"],
        "Configuration category mismatch.",
    )

    category = ConfigurationCategory(
        id=c["id"],
        code=c["code"],
        is_active=c["is_active"],
    )

    definition = ConfigurationDefinition(
        id=d["id"],
        category=category,
        key=d["key"],
        value_type=d["value_type"],
        default_value=d["default_value"],
        validation_rules=d["validation_rules"],
        allow_organization_override=d[
            "allow_organization_override"
        ],
        allow_branch_override=d[
            "allow_branch_override"
        ],
        is_security_critical=d["is_security_critical"],
        is_active=d["is_active"],
        schema_version=d["schema_version"],
    )

    validate_critical_configuration(definition)

    require(
        definition.is_active,
        "Configuration definition is inactive.",
    )

    require(
        definition.category.is_active,
        "Configuration category is inactive.",
    )

    value = definition.default_value
    source = "default"
    override_version = None

    if organization_json is not None:

        data = json.loads(organization_json)

        require(
            data["organization_id"] == resolved_org,
            "Organization configuration scope mismatch.",
        )

        override = OrganizationConfiguration(
            id=data["id"],
            organization_id=data["organization_id"],
            definition_id=data["definition_id"],
            value=data["value"],
            version=data["version"],
            definition_version=data["definition_version"],
        )

        value = validate_stored_override(
            definition=definition,
            override=override,
            scope="organization",
        )

        source = "organization"
        override_version = override.version

    if branch_json is not None:

        data = json.loads(branch_json)

        require(
            data["branch_id"] == resolved_branch,
            "Branch configuration scope mismatch.",
        )

        override = BranchConfiguration(
            id=data["id"],
            branch_id=data["branch_id"],
            definition_id=data["definition_id"],
            value=data["value"],
            version=data["version"],
            definition_version=data["definition_version"],
        )

        value = validate_stored_override(
            definition=definition,
            override=override,
            scope="branch",
        )

        source = "branch"
        override_version = override.version

    return EffectiveConfiguration(
        key=definition.key,
        value=value,
        source=source,
        organization_id=resolved_org,
        branch_id=resolved_branch,
        definition_id=definition.pk,
        definition_version=definition.schema_version,
        override_version=override_version,
    )


def resolve_configuration(
    *,
    key,
    organization_id,
    branch_id=None,
) -> EffectiveConfiguration:
    """Resolve configuration from one PostgreSQL statement.

    Callers must independently authorize organizational scope.
    A statement snapshot is not a transaction-wide policy lock.
    """

    from django.db import connections

    conn = connections["default"]

    require(
        conn.vendor == "postgresql",
        "Consistent configuration resolution requires PostgreSQL.",
    )

    require(
        not conn.needs_rollback,
        "Configuration transaction requires rollback.",
    )

    require(
        conn.in_atomic_block or conn.get_autocommit(),
        "Configuration resolution requires a managed transaction.",
    )

    return _resolve_configuration_single_statement(
        key=key,
        organization_id=organization_id,
        branch_id=branch_id,
    )
