"""Scoped Operations attendance review and read-only decision history."""
from datetime import date
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Q
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_http_methods

from webroaster.hr_payroll_views import organization_selection
from webroaster.models import Attendance
from webroaster.scoped_attendance_views import lock_scope
from webroaster.secure_attendance_services import (
    locked_identity, locked_site_owner, has_explicit_site_eligibility,
    verify_scoped_attendance, reject_scoped_attendance, ATTENDANCE_REVIEW_ROLES,
)

PERMISSIONS = ("webroaster.view_attendance", "webroaster.change_attendance")
STATUSES = ("pending", "verified", "rejected")


@never_cache
@login_required
@csrf_protect
@require_http_methods(["GET", "POST"])
@transaction.atomic
def verification_queue(request):
    organizations, selected = organization_selection(request, PERMISSIONS)
    if request.method == "GET" and selected is None and len(organizations) == 1:
        selected = organizations[0]
    day = timezone.localdate()
    values = request.GET.getlist("date")
    if values:
        if len(values) != 1:
            raise PermissionDenied("Ambiguous attendance date.")
        try:
            day = date.fromisoformat(values[0])
        except ValueError:
            raise PermissionDenied("Invalid attendance date.")
    if day > timezone.localdate():
        raise PermissionDenied("Future attendance unavailable.")
    status_values = request.GET.getlist("status", ["pending"])
    if len(status_values) != 1 or status_values[0] not in STATUSES:
        raise PermissionDenied("Invalid review status.")
    status = status_values[0]
    records = []
    reviewer_label = ""
    if selected is not None:
        actor = lock_scope(request.user, selected.pk, PERMISSIONS)
        actor, verifier, _identity = locked_identity(user=actor, organization_id=selected.pk)
        if verifier.role not in ATTENDANCE_REVIEW_ROLES:
            raise PermissionDenied("Attendance verifier role required.")
        reviewer_label = ATTENDANCE_REVIEW_ROLES[verifier.role]
        if request.method == "POST":
            fields = {"attendance_id", "decision", "reason"}
            if (status != "pending" or request.FILES
                    or set(request.POST) - fields - {"csrfmiddlewaretoken"}
                    or any(len(request.POST.getlist(field)) != 1 for field in fields)):
                raise PermissionDenied("Invalid review request.")
            raw = request.POST["attendance_id"]
            decision = request.POST["decision"]
            reason = request.POST["reason"]
            if (not raw.isascii() or not raw.isdecimal() or not 1 <= len(raw) <= 18
                    or int(raw) <= 0 or decision not in ("approve", "reject")):
                raise PermissionDenied("Invalid attendance decision.")
            if not Attendance.objects.filter(pk=int(raw), date=day,
                    employee__organization_id=selected.pk).exists():
                raise PermissionDenied("Attendance unavailable.")
            try:
                with transaction.atomic():
                    service = verify_scoped_attendance if decision == "approve" else reject_scoped_attendance
                    service(user=actor, organization_id=selected.pk, attendance_id=int(raw), reason=reason)
                messages.success(request, "Attendance verified; eligible wages updated." if decision == "approve"
                    else "Attendance rejected; excluded from payroll.")
            except ValidationError as exc:
                messages.error(request, "; ".join(exc.messages))
            return redirect(request.path + "?organization_id=" + str(selected.pk) + "&date=" + day.isoformat() + "&status=pending")
        candidates = Attendance.objects.filter(
            date=day, verification_status=status, employee__organization_id=selected.pk,
            scheduled_guard__organization_id=selected.pk, site__isnull=False, shift__isnull=False,
        ).filter(Q(attended_guard__isnull=True) | Q(attended_guard__organization_id=selected.pk))
        if status == "pending":
            candidates = candidates.exclude(
                Q(employee_id=verifier.pk) | Q(scheduled_guard_id=verifier.pk) | Q(attended_guard_id=verifier.pk)
            ).filter(recorded_by_id__isnull=False).exclude(recorded_by_id=actor.pk)
        candidates = candidates.order_by("pk").select_related(
            "employee", "scheduled_guard", "attended_guard", "site", "shift",
            "recorded_by", "reviewed_by_employee", "reviewed_by_user", "verified_by")
        for attendance in candidates:
            try:
                site, owner = locked_site_owner(attendance.site_id)
                if owner != selected.pk or not has_explicit_site_eligibility(
                    employee_id=verifier.pk, site=site, work_date=day,
                ):
                    continue
            except (PermissionDenied, ValidationError):
                continue
            records.append(attendance)
    return render(request, "webroaster/hr_payroll_attendance.html", {
        "active_model": "attendance", "organizations": organizations, "selected": selected,
        "records": records, "day": day, "status": status, "reviewer_label": reviewer_label,
    })
