from datetime import date, time, timedelta
from uuid import uuid4
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction
from django.test import Client as HttpClient, TestCase
from django.utils import timezone
from enterprise.authorization import authorize
from enterprise.identity_services import verify_employee_identity
from enterprise.models import AttendanceRecorderDelegation, EmployeeIdentity, Organization, UserScopeGrant
from webroaster.models import Attendance, Client, Deployment, Employee, Region, Salary, Shift, Site
from webroaster.secure_attendance_services import (
    issue_attendance_recorder_delegation, revoke_attendance_recorder_delegation,
    locked_recording_authority, verify_scoped_attendance,
)


class AttendanceRecorderDelegationTests(TestCase):
    def setUp(self):
        # The runner must provide a named, fresh test database, not a live DB.
        self.assertTrue(str(connection.settings_dict["NAME"]).startswith("test_rca3b_"))
        self.day = timezone.localdate()
        self.org = Organization.objects.create(code="RCA3B", name="Synthetic RCA3B tenant", is_active=True)
        self.other_org = Organization.objects.create(code="RCA3B-OTHER", name="Synthetic other tenant", is_active=True)
        self.region = Region.objects.create(region_name="Synthetic RCA3B region")
        self.site = self.make_site(self.org, "approved")
        self.other_site = self.make_site(self.org, "not approved")
        self.foreign_site = self.make_site(self.other_org, "foreign")
        self.employee = self.make_employee("hr_officer", "hr_officer", "hr")
        self.guard = self.make_employee("guard", "security_guard", "operations")
        self.replacement = self.make_employee("guard", "security_guard", "operations")
        self.site.guards.add(self.guard, self.replacement)
        self.shift = Shift.objects.create(start_time=time(7, 11), end_time=time(18, 11), hours_per_shift=0)
        self.deployment = Deployment.objects.create(client=self.site.client, site=self.site, shift=self.shift,
            shift_coverage="day", start_date=self.day, end_date=self.day, status="active")
        User = get_user_model()
        self.actor = User.objects.create_superuser(username="rca3b-recorder", password=None)
        self.approver = User.objects.create_superuser(username="rca3b-independent", password=None)
        self.client.force_login(self.actor)
        self.key = f"{self.deployment.pk}_day_{self.guard.pk}"
        self.payload = {
            "site": str(self.site.pk), "mark_date": str(self.day), "row_key": self.key,
            f"deployment_id_{self.key}": str(self.deployment.pk),
            f"scheduled_guard_id_{self.key}": str(self.guard.pk),
            f"shift_type_{self.key}": "day", f"present_{self.key}": "on",
            f"attended_guard_{self.key}": str(self.replacement.pk),
            f"reason_{self.key}": "Replaced",
        }

    def make_site(self, org, suffix):
        client = Client.objects.create(organization=org, client_name="Synthetic client "+suffix,
            contact_person="Test", phone_number="0700000000", email="client@example.test", address="Synthetic")
        return Site.objects.create(client=client, region=self.region, site_name="Synthetic site "+suffix,
            site_address="Synthetic", day_shift_guards=1, night_shift_guards=0)

    def make_employee(self, role, position, department):
        token=uuid4().hex[:12]
        return Employee.objects.create(organization=self.org, first_name="Synthetic", last_name=role,
            date_of_birth=date(1990,1,1), gender="M", phone_number="0700000000",
            email=token+"@example.test", address="Synthetic", national_id="RCA3B-"+token,
            role=role, position=position, department=department, hire_date=date(2020,1,1), status="active")

    def link(self):
        verify_employee_identity(actor=self.approver, employee_id=self.employee.pk,
                                 user_id=self.actor.pk, reason="Independent isolated synthetic identity")
        return EmployeeIdentity.objects.get(user=self.actor)

    def issue(self, **kw):
        params=dict(approver=self.approver, user_id=self.actor.pk, organization_id=self.org.pk,
                    site_id=self.site.pk, valid_until=timezone.now()+timedelta(hours=1),
                    work_date_from=self.day, work_date_until=self.day,
                    reason="Independent isolated synthetic recording approval")
        params.update(kw)
        return issue_attendance_recorder_delegation(**params)

    def post(self, **changes):
        data=dict(self.payload);data.update(changes)
        return self.client.post("/attendance/", data)

    def assert_no_grants(self):
        self.assertFalse(UserScopeGrant.objects.filter(user=self.actor).exists())
        for p in ("view_attendance", "add_attendance", "change_attendance"):
            self.assertFalse(authorize(user=self.actor, permission="webroaster."+p, organization_id=self.org.pk).allowed)

    def test_superuser_without_identity_and_delegation_denied(self):
        self.assertEqual(self.post().status_code,403)
        self.assertFalse(Attendance.objects.filter(deployment=self.deployment).exists())
        self.link()
        self.assertEqual(self.post().status_code,403)
        self.assert_no_grants()

    def test_self_approval_and_cross_tenant_issuance_denied(self):
        self.link()
        with self.assertRaises(PermissionDenied):
            self.issue(approver=self.actor)
        with self.assertRaises(PermissionDenied):
            self.issue(site_id=self.foreign_site.pk)
        self.assertFalse(AttendanceRecorderDelegation.objects.exists())

    def test_delegated_post_replacement_and_independent_verification(self):
        self.link(); self.issue()
        self.assert_no_grants()
        self.assertEqual(self.post().status_code,302)
        attendance=Attendance.objects.get(deployment=self.deployment,scheduled_guard=self.guard)
        self.assertEqual(attendance.recorded_by_id,self.actor.pk)
        self.assertEqual(attendance.attended_guard_id,self.replacement.pk)
        self.assertEqual(attendance.employee_id,self.replacement.pk)
        self.assertEqual(attendance.shift_id,self.shift.pk)
        self.assertEqual(attendance.verification_status,"pending")
        self.assertEqual(self.employee.role,"hr_officer")
        with self.assertRaises(PermissionDenied):
            verify_scoped_attendance(user=self.actor, organization_id=self.org.pk, attendance_id=attendance.pk)
        # Existing scoped verification path remains independently authorized.
        User=get_user_model()
        from django.contrib.auth.models import Group, Permission
        from enterprise.models import EnterpriseRole
        verifier_emp=self.make_employee("manager","operations_officer","operations")
        verifier=User.objects.create_user(username="rca3b-verifier",is_staff=True,password=None)
        self.site.guards.add(verifier_emp)
        verify_employee_identity(actor=self.approver,employee_id=verifier_emp.pk,user_id=verifier.pk,
                                 reason="Synthetic independent verifier")
        group=Group.objects.create(name="SECURE360 | RCA3B synthetic verifier")
        role=EnterpriseRole(group=group,display_name=group.name,is_active=True)
        role.full_clean();role.save()
        role.permissions.set(Permission.objects.filter(content_type__app_label="webroaster",
                                                        codename__in=("view_attendance","change_attendance")))
        grant=UserScopeGrant(user=verifier,role=group,organization=self.org,valid_from=timezone.now(),
                             granted_by=self.approver,grant_reason="Synthetic verifier only",is_active=True)
        grant.full_clean();grant.save()
        verified=verify_scoped_attendance(user=verifier,organization_id=self.org.pk,attendance_id=attendance.pk)
        self.assertEqual(verified.verification_status,"verified")
        self.assertEqual(verified.verified_by_id,verifier_emp.pk)
        self.assertTrue(Salary.objects.filter(employee=self.replacement).exists())
        self.assertEqual(self.post().status_code,403)
        self.assert_no_grants()

    def test_wrong_site_other_tenant_date_and_revocation_denied(self):
        self.link(); delegation=self.issue()
        self.assertEqual(self.post(site=str(self.other_site.pk)).status_code,403)
        self.assertEqual(self.post(site=str(self.foreign_site.pk)).status_code,403)
        self.assertEqual(self.post(mark_date=str(self.day-timedelta(days=1))).status_code,403)
        self.assertEqual(self.post(mark_date=str(self.day+timedelta(days=1))).status_code,403)
        revoke_attendance_recorder_delegation(approver=self.approver,delegation_id=delegation.pk,
                                              reason="Synthetic test revocation")
        self.assertEqual(self.post().status_code,403)
        self.assertFalse(Attendance.objects.filter(deployment=self.deployment).exists())

    def test_expired_and_revoked_identity_denied(self):
        identity=self.link(); delegation=self.issue()
        # QuerySet.update only in a synthetic database to simulate clock/history state.
        now=timezone.now()
        AttendanceRecorderDelegation.objects.filter(pk=delegation.pk).update(
            approved_at=now-timedelta(hours=2),valid_from=now-timedelta(hours=2),
            valid_until=now-timedelta(hours=1))
        self.assertEqual(self.post().status_code,403)
        AttendanceRecorderDelegation.objects.filter(pk=delegation.pk).update(valid_until=now+timedelta(hours=1))
        EmployeeIdentity.objects.filter(pk=identity.pk).update(is_active=False,revoked_by=self.approver,
            revoked_at=now,revocation_reason="Synthetic identity revocation")
        self.assertEqual(self.post().status_code,403)

    def test_legacy_provenance_and_csrf_denied(self):
        self.link();self.issue()
        secure_client=HttpClient(enforce_csrf_checks=True)
        secure_client.force_login(self.actor)
        self.assertEqual(secure_client.post("/attendance/",self.payload).status_code,403)
        self.assertFalse(Attendance.objects.filter(deployment=self.deployment).exists())
        legacy=Attendance.objects.create(deployment=self.deployment,site=self.site,shift=self.shift,
            scheduled_guard=self.guard,employee=self.guard,present=False,date=self.day,time_in=self.shift.start_time)
        self.assertEqual(self.post().status_code,403)
        legacy.refresh_from_db()
        self.assertIsNone(legacy.recorded_by_id)
        self.assertFalse(legacy.present)

    def test_real_deployment_placeholder_can_be_marked(self):
        self.deployment.day_guards.add(self.guard)
        self.deployment.sync_operational_plan()
        placeholder=Attendance.objects.get(deployment=self.deployment,scheduled_guard=self.guard)
        self.assertIsNone(placeholder.recorded_by_id)
        self.assertEqual(placeholder.attendance_source,"deployment_roster")
        self.assertEqual(placeholder.reason,"Awaiting supervisor verification")
        self.link();self.issue()
        self.assertEqual(self.post().status_code,302)
        placeholder.refresh_from_db()
        self.assertEqual(placeholder.recorded_by_id,self.actor.pk)
        self.assertEqual(placeholder.attended_guard_id,self.replacement.pk)
        self.assertEqual(placeholder.attendance_source,"manual")

    def test_ordinary_scoped_manager_recording_preserved(self):
        from django.contrib.auth.models import Group, Permission
        from enterprise.models import EnterpriseRole
        manager=self.make_employee("manager","operations_officer","operations")
        user=get_user_model().objects.create_superuser(username="rca3b-manager",password=None)
        verify_employee_identity(actor=self.approver,employee_id=manager.pk,user_id=user.pk,
                                 reason="Synthetic manager identity")
        self.site.guards.add(manager)
        group=Group.objects.create(name="SECURE360 | RCA3B synthetic standard recorder")
        role=EnterpriseRole(group=group,display_name=group.name,is_active=True)
        role.full_clean();role.save()
        role.permissions.set(Permission.objects.filter(content_type__app_label="webroaster",
                            codename__in=("view_attendance","add_attendance","change_attendance")))
        grant=UserScopeGrant(user=user,role=group,organization=self.org,valid_from=timezone.now(),
                            granted_by=self.approver,grant_reason="Synthetic standard recorder",is_active=True)
        grant.full_clean();grant.save()
        self.client.force_login(user)
        self.assertEqual(self.post().status_code,302)
        self.assertEqual(Attendance.objects.get(deployment=self.deployment,scheduled_guard=self.guard).recorded_by_id,user.pk)
        self.assertFalse(AttendanceRecorderDelegation.objects.exists())

    def test_actual_csrf_token_delegate_post(self):
        import re
        self.link();self.issue()
        secure_client=HttpClient(enforce_csrf_checks=True)
        secure_client.force_login(self.actor)
        page=secure_client.get("/attendance/",{"site":str(self.site.pk),"mark_date":str(self.day)})
        self.assertEqual(page.status_code,200)
        m=re.search(r'name=["\']csrfmiddlewaretoken["\']\s+value=["\']([^"\']+)["\']',
                    page.content.decode("utf-8",errors="replace"))
        self.assertIsNotNone(m,"Attendance form must expose a genuine CSRF token")
        data=dict(self.payload);data["csrfmiddlewaretoken"]=m.group(1)
        response=secure_client.post("/attendance/",data)
        self.assertEqual(response.status_code,302)
        self.assertEqual(Attendance.objects.get(deployment=self.deployment,scheduled_guard=self.guard).recorded_by_id,self.actor.pk)
