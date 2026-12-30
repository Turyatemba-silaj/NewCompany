from django.db import migrations


FORWARD_SQL = """
LOCK TABLE public.attendance IN ACCESS EXCLUSIVE MODE;

DO $$
BEGIN
    IF EXISTS (
        SELECT 1
        FROM public.attendance
        WHERE verification_status IS DISTINCT FROM 'pending'
           OR verified_by_id IS NOT NULL
           OR verified_at IS NOT NULL
           OR COALESCE(verification_method, '') <> ''
    ) THEN
        RAISE EXCEPTION
            'Historical attendance requires individual evidence review'
            USING ERRCODE = '23514';
    END IF;
END;
$$;

CREATE FUNCTION public.s360_verified_attendance_guard()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, public
AS $$
DECLARE
    actual_org bigint;
    scheduled_org bigint;
    verifier_org bigint;
    verifier_role text;
BEGIN
    IF TG_OP = 'DELETE' THEN
        IF OLD.verification_status = 'verified' THEN
            RAISE EXCEPTION
                'Verified attendance cannot be deleted'
                USING ERRCODE = '23514';
        END IF;
        RETURN OLD;
    END IF;

    IF TG_OP = 'UPDATE' THEN
        IF OLD.verification_status = 'verified'
           AND NEW IS DISTINCT FROM OLD THEN
            RAISE EXCEPTION
                'Verified attendance is immutable'
                USING ERRCODE = '23514';
        END IF;
    END IF;

    IF NEW.verification_status NOT IN
        ('pending', 'verified', 'rejected', 'exception') THEN
        RAISE EXCEPTION
            'Invalid attendance verification status'
            USING ERRCODE = '23514';
    END IF;

    IF NEW.verification_status = 'verified' THEN

        IF NEW.verified_by_id IS NULL
           OR NEW.verified_at IS NULL
           OR NEW.site_id IS NULL
           OR NEW.shift_id IS NULL
           OR NEW.scheduled_guard_id IS NULL THEN

            RAISE EXCEPTION
                'Verified attendance requires complete evidence'
                USING ERRCODE = '23514';

        END IF;

        SELECT organization_id
        INTO scheduled_org
        FROM public.employees
        WHERE employee_id = NEW.scheduled_guard_id
        FOR SHARE;

        SELECT organization_id, role
        INTO verifier_org, verifier_role
        FROM public.employees
        WHERE employee_id = NEW.verified_by_id
        FOR SHARE;

        IF scheduled_org IS NULL
           OR verifier_org IS DISTINCT FROM scheduled_org THEN

            RAISE EXCEPTION
                'Attendance verifier organization mismatch'
                USING ERRCODE = '23514';

        END IF;

        IF verifier_role IS NULL
           OR verifier_role NOT IN
               ('supervisor', 'manager', 'operations_officer') THEN

            RAISE EXCEPTION
                'Invalid attendance verifier role'
                USING ERRCODE = '23514';

        END IF;

        IF NEW.present THEN

            IF NEW.attended_guard_id IS NULL
               OR NEW.employee_id IS DISTINCT FROM
                  NEW.attended_guard_id THEN

                RAISE EXCEPTION
                    'Actual attending employee mismatch'
                    USING ERRCODE = '23514';

            END IF;

            SELECT organization_id
            INTO actual_org
            FROM public.employees
            WHERE employee_id = NEW.attended_guard_id
            FOR SHARE;

            IF actual_org IS DISTINCT FROM scheduled_org THEN

                RAISE EXCEPTION
                    'Cross-organization attendance denied'
                    USING ERRCODE = '23514';

            END IF;

            IF NEW.verified_by_id = NEW.attended_guard_id THEN

                RAISE EXCEPTION
                    'Self-verification of attendance denied'
                    USING ERRCODE = '23514';

            END IF;

        END IF;
    END IF;

    RETURN NEW;
END;
$$;

CREATE TRIGGER s360_verified_attendance_guard
BEFORE INSERT OR UPDATE OR DELETE
ON public.attendance
FOR EACH ROW
EXECUTE FUNCTION public.s360_verified_attendance_guard();

ALTER TABLE public.attendance
ENABLE ALWAYS TRIGGER s360_verified_attendance_guard;


CREATE FUNCTION public.s360_attendance_no_truncate()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    RAISE EXCEPTION
        'Attendance truncation prohibited'
        USING ERRCODE = '23514';
END;
$$;

CREATE TRIGGER s360_attendance_no_truncate
BEFORE TRUNCATE ON public.attendance
FOR EACH STATEMENT
EXECUTE FUNCTION public.s360_attendance_no_truncate();

ALTER TABLE public.attendance
ENABLE ALWAYS TRIGGER s360_attendance_no_truncate;


CREATE FUNCTION public.s360_verified_shift_guard()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, public
AS $$
BEGIN
    IF NEW.shift_type IS DISTINCT FROM OLD.shift_type
       AND EXISTS (
           SELECT 1
           FROM public.attendance
           WHERE shift_id = OLD.shift_id
             AND verification_status = 'verified'
       ) THEN

        RAISE EXCEPTION
            'Verified attendance shift category is immutable'
            USING ERRCODE = '23514';

    END IF;

    RETURN NEW;
END;
$$;

CREATE TRIGGER s360_verified_shift_guard
BEFORE UPDATE ON public.shifts
FOR EACH ROW
EXECUTE FUNCTION public.s360_verified_shift_guard();

ALTER TABLE public.shifts
ENABLE ALWAYS TRIGGER s360_verified_shift_guard;
"""


REVERSE_SQL = """
DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM public.attendance
        WHERE verification_status = 'verified'
    ) THEN
        RAISE EXCEPTION
            'Cannot remove protection from verified attendance';
    END IF;
END;
$$;

DROP TRIGGER s360_verified_shift_guard ON public.shifts;
DROP FUNCTION public.s360_verified_shift_guard();

DROP TRIGGER s360_attendance_no_truncate ON public.attendance;
DROP FUNCTION public.s360_attendance_no_truncate();

DROP TRIGGER s360_verified_attendance_guard ON public.attendance;
DROP FUNCTION public.s360_verified_attendance_guard();
"""


class Migration(migrations.Migration):

    atomic = True

    dependencies = [
        (
            "webroaster",
            "0123_organization_specific_payroll_period",
        ),
    ]

    operations = [
        migrations.RunSQL(
            sql=FORWARD_SQL,
            reverse_sql=REVERSE_SQL,
        ),
    ]