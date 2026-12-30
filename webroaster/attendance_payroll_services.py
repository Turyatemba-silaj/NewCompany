from django.apps import apps
from django.core.exceptions import ValidationError


def verified_attendance_queryset(
    *,
    organization_id,
    employee_id,
    start_date,
    end_date,
):
    """
    Return verified attendance candidates for one employee.

    Historical eligibility evidence and trusted verifier
    authorization must be integrated before production use.
    """

    if not organization_id or not employee_id:
        raise ValidationError(
            "Organization and employee are required."
        )

    if not start_date or not end_date:
        raise ValidationError(
            "Attendance period is required."
        )

    if start_date > end_date:
        raise ValidationError(
            "Invalid attendance period."
        )

    Attendance = apps.get_model(
        "webroaster", "Attendance"
    )

    return Attendance.objects.filter(
        employee_id=employee_id,
        employee__organization_id=organization_id,
        attended_guard_id=employee_id,
        attended_guard__organization_id=organization_id,
        scheduled_guard__organization_id=organization_id,
        verified_by__organization_id=organization_id,
        verification_status="verified",
        verified_at__isnull=False,
        present=True,
        site__isnull=False,
        shift__shift_type__in=("day", "night"),
        date__range=(start_date, end_date),
    )


def verified_shift_candidates(
    *,
    organization_id,
    employee_id,
    start_date,
    end_date,
):
    queryset = verified_attendance_queryset(
        organization_id=organization_id,
        employee_id=employee_id,
        start_date=start_date,
        end_date=end_date,
    )

    return tuple(
        queryset.order_by(
            "date",
            "shift__shift_type",
        ).values_list(
            "date",
            "shift__shift_type",
        ).distinct()
    )


def count_verified_shift_candidates(
    *,
    organization_id,
    employee_id,
    start_date,
    end_date,
):
    # Candidate only; authoritative payroll uses sealed historical evidence.
    return len({
        work_date for work_date, _category in verified_shift_candidates(
            organization_id=organization_id,
            employee_id=employee_id,
            start_date=start_date,
            end_date=end_date,
        )
    })