
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db import connection

from enterprise.configuration_unicode_policy import (
    is_configuration_text,
)


class ConfigurationSecurityError(PermissionDenied):
    pass


def require(condition, message):

    if not condition:
        raise ConfigurationSecurityError(message)


def validate_identifier(value):

    require(
        type(value) is int
        and 1 <= value <= 2**63 - 1,
        "Invalid identifier.",
    )

    return value


def validate_change_reason(reason):

    require(
        type(reason) is str,
        "Change reason must be a string.",
    )

    require(
        1 <= len(reason) <= 1000,
        "Change reason must contain 1 to 1000 characters.",
    )

    require(
        is_configuration_text(reason, 1000),
        "Invalid change reason.",
    )

    return reason


def validate_expected_version(version):

    require(
        type(version) is int
        and 0 <= version <= 2147483646,
        "Invalid expected configuration version.",
    )

    return version


def require_configuration_transaction():

    require(
        connection.vendor == "postgresql",
        "Unsupported configuration database.",
    )

    require(
        connection.features.supports_transactions,
        "Transactions are required.",
    )

    require(
        connection.features.has_select_for_update,
        "Row-level locking is required.",
    )

    require(
        connection.in_atomic_block,
        "An active transaction is required.",
    )

    require(
        not connection.needs_rollback,
        "Transaction requires rollback.",
    )


def apply_configuration_transaction_limits():

    require_configuration_transaction()

    with connection.cursor() as cursor:

        cursor.execute(
            "SET LOCAL lock_timeout = '3s'"
        )

        cursor.execute(
            "SET LOCAL statement_timeout = '15s'"
        )

        cursor.execute(
            "SET LOCAL idle_in_transaction_session_timeout = '30s'"
        )


def lock_configuration_administrator(*, actor_id):

    require_configuration_transaction()

    validate_identifier(actor_id)

    User = get_user_model()

    actor = (
        User.objects
        .select_for_update()
        .filter(pk=actor_id)
        .first()
    )

    require(
        actor is not None,
        "Configuration administrator unavailable.",
    )

    require(
        actor.is_active
        and actor.is_staff
        and actor.is_superuser,
        "Configuration administrator authorization denied.",
    )

    return actor
