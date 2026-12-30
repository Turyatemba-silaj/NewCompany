from django.apps import apps
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction
from django.db.models import Q
from django.utils import timezone

from enterprise.authorization import authorize


def require(condition, message):
    if not condition:
        raise PermissionDenied(message)


def require_scope(user, organization_id, permission):

    decision = authorize(
        user=user,
        permission=permission,
        organization_id=organization_id,
    )

    require(
        decision.allowed,
        "Organization permission denied.",
    )

    return decision


def locked_identity(*, user, organization_id):

    require(
        connection.in_atomic_block,
        "Identity resolution requires a transaction.",
    )

    require(
        getattr(user, "is_authenticated", False),
        "Authentication required.",
    )

    User = get_user_model()

    actor = User.objects.select_for_update().filter(
        pk=user.pk,
        is_active=True,
        is_staff=True,
    ).first()

    require(
        actor is not None,
        "Active staff account required.",
    )

    Identity = apps.get_model(
        "enterprise", "EmployeeIdentity"
    )

    identity = Identity.objects.select_for_update().filter(
        user_id=actor.pk,
        is_active=True,
        verified_by__isnull=False,
        verified_at__isnull=False,
        revoked_at__isnull=True,
        revoked_by__isnull=True,
    ).first()

    require(
        identity is not None,
        "Verified employee identity required.",
    )

    require(
        identity.verified_by_id != actor.pk
        and bool(identity.verification_reason.strip())
        and identity.verified_at <= timezone.now(),
        "Invalid employee identity evidence.",
    )

    Employee = apps.get_model(
        "webroaster", "Employee"
    )

    employee = Employee.objects.select_for_update().filter(
        pk=identity.employee_id,
        organization_id=organization_id,
        status="active",
    ).first()

    require(
        employee is not None,
        "Active employee in requested organization required.",
    )

    return actor, employee, identity


def locked_site_owner(site_id):

    Site = apps.get_model("webroaster", "Site")
    Client = apps.get_model("webroaster", "Client")
    Contract = apps.get_model("webroaster", "Contract")

    site = Site.objects.select_for_update().get(
        pk=site_id
    )

    client_id = site.client_id

    if site.contract_id:

        contract = Contract.objects.select_for_update().get(
            pk=site.contract_id
        )

        require(
            client_id is None
            or client_id == contract.client_id,
            "Site and contract client mismatch.",
        )

        client_id = contract.client_id

    require(
        client_id is not None,
        "Site client ownership required.",
    )

    client = Client.objects.select_for_update().get(
        pk=client_id
    )

    require(
        client.organization_id is not None,
        "Site organization ownership required.",
    )

    return site, client.organization_id


def has_explicit_site_eligibility(
    *,
    employee_id,
    site,
    work_date,
):

    if not connection.in_atomic_block:
        raise RuntimeError(
            "Eligibility resolution requires a transaction."
        )

    through = site.guards.through

    direct = list(
        through.objects.select_for_update().filter(
            site_id=site.pk,
            employee_id=employee_id,
        ).values_list("pk", flat=True)
    )

    if direct:
        return True

    if not site.region_id:
        return False

    Area = apps.get_model(
        "webroaster", "DeploymentArea"
    )

    eligible = Area.objects.select_for_update().filter(
        employee_id=employee_id,
        region_id=site.region_id,
        status="active",
        start_date__lte=work_date,
    ).filter(
        Q(end_date__isnull=True)
        | Q(end_date__gte=work_date)
    ).order_by("pk").first()

    return eligible is not None


@transaction.atomic
def verify_scoped_attendance(
    *,
    user,
    organization_id,
    attendance_id,
):

    actor, verifier, identity = locked_identity(
        user=user,
        organization_id=organization_id,
    )

    require(
        verifier.role in (
            "supervisor",
            "manager",
            "operations_officer",
        ),
        "Attendance verifier role required.",
    )

    require_scope(
        actor,
        organization_id,
        "webroaster.view_attendance",
    )

    require_scope(
        actor,
        organization_id,
        "webroaster.change_attendance",
    )

    Attendance = apps.get_model(
        "webroaster", "Attendance"
    )

    attendance = Attendance.objects.select_for_update().filter(
        pk=attendance_id,
        employee__organization_id=organization_id,
        scheduled_guard__organization_id=organization_id,
    ).first()

    require(
        attendance is not None,
        "Attendance is outside authorized scope.",
    )

    require(
        attendance.verification_status == "pending",
        "Only pending attendance may be verified.",
    )

    require(
        attendance.site_id is not None
        and attendance.shift_id is not None,
        "Attendance site and shift required.",
    )

    require(
        attendance.date <= timezone.localdate(),
        "Future attendance cannot be verified.",
    )

    require(
        verifier.pk not in {
            attendance.employee_id,
            attendance.scheduled_guard_id,
            attendance.attended_guard_id,
        },
        "Self-verification prohibited.",
    )

    site, owner = locked_site_owner(
        attendance.site_id
    )

    require(
        owner == organization_id,
        "Cross-organization site denied.",
    )

    require(
        has_explicit_site_eligibility(
            employee_id=verifier.pk,
            site=site,
            work_date=attendance.date,
        ),
        "Verifier is outside deployment jurisdiction.",
    )

    # Record-level separation: the recorder cannot verify their own submission.
    # Unknown legacy recorder provenance requires a separate reviewed workflow.
    require(
        attendance.recorded_by_id is not None,
        "Attendance recorder provenance required.",
    )
    require(
        attendance.recorded_by_id != actor.pk,
        "Attendance recorder cannot verify the same record.",
    )

    attendance.full_clean()

    verified_at = timezone.now()

    updated = Attendance.objects.filter(
        pk=attendance.pk,
        verification_status="pending",
    ).update(
        verification_status="verified",
        verification_method="supervisor",
        verified_by_id=verifier.pk,
        verified_at=verified_at,
        updated_at=verified_at,
    )

    if updated != 1:
        raise ValidationError(
            "Attendance verification state changed."
        )

    with connection.cursor() as cursor:

        cursor.execute(
            """
            SELECT
                s360_historical_evidence IS NOT NULL,
                s360_historical_evidence ->> 'organization_id',
                s360_historical_evidence ->> 'verified_by_id'
            FROM public.attendance
            WHERE attendance_id = %s
            """,
            [attendance.pk],
        )

        evidence = cursor.fetchone()

    if evidence != (
        True,
        str(organization_id),
        str(verifier.pk),
    ):
        raise ValidationError(
            "Historical attendance evidence mismatch."
        )

    require_scope(
        actor,
        organization_id,
        "webroaster.change_attendance",
    )

    attendance.refresh_from_db()

    # Recompute only affected organization-owned salaries within the verification transaction.
    for employee in attendance.impacted_salary_employees():
        require(employee.organization_id == organization_id, "Cross-organization payroll refresh denied.")
        attendance.refresh_salary_for(employee)

    return attendance