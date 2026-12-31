from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion

FORWARD_SQL = """
CREATE FUNCTION public.s360_workflow_attendance_review_guard()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, public
AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        IF OLD.verification_status IN ('verified', 'rejected') THEN
            RAISE EXCEPTION 'Reviewed attendance cannot be deleted' USING ERRCODE = '23514';
        END IF;
        RETURN OLD;
    END IF;
    IF TG_OP = 'UPDATE' AND OLD.verification_status IN ('verified', 'rejected') THEN
        IF NEW IS DISTINCT FROM OLD THEN
            RAISE EXCEPTION 'Reviewed attendance is immutable' USING ERRCODE = '23514';
        END IF;
        RETURN NEW;
    END IF;
    IF NEW.verification_status IN ('verified', 'rejected') THEN
        IF TG_OP <> 'UPDATE' THEN
            RAISE EXCEPTION 'Review requires a pending record' USING ERRCODE = '23514';
        END IF;
        IF OLD.verification_status <> 'pending'
           OR NEW.recorded_by_id IS NULL
           OR NEW.reviewed_by_user_id IS NULL OR NEW.reviewed_by_employee_id IS NULL
           OR NEW.reviewed_at IS NULL OR NEW.reviewed_at > clock_timestamp()
           OR NEW.recorded_by_id = NEW.reviewed_by_user_id
           OR NEW.site_id IS NULL OR NEW.shift_id IS NULL OR NEW.scheduled_guard_id IS NULL
           OR NEW.reviewed_by_employee_id = NEW.employee_id
           OR NEW.reviewed_by_employee_id = NEW.scheduled_guard_id
           OR NEW.reviewed_by_employee_id = NEW.attended_guard_id THEN
            RAISE EXCEPTION 'Invalid review provenance' USING ERRCODE = '23514';
        END IF;
        IF (to_jsonb(NEW) - ARRAY['verification_status','verification_method','verified_by_id',
            'verified_at','reviewed_by_user_id','reviewed_by_employee_id','reviewed_at',
            'review_reason','updated_at','s360_historical_evidence'])
           IS DISTINCT FROM
           (to_jsonb(OLD) - ARRAY['verification_status','verification_method','verified_by_id',
            'verified_at','reviewed_by_user_id','reviewed_by_employee_id','reviewed_at',
            'review_reason','updated_at','s360_historical_evidence']) THEN
            RAISE EXCEPTION 'Review cannot change recorded attendance' USING ERRCODE = '23514';
        END IF;
        IF NOT EXISTS (
            SELECT 1 FROM public.enterprise_employeeidentity i
            JOIN public.auth_user u ON u.id = i.user_id
            JOIN public.employees e ON e.employee_id = i.employee_id
            JOIN public.employees actual ON actual.employee_id = NEW.employee_id
            JOIN public.employees scheduled ON scheduled.employee_id = NEW.scheduled_guard_id
            WHERE i.user_id = NEW.reviewed_by_user_id
              AND i.employee_id = NEW.reviewed_by_employee_id
              AND u.is_active AND u.is_staff AND i.is_active
              AND i.verified_by_id IS NOT NULL AND i.verified_by_id <> i.user_id
              AND i.verified_at IS NOT NULL AND i.verified_at <= NEW.reviewed_at
              AND btrim(i.verification_reason) <> ''
              AND i.revoked_at IS NULL AND i.revoked_by_id IS NULL
              AND e.status = 'active'
              AND e.role IN ('supervisor','manager','operations_officer')
              AND e.organization_id = actual.organization_id
              AND e.organization_id = scheduled.organization_id
              AND (NEW.attended_guard_id IS NULL OR EXISTS (
                  SELECT 1 FROM public.employees a WHERE a.employee_id = NEW.attended_guard_id
                  AND a.organization_id = e.organization_id
              ))
        ) THEN
            RAISE EXCEPTION 'Invalid reviewer identity' USING ERRCODE = '23514';
        END IF;
        IF NEW.verification_status = 'verified' THEN
            IF NEW.verified_by_id IS DISTINCT FROM NEW.reviewed_by_employee_id
               OR NEW.verified_at IS DISTINCT FROM NEW.reviewed_at
               OR NEW.verification_method <> 'supervisor' THEN
                RAISE EXCEPTION 'Approval evidence mismatch' USING ERRCODE = '23514';
            END IF;
        ELSE
            IF btrim(NEW.review_reason) = '' OR NEW.verified_by_id IS NOT NULL
               OR NEW.verified_at IS NOT NULL OR NEW.verification_method <> ''
               OR NEW.s360_historical_evidence IS NOT NULL THEN
                RAISE EXCEPTION 'Rejection requires reason and no approval evidence' USING ERRCODE = '23514';
            END IF;
        END IF;
    ELSIF NEW.reviewed_by_user_id IS NOT NULL OR NEW.reviewed_by_employee_id IS NOT NULL
        OR NEW.reviewed_at IS NOT NULL OR NEW.review_reason <> '' THEN
        RAISE EXCEPTION 'Reviewer metadata requires a decision' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER s360_workflow_attendance_review_guard
BEFORE INSERT OR UPDATE OR DELETE ON public.attendance
FOR EACH ROW EXECUTE FUNCTION public.s360_workflow_attendance_review_guard();
ALTER TABLE public.attendance ENABLE ALWAYS TRIGGER s360_workflow_attendance_review_guard;
"""

# A rollback would destroy review evidence. Refuse it after any new review.
REVERSE_SQL = """
LOCK TABLE public.attendance IN ACCESS EXCLUSIVE MODE;
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM public.attendance WHERE reviewed_at IS NOT NULL
        OR reviewed_by_user_id IS NOT NULL OR reviewed_by_employee_id IS NOT NULL
        OR review_reason <> '') THEN
        RAISE EXCEPTION 'Review evidence exists; rollback requires a separate preservation plan';
    END IF;
END; $$;
DROP TRIGGER s360_workflow_attendance_review_guard ON public.attendance;
DROP FUNCTION public.s360_workflow_attendance_review_guard();
"""

class Migration(migrations.Migration):
    atomic = True
    dependencies = [
        ("webroaster", "0127_supervisor_pay_basis"),
        ("enterprise", "0027_attendance_recorder_delegation"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]
    operations = [
        migrations.AddField(model_name="attendance", name="reviewed_by_user",
            field=models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=django.db.models.deletion.PROTECT,
                blank=True, null=True, related_name="+", editable=False)),
        migrations.AddField(model_name="attendance", name="reviewed_by_employee",
            field=models.ForeignKey("webroaster.employee", on_delete=django.db.models.deletion.PROTECT,
                blank=True, null=True, related_name="+", editable=False)),
        migrations.AddField(model_name="attendance", name="reviewed_at",
            field=models.DateTimeField(blank=True, null=True, editable=False)),
        migrations.AddField(model_name="attendance", name="review_reason",
            field=models.CharField(max_length=500, blank=True, default="", editable=False)),
        migrations.RunSQL(FORWARD_SQL, REVERSE_SQL),
    ]
