from datetime import date, time
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase
from django.urls import reverse

from webroaster.models import (
    Attendance,
    Employee,
    PayrollPeriod,
    PayrollRun,
    Region,
    Salary,
    Shift,
    Site,
)

from .models import PayrollRunLine, PayrollWorkflow, SalaryForPeriod
from .payroll_workflow import calculate


class PayrollReconciliationTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="head-of-finance",
            password="test-password",
            is_staff=True,
        )
        finance_group, _ = Group.objects.get_or_create(name="Head of Finance")
        self.user.groups.add(finance_group)
        self.client.force_login(self.user)
        _fin13b_grant(self.user, ("view_payrollrun", "view_employee", "view_salary"))

        self.scheduled_guard = self.create_guard("Scheduled")
        self.actual_guard = self.create_guard("Relief")
        self.region = Region.objects.create(region_name="Payroll Test Region")
        self.site = Site.objects.create(
            site_name="Payroll Test Site",
            site_address="Kampala",
            region=self.region,
            day_shift_guards=1,
        )
        self.site.guards.add(self.scheduled_guard, self.actual_guard)
        shift = Shift.objects.create(
            start_time=time(8),
            end_time=time(16),
            hours_per_shift=Decimal("8.00"),
        )
        attendance = Attendance.objects.create(
            site=self.site,
            shift=shift,
            scheduled_guard=self.scheduled_guard,
            attended_guard=self.actual_guard,
            present=True,
            employee=self.actual_guard,
            date=date(2026, 1, 5),
            time_in=time(8),
        )

        _fin13b_verify(attendance)

        period = PayrollPeriod.objects.create(
            **_fin13_owned_payroll_kwargs(PayrollPeriod),
            name="January 2026",
            start_date=date(2026, 1, 1),
            end_date=date(2026, 1, 31),
        )
        run = PayrollRun.objects.create(period=period, status="calculated", **_fin13_owned_payroll_kwargs(PayrollRun))
        run.salaries.set([
            Salary.objects.get(employee=self.scheduled_guard),
            Salary.objects.get(employee=self.actual_guard),
        ])
        self.workflow = PayrollWorkflow.objects.create(
            run=run,
            period_start=period.start_date,
            period_end=period.end_date,
            stage="calculated",
        )
        PayrollRunLine.objects.create(
            workflow=self.workflow,
            salary=Salary.objects.get(employee=self.actual_guard),
            gross=Decimal("12000.00"),
            deductions=Decimal("0.00"),
            net=Decimal("12000.00"),
            payable_shifts=0,
            rate=Decimal("9000.00"),
        )
        PayrollRunLine.objects.create(
            workflow=self.workflow,
            salary=Salary.objects.get(employee=self.scheduled_guard),
            gross=Decimal("0.00"),
            deductions=Decimal("0.00"),
            net=Decimal("0.00"),
            payable_shifts=0,
            rate=Decimal("9000.00"),
        )

        # Keep historical snapshots deliberately different from current attendance.
        # Establish reconciled totals before the canonical submission freezes them.
        PayrollRun.objects.filter(pk=run.pk).update(
            total_gross=Decimal("12000.00"), total_deductions=Decimal("0.00"),
            total_net=Decimal("12000.00"),
        )
        if self._testMethodName == "test_approval_is_reached_through_reconciliation_page":
            self._submit_verify_fixture(run)

    def _submit_verify_fixture(self, run):
        from django.test import Client as TestClient
        from django.contrib.auth import get_user_model
        from uuid import uuid4
        permissions = ("view_payrollrun", "view_employee", "view_salary", "change_payrollrun")
        def make_actor(role, *, scoped=True):
            actor = get_user_model().objects.create_user(
                username="fin13e-" + uuid4().hex[:12], is_staff=True, password=None)
            actor.groups.add(Group.objects.get_or_create(name=role)[0])
            if scoped:
                _fin13b_grant(actor, permissions)
            client = TestClient()
            client.force_login(actor)
            return actor, client

        endpoint = reverse("banking:workflow_action", args=[self.workflow.pk])
        submitter, submit_client = make_actor("Human Resources")
        verifier, verify_client = make_actor("Human Resources")
        _, unscoped = make_actor("Human Resources", scoped=False)

        _, scoped_finance = make_actor("Finance Officer")
        self.assertEqual(scoped_finance.post(endpoint, {"action": "submit"}).status_code, 403)
        self.assertEqual(unscoped.post(endpoint, {"action": "submit"}).status_code, 403)
        self.workflow.refresh_from_db()
        self.assertEqual(self.workflow.stage, "calculated")
        # A scoped HR actor may reach the endpoint, but stale calculation
        # evidence must never advance the workflow or create a submission event.
        rejected = submit_client.post(endpoint, {"action": "submit"}, follow=True)
        self.assertEqual(rejected.status_code, 200)
        self.assertContains(
            rejected,
            "Payroll payable days differ from the verified snapshot. Controlled reconciliation required.",
        )
        self.workflow.refresh_from_db()
        run.refresh_from_db()
        self.assertEqual((self.workflow.stage, run.status), ("calculated", "calculated"))
        self.assertFalse(self.workflow.events.exists())

        # Reconcile the synthetic calculated fixture through the existing canonical
        # calculation service; do not modify guards, attendance evidence, or rates.
        salaries = list(SalaryForPeriod.objects.filter(
            pk__in=run.salaries.values_list("pk", flat=True),
        ).order_by("pk"))
        self.assertEqual(len(salaries), 2)
        calculate(self.workflow, salaries)
        run.refresh_from_db()
        self.workflow.refresh_from_db()
        self.assertEqual((self.workflow.stage, run.status), ("calculated", "calculated"))
        lines = {line.salary.employee_id: line for line in self.workflow.lines.select_related("salary__employee")}
        self.assertEqual(set(lines), {self.actual_guard.pk, self.scheduled_guard.pk})
        self.assertEqual(lines[self.actual_guard.pk].payable_shifts, 1)
        self.assertEqual(lines[self.scheduled_guard.pk].payable_shifts, 0)
        for line in lines.values():
            self.assertEqual(line.rate, line.salary.daily_rate)
        self.assertEqual(sum(line.gross for line in lines.values()), run.total_gross)
        self.assertEqual(sum(line.deductions for line in lines.values()), run.total_deductions)
        self.assertEqual(sum(line.net for line in lines.values()), run.total_net)
        self.assertGreater(run.total_net, Decimal("0.00"))

        # Now submit the reconciled fixture through the original scoped HTTP endpoint.
        self.assertEqual(submit_client.post(endpoint, {"action": "submit"}).status_code, 302)
        self.workflow.refresh_from_db()
        run.refresh_from_db()
        self.assertEqual((self.workflow.stage, run.status), ("submitted", "calculated"))
        # Same actor with both workflow roles must still not verify.
        submitter.groups.add(Group.objects.get_or_create(name="Human Resources")[0])
        self.assertEqual(submit_client.post(endpoint, {"action": "verify"}).status_code, 302)
        self.workflow.refresh_from_db()
        self.assertEqual(self.workflow.stage, "submitted")
        self.assertEqual(verify_client.post(endpoint, {"action": "verify"}).status_code, 302)
        self.workflow.refresh_from_db()
        run.refresh_from_db()
        self.assertEqual((self.workflow.stage, run.status), ("verified", "reviewed"))
        self.assertEqual(list(self.workflow.events.order_by("pk").values_list("action", "actor_id")),
                         [("submit", submitter.pk), ("verify", verifier.pk)])
        self.assertEqual(verify_client.post(endpoint, {"action": "pay"}).status_code, 403)
        self.assertEqual(unscoped.get(reverse("banking:workflow_detail", args=[self.workflow.pk])).status_code, 403)
        self.assertEqual(unscoped.get(reverse("banking:workflow_reconciliation", args=[self.workflow.pk])).status_code, 403)

    def create_guard(self, first_name):
        return Employee.objects.create(
            organization=_fin13_fixture_org(),
            first_name=first_name,
            last_name="Guard",
            date_of_birth=date(1990, 1, 1),
            gender="M",
            phone_number="0700000000",
            email=f"{first_name.lower()}@example.com",
            address="Kampala",
            national_id=f"NID-{first_name}",
            role="guard",
            position="security_guard",
            department="operations",
            hire_date=date(2020, 1, 1),
            status="active",
        )

    def test_reconciliation_shows_attendance_and_changed_payroll_inputs(self):
        response = self.client.get(
            reverse("banking:workflow_reconciliation", args=[self.workflow.pk]),
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.actual_guard.employee_number)
        self.assertContains(response, self.scheduled_guard.employee_number)
        self.assertContains(response, "Payroll Test Site")
        self.assertContains(response, "Day")
        self.assertContains(response, "Actual guard differs from scheduled guard")
        self.assertContains(
            response,
            "Attendance now shows 1 payable shift(s); payroll was calculated on 0",
        )
        self.assertContains(response, "Rate changed since calculation")
        self.assertNotContains(response, "Approve Payment")
        self.assertEqual(self.workflow.stage, "calculated")
        lines_by_employee = {
            line.salary.employee_id: line for line in response.context["lines"]
        }
        self.assertTrue(
            lines_by_employee[self.actual_guard.pk].attendance_records[0].payable_for_employee
        )
        self.assertFalse(
            lines_by_employee[self.scheduled_guard.pk].attendance_records[0].payable_for_employee
        )

        # The stale snapshot was visible to the scoped reader, but not approvable.
        # First exercise independent HR submit/verify after canonical recalculation.
        self._submit_verify_fixture(self.workflow.run)
        endpoint = reverse("banking:workflow_action", args=[self.workflow.pk])
        self.assertEqual(self.client.post(endpoint, {"action": "approve"}).status_code, 403)
        self.workflow.refresh_from_db()
        self.assertEqual(self.workflow.stage, "verified")
        _fin13b_grant(self.user, ("change_payrollrun",))
        reconciled = self.client.get(
            reverse("banking:workflow_reconciliation", args=[self.workflow.pk]),
        )
        self.assertEqual(reconciled.status_code, 200)
        self.assertContains(reconciled, "Approve Payment")
        self.assertNotContains(reconciled, "Attendance now shows 1 payable shift(s); payroll was calculated on 0")
        self.assertNotContains(reconciled, "Rate changed since calculation")
        self.assertEqual(self.client.post(endpoint, {"action": "approve"}).status_code, 302)
        self.workflow.refresh_from_db()
        self.assertEqual(self.workflow.stage, "approved")
        self.assertEqual(self.workflow.run.status, "approved")
        self.assertEqual(self.workflow.events.order_by("-pk").first().actor_id, self.user.pk)
        self.assertEqual(self.workflow.events.order_by("-pk").first().action, "approve")
        self.assertEqual(self.client.post(endpoint, {"action": "pay"}).status_code, 403)

    def test_approval_is_reached_through_reconciliation_page(self):
        response = self.client.get(
            reverse("banking:workflow_detail", args=[self.workflow.pk]),
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Review payroll reconciliation and attendance")
        self.assertNotContains(response, "Approve Payment")

    def test_calculation_saves_payable_shift_and_rate_snapshots(self):
        salary = SalaryForPeriod.objects.get(employee=self.actual_guard)

        calculate(self.workflow, [salary])

        line = self.workflow.lines.get(salary=salary)
        self.assertEqual(line.payable_shifts, 1)
        self.assertEqual(line.rate, self.actual_guard.daily_rate)


# FIN.13c.2b.1a: explicit synthetic ownership for legacy regression fixtures.
# Only test code calls these helpers; no production data or permissions are changed.
def _fin13_fixture_org():
    from django.db import connection
    from enterprise.models import Organization
    import re
    name = str(connection.settings_dict["NAME"])
    if not connection.in_atomic_block or not (
        re.fullmatch(r"s360_fin13_t_[a-f0-9]{12}", name) or name.startswith("test_")
    ):
        raise RuntimeError("FIN13 fixture outside a transactional test database")
    org, created = Organization.objects.get_or_create(
        code="FIN13-REGRESSION",
        defaults={"name": "FIN13 synthetic regression tenant", "is_active": True},
    )
    if org.name != "FIN13 synthetic regression tenant" or not org.is_active:
        raise RuntimeError("Unexpected synthetic regression tenant")
    return org


def _fin13_owned_payroll_kwargs(model):
    # Fail closed if Django model ownership is not exposed by the live ORM.
    from enterprise.models import Organization
    field = model._meta.get_field("organization")
    if not field.many_to_one or field.related_model is not Organization:
        raise RuntimeError("Unexpected payroll ownership field: " + model._meta.label)
    return {"organization": _fin13_fixture_org()}


def _fin13_scoped_fixture(client, codenames):
    from django.contrib.auth import get_user_model, SESSION_KEY
    from django.contrib.auth.models import Group, Permission
    from django.utils import timezone
    from enterprise.models import EnterpriseRole, UserScopeGrant, Organization
    from enterprise.authorization import authorize
    org = _fin13_fixture_org()
    user = get_user_model().objects.get(pk=client.session[SESSION_KEY])
    # Dedicated synthetic independent grantor only. No global role memberships
    # or direct permissions are added to the user being tested.
    grantor = get_user_model().objects.create_superuser(
        username="fin13-fixture-grantor", password=None,
    )
    group = Group.objects.create(name="SECURE360 | FIN13 regression scope")
    role = EnterpriseRole(group=group, display_name="FIN13 regression scope", is_active=True)
    role.full_clean()
    role.save()
    permissions = list(Permission.objects.filter(
        content_type__app_label="webroaster", codename__in=codenames,
    ))
    if {p.codename for p in permissions} != set(codenames) or len(permissions) != len(codenames):
        raise RuntimeError("Expected permission catalog missing")
    role.permissions.set(permissions)
    grant = UserScopeGrant(
        user=user, role=group, organization=org, valid_from=timezone.now(),
        granted_by=grantor, grant_reason="FIN13 isolated synthetic regression fixture", is_active=True,
    )
    grant.full_clean()
    grant.save()
    outsider = Organization.objects.create(
        code="FIN13-OUTSIDE", name="FIN13 unrelated synthetic tenant", is_active=True,
    )
    for codename in codenames:
        perm = "webroaster." + codename
        if not authorize(user=user, permission=perm, organization_id=org.pk).allowed:
            raise RuntimeError("Scoped permission fixture not accepted: " + perm)
        if authorize(user=user, permission=perm, organization_id=outsider.pk).allowed:
            raise RuntimeError("Cross-tenant permission unexpectedly accepted: " + perm)
    if "view_asset" in codenames:
        from webroaster.models import Asset
        from enterprise.tenant_queries import scoped_business_queryset
        local = Asset.objects.create(organization=org, asset_type="equipment",
                                     asset_name="FIN13 in-scope asset", quantity=1)
        remote = Asset.objects.create(organization=outsider, asset_type="equipment",
                                      asset_name="FIN13 unrelated asset", quantity=1)
        scoped = scoped_business_queryset(user=user, model=Asset, action="view")
        if not scoped.filter(pk=local.pk).exists() or scoped.filter(pk=remote.pk).exists():
            raise RuntimeError("Tenant-scoped asset query failed")

# FIN.13c.2b.1b: independently verified, organization-scoped synthetic actors.
def _fin13b_grant(user, permissions):
    from django.contrib.auth import get_user_model
    from django.contrib.auth.models import Group, Permission
    from django.utils import timezone
    from enterprise.models import EnterpriseRole, Organization, UserScopeGrant
    from enterprise.authorization import authorize
    from uuid import uuid4
    org = _fin13_fixture_org()
    suffix = uuid4().hex[:12]
    grantor = get_user_model().objects.create_superuser(username="fin13-grant-" + suffix, password=None)
    group = Group.objects.create(name="SECURE360 | FIN13 scope " + suffix)
    role = EnterpriseRole(group=group, display_name=group.name, is_active=True)
    role.full_clean()
    role.save()
    rows = list(Permission.objects.filter(content_type__app_label="webroaster", codename__in=permissions))
    if {row.codename for row in rows} != set(permissions):
        raise RuntimeError("Scoped permission catalog mismatch")
    role.permissions.set(rows)
    grant = UserScopeGrant(user=user, role=group, organization=org, valid_from=timezone.now(),
        granted_by=grantor, grant_reason="FIN13 isolated regression", is_active=True)
    grant.full_clean()
    grant.save()
    outsider = Organization.objects.create(code="F13-" + suffix, name="Unrelated synthetic tenant", is_active=True)
    for name in permissions:
        assert authorize(user=user, permission="webroaster." + name, organization_id=org.pk).allowed
        assert not authorize(user=user, permission="webroaster." + name, organization_id=outsider.pk).allowed
    return grantor

def _fin13b_owned_site(site):
    from webroaster.models import Client
    org = _fin13_fixture_org()
    if site.client_id is None:
        site.client = Client.objects.create(organization=org, client_name="FIN13 Site " + str(site.pk),
            contact_person="Synthetic", phone_number="0700000000", email="client@example.test", address="Synthetic")
        site.save(update_fields=["client"])
    if site.client.organization_id != org.pk:
        raise RuntimeError("Incorrect site ownership")
    return org

def _fin13b_actor(site, permissions):
    from datetime import date
    from uuid import uuid4
    from django.contrib.auth import get_user_model
    from django.contrib.auth.models import Group
    from enterprise.identity_services import verify_employee_identity
    from webroaster.models import Employee
    org = _fin13b_owned_site(site)
    suffix = uuid4().hex[:12]
    employee = Employee.objects.create(organization=org, first_name="FIN13", last_name="Verifier",
        date_of_birth=date(1990,1,1), gender="M", phone_number="0700000000",
        email=suffix+"@example.test", address="Synthetic", national_id="F13-"+suffix,
        role="manager", position="operations_officer", department="operations",
        hire_date=date(2020,1,1), status="active")
    user = get_user_model().objects.create_user(username="fin13-actor-"+suffix,
        email=employee.email, password=None, is_staff=True)
    group, _ = Group.objects.get_or_create(name="Operations Manager")
    user.groups.add(group)
    site.guards.add(employee)
    grantor = _fin13b_grant(user, permissions)
    verify_employee_identity(actor=grantor, employee_id=employee.pk, user_id=user.pk,
        reason="Independent synthetic regression identity")
    return user

def _fin13b_verify(attendance):
    from django.core.exceptions import PermissionDenied
    from webroaster.secure_attendance_services import verify_scoped_attendance
    from django.contrib.auth import get_user_model
    org = _fin13b_owned_site(attendance.site)
    user = _fin13b_actor(attendance.site, ("view_attendance", "change_attendance"))
    # An unrelated active staff account must not be able to verify.
    from uuid import uuid4
    unauthorized = get_user_model().objects.create_user(username="denied-"+uuid4().hex[:12], is_staff=True)
    try:
        verify_scoped_attendance(user=unauthorized, organization_id=org.pk, attendance_id=attendance.pk)
    except PermissionDenied:
        pass
    else:
        raise AssertionError("Unscoped actor verified attendance")
    result = verify_scoped_attendance(user=user, organization_id=org.pk, attendance_id=attendance.pk)
    assert result.verification_status == "verified"
    assert result.verified_by_id not in (result.employee_id, result.scheduled_guard_id, result.attended_guard_id)
    return result

def _fin13b_record_client(client, site):
    user = _fin13b_actor(site, ("view_attendance", "add_attendance", "change_attendance"))
    client.force_login(user)
    return user
