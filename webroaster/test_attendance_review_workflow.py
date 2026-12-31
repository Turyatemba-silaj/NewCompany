"""Synthetic-only, isolated PostgreSQL acceptance of the new workflow."""
from datetime import date, time, timedelta
from uuid import uuid4
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction, IntegrityError
from django.test import TestCase, Client as HttpClient
from django.urls import reverse
from django.utils import timezone
from enterprise.identity_services import verify_employee_identity
from enterprise.models import EnterpriseRole, Organization, UserScopeGrant
from webroaster.models import Attendance, Client, Deployment, Employee, Region, Salary, Shift, Site
from webroaster.secure_attendance_services import (
    verify_scoped_attendance, reject_scoped_attendance,
)
from webroaster.historical_payroll_services import historical_shift_count


class AttendanceReviewWorkflowTests(TestCase):
    def setUp(self):
        self.assertTrue(str(connection.settings_dict["NAME"]).startswith("test_s360_workflow_"))
        self.day = timezone.localdate()
        self.org = Organization.objects.create(code="WFTEST", name="Synthetic workflow tenant", is_active=True)
        self.other = Organization.objects.create(code="WFOTHER", name="Synthetic other tenant", is_active=True)
        self.region = Region.objects.create(region_name="Synthetic workflow region")
        client = Client.objects.create(organization=self.org, client_name="Synthetic client",
            contact_person="Test", phone_number="0700000000", email="client@example.test", address="Synthetic")
        self.site = Site.objects.create(client=client, region=self.region, site_name="Synthetic site",
            site_address="Synthetic", day_shift_guards=1, night_shift_guards=0)
        self.guard = self.employee("guard", "security_guard")
        self.actual = self.employee("guard", "security_guard")
        self.recorder_employee = self.employee("manager", "operations_officer")
        self.verifier_employee = self.employee("manager", "operations_officer")
        self.site.guards.add(self.guard, self.actual, self.recorder_employee, self.verifier_employee)
        self.shift = Shift.objects.create(start_time=time(7,11), end_time=time(18,11), hours_per_shift=0)
        self.deployment = Deployment.objects.create(client=client, site=self.site, shift=self.shift,
            shift_coverage="day", start_date=self.day, end_date=self.day, status="active")
        User = get_user_model()
        approver = User.objects.create_superuser(username="wf-synthetic-identity-admin", password=None)
        group = Group.objects.create(name="SECURE360 | Synthetic workflow operations")
        role = EnterpriseRole(group=group, display_name=group.name, is_active=True)
        role.full_clean(); role.save()
        role.permissions.set(Permission.objects.filter(content_type__app_label="webroaster",
            codename__in=("view_attendance", "change_attendance", "add_attendance")))
        self.recorder = User.objects.create_superuser(username="wf-synthetic-recorder", password=None)
        self.verifier = User.objects.create_user(username="wf-synthetic-verifier", is_staff=True, password=None)
        for user, employee in ((self.recorder, self.recorder_employee), (self.verifier, self.verifier_employee)):
            verify_employee_identity(actor=approver, employee_id=employee.pk, user_id=user.pk,
                reason="Independent synthetic isolated test identity")
            grant = UserScopeGrant(user=user, role=group, organization=self.org,
                valid_from=timezone.now(), granted_by=approver,
                grant_reason="Synthetic workflow scope", is_active=True)
            grant.full_clean(); grant.save()
        self.url = reverse("webroaster:hr_payroll_verify_queue") + "?organization_id=" + str(self.org.pk) + "&date=" + str(self.day)
        self.params = {"user": self.verifier, "organization_id": self.org.pk}

    def employee(self, role, position):
        token = uuid4().hex[:12]
        return Employee.objects.create(organization=self.org, first_name="Synthetic", last_name=role,
            date_of_birth=date(1990,1,1), gender="M", phone_number="0700000000",
            email=token+"@example.test", address="Synthetic", national_id="WF-"+token,
            role=role, position=position, department="operations", hire_date=date(2020,1,1), status="active")

    def wages(self):
        return list(Salary.objects.order_by("pk").values())

    def pending(self, present=True):
        return Attendance.objects.create(deployment=self.deployment, site=self.site, shift=self.shift,
            scheduled_guard=self.guard, attended_guard=self.actual if present else None,
            employee=self.actual if present else self.guard, present=present, date=self.day,
            time_in=self.shift.start_time, time_out=self.shift.end_time, recorded_by=self.recorder,
            reason="Synthetic replacement" if present else "Synthetic absence")

    def count(self, employee):
        return historical_shift_count(organization_id=self.org.pk, employee_id=employee.pk,
            start_date=self.day, end_date=self.day)

    def test_pending_edit_and_approval_pay_actual_guard_only(self):
        before = self.wages()
        record = self.pending()
        self.assertEqual(record.verification_status, "pending")
        self.assertFalse(record.is_payable_shift)
        record.remarks = "Pending edit"; record.save()
        self.assertEqual(self.wages(), before)
        self.assertEqual(self.count(self.actual), 0)
        result = verify_scoped_attendance(**self.params, attendance_id=record.pk, reason="Physical attendance confirmed")
        self.assertEqual(result.verification_status, "verified")
        self.assertEqual(result.reviewed_by_user_id, self.verifier.pk)
        self.assertEqual(result.reviewed_by_employee_id, self.verifier_employee.pk)
        self.assertEqual(result.reviewed_at, result.verified_at)
        self.assertEqual(self.count(self.actual), 1)
        self.assertEqual(self.count(self.guard), 0)
        self.assertEqual(Salary.objects.get(employee=self.actual).basic_salary, self.actual.daily_rate)
        self.assertGreater(self.actual.daily_rate, 0)
        self.assertEqual(Salary.objects.get(employee=self.guard).basic_salary, 0)
        with self.assertRaises(PermissionDenied):
            reject_scoped_attendance(**self.params, attendance_id=record.pk, reason="Too late")

    def test_rejection_has_reason_and_never_refreshes_payroll(self):
        before = self.wages()
        record = self.pending()
        with self.assertRaises(ValidationError):
            reject_scoped_attendance(**self.params, attendance_id=record.pk, reason=" ")
        result = reject_scoped_attendance(**self.params, attendance_id=record.pk, reason="Attendance not substantiated")
        self.assertEqual(result.verification_status, "rejected")
        self.assertEqual(result.review_reason, "Attendance not substantiated")
        self.assertEqual(result.reviewed_by_user_id, self.verifier.pk)
        self.assertIsNone(result.verified_at)
        self.assertFalse(result.is_payable_shift)
        self.assertEqual(self.count(self.actual), 0)
        self.assertEqual(self.wages(), before)
        with self.assertRaises(PermissionDenied):
            verify_scoped_attendance(**self.params, attendance_id=record.pk)
        with self.assertRaises(PermissionDenied):
            result.save()
        with self.assertRaises(IntegrityError), transaction.atomic():
            Attendance.objects.filter(pk=record.pk).update(review_reason="tampered")
        with self.assertRaises(IntegrityError), transaction.atomic():
            Attendance.objects.filter(pk=record.pk).delete()

    def test_direct_transition_and_self_review_denied(self):
        record = self.pending()
        for service, extra in ((verify_scoped_attendance, {}), (reject_scoped_attendance, {"reason":"Test reason"})):
            with self.assertRaises(PermissionDenied):
                service(user=self.recorder, organization_id=self.org.pk, attendance_id=record.pk, **extra)
            with self.assertRaises(PermissionDenied):
                service(user=self.verifier, organization_id=self.other.pk, attendance_id=record.pk, **extra)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Attendance.objects.filter(pk=record.pk).update(verification_status="rejected")
        record.refresh_from_db()
        self.assertEqual(record.verification_status, "pending")

    def test_approved_absence_has_no_payroll_effect(self):
        before = self.wages()
        record = self.pending(present=False)
        result = verify_scoped_attendance(**self.params, attendance_id=record.pk)
        self.assertEqual(result.verification_status, "verified")
        self.assertEqual(self.count(self.guard), 0)
        self.assertEqual(self.wages(), before)

    def test_queue_approval_and_rejection_history_http(self):
        record = self.pending()
        self.client.force_login(self.verifier)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'value="approve"')
        self.assertContains(response, 'value="reject"')
        no_csrf = HttpClient(enforce_csrf_checks=True)
        no_csrf.force_login(self.verifier)
        self.assertEqual(no_csrf.post(self.url, {"attendance_id": record.pk,
            "decision":"reject", "reason":"Not substantiated"}).status_code, 403)
        self.assertEqual(self.client.post(self.url, {"attendance_id": record.pk,
            "decision":"reject", "reason":"Not substantiated"}).status_code, 302)
        record.refresh_from_db()
        self.assertEqual(record.verification_status, "rejected")
        history = self.client.get(self.url + "&status=rejected")
        self.assertContains(history, "Not substantiated")
        self.assertNotContains(history, 'value="reject"')
        self.assertEqual(self.client.post(self.url, {"attendance_id": record.pk,
            "decision":"approve", "reason":""}).status_code, 403)

    def test_pending_and_rejected_shifts_preserve_wage_records(self):
        before = self.wages()
        record = self.pending()
        reject_scoped_attendance(**self.params, attendance_id=record.pk, reason="Invalid timesheet")
        self.assertEqual(self.wages(), before)
        self.assertEqual(self.count(self.guard), 0)
        self.assertEqual(self.count(self.actual), 0)

    def test_roster_post_then_review(self):
        self.client.force_login(self.recorder)
        key = f"{self.deployment.pk}_day_{self.guard.pk}"
        payload = {
            "site": str(self.site.pk), "mark_date": str(self.day), "row_key": key,
            f"deployment_id_{key}": str(self.deployment.pk),
            f"scheduled_guard_id_{key}": str(self.guard.pk),
            f"shift_type_{key}": "day", f"present_{key}": "on",
            f"attended_guard_{key}": str(self.actual.pk), f"reason_{key}": "Replaced",
        }
        before = self.wages()
        response = self.client.post("/attendance/", payload)
        self.assertEqual(response.status_code, 302)
        record = Attendance.objects.get(deployment=self.deployment, scheduled_guard=self.guard)
        self.assertEqual(record.recorded_by_id, self.recorder.pk)
        self.assertEqual(record.verification_status, "pending")
        self.assertEqual(self.wages(), before)
        self.client.force_login(self.verifier)
        response = self.client.post(self.url, {"attendance_id": record.pk, "decision":"approve", "reason":"Confirmed"})
        self.assertEqual(response.status_code, 302)
        record.refresh_from_db()
        self.assertEqual(record.verification_status, "verified")
        self.assertEqual(self.count(self.actual), 1)
        self.client.force_login(self.recorder)
        self.assertEqual(self.client.post("/attendance/", payload).status_code, 403)

    def test_operations_officer_authorized_review(self):
        Employee.objects.filter(pk=self.verifier_employee.pk).update(
            role="operations_officer", position="operations_officer")
        record = self.pending()
        self.client.force_login(self.verifier)
        self.assertContains(self.client.get(self.url), "Operations Officer")
        result = verify_scoped_attendance(**self.params, attendance_id=record.pk, reason="Officer confirmed")
        self.assertEqual(result.verification_status, "verified")
        self.assertEqual(self.count(self.actual), 1)

    def test_site_supervisor_authorized_review(self):
        Employee.objects.filter(pk=self.verifier_employee.pk).update(
            role="supervisor", position="site_supervisor")
        record = self.pending()
        self.client.force_login(self.verifier)
        self.assertContains(self.client.get(self.url), "Site Supervisor")
        result = verify_scoped_attendance(**self.params, attendance_id=record.pk, reason="Supervisor confirmed")
        self.assertEqual(result.verification_status, "verified")
        self.assertEqual(self.count(self.actual), 1)

    def test_non_operations_roles_cannot_review_even_with_scope(self):
        record = self.pending()
        before = self.wages()
        for role in ("hr_officer", "finance_officer", "head_of_finance", "administrator", "general_manager", "guard"):
            Employee.objects.filter(pk=self.verifier_employee.pk).update(role=role)
            with self.subTest(role=role):
                with self.assertRaises(PermissionDenied):
                    verify_scoped_attendance(**self.params, attendance_id=record.pk)
                with self.assertRaises(PermissionDenied):
                    reject_scoped_attendance(**self.params, attendance_id=record.pk, reason="Do not permit")
        record.refresh_from_db()
        self.assertEqual(record.verification_status, "pending")
        self.assertEqual(self.wages(), before)

    def test_operations_role_without_site_assignment_cannot_review(self):
        record = self.pending()
        self.site.guards.remove(self.verifier_employee)
        with self.assertRaises(PermissionDenied):
            verify_scoped_attendance(**self.params, attendance_id=record.pk)
        with self.assertRaises(PermissionDenied):
            reject_scoped_attendance(**self.params, attendance_id=record.pk, reason="No site authority")
        record.refresh_from_db()
        self.assertEqual(record.verification_status, "pending")
