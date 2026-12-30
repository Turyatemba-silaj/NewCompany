"""Single-record attendance verification UI using the existing trusted service."""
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
    verify_scoped_attendance,
)

PERMISSIONS = ("webroaster.view_attendance", "webroaster.change_attendance")


@never_cache
@login_required
@csrf_protect
@require_http_methods(["GET", "POST"])
@transaction.atomic
def verification_queue(request):
    organizations, selected = organization_selection(request, PERMISSIONS)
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
    records = []
    if selected is not None:
        actor = lock_scope(request.user, selected.pk, PERMISSIONS)
        actor, verifier, _identity = locked_identity(user=actor, organization_id=selected.pk)
        if verifier.role not in ("supervisor", "manager", "operations_officer"):
            raise PermissionDenied("Attendance verifier role required.")
        if request.method == "POST":
            if (request.FILES or set(request.POST) - {"attendance_id", "csrfmiddlewaretoken"}
                    or len(request.POST.getlist("attendance_id")) != 1):
                raise PermissionDenied("Invalid verification request.")
            raw = request.POST.get("attendance_id", "")
            if not raw.isascii() or not raw.isdecimal() or not 1 <= len(raw) <= 18 or int(raw) <= 0:
                raise PermissionDenied("Invalid attendance record.")
            # The secured service validates record scope, identity, work date,
            # site jurisdiction, self-verification and immutable evidence.
            if not Attendance.objects.filter(pk=int(raw), date=day,
                    employee__organization_id=selected.pk).exists():
                raise PermissionDenied("Attendance unavailable.")
            try:
                with transaction.atomic():
                    verify_scoped_attendance(user=actor, organization_id=selected.pk, attendance_id=int(raw))
                messages.success(request, "Attendance verified; wage preview now includes the eligible day.")
            except ValidationError:
                messages.error(request, "Attendance validation failed; review the record and assignment.")
            return redirect(request.path + "?organization_id=" + str(selected.pk) + "&date=" + day.isoformat())
        candidates = Attendance.objects.filter(
            date=day, verification_status="pending", employee__organization_id=selected.pk,
            scheduled_guard__organization_id=selected.pk, site__isnull=False, shift__isnull=False,
        ).filter(Q(attended_guard__isnull=True) | Q(attended_guard__organization_id=selected.pk)
        ).exclude(Q(employee_id=verifier.pk) | Q(scheduled_guard_id=verifier.pk) | Q(attended_guard_id=verifier.pk)
        ).filter(recorded_by_id__isnull=False).exclude(recorded_by_id=actor.pk).order_by("pk").select_related("employee", "scheduled_guard", "attended_guard", "site", "shift")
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
        "records": records, "day": day,
    })
