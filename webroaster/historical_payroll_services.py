from collections import defaultdict

from django.core.exceptions import ValidationError
from django.db import connection


# Candidate calculations only.
# Production activation requires trusted verification
# provenance and complete behavioral acceptance.

BASE_SQL = """
SELECT
    a.attendance_id,
    a.employee_id,
    a.scheduled_guard_id,
    a.attended_guard_id,
    a.date,
    a.s360_shift_category,
    a.present
FROM public.attendance a
JOIN public.employees employee
    ON employee.employee_id = a.employee_id
JOIN public.employees scheduled
    ON scheduled.employee_id = a.scheduled_guard_id
JOIN public.employees verifier
    ON verifier.employee_id = a.verified_by_id
LEFT JOIN public.employees actual
    ON actual.employee_id = a.attended_guard_id
WHERE a.verification_status = 'verified'
  AND a.verified_at IS NOT NULL
  AND a.s360_historical_evidence IS NOT NULL
  AND a.s360_historical_evidence ->> 'version' = '1'
  AND employee.organization_id = %s
  AND scheduled.organization_id = employee.organization_id
  AND verifier.organization_id = employee.organization_id
  AND a.s360_historical_evidence ->> 'organization_id'
      = employee.organization_id::text
  AND a.s360_historical_evidence ->> 'site_id'
      = a.site_id::text
  AND a.s360_historical_evidence ->> 'attendance_date'
      = a.date::text
  AND a.s360_historical_evidence ->> 'shift_id'
      = a.shift_id::text
  AND a.s360_historical_evidence ->> 'shift_category'
      = a.s360_shift_category
  AND a.s360_historical_evidence ->> 'scheduled_guard_id'
      = a.scheduled_guard_id::text
  AND a.s360_historical_evidence ->> 'verified_by_id'
      = a.verified_by_id::text
  AND a.s360_historical_evidence ->> 'present'
      = a.present::text
  AND a.s360_shift_category IN ('day', 'night')
  AND a.verified_by_id <> a.scheduled_guard_id
  AND (
      a.s360_historical_evidence
          ->> 'scheduled_direct_assignment' = 'true'
      OR
      a.s360_historical_evidence
          ->> 'scheduled_deployment_area_id' IS NOT NULL
  )
  AND (
      (
          a.present = TRUE
          AND a.attended_guard_id = a.employee_id
          AND actual.organization_id = employee.organization_id
          AND a.verified_by_id <> a.attended_guard_id
          AND a.s360_historical_evidence
              ->> 'attended_guard_id' = a.attended_guard_id::text
          AND (
              a.s360_historical_evidence
                  ->> 'actual_direct_assignment' = 'true'
              OR
              a.s360_historical_evidence
                  ->> 'actual_deployment_area_id' IS NOT NULL
          )
      )
      OR
      (
          a.present = FALSE
          AND a.attended_guard_id IS NULL
          AND a.employee_id = a.scheduled_guard_id
      )
  )
"""


def historical_attendance_rows(
    *,
    organization_id,
    employee_id=None,
    start_date=None,
    end_date=None,
):

    if not organization_id:
        raise ValidationError(
            "Organization is required."
        )

    if start_date and end_date and start_date > end_date:
        raise ValidationError(
            "Invalid attendance period."
        )

    sql = BASE_SQL
    params = [organization_id]

    if employee_id is not None:

        sql += """
        AND (
            a.employee_id = %s
            OR a.scheduled_guard_id = %s
        )
        """

        params.extend([employee_id, employee_id])

    if start_date is not None:
        sql += " AND a.date >= %s"
        params.append(start_date)

    if end_date is not None:
        sql += " AND a.date <= %s"
        params.append(end_date)

    sql += """
    ORDER BY
        a.date,
        a.s360_shift_category,
        a.attendance_id
    """

    with connection.cursor() as cursor:

        cursor.execute(sql, params)

        return tuple(cursor.fetchall())


def historical_shift_keys(
    *,
    organization_id,
    employee_id,
    start_date=None,
    end_date=None,
):

    if not employee_id:
        raise ValidationError(
            "Employee is required."
        )

    rows = historical_attendance_rows(
        organization_id=organization_id,
        employee_id=employee_id,
        start_date=start_date,
        end_date=end_date,
    )

    return tuple(sorted({
        (work_date, category)
        for (
            attendance_id,
            employee,
            scheduled,
            actual,
            work_date,
            category,
            present,
        ) in rows
        if present
        and actual == employee_id
        and employee == employee_id
    }))


def historical_shift_count(
    *,
    organization_id,
    employee_id,
    start_date=None,
    end_date=None,
):

    return len(
        historical_payable_dates(
            organization_id=organization_id,
            employee_id=employee_id,
            start_date=start_date,
            end_date=end_date,
        )
    )


def historical_payable_dates(
    *, organization_id, employee_id, start_date=None, end_date=None,
):
    """One payable day per actual employee and date; keep raw shift evidence."""
    return tuple(sorted({
        work_date for work_date, _category in historical_shift_keys(
            organization_id=organization_id,
            employee_id=employee_id,
            start_date=start_date,
            end_date=end_date,
        )
    }))


def payable_dates_by_employee(rows):
    dates = defaultdict(set)
    for _pk, employee, _scheduled, actual, work_date, _category, present in rows:
        if present and actual is not None and employee == actual:
            dates[actual].add(work_date)
    return dates


def latest_historical_attendance_date(
    *,
    organization_id,
    employee_id,
):

    shifts = historical_shift_keys(
        organization_id=organization_id,
        employee_id=employee_id,
    )

    return max(
        (work_date for work_date, category in shifts),
        default=None,
    )


def historical_attendance_counts(
    *,
    organization_id,
    start_date,
    end_date,
):

    if start_date is None or end_date is None:
        raise ValidationError(
            "Reporting period is required."
        )

    counts = defaultdict(lambda: [0, 0, 0, 0])

    scheduled_keys = set()
    worked_keys = set()

    rows = historical_attendance_rows(
        organization_id=organization_id,
        start_date=start_date,
        end_date=end_date,
    )

    for (
        attendance_id,
        employee,
        scheduled,
        actual,
        work_date,
        category,
        present,
    ) in rows:

        worker = actual if present else None

        scheduled_key = (
            scheduled,
            work_date,
            category,
        )

        if scheduled_key not in scheduled_keys:

            scheduled_keys.add(scheduled_key)

            counts[scheduled][0] += 1

            if worker != scheduled:
                counts[scheduled][3] += 1

        if worker is not None:

            worked_key = (
                worker,
                work_date,
                category,
            )

            if worked_key not in worked_keys:

                worked_keys.add(worked_key)

                counts[worker][1] += 1

                if worker != scheduled:
                    counts[worker][2] += 1

    return counts


def reconcile_historical_shifts(
    *,
    organization_id,
    employee_id,
    start_date,
    end_date,
):

    payroll_count = historical_shift_count(
        organization_id=organization_id,
        employee_id=employee_id,
        start_date=start_date,
        end_date=end_date,
    )

    rows = historical_attendance_rows(
        organization_id=organization_id,
        start_date=start_date,
        end_date=end_date,
    )
    report_count = len(payable_dates_by_employee(rows).get(employee_id, ()))

    return {
        "employee_id": employee_id,
        "payroll_candidate_shifts": payroll_count,
        "reported_candidate_shifts": report_count,
        "difference": payroll_count - report_count,
        "reconciled": payroll_count == report_count,
    }