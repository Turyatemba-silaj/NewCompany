from django.db import migrations


FORWARD_SQL = """
CREATE FUNCTION secure360_guard_identity_lifecycle()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN

    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION
            'Employee identity deletion is prohibited'
            USING ERRCODE = '23514';
    END IF;

    IF TG_OP = 'TRUNCATE' THEN
        RAISE EXCEPTION
            'Employee identity truncation is prohibited'
            USING ERRCODE = '23514';
    END IF;

    IF TG_OP = 'INSERT' THEN

        IF NEW.is_active IS NOT TRUE
           OR NEW.verified_by_id IS NULL
           OR NEW.verified_at IS NULL
           OR NEW.verified_at > clock_timestamp()
           OR NEW.verified_by_id = NEW.user_id
           OR NEW.verification_reason !~ '[^[:space:]]'
           OR char_length(NEW.verification_reason) > 4000
           OR NEW.revoked_by_id IS NOT NULL
           OR NEW.revoked_at IS NOT NULL
           OR NEW.revocation_reason <> ''
        THEN
            RAISE EXCEPTION
                'Invalid initial employee identity'
                USING ERRCODE = '23514';
        END IF;

        IF NOT EXISTS (
            SELECT 1 FROM auth_user
            WHERE id = NEW.verified_by_id
              AND is_active
              AND is_staff
              AND is_superuser
        ) THEN
            RAISE EXCEPTION
                'Invalid identity verification administrator'
                USING ERRCODE = '23514';
        END IF;

        IF NOT EXISTS (
            SELECT 1 FROM auth_user
            WHERE id = NEW.user_id
              AND is_active
        ) THEN
            RAISE EXCEPTION
                'Inactive identity account'
                USING ERRCODE = '23514';
        END IF;

        IF NOT EXISTS (
            SELECT 1 FROM employees
            WHERE employee_id = NEW.employee_id
              AND status = 'active'
        ) THEN
            RAISE EXCEPTION
                'Inactive employee identity'
                USING ERRCODE = '23514';
        END IF;

        RETURN NEW;

    END IF;

    IF TG_OP = 'UPDATE' THEN

        IF OLD.revoked_at IS NOT NULL THEN
            RAISE EXCEPTION
                'Revoked identities are immutable'
                USING ERRCODE = '23514';
        END IF;

        IF NEW.id IS DISTINCT FROM OLD.id
           OR NEW.employee_id IS DISTINCT FROM OLD.employee_id
           OR NEW.user_id IS DISTINCT FROM OLD.user_id
           OR NEW.verified_by_id IS DISTINCT FROM OLD.verified_by_id
           OR NEW.verified_at IS DISTINCT FROM OLD.verified_at
           OR NEW.verification_reason IS DISTINCT FROM OLD.verification_reason
           OR NEW.created_at IS DISTINCT FROM OLD.created_at
        THEN
            RAISE EXCEPTION
                'Identity verification history is immutable'
                USING ERRCODE = '23514';
        END IF;

        IF OLD.is_active IS NOT TRUE
           OR NEW.is_active IS NOT FALSE
           OR NEW.revoked_by_id IS NULL
           OR NEW.revoked_at IS NULL
           OR NEW.revoked_at < OLD.verified_at
           OR NEW.revoked_at > clock_timestamp()
           OR NEW.revocation_reason !~ '[^[:space:]]'
           OR char_length(NEW.revocation_reason) > 4000
        THEN
            RAISE EXCEPTION
                'Only valid identity revocation is permitted'
                USING ERRCODE = '23514';
        END IF;

        IF NOT EXISTS (
            SELECT 1 FROM auth_user
            WHERE id = NEW.revoked_by_id
              AND is_active
              AND is_staff
              AND is_superuser
        ) THEN
            RAISE EXCEPTION
                'Invalid identity revocation administrator'
                USING ERRCODE = '23514';
        END IF;

        RETURN NEW;

    END IF;

    RAISE EXCEPTION 'Unsupported identity operation';

END;
$$;

CREATE TRIGGER secure360_identity_lifecycle
BEFORE INSERT OR UPDATE OR DELETE
ON enterprise_employeeidentity
FOR EACH ROW
EXECUTE FUNCTION secure360_guard_identity_lifecycle();

CREATE TRIGGER secure360_identity_no_truncate
BEFORE TRUNCATE
ON enterprise_employeeidentity
FOR EACH STATEMENT
EXECUTE FUNCTION secure360_guard_identity_lifecycle();
"""


REVERSE_SQL = """
DROP TRIGGER secure360_identity_no_truncate
ON enterprise_employeeidentity;

DROP TRIGGER secure360_identity_lifecycle
ON enterprise_employeeidentity;

DROP FUNCTION secure360_guard_identity_lifecycle();
"""


def install_protection(apps, schema_editor):

    if schema_editor.connection.vendor != "postgresql":
        raise RuntimeError(
            "Employee identity lifecycle protection "
            "requires PostgreSQL."
        )

    Identity = apps.get_model(
        "enterprise", "EmployeeIdentity"
    )

    if Identity.objects.using(
        schema_editor.connection.alias
    ).exists():
        raise RuntimeError(
            "Existing identities require a lifecycle review."
        )

    schema_editor.execute(FORWARD_SQL)


def remove_protection(apps, schema_editor):

    if schema_editor.connection.vendor != "postgresql":
        raise RuntimeError("PostgreSQL required.")

    schema_editor.execute(REVERSE_SQL)


class Migration(migrations.Migration):

    atomic = True

    dependencies = [
        ("enterprise", "0010_employeeidentity"),
    ]

    operations = [
        migrations.RunPython(
            install_protection,
            remove_protection,
        ),
    ]
