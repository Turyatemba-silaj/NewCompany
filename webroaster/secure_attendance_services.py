from django.apps import apps
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction
from django.db.models import Q
from django.utils import timezone

from enterprise.authorization import authorize


# Manager is the primary business reviewer; an authorized Operations Officer
# or Supervisor can review independently within the same site/date scope.
# This order is a routing recommendation, not a permission escalation.
ATTENDANCE_REVIEW_ROLES = {
    "manager": "Operations Manager — primary reviewer",
    "operations_officer": "Operations Officer — authorized reviewer",
    "supervisor": "Site Supervisor — authorized reviewer",
}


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


def _locked_pending_review(
    *, user, organization_id, attendance_id,
):

    actor, verifier, identity = locked_identity(
        user=user,
        organization_id=organization_id,
    )

    require(
        verifier.role in ATTENDANCE_REVIEW_ROLES,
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

    attendance = Attendance.objects.select_for_update(of=("self",)).filter(
        pk=attendance_id,
        employee__organization_id=organization_id,
        scheduled_guard__organization_id=organization_id,
    ).filter(
        Q(attended_guard__isnull=True) | Q(attended_guard__organization_id=organization_id),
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

    return actor, verifier, attendance


def _review_note(reason, *, required=False):
    if not isinstance(reason, str):
        raise ValidationError("Invalid review reason.")
    reason = reason.strip()
    if len(reason) > 500 or (required and not reason):
        raise ValidationError("A rejection reason is required (maximum 500 characters).")
    return reason


@transaction.atomic
def verify_scoped_attendance(*, user, organization_id, attendance_id, reason=""):
    reason = _review_note(reason)
    actor, verifier, attendance = _locked_pending_review(
        user=user, organization_id=organization_id, attendance_id=attendance_id,
    )
    Attendance = type(attendance)
    from enterprise.field_services import assert_reconciliation_integrity
    assert_reconciliation_integrity(attendance)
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
        reviewed_by_user_id=actor.pk,
        reviewed_by_employee_id=verifier.pk,
        reviewed_at=verified_at,
        review_reason=reason,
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

    # Only the actual payable employee's wage record changes. An approved
    # absence is historical evidence, but earns no wage and creates no salary.
    if attendance.present and attendance.attended_guard_id:
        employee = attendance.attended_guard
        require(employee.organization_id == organization_id, "Cross-organization payroll refresh denied.")
        # Serialize wage refresh for simultaneous approvals for the same employee.
        employee = type(employee).objects.select_for_update().get(pk=employee.pk)
        attendance.refresh_salary_for(employee)

    return attendance


@transaction.atomic
def reject_scoped_attendance(*, user, organization_id, attendance_id, reason):
    reason = _review_note(reason, required=True)
    actor, verifier, attendance = _locked_pending_review(
        user=user, organization_id=organization_id, attendance_id=attendance_id,
    )
    now = timezone.now()
    updated = type(attendance).objects.filter(
        pk=attendance.pk, verification_status="pending",
    ).update(
        verification_status="rejected",
        verified_by_id=None, verified_at=None, verification_method="",
        reviewed_by_user_id=actor.pk, reviewed_by_employee_id=verifier.pk,
        reviewed_at=now, review_reason=reason, updated_at=now,
    )
    if updated != 1:
        raise ValidationError("Attendance review state changed.")
    require_scope(actor, organization_id, "webroaster.change_attendance")
    attendance.refresh_from_db()
    return attendance


def _locked_delegation_admin(*, actor, subject_user_id):
    """Independent active platform-administrator boundary for recording delegation."""
    require(getattr(actor, "is_authenticated", False), "Authentication required.")
    admin = get_user_model().objects.select_for_update().filter(
        pk=actor.pk, is_active=True, is_staff=True, is_superuser=True,
    ).first()
    require(admin is not None and admin.pk != subject_user_id,
            "Independent active administrator required.")
    return admin


@transaction.atomic
def issue_attendance_recorder_delegation(*, approver, user_id, organization_id, site_id,
                                         valid_until, work_date_from, work_date_until, reason):
    """Issue an audited recording-only capability. Does not create an identity or scope grant."""
    site, owner = locked_site_owner(site_id)
    require(owner == organization_id and site.status == "active", "Site ownership denied.")
    admin = _locked_delegation_admin(actor=approver, subject_user_id=user_id)
    User = get_user_model()
    actor, employee, identity = locked_identity(user=User.objects.get(pk=user_id),
                                                 organization_id=organization_id)
    require(employee.role == "hr_officer", "HR recording delegation requires an HR officer.")
    Organization = apps.get_model("enterprise", "Organization")
    require(Organization.objects.select_for_update().filter(
        pk=organization_id, is_active=True).exists(), "Organization unavailable.")
    now = timezone.now()
    require(timezone.is_aware(valid_until) and valid_until > now, "Explicit future expiry required.")
    require(bool((reason or "").strip()), "Independent approval reason required.")
    Delegation = apps.get_model("enterprise", "AttendanceRecorderDelegation")
    require(not Delegation.objects.select_for_update().filter(
        identity=identity, organization_id=organization_id, site=site, is_active=True,
    ).exists(), "Existing active delegation must be independently revoked first.")
    delegation = Delegation(
        identity=identity, organization_id=organization_id, site=site,
        approved_by=admin, approved_at=now, approval_reason=reason.strip(),
        valid_from=now, valid_until=valid_until, work_date_from=work_date_from,
        work_date_until=work_date_until, is_active=True,
    )
    delegation.save()
    return delegation


@transaction.atomic
def revoke_attendance_recorder_delegation(*, approver, delegation_id, reason):
    Delegation = apps.get_model("enterprise", "AttendanceRecorderDelegation")
    preliminary = Delegation.objects.get(pk=delegation_id)
    # Serialize with recorder and issuer: both start by locking the same site.
    locked_site_owner(preliminary.site_id)
    delegation = Delegation.objects.select_for_update().get(pk=delegation_id)
    admin = _locked_delegation_admin(actor=approver, subject_user_id=delegation.identity.user_id)
    require(delegation.is_active and bool((reason or "").strip()), "Active delegation and reason required.")
    delegation.is_active = False
    delegation.revoked_by = admin
    delegation.revoked_at = timezone.now()
    delegation.revocation_reason = reason.strip()
    delegation.save(update_fields=["is_active", "revoked_by", "revoked_at", "revocation_reason"])
    return delegation


def locked_recording_authority(*, user, site_id, work_date, request=None):
    """The sole recording-specific branch; never used by verification or report routes."""
    from webroaster.scoped_attendance_views import lock_scope
    require(connection.in_atomic_block, "Recording authority requires a transaction.")
    require(work_date is not None and work_date <= timezone.localdate(),
            "Valid non-future attendance date required.")
    site, organization_id = locked_site_owner(site_id)
    # Preserve the ordinary recorder authorization path exactly.
    try:
        actor = lock_scope(user, organization_id, (
            "webroaster.view_attendance", "webroaster.add_attendance", "webroaster.change_attendance",
        ))
        _, employee, _ = locked_identity(user=actor, organization_id=organization_id)
        require(employee.role in ("supervisor", "manager", "operations_officer"),
                "Attendance recorder role required.")
        require(has_explicit_site_eligibility(employee_id=employee.pk, site=site, work_date=work_date),
                "Recorder outside deployment jurisdiction.")
        return site, organization_id, actor, None
    except PermissionDenied:
        # No superuser fallback: a separate, persisted, independently approved
        # site/date capability must exist. Ordinary grants remain unchanged.
        pass
    try:
        return _locked_independent_recording_authority(user=user, site=site, organization_id=organization_id, work_date=work_date)
    except PermissionDenied:
        from webroaster.local_single_admin_attendance import locked_local_recording_authority
        local = locked_local_recording_authority(user=user, site=site, organization_id=organization_id,
                                                 work_date=work_date, request=request)
        if local is None:
            raise
        actor, policy = local
        return site, organization_id, actor, policy


def _locked_independent_recording_authority(*, user, site, organization_id, work_date):
    actor, employee, identity = locked_identity(user=user, organization_id=organization_id)
    require(employee.role == "hr_officer" and site.status == "active",
            "Active HR recorder and site required.")
    Organization = apps.get_model("enterprise", "Organization")
    require(Organization.objects.select_for_update().filter(
        pk=organization_id, is_active=True).exists(), "Organization unavailable.")
    now = timezone.now()
    Delegation = apps.get_model("enterprise", "AttendanceRecorderDelegation")
    matches = list(Delegation.objects.select_for_update().filter(
        identity=identity, organization_id=organization_id, site=site, is_active=True,
        approved_at__lte=now, valid_from__lte=now, valid_until__gt=now,
        work_date_from__lte=work_date, work_date_until__gte=work_date,
        revoked_at__isnull=True, revoked_by__isnull=True,
    )[:2])
    require(len(matches) == 1, "Active site/date recording delegation required.")
    delegation = matches[0]
    require(delegation.valid_from >= delegation.approved_at and bool(delegation.approval_reason.strip()),
            "Invalid delegation approval evidence.")
    _locked_delegation_admin(actor=delegation.approved_by, subject_user_id=actor.pk)
    return site, organization_id, actor, delegation


def require_delegated_record_editable(attendance, actor):
    """Allow new submissions and real untouched deployment roster placeholders only."""
    if attendance is None:
        return
    require(attendance.verification_status == "pending" and attendance.verified_by_id is None
            and attendance.verified_at is None, "Only unverified pending records can be recorded.")
    from enterprise.field_models import FieldReconciliation
    require(attendance.attendance_source != "field_sync" and not FieldReconciliation.objects.filter(attendance=attendance).exists(), "Field-reconciled attendance requires independent review.")
    if attendance.recorded_by_id == actor.pk:
        return
    # The deployment planner creates this exact pending placeholder; there is no
    # earlier completed mark to reattribute. A real POST supplies current recorder.
    placeholder = (
        attendance.recorded_by_id is None and attendance.attendance_source == "deployment_roster"
        and attendance.roster_assignment_id is not None and not attendance.present
        and attendance.attended_guard_id is None
        and attendance.employee_id == attendance.scheduled_guard_id
        and attendance.reason == "Awaiting supervisor verification"
        and not attendance.remarks and not attendance.verification_method
        and attendance.time_out is None
    )
    require(placeholder, "Legacy or another recorder's attendance requires independent review.")

