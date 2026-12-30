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

DO $$
BEGIN
    IF EXISTS (
        SELECT 1
        FROM public.attendance a
        LEFT JOIN public.shifts s
            ON s.shift_id = a.shift_id
        WHERE (
            a.present IS TRUE
            OR a.scheduled_guard_id IS NOT NULL
            OR a.shift_id IS NOT NULL
        )
        AND (
            s.shift_type IS NULL
            OR s.shift_type NOT IN ('day', 'night')
        )
    ) THEN
        RAISE EXCEPTION
            'Historical attendance has invalid shift categories'
            USING ERRCODE = '23514';
    END IF;

    IF EXISTS (
        SELECT 1
        FROM public.attendance
        WHERE present IS TRUE
          AND attended_guard_id IS NULL
    ) THEN
        RAISE EXCEPTION
            'Present historical attendance lacks an actual guard'
            USING ERRCODE = '23514';
    END IF;

    IF EXISTS (
        SELECT 1
        FROM public.attendance a
        JOIN public.shifts s
            ON s.shift_id = a.shift_id
        WHERE a.present IS TRUE
          AND a.attended_guard_id IS NOT NULL
        GROUP BY
            a.attended_guard_id,
            a.date,
            s.shift_type
        HAVING COUNT(*) > 1
    ) THEN
        RAISE EXCEPTION
            'Duplicate historical actual guard shifts'
            USING ERRCODE = '23514';
    END IF;

    IF EXISTS (
        SELECT 1
        FROM public.attendance a
        JOIN public.shifts s
            ON s.shift_id = a.shift_id
        WHERE a.scheduled_guard_id IS NOT NULL
        GROUP BY
            a.scheduled_guard_id,
            a.date,
            s.shift_type
        HAVING COUNT(*) > 1
    ) THEN
        RAISE EXCEPTION
            'Duplicate historical scheduled guard shifts'
            USING ERRCODE = '23514';
    END IF;
END;
$$;

ALTER TABLE public.attendance
ADD COLUMN s360_shift_category text;

UPDATE public.attendance a
SET s360_shift_category = s.shift_type
FROM public.shifts s
WHERE s.shift_id = a.shift_id;

DO $$
BEGIN
    IF EXISTS (
        SELECT 1
        FROM public.attendance a
        LEFT JOIN public.shifts s
            ON s.shift_id = a.shift_id
        WHERE a.s360_shift_category
              IS DISTINCT FROM s.shift_type
    ) THEN
        RAISE EXCEPTION
            'Historical shift category reconciliation failed'
            USING ERRCODE = '23514';
    END IF;
END;
$$;

CREATE FUNCTION public.s360_attendance_shift_category()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, public
AS $$
DECLARE
    category text;
BEGIN
    IF NEW.shift_id IS NOT NULL THEN
        SELECT shift_type
        INTO category
        FROM public.shifts
        WHERE shift_id = NEW.shift_id
        FOR SHARE;
    END IF;

    NEW.s360_shift_category := category;

    IF NEW.present OR NEW.scheduled_guard_id IS NOT NULL THEN

        IF category IS NULL
           OR category NOT IN ('day', 'night') THEN
            RAISE EXCEPTION
                'Attendance requires a valid shift category'
                USING ERRCODE = '23514';
        END IF;

    END IF;

    IF NEW.present AND NEW.attended_guard_id IS NULL THEN
        RAISE EXCEPTION
            'Present attendance requires an actual guard'
            USING ERRCODE = '23514';
    END IF;

    RETURN NEW;
END;
$$;

CREATE TRIGGER s360_attendance_shift_category
BEFORE INSERT OR UPDATE
ON public.attendance
FOR EACH ROW
EXECUTE FUNCTION public.s360_attendance_shift_category();

ALTER TABLE public.attendance
ENABLE ALWAYS TRIGGER s360_attendance_shift_category;

CREATE UNIQUE INDEX s360_unique_actual_attendance_shift
ON public.attendance (
    attended_guard_id,
    date,
    s360_shift_category
)
WHERE present = TRUE
  AND attended_guard_id IS NOT NULL;

CREATE UNIQUE INDEX s360_unique_scheduled_attendance_shift
ON public.attendance (
    scheduled_guard_id,
    date,
    s360_shift_category
)
WHERE scheduled_guard_id IS NOT NULL;

CREATE FUNCTION public.s360_attendance_shift_type_guard()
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
       ) THEN
        RAISE EXCEPTION
            'Shift category cannot change after attendance capture'
            USING ERRCODE = '23514';
    END IF;

    RETURN NEW;
END;
$$;

CREATE TRIGGER s360_attendance_shift_type_guard
BEFORE UPDATE ON public.shifts
FOR EACH ROW
EXECUTE FUNCTION public.s360_attendance_shift_type_guard();

ALTER TABLE public.shifts
ENABLE ALWAYS TRIGGER s360_attendance_shift_type_guard;
"""


REVERSE_SQL = """
LOCK TABLE public.attendance IN ACCESS EXCLUSIVE MODE;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM public.attendance) THEN
        RAISE EXCEPTION
            'Cannot remove uniqueness protection from populated attendance';
    END IF;
END;
$$;

DROP TRIGGER s360_attendance_shift_type_guard
ON public.shifts;

DROP FUNCTION public.s360_attendance_shift_type_guard();

DROP INDEX public.s360_unique_scheduled_attendance_shift;
DROP INDEX public.s360_unique_actual_attendance_shift;

DROP TRIGGER s360_attendance_shift_category
ON public.attendance;

DROP FUNCTION public.s360_attendance_shift_category();

ALTER TABLE public.attendance
DROP COLUMN s360_shift_category;
"""


class Migration(migrations.Migration):

    atomic = True

    dependencies = [
        ("webroaster", "0124_verified_attendance_integrity"),
    ]

    operations = [
        migrations.RunSQL(
            sql=FORWARD_SQL,
            reverse_sql=REVERSE_SQL,
        ),
    ]