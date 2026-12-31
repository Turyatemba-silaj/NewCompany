"""Isolated synthetic Django/PostgreSQL report acceptance tests."""
from datetime import date, timedelta
from io import BytesIO
from zipfile import ZipFile
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.db import connection
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from enterprise.models import Branch, Department, EmployeeAssignment, EnterpriseRole, Organization, UserScopeGrant
from enterprise.role_services import available_role_permissions
from webroaster.models import Client, Employee
from webroaster.executive_management_report import ORDER, ReportBuilder

class ExecutiveManagementReportTests(TestCase):
    def setUp(self):
        self.assertTrue(str(connection.settings_dict["NAME"]).startswith("test_s360_executive_"))
        self.org=Organization.objects.create(code="EXEC_SYNTH",name="Synthetic report organization")
        self.other=Organization.objects.create(code="EXEC_OTHER",name="Synthetic other organization")
        for code in ORDER:
            Department.objects.create(organization=self.org,code=code,name="Synthetic "+code)
        Department.objects.create(organization=self.other,code="MGT",name="Other executive")
        Department.objects.create(organization=self.org,code="DISABLED",name="Disabled department",is_active=False)
        User=get_user_model()
        self.approver=User.objects.create_superuser(username="exec_synthetic_issuer",password=None)
        self.user=User.objects.create_user(username="exec_synthetic_staff",is_staff=True,password=None)
        self.group,_=Group.objects.get_or_create(name="SECURE360 | System Administrator")
        self.role,_=EnterpriseRole.objects.get_or_create(group=self.group,defaults={"display_name":"Synthetic executive system administrator"})
        self.role.is_active=True
        self.role.full_clean();self.role.save()
        # Grant only synthetic read permissions; all live permissions remain unchanged.
        self.role.permissions.set(available_role_permissions().filter(codename__startswith="view_"))
        grant=UserScopeGrant(user=self.user,role=self.group,organization=self.org,valid_from=timezone.now()-timedelta(minutes=1),
                             is_active=True,granted_by=self.approver,grant_reason="Synthetic report test")
        grant.full_clean();grant.save()
        for org,name in ((self.org,"Owned client"),(self.other,"Foreign client"),(self.other,"Foreign client 2"),(None,"Unowned client")):
            Client.objects.create(organization=org,client_name=name,contact_person="Synthetic",phone_number="0700000000",
                                  email="synthetic@example.test",address="Synthetic")
        self.day=timezone.localdate()
        self.url=reverse("s360_executive_report")
        self.client.force_login(self.user)

    def report(self):
        return ReportBuilder(self.user,self.org,self.day,self.day).build()

    def metric(self,report,code,label):
        return next(r for d in report["sections"] if d["code"]==code for r in d["metrics"] if r["label"]==label)

    def test_all_active_departments_and_tenant_owned_clients(self):
        # Regression: a real assignment counts once, zero remains available,
        # and a current assignment in a different organization is excluded.
        for index,org,code in ((1,self.org,"OPS"),(2,self.other,"MGT")):
            employee=Employee.objects.create(organization=org,first_name="Synthetic",last_name="Report guard",
                date_of_birth=date(1990,1,1),gender="M",phone_number="0700000000",
                email=f"exec-assignment-{index}@example.test",address="Synthetic",national_id=f"EXECSYNTH{index}",
                role="guard",position="security_guard",department="operations",hire_date=date(2020,1,1),status="active")
            branch=Branch.objects.create(organization=org,code="EXEC_BRANCH",name="Synthetic branch")
            EmployeeAssignment.objects.create(employee=employee,branch=branch,
                department=Department.objects.get(organization=org,code=code),
                start_date=self.day,is_current=True,assigned_by=self.approver,assignment_reason="Synthetic report regression")
        report=self.report()
        self.assertEqual([d["code"] for d in report["sections"]],list(ORDER))
        self.assertEqual(report["coverage"]["departments"],13)
        self.assertEqual(self.metric(report,"CS","Organization-owned client records")["value"],1)
        for code in ORDER:
            metric=self.metric(report,code,"Currently assigned active employees")
            self.assertEqual(metric["status"],"Available")
            self.assertEqual(metric["value"],1 if code=="OPS" else 0)

    def test_restricted_is_not_zero_and_unconnected_is_explicit(self):
        permission=Permission.objects.get(content_type__app_label="webroaster",codename="view_attendance")
        self.role.permissions.remove(permission)
        report=self.report()
        metric=self.metric(report,"OPS","Pending recorded shifts")
        self.assertEqual(metric["status"],"Restricted");self.assertIsNone(metric["value"])
        metric=self.metric(report,"ICT","ICT service availability, tickets and resolution times")
        self.assertEqual(metric["status"],"Not connected");self.assertIsNone(metric["value"])
        metric=self.metric(report,"HR","Active employees")
        self.assertEqual(metric["status"],"Available");self.assertEqual(metric["value"],0)

    def test_pending_attendance_and_payroll_empty_results_are_real_zero(self):
        report=self.report()
        for code,label in (("OPS","Pending recorded shifts"),("OPS","Verified eligible employee-days"),
                           ("FIN","Salary records linked to approved/paid runs"),("FIN","Payroll runs in complete selected periods")):
            metric=self.metric(report,code,label)
            self.assertEqual(metric["status"],"Available");self.assertEqual(metric["value"],0)

    def test_report_and_sidebar_render(self):
        response=self.client.get(self.url,{"period":"daily","organization_id":self.org.pk})
        self.assertEqual(response.status_code,200)
        self.assertContains(response,"Consolidated Management Report")
        self.assertContains(response,"Synthetic ICT")
        self.assertContains(response,"Download PDF")
        self.assertNotContains(response,"Synthetic other organization")
        self.assertIn("no-store",response["Cache-Control"])

    def test_foreign_organization_invalid_filters_and_no_grant_denied(self):
        self.assertEqual(self.client.get(self.url,{"organization_id":self.other.pk}).status_code,403)
        self.assertEqual(self.client.get(self.url+"?period=daily&period=monthly").status_code,403)
        outsider=get_user_model().objects.create_superuser(username="exec_no_grant",password=None)
        self.client.force_login(outsider)
        self.assertEqual(self.client.get(self.url).status_code,403)
        self.assertEqual(self.client.get(self.url,{"format":"xlsx"}).status_code,403)

    def test_invalid_dates_and_write_method(self):
        response=self.client.get(self.url,{"period":"custom","start":"invalid","end":str(self.day)})
        self.assertEqual(response.status_code,400)
        self.assertEqual(self.client.post(self.url,{}).status_code,405)

    def test_exports(self):
        pdf=self.client.get(self.url,{"period":"daily","format":"pdf"})
        self.assertEqual(pdf.status_code,200);self.assertTrue(pdf.content.startswith(b"%PDF"))
        self.assertIn("attachment",pdf["Content-Disposition"])
        xlsx=self.client.get(self.url,{"period":"daily","format":"xlsx"})
        self.assertEqual(xlsx.status_code,200)
        with ZipFile(BytesIO(xlsx.content)) as z:
            self.assertIn("xl/worksheets/sheet2.xml",z.namelist())
            strings=z.read("xl/sharedStrings.xml")
            self.assertIn(b"Organization-owned client records",strings)
            self.assertNotIn(b"Foreign client",strings)
