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

ALTER TABLE public.attendance
ADD COLUMN s360_historical_evidence jsonb;


CREATE FUNCTION public.s360_capture_attendance_evidence()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, public
AS $$
DECLARE
    site_record record;
    employee_org bigint;
    scheduled_org bigint;
    actual_role text;
    scheduled_role text;
    direct_owner bigint;
    contract_owner bigint;
    site_owner bigint;
    contract_client bigint;
    actual_area bigint;
    scheduled_area bigint;
    actual_direct boolean;
    scheduled_direct boolean;
    category text;
BEGIN

    IF TG_OP = 'UPDATE' THEN
        IF OLD.verification_status = 'verified' THEN
            IF NEW.s360_historical_evidence
               IS DISTINCT FROM OLD.s360_historical_evidence THEN
                RAISE EXCEPTION
                    'Historical attendance evidence is immutable'
                    USING ERRCODE = '23514';
            END IF;

            RETURN NEW;
        END IF;
    END IF;

    IF NEW.s360_historical_evidence IS NOT NULL THEN
        RAISE EXCEPTION
            'Historical evidence must be generated internally'
            USING ERRCODE = '23514';
    END IF;

    IF NEW.verification_status <> 'verified' THEN
        RETURN NEW;
    END IF;

    SELECT site_id, client_id, contract_id, region_id
    INTO site_record
    FROM public.sites
    WHERE site_id = NEW.site_id
    FOR SHARE;

    IF NOT FOUND THEN
        RAISE EXCEPTION
            'Verified attendance requires an existing site'
            USING ERRCODE = '23514';
    END IF;

    IF site_record.client_id IS NOT NULL THEN
        SELECT organization_id
        INTO direct_owner
        FROM public.clients
        WHERE client_id = site_record.client_id
        FOR SHARE;

        IF direct_owner IS NULL THEN
            RAISE EXCEPTION
                'Site client organization is missing'
                USING ERRCODE = '23514';
        END IF;
    END IF;

    IF site_record.contract_id IS NOT NULL THEN
        SELECT client_id
        INTO contract_client
        FROM public.contracts
        WHERE contract_id = site_record.contract_id
        FOR SHARE;

        SELECT organization_id
        INTO contract_owner
        FROM public.clients
        WHERE client_id = contract_client
        FOR SHARE;

        IF contract_owner IS NULL THEN
            RAISE EXCEPTION
                'Site contract organization is missing'
                USING ERRCODE = '23514';
        END IF;
    END IF;

    IF site_record.client_id IS NOT NULL
       AND site_record.contract_id IS NOT NULL
       AND site_record.client_id IS DISTINCT FROM contract_client THEN

        RAISE EXCEPTION
            'Site client and contract client mismatch'
            USING ERRCODE = '23514';

    END IF;

    site_owner := COALESCE(direct_owner, contract_owner);

    IF site_owner IS NULL THEN
        RAISE EXCEPTION
            'Attendance site organization cannot be established'
            USING ERRCODE = '23514';
    END IF;

    SELECT organization_id, role
    INTO scheduled_org, scheduled_role
    FROM public.employees
    WHERE employee_id = NEW.scheduled_guard_id
    FOR SHARE;

    IF scheduled_org IS DISTINCT FROM site_owner
       OR scheduled_role IS NULL
       OR scheduled_role NOT IN ('guard', 'supervisor') THEN

        RAISE EXCEPTION
            'Scheduled employee ownership or role mismatch'
            USING ERRCODE = '23514';

    END IF;

    SELECT EXISTS (
        SELECT 1
        FROM public.sites_guards
        WHERE site_id = NEW.site_id
          AND employee_id = NEW.scheduled_guard_id
    )
    INTO scheduled_direct;

    SELECT deployment_area_id
    INTO scheduled_area
    FROM public.deployment_areas
    WHERE employee_id = NEW.scheduled_guard_id
      AND region_id = site_record.region_id
      AND status = 'active'
      AND start_date <= NEW.date
      AND (end_date IS NULL OR end_date >= NEW.date)
    ORDER BY deployment_area_id
    LIMIT 1
    FOR SHARE;

    IF NOT scheduled_direct AND scheduled_area IS NULL THEN
        RAISE EXCEPTION
            'Scheduled employee historical eligibility missing'
            USING ERRCODE = '23514';
    END IF;

    IF NEW.present THEN

        SELECT organization_id, role
        INTO employee_org, actual_role
        FROM public.employees
        WHERE employee_id = NEW.attended_guard_id
        FOR SHARE;

        IF employee_org IS DISTINCT FROM site_owner
           OR actual_role IS NULL
           OR actual_role NOT IN ('guard', 'supervisor') THEN

            RAISE EXCEPTION
                'Actual employee ownership or role mismatch'
                USING ERRCODE = '23514';

        END IF;

        SELECT EXISTS (
            SELECT 1
            FROM public.sites_guards
            WHERE site_id = NEW.site_id
              AND employee_id = NEW.attended_guard_id
        )
        INTO actual_direct;

        SELECT deployment_area_id
        INTO actual_area
        FROM public.deployment_areas
        WHERE employee_id = NEW.attended_guard_id
          AND region_id = site_record.region_id
          AND status = 'active'
          AND start_date <= NEW.date
          AND (end_date IS NULL OR end_date >= NEW.date)
        ORDER BY deployment_area_id
        LIMIT 1
        FOR SHARE;

        IF NOT actual_direct AND actual_area IS NULL THEN
            RAISE EXCEPTION
                'Actual employee historical eligibility missing'
                USING ERRCODE = '23514';
        END IF;

    ELSE

        IF NEW.attended_guard_id IS NOT NULL
           OR NEW.employee_id IS DISTINCT FROM NEW.scheduled_guard_id THEN

            RAISE EXCEPTION
                'Absent attendance employee mismatch'
                USING ERRCODE = '23514';

        END IF;

    END IF;

    SELECT shift_type
    INTO category
    FROM public.shifts
    WHERE shift_id = NEW.shift_id
    FOR SHARE;

    IF category IS NULL OR category NOT IN ('day', 'night') THEN
        RAISE EXCEPTION
            'Historical attendance requires a valid shift'
            USING ERRCODE = '23514';
    END IF;

    NEW.s360_historical_evidence := jsonb_build_object(
        'version', 1,
        'organization_id', site_owner,
        'site_id', NEW.site_id,
        'client_id', COALESCE(site_record.client_id, contract_client),
        'contract_id', site_record.contract_id,
        'region_id', site_record.region_id,
        'scheduled_guard_id', NEW.scheduled_guard_id,
        'attended_guard_id', NEW.attended_guard_id,
        'attendance_date', NEW.date,
        'shift_id', NEW.shift_id,
        'shift_category', category,
        'present', NEW.present,
        'scheduled_direct_assignment', scheduled_direct,
        'scheduled_deployment_area_id', scheduled_area,
        'actual_direct_assignment', actual_direct,
        'actual_deployment_area_id', actual_area,
        'verified_by_id', NEW.verified_by_id,
        'verified_at', NEW.verified_at,
        'verification_method', NEW.verification_method,
        'captured_at', clock_timestamp()
    );

    RETURN NEW;
END;
$$;


CREATE TRIGGER s360_capture_attendance_evidence
BEFORE INSERT OR UPDATE
ON public.attendance
FOR EACH ROW
EXECUTE FUNCTION public.s360_capture_attendance_evidence();

ALTER TABLE public.attendance
ENABLE ALWAYS TRIGGER s360_capture_attendance_evidence;


ALTER TABLE public.attendance
ADD CONSTRAINT s360_verified_attendance_evidence_required
CHECK (
    (
        verification_status = 'verified'
        AND s360_historical_evidence IS NOT NULL
    )
    OR
    (
        verification_status <> 'verified'
        AND s360_historical_evidence IS NULL
    )
);
"""


REVERSE_SQL = """
LOCK TABLE public.attendance IN ACCESS EXCLUSIVE MODE;

DO $$
BEGIN
    IF EXISTS (
        SELECT 1
        FROM public.attendance
        WHERE s360_historical_evidence IS NOT NULL
    ) THEN
        RAISE EXCEPTION
            'Cannot remove recorded historical attendance evidence';
    END IF;
END;
$$;

ALTER TABLE public.attendance
DROP CONSTRAINT s360_verified_attendance_evidence_required;

DROP TRIGGER s360_capture_attendance_evidence
ON public.attendance;

DROP FUNCTION public.s360_capture_attendance_evidence();

ALTER TABLE public.attendance
DROP COLUMN s360_historical_evidence;
"""


class Migration(migrations.Migration):

    atomic = True

    dependencies = [
        ("webroaster", "0125_attendance_shift_uniqueness"),
    ]

    operations = [
        migrations.RunSQL(
            sql=FORWARD_SQL,
            reverse_sql=REVERSE_SQL,
        ),
    ]