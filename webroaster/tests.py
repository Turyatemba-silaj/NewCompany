import csv
import json
import io
from zipfile import ZipFile
from tempfile import TemporaryDirectory
from datetime import date, time, timedelta
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.contrib.messages.storage.fallback import FallbackStorage
from django.core.exceptions import ValidationError
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.db import IntegrityError, transaction
from django.db.migrations import Migration
from django.forms import modelformset_factory
from django.http import HttpResponse
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from urllib.parse import urlsplit

from .access import can_access_model, change_group_permissions, change_user_access, sync_role_group_permissions, user_allowed_models
from .accounts import AccountEmailDeliveryError, send_account_password_link
from .finance import salary_payslip_context
from .forms_base import get_default_shift
from .forms_finance import AdvanceForm, ExpenseForm, InvoiceForm
from .views import build_create_formset, get_config, system_health
from .forms_hr import DisciplinaryActionForm, EmployeeForm, PerformanceEvaluationForm
from .forms_operations import DeploymentForm, SiteForm, SitePostForm
from .middleware import RequestAuditMiddleware
from .models import AccessChangeLog, Advance, AdvanceNotification, Asset, AssetAssignment, Attendance, AuditLog, Budget, BudgetNotification, Client, ClientUserAccess, CompanyEvent, Contract, ContractDeliverable, Deployment, DeploymentArea, Disciplinary_Action, DisciplinaryNotification, Employee, Expense, ExpenseNotification, GuardPresenceVerification, Invoice, InvoiceBillableItem, JobApplication, JobPosting, Leave, LeaveNotification, Notification, PatrolCheckpoint, PatrolCheckpointVisit, PatrolRoute, PatrolSession, Paymee, PayrollDeduction, Payment, Performance_Evaluation, GoodsReceivedNote, ProcurementApproval, ProcurementNotification, ProcurementRequisition, PurchaseOrder, Region, Roster, RosterAssignment, Salary, SitePost, SupervisorVisit, SupplierInvoice, SupplierPayment, SupplierProformaInvoice, SupplierProformaItemPrice, Shift, Site, Supplier, WebsiteAdvertisement, WebsiteResource, AssociatedLink
from .hr import notify_disciplinary_employee
from .operations import build_monthly_roster_matrix, build_supervisor_checklist_rows, default_monthly_roster_period, import_flat_roster, import_matrix_roster, next_roster_period, parse_scheduled_period, read_xlsx_rows, rotating_scheduled_guards, write_monthly_roster_csv

def login_test_staff(client, username="staff"):
    user, _created = get_user_model().objects.get_or_create(username=username)
    user.set_password("test-pass")
    user.is_staff = True
    user.is_superuser = True
    user.save(update_fields=["password", "is_staff", "is_superuser"])
    client.force_login(user)
    return user

class AdvanceFormTests(SimpleTestCase):
    def test_advance_form_uses_native_date_widget_for_disbursement_date(self):
        form = AdvanceForm()

        self.assertIn("disbursement_date", form.fields)
        self.assertEqual(form.fields["disbursement_date"].widget.input_type, "date")
        self.assertIn('type="date"', form["disbursement_date"].as_widget())
        self.assertNotIn("approval_status", form.fields)
        self.assertNotIn("verification_status", form.fields)
        self.assertNotIn("status", form.fields)


class AccessAdministrationTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.admin = User.objects.create_superuser(
            username="access-admin",
            email="access-admin@example.com",
            password="Admin-Password-2026!",
        )
        self.user = User.objects.create_user(
            username="access-staff",
            email="access-staff@example.com",
            password="Staff-Password-2026!",
            is_staff=True,
        )
        self.group = Group.objects.get(name="Human Resources")

    def test_unassigned_staff_has_no_business_module_access(self):
        self.assertEqual(user_allowed_models(self.user), set())
        self.assertFalse(can_access_model(self.user, "employees"))

    def test_access_change_records_atomic_before_and_after_values(self):
        change_user_access(
            self.admin,
            self.user,
            groups=[self.group],
            action="assign_role",
        )

        event = AccessChangeLog.objects.get(affected_user=self.user)
        self.assertEqual(event.actor, self.admin)
        self.assertEqual(event.action, "assign_role")
        self.assertEqual(event.previous_values["groups"], [])
        self.assertEqual(event.new_values["groups"], ["Human Resources"])

    def test_employee_role_sync_does_not_replace_group_permissions(self):
        permission = Permission.objects.get(
            content_type__app_label="webroaster",
            codename="approve_advance",
        )
        self.group.permissions.add(permission)

        sync_role_group_permissions(self.group)

        self.assertTrue(self.group.permissions.filter(pk=permission.pk).exists())

    def test_migration_seeds_advance_permissions_on_initial_role_groups(self):
        assignments = (
            ("Operations Manager", "verify_advance"),
            ("Human Resources", "approve_advance"),
            ("Finance Officer", "pay_advance"),
        )
        for group_name, codename in assignments:
            with self.subTest(group=group_name, permission=codename):
                group = Group.objects.get(name=group_name)
                self.assertTrue(group.permissions.filter(codename=codename).exists())

    def test_group_permission_change_is_audited(self):
        permission = Permission.objects.get(
            content_type__app_label="webroaster",
            codename="approve_advance",
        )
        self.group.permissions.clear()

        change_group_permissions(self.admin, self.group, [permission])

        event = AccessChangeLog.objects.get(affected_group=self.group)
        self.assertEqual(event.actor, self.admin)
        self.assertEqual(event.action, "update_group_permissions")
        self.assertIn(["webroaster", "approve_advance"], event.new_values["permissions"])

    def test_staff_access_report_is_available_to_administrators(self):
        self.client.force_login(self.admin)

        response = self.client.get(reverse("admin:auth_user_access_report"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "User access report")
        self.assertContains(response, "access-staff")

    def test_group_admin_lists_active_members_and_permissions(self):
        self.user.groups.add(self.group)
        self.client.force_login(self.admin)

        response = self.client.get(reverse("admin:auth_group_changelist"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Human Resources")
        self.assertContains(response, "access-staff")
        self.assertContains(response, "Finance")

    def test_user_admin_search_matches_linked_employee_number(self):
        employee = Employee.objects.create(
            organization=_fin13_fixture_org(),
            first_name="Access",
            last_name="Staff",
            date_of_birth=date(1990, 1, 1),
            gender="M",
            phone_number="0700000097",
            email=self.user.email,
            address="Kampala",
            national_id="NAT-ACCESS-SEARCH",
            role="guard",
            position="security_guard",
            department="operations",
            hire_date=date(2020, 1, 1),
            status="active",
        )
        self.client.force_login(self.admin)

        response = self.client.get(
            reverse("admin:auth_user_changelist"),
            {"q": employee.employee_number},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.user.username)


class EmployeeConfigTests(SimpleTestCase):
    def test_employee_config_uses_current_deployment_area_property(self):
        config = get_config("employees")

        self.assertNotIn("deployment_area", config.get("entry_fields", []))
        self.assertNotIn("deployment_area", config.get("detail_fields", []))
        self.assertIn("current_deployment_area", config.get("fields", []))
        self.assertIn("current_deployment_area", config.get("detail_fields", []))


class SystemHealthTests(SimpleTestCase):
    def test_health_endpoint_reports_pending_migrations_as_unavailable(self):
        migration = Migration("missing_column", "webroaster")

        with patch("webroaster.views.connection"):
            with patch("webroaster.views.MigrationExecutor") as executor_class:
                executor = executor_class.return_value
                executor.loader.graph.leaf_nodes.return_value = []
                executor.migration_plan.return_value = [(migration, False)]
                response = system_health(
                    RequestFactory().get("/system/health/")
                )

        self.assertEqual(response.status_code, 503)
        self.assertEqual(
            json.loads(response.content),
            {
                "ok": False,
                "database": "ok",
                "migrations": "pending",
                "pending_migrations": ["webroaster.missing_column"],
            },
        )

    def test_health_endpoint_reports_current_migration_state(self):
        with patch("webroaster.views.connection"):
            with patch("webroaster.views.MigrationExecutor") as executor_class:
                executor = executor_class.return_value
                executor.loader.graph.leaf_nodes.return_value = []
                executor.migration_plan.return_value = []
                response = system_health(
                    RequestFactory().get("/system/health/")
                )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            json.loads(response.content),
            {"ok": True, "database": "ok", "migrations": "ok"},
        )


class AssetAssignmentStockTests(TestCase):
    def setUp(self):
        region = Region.objects.create(region_name="Asset Stock Region")
        self.site = Site.objects.create(
            region=region,
            site_name="Asset Stock Site",
            site_address="Kampala",
        )
        self.asset = Asset.objects.create(
            asset_type="equipment",
            asset_name="Radio",
            quantity=5,
        )

    def create_assignment(self, quantity, **kwargs):
        return AssetAssignment.objects.create(
            asset=self.asset,
            quantity=quantity,
            site=self.site,
            **kwargs,
        )

    def test_assignment_cannot_exceed_remaining_stock(self):
        self.create_assignment(4)

        with self.assertRaises(ValidationError):
            self.create_assignment(2)

        self.assertEqual(self.asset.stock_balance, 1)

    def test_assignment_update_excludes_its_existing_quantity(self):
        assignment = self.create_assignment(4)
        assignment.quantity = 5

        assignment.save()

        self.assertEqual(self.asset.stock_balance, 0)
        assignment.quantity = 6
        with self.assertRaises(ValidationError):
            assignment.save()
        assignment.refresh_from_db()
        self.assertEqual(assignment.quantity, 5)

    def test_returned_assets_restore_available_stock(self):
        self.create_assignment(
            5,
            assigned_date=date(2026, 12, 1),
            status="returned",
            return_date=date(2026, 12, 1),
        )

        assignment = self.create_assignment(5)

        self.assertEqual(assignment.quantity, 5)
        self.assertEqual(self.asset.stock_balance, 0)

    def test_lost_assets_do_not_return_to_available_stock(self):
        self.create_assignment(
            5,
            status="lost",
            accountability_notes="Loss recorded",
        )

        self.assertEqual(self.asset.stock_balance, 0)

    def test_create_formset_checks_combined_quantity_for_same_asset(self):
        formset_class = build_create_formset(get_config("asset-assignments"))
        data = {
            "records-TOTAL_FORMS": "2",
            "records-INITIAL_FORMS": "0",
            "records-MIN_NUM_FORMS": "0",
            "records-MAX_NUM_FORMS": "1000",
        }
        for index in range(2):
            data.update({
                f"records-{index}-asset": str(self.asset.pk),
                f"records-{index}-quantity": "3",
                f"records-{index}-site": str(self.site.pk),
                f"records-{index}-assigned_date": "2026-12-01",
                f"records-{index}-status": "assigned",
                f"records-{index}-condition_issued": "good",
            })

        formset = formset_class(
            data=data,
            queryset=AssetAssignment.objects.none(),
            prefix="records",
        )

        self.assertFalse(formset.is_valid())
        self.assertIn("available in stock", str(formset.errors))
        self.assertEqual(AssetAssignment.objects.count(), 0)

    def test_assignment_crossing_ten_units_shows_low_stock_alert(self):
        self.asset.quantity = 11
        self.asset.save()
        login_test_staff(self.client, "asset-stock-alert")

        response = self.client.post(
            reverse("webroaster:create", args=["asset-assignments"]),
            {
                "records-TOTAL_FORMS": "1",
                "records-INITIAL_FORMS": "0",
                "records-MIN_NUM_FORMS": "0",
                "records-MAX_NUM_FORMS": "1000",
                "records-0-asset": str(self.asset.pk),
                "records-0-quantity": "1",
                "records-0-site": str(self.site.pk),
                "records-0-assigned_date": "2026-12-01",
                "records-0-status": "assigned",
                "records-0-condition_issued": "good",
            },
            follow=True,
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Low stock alert: Radio has 10")
        self.assertEqual(self.asset.stock_balance, 10)

    def test_dashboard_lists_low_stock_asset_groups(self):
        login_test_staff(self.client, "asset-stock-dashboard")

        response = self.client.get(reverse("webroaster:home"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Low Stock Alerts")
        self.assertContains(response, "Radio")
        self.assertEqual(len(response.context["low_stock_assets"]), 1)

    def test_assignment_form_shows_available_stock_for_selected_asset(self):
        login_test_staff(self.client, "asset-stock-form")

        response = self.client.get(
            reverse("webroaster:create", args=["asset-assignments"])
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Select an asset to see its available store quantity")
        self.assertEqual(
            response.context["asset_assignment_stock"][str(self.asset.pk)]["available"],
            5,
        )

    def test_edit_form_shows_store_balance_and_replacement_limit(self):
        assignment = self.create_assignment(2)
        login_test_staff(self.client, "asset-stock-edit-form")

        response = self.client.get(
            reverse(
                "webroaster:update",
                args=["asset-assignments", assignment.pk],
            )
        )

        self.assertEqual(response.status_code, 200)
        stock = response.context["asset_assignment_stock"][str(self.asset.pk)]
        self.assertEqual(stock["in_store"], 3)
        self.assertEqual(stock["available"], 5)


class SitePostCapacityTests(TestCase):
    def setUp(self):
        region = Region.objects.create(region_name="Site Post Capacity Region")
        self.site = Site.objects.create(
            region=region,
            site_name="Site Post Capacity Site",
            site_address="Kampala",
            day_shift_guards=3,
            night_shift_guards=2,
        )
        self.existing_post = SitePost.objects.create(
            site=self.site,
            post_name="Main Gate",
            required_day_guards=2,
            required_night_guards=1,
        )

    def test_site_post_form_cannot_exceed_site_day_or_night_requirements(self):
        form = SitePostForm(data={
            "site": self.site.pk,
            "post_name": "Store",
            "description": "",
            "required_day_guards": 2,
            "required_night_guards": 2,
            "is_active": True,
        })

        self.assertFalse(form.is_valid())
        self.assertIn("required_day_guards", form.errors)
        self.assertIn("required_night_guards", form.errors)

    def test_site_post_update_excludes_its_existing_requirements(self):
        form = SitePostForm(
            data={
                "site": self.site.pk,
                "post_name": "Main Gate",
                "description": "",
                "required_day_guards": 3,
                "required_night_guards": 2,
                "is_active": True,
            },
            instance=self.existing_post,
        )

        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        self.existing_post.refresh_from_db()
        self.assertEqual(self.existing_post.required_day_guards, 3)
        self.assertEqual(self.existing_post.required_night_guards, 2)

    def test_site_cannot_be_saved_below_its_post_guard_totals(self):
        self.site.day_shift_guards = 1
        self.site.night_shift_guards = 0

        with self.assertRaises(ValidationError):
            self.site.save()


class ClientServiceReportTests(TestCase):
    def setUp(self):
        self.client_record = Client.objects.create(
            client_name="Pilot Customer",
            contact_person="Customer Contact",
            phone_number="0700000010",
            email="pilot@example.com",
            address="Kampala",
        )
        self.contract = Contract.objects.create(
            client=self.client_record,
            contract_start_date=date(2026, 1, 1),
            contract_end_date=date(2027, 12, 31),
            day_shift_guards=1,
            night_shift_guards=1,
            rate_per_guard=Decimal("150000.00"),
            contract_status="active",
        )
        self.region = Region.objects.create(region_name="Pilot Customer Region")
        self.site = Site.objects.create(
            client=self.client_record,
            contract=self.contract,
            region=self.region,
            site_name="Pilot Customer HQ",
            site_address="Kampala",
            day_shift_guards=1,
            night_shift_guards=1,
            required_supervisor_visits_per_month=2,
        )
        self.user = get_user_model().objects.create_user(
            username="pilot-customer",
            password="customer-password",
        )
        self.access = ClientUserAccess.objects.create(
            user=self.user,
            client=self.client_record,
            contract=self.contract,
            can_view_service_reports=True,
        )
        self.route = PatrolRoute.objects.create(
            site=self.site,
            route_name="Perimeter",
            required_frequency_minutes=60,
        )
        self.gate_checkpoint = PatrolCheckpoint.objects.create(
            route=self.route,
            checkpoint_name="Main gate",
            sequence=1,
        )
        self.warehouse_checkpoint = PatrolCheckpoint.objects.create(
            route=self.route,
            checkpoint_name="Warehouse",
            sequence=2,
        )

    def test_staff_session_can_switch_to_separate_client_portal_account(self):
        self.user.email = self.client_record.email
        self.user.save(update_fields=["email"])
        staff_user = get_user_model().objects.create_user(
            username="pilot-contact-staff",
            email=self.client_record.email,
            password="staff-password",
            is_staff=True,
        )
        self.client.force_login(staff_user)

        login_page = self.client.get(reverse("webroaster:client_portal_login"))
        self.assertEqual(login_page.status_code, 200)

        login_response = self.client.post(
            reverse("webroaster:client_portal_login"),
            {"username": self.client_record.email, "password": "customer-password"},
        )
        self.assertRedirects(login_response, reverse("webroaster:client_service_report"))
        portal_response = self.client.get(reverse("webroaster:client_service_report"))

        self.assertEqual(portal_response.status_code, 200)
        self.assertEqual(portal_response.wsgi_request.user.pk, self.user.pk)
        self.assertFalse(portal_response.wsgi_request.user.is_staff)

    def test_staff_account_cannot_authenticate_or_access_client_portal(self):
        staff_user = get_user_model().objects.create_user(
            username="staff-with-client-grant",
            email="staff-with-client-grant@example.com",
            password="staff-password",
            is_staff=True,
        )
        ClientUserAccess.objects.create(
            user=staff_user,
            client=self.client_record,
            can_view_service_reports=True,
            can_view_invoices=True,
        )

        login_response = self.client.post(
            reverse("webroaster:client_portal_login"),
            {"username": staff_user.username, "password": "staff-password"},
        )
        self.assertEqual(login_response.status_code, 200)
        self.assertFalse(login_response.context["form"].is_valid())

        self.client.force_login(staff_user)
        report_response = self.client.get(reverse("webroaster:client_service_report"))
        receipt_response = self.client.get(reverse("webroaster:client_payment_receipt", args=[1]))

        self.assertEqual(report_response.status_code, 403)
        self.assertEqual(receipt_response.status_code, 403)

    def test_customer_can_review_monthly_service_and_follow_up_report(self):
        now = timezone.now()
        missed_session = PatrolSession.objects.create(
            route=self.route,
            site=self.site,
            started_at=now - timedelta(hours=4),
            status="scheduled",
        )
        PatrolCheckpointVisit.objects.create(
            session=missed_session,
            checkpoint=self.gate_checkpoint,
            visited_at=now - timedelta(hours=3),
            verification_method="qr",
        )
        completed_session = PatrolSession.objects.create(
            route=self.route,
            site=self.site,
            started_at=now - timedelta(days=1),
            status="scheduled",
        )
        for checkpoint in (self.gate_checkpoint, self.warehouse_checkpoint):
            PatrolCheckpointVisit.objects.create(
                session=completed_session,
                checkpoint=checkpoint,
                visited_at=now - timedelta(hours=1),
                verification_method="qr",
            )
        SupervisorVisit.objects.create(
            site=self.site,
            visit_started_at=now - timedelta(days=2),
            status="missed",
            remarks="Return to confirm the warehouse access point.",
        )
        completed_visit = SupervisorVisit.objects.create(
            site=self.site,
            visit_started_at=now - timedelta(days=1),
            visit_completed_at=now - timedelta(days=1) + timedelta(minutes=30),
            status="completed",
        )
        guard = Employee.objects.create(
            organization=_fin13_fixture_org(),
            first_name="Pilot",
            last_name="Guard",
            date_of_birth=date(1990, 1, 1),
            gender="M",
            phone_number="0700000012",
            email="pilot.guard@example.com",
            address="Kampala",
            national_id="NIN-PILOT-GUARD",
            hire_date=date(2020, 1, 1),
        )
        GuardPresenceVerification.objects.create(
            supervisor_visit=completed_visit,
            guard=guard,
            site=self.site,
            status="present",
            verification_method="supervisor",
        )
        reporting_period = timezone.localdate().strftime("%Y-%m")

        login_response = self.client.post(
            reverse("webroaster:client_portal_login"),
            {"username": "pilot-customer", "password": "customer-password"},
        )
        self.assertRedirects(login_response, reverse("webroaster:client_service_report"))

        response = self.client.get(
            reverse("webroaster:client_service_report"),
            {"reporting_period": reporting_period},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Agreed patrol routes")
        self.assertContains(response, "Main gate")
        self.assertContains(response, "QR")
        self.assertContains(response, "Missed requirements and follow-up")
        self.assertContains(response, "Warehouse")
        self.assertContains(response, "Return to confirm the warehouse access point.")
        site_report = response.context["site_rows"][0]
        self.assertEqual(site_report["required_patrols"], 2)
        self.assertEqual(site_report["completed_patrols"], 1)
        self.assertEqual(site_report["missed_patrols"], 1)
        self.assertEqual(site_report["required_supervisor_visits"], 2)
        self.assertEqual(site_report["completed_supervisor_visits"], 1)
        self.assertEqual(site_report["missed_supervisor_visits"], 1)
        self.assertEqual(site_report["verified_guard_checks"], 1)
        self.assertContains(response, "Present: 1")

        csv_response = self.client.get(
            reverse("webroaster:client_service_report"),
            {"reporting_period": reporting_period, "export": "csv"},
        )

        self.assertEqual(csv_response.status_code, 200)
        self.assertIn("text/csv", csv_response["Content-Type"])
        self.assertIn(b"Return to confirm the warehouse access point.", csv_response.content)

    def test_customer_can_download_formatted_excel_and_pdf_reports(self):
        self.client.force_login(self.user)
        report_url = reverse("webroaster:client_service_report")
        query = {"reporting_period": timezone.localdate().strftime("%Y-%m")}

        excel_response = self.client.get(report_url, {**query, "export": "xlsx"})
        self.assertEqual(excel_response.status_code, 200)
        self.assertIn(
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            excel_response["Content-Type"],
        )
        self.assertIn("client-account-report-", excel_response["Content-Disposition"])
        with ZipFile(io.BytesIO(excel_response.content)) as workbook:
            workbook_xml = workbook.read("xl/workbook.xml")
        self.assertIn(b"Monthly Summary", workbook_xml)
        self.assertIn(b"Patrol Checkpoints", workbook_xml)
        self.assertIn(b"Follow-up", workbook_xml)

        pdf_response = self.client.get(report_url, {**query, "export": "pdf"})
        self.assertEqual(pdf_response.status_code, 200)
        self.assertEqual(pdf_response["Content-Type"], "application/pdf")
        self.assertTrue(pdf_response.content.startswith(b"%PDF-"))
        self.assertIn("client-account-report-", pdf_response["Content-Disposition"])

        foreign_contract = Contract.objects.create(
            client=self.client_record,
            contract_start_date=date(2026, 1, 1),
            contract_end_date=date(2027, 12, 31),
            day_shift_guards=1,
            night_shift_guards=0,
            rate_per_guard=Decimal("120000.00"),
            contract_status="active",
        )
        foreign_site = Site.objects.create(
            client=self.client_record,
            contract=foreign_contract,
            region=self.region,
            site_name="Unselected Account Site",
            site_address="Entebbe",
        )
        denied_export = self.client.get(
            report_url,
            {**query, "site": foreign_site.pk, "export": "pdf"},
        )
        self.assertEqual(denied_export.status_code, 404)

    def test_client_portal_shows_contract_invoices_balances_and_receipts(self):
        self.access.can_view_service_reports = False
        self.access.save(update_fields=["can_view_service_reports"])
        invoice = Invoice.objects.create(
            contract=self.contract,
            client=self.client_record,
            invoice_date=date(2026, 12, 1),
            due_date=date(2027, 12, 31),
            status="sent",
        )
        draft_invoice = Invoice.objects.create(
            contract=self.contract,
            client=self.client_record,
            invoice_date=date(2026, 12, 2),
            due_date=date(2027, 12, 31),
            status="draft",
        )
        draft_payment = Payment.objects.create(
            invoice=draft_invoice,
            payment_date=date(2026, 12, 3),
            amount=Decimal("10.00"),
            payment_method="bank_transfer",
        )
        payment = Payment.objects.create(
            invoice=invoice,
            payment_date=date(2026, 12, 3),
            amount=Decimal("100000.00"),
            payment_method="bank_transfer",
        )
        self.client.force_login(self.user)

        response = self.client.get(reverse("webroaster:client_service_report"))

        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context["show_service_reports"])
        self.assertTrue(response.context["show_invoices"])
        self.assertContains(response, invoice.invoice_number)
        self.assertNotContains(response, draft_invoice.invoice_number)
        self.assertEqual(response.context["invoice_rows"][0]["invoice"], invoice)
        self.assertGreater(response.context["invoice_rows"][0]["balance"], Decimal("0.00"))
        self.assertContains(response, f"RCT-{payment.pk:06d}")
        self.assertNotContains(response, f"RCT-{draft_payment.pk:06d}")
        self.assertContains(response, "Excel report")
        self.assertContains(response, "PDF report")
        self.assertNotContains(response, "Agreed patrol routes")

        excel_response = self.client.get(
            reverse("webroaster:client_service_report"),
            {"export": "xlsx"},
        )
        self.assertEqual(excel_response.status_code, 200)
        with ZipFile(io.BytesIO(excel_response.content)) as workbook:
            workbook_xml = workbook.read("xl/workbook.xml")
        self.assertIn(b"Invoices", workbook_xml)
        self.assertIn(b"Financial Summary", workbook_xml)
        self.assertNotIn(b"Monthly Summary", workbook_xml)

        receipt_response = self.client.get(
            reverse("webroaster:client_payment_receipt", args=[payment.pk])
        )

        self.assertEqual(receipt_response.status_code, 200)
        self.assertContains(receipt_response, f"RCT-{payment.pk:06d}")
        self.assertContains(receipt_response, invoice.invoice_number)
        self.assertEqual(
            self.client.get(
                reverse("webroaster:client_payment_receipt", args=[draft_payment.pk])
            ).status_code,
            404,
        )

    def test_past_monthly_target_is_reported_as_missed_without_visit_records(self):
        previous_month = timezone.localdate().replace(day=1) - timedelta(days=1)
        reporting_period = previous_month.strftime("%Y-%m")
        self.client.force_login(self.user)

        response = self.client.get(
            reverse("webroaster:client_service_report"),
            {"reporting_period": reporting_period},
        )

        self.assertEqual(response.status_code, 200)
        site_report = response.context["site_rows"][0]
        self.assertEqual(site_report["required_supervisor_visits"], 2)
        self.assertEqual(site_report["missed_supervisor_visits"], 2)
        self.assertEqual(site_report["pending_supervisor_visits"], 0)
        self.assertContains(response, "2 of 2 required visits were not completed.")

        csv_response = self.client.get(
            reverse("webroaster:client_service_report"),
            {"reporting_period": reporting_period, "export": "csv"},
        )

        self.assertIn(b"2 of 2 required visits were not completed.", csv_response.content)

    def test_customer_report_is_limited_to_active_site_access(self):
        other_client = Client.objects.create(
            client_name="Other Customer",
            contact_person="Other Contact",
            phone_number="0700000011",
            email="other@example.com",
            address="Entebbe",
        )
        other_contract = Contract.objects.create(
            client=self.client_record,
            contract_start_date=date(2026, 1, 1),
            contract_end_date=date(2027, 12, 31),
            day_shift_guards=1,
            night_shift_guards=0,
            rate_per_guard=Decimal("120000.00"),
            contract_status="active",
        )
        other_contract_site = Site.objects.create(
            client=self.client_record,
            contract=other_contract,
            region=self.region,
            site_name="Pilot Customer Other Contract Site",
            site_address="Jinja Road",
        )
        other_contract_invoice = Invoice.objects.create(
            contract=other_contract,
            client=self.client_record,
            invoice_date=date(2026, 12, 1),
            due_date=date(2027, 12, 31),
            status="sent",
        )
        other_contract_payment = Payment.objects.create(
            invoice=other_contract_invoice,
            payment_date=date(2026, 12, 3),
            amount=Decimal("10000.00"),
            payment_method="bank_transfer",
        )
        other_site = Site.objects.create(
            client=other_client,
            region=self.region,
            site_name="Other Customer Site",
            site_address="Entebbe",
        )
        self.client.force_login(self.user)

        response = self.client.get(reverse("webroaster:client_service_report"))
        restricted_response = self.client.get(
            reverse("webroaster:client_service_report"),
            {"site": other_site.pk},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Pilot Customer HQ")
        self.assertNotContains(response, "Pilot Customer Other Contract Site")
        self.assertNotContains(response, other_contract_invoice.invoice_number)
        self.assertNotContains(response, "Other Customer Site")
        self.assertEqual(restricted_response.status_code, 404)
        self.assertEqual(
            self.client.get(
                reverse("webroaster:client_payment_receipt", args=[other_contract_payment.pk])
            ).status_code,
            404,
        )

    def test_client_wide_access_includes_all_client_contracts(self):
        second_contract = Contract.objects.create(
            client=self.client_record,
            contract_start_date=date(2026, 1, 1),
            contract_end_date=date(2027, 12, 31),
            day_shift_guards=1,
            night_shift_guards=0,
            rate_per_guard=Decimal("120000.00"),
            contract_status="active",
        )
        second_site = Site.objects.create(
            client=self.client_record,
            contract=second_contract,
            region=self.region,
            site_name="Pilot Customer Secondary Site",
            site_address="Entebbe",
        )
        second_invoice = Invoice.objects.create(
            contract=second_contract,
            client=self.client_record,
            invoice_date=date(2026, 12, 1),
            due_date=date(2027, 12, 31),
            status="sent",
        )
        second_payment = Payment.objects.create(
            invoice=second_invoice,
            payment_date=date(2026, 12, 3),
            amount=Decimal("10000.00"),
            payment_method="bank_transfer",
        )
        other_client = Client.objects.create(
            client_name="Different Client",
            contact_person="Different Contact",
            phone_number="0700000099",
            email="different@example.com",
            address="Entebbe",
        )
        other_contract = Contract.objects.create(
            client=other_client,
            contract_start_date=date(2026, 1, 1),
            contract_end_date=date(2027, 12, 31),
            day_shift_guards=1,
            night_shift_guards=0,
            rate_per_guard=Decimal("120000.00"),
            contract_status="active",
        )
        other_invoice = Invoice.objects.create(
            contract=other_contract,
            client=other_client,
            invoice_date=date(2026, 12, 1),
            due_date=date(2027, 12, 31),
            status="sent",
        )
        self.access.contract = None
        self.access.can_view_all_contracts = True
        self.access.save(update_fields=["contract", "can_view_all_contracts"])
        self.client.force_login(self.user)

        response = self.client.get(reverse("webroaster:client_service_report"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.site.site_name)
        self.assertContains(response, second_site.site_name)
        self.assertContains(response, second_invoice.invoice_number)
        self.assertNotContains(response, other_invoice.invoice_number)

        receipt_response = self.client.get(
            reverse("webroaster:client_payment_receipt", args=[second_payment.pk])
        )
        self.assertEqual(receipt_response.status_code, 200)

    @override_settings(
        EMAIL_HOST="smtp.example.com",
        EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
        DEFAULT_FROM_EMAIL="accounts@example.com",
    )
    def test_admin_can_invite_client_contact_without_an_employee_record(self):
        from django.contrib import admin as django_admin
        from .admin import ClientAdmin

        admin_user = get_user_model().objects.create_superuser(
            username="client-portal-admin",
            email="client-portal-admin@example.com",
            password="admin-password",
        )
        request = RequestFactory().post("/admin/webroaster/client/")
        request.user = admin_user
        request.session = {}
        request._messages = FallbackStorage(request)

        ClientAdmin(Client, django_admin.site).invite_client_portal_contact(
            request,
            Client.objects.filter(pk=self.client_record.pk),
        )

        client_user = get_user_model().objects.get(
            email=self.client_record.email,
            client_access__client=self.client_record,
        )
        access = ClientUserAccess.objects.get(user=client_user, client=self.client_record)
        self.assertFalse(client_user.is_staff)
        self.assertFalse(Employee.objects.filter(email=self.client_record.email).exists())
        self.assertFalse(Employee.objects.filter(employee_number=client_user.username).exists())
        self.assertIsNone(access.contract_id)
        self.assertTrue(access.can_view_all_contracts)
        self.assertTrue(access.can_view_invoices)
        self.assertTrue(access.can_view_service_reports)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn(self.client_record.contact_person, mail.outbox[0].body)

        invitation_url = next(
            line for line in mail.outbox[0].body.splitlines()
            if line.startswith("http")
        )
        invitation_path = urlsplit(invitation_url).path
        password = "Client-Portal-Password-2026!"
        password_response = self.client.post(invitation_path, {
            "new_password1": password,
            "new_password2": password,
        })
        self.assertRedirects(password_response, reverse("webroaster:client_portal_login"))

        login_response = self.client.post(reverse("webroaster:client_portal_login"), {
            "username": self.client_record.email,
            "password": password,
        })
        self.assertRedirects(login_response, reverse("webroaster:client_service_report"))
        portal_response = self.client.get(reverse("webroaster:client_service_report"))
        self.assertEqual(portal_response.status_code, 200)
        self.assertContains(portal_response, self.client_record.contact_person)

        self.client.logout()
        forgot_response = self.client.post(
            reverse("webroaster:client_forgot_password"),
            {"email": self.client_record.email},
        )
        self.assertRedirects(forgot_response, reverse("webroaster:client_forgot_password"))
        self.assertEqual(len(mail.outbox), 2)

    def test_client_manager_can_set_temporary_client_credentials(self):
        admin_user = get_user_model().objects.create_user(
            username="client-manager",
            email="client-manager@example.com",
            password="admin-password",
            is_staff=True,
        )
        change_client = Permission.objects.get(
            content_type__app_label="webroaster",
            codename="change_client",
        )
        admin_user.user_permissions.add(change_client)
        staff_contact = get_user_model().objects.create_user(
            username="employee-contact",
            email=self.client_record.email,
            password="staff-password",
            is_staff=True,
        )
        self.client.force_login(admin_user)

        credentials_url = reverse(
            "admin:webroaster_client_portal_credentials",
            args=(self.client_record.pk,),
        )
        unprivileged_admin = get_user_model().objects.create_user(
            username="client-viewer",
            email="client-viewer@example.com",
            password="viewer-password",
            is_staff=True,
        )
        self.client.force_login(unprivileged_admin)
        self.assertEqual(self.client.get(credentials_url).status_code, 403)

        self.client.force_login(admin_user)
        self.assertEqual(self.client.get(credentials_url).status_code, 200)
        temporary_password = "Equity-Temporary-Access-2026!"
        response = self.client.post(credentials_url, {
            "temporary_password": temporary_password,
            "confirm_temporary_password": temporary_password,
        })

        self.assertRedirects(
            response,
            reverse("admin:webroaster_client_change", args=(self.client_record.pk,)),
        )
        client_user = get_user_model().objects.get(
            email=self.client_record.email,
            client_access__client=self.client_record,
        )
        self.assertNotEqual(client_user.pk, staff_contact.pk)
        self.assertFalse(client_user.is_staff)
        self.assertTrue(client_user.check_password(temporary_password))
        self.assertFalse(staff_contact.client_access.exists())
        self.assertTrue(client_user.password_profile.force_password_change)

        self.client.logout()
        login_response = self.client.post(
            reverse("webroaster:client_portal_login"),
            {"username": self.client_record.email, "password": temporary_password},
        )
        self.assertRedirects(
            login_response,
            reverse("webroaster:client_service_report"),
            fetch_redirect_response=False,
        )
        expired_response = self.client.get(reverse("webroaster:client_service_report"))
        self.assertRedirects(
            expired_response,
            reverse("webroaster:password_expired"),
            fetch_redirect_response=False,
        )
        updated_password = "Equity-Client-Password-Changed-2026!"
        change_response = self.client.post(
            reverse("webroaster:password_expired"),
            {
                "current_password": temporary_password,
                "new_password": updated_password,
                "confirm_password": updated_password,
            },
        )
        self.assertRedirects(change_response, reverse("webroaster:client_service_report"))
        portal_response = self.client.get(reverse("webroaster:client_service_report"))
        self.assertEqual(portal_response.status_code, 200)
        client_user.refresh_from_db()
        self.assertTrue(client_user.check_password(updated_password))
        self.assertFalse(client_user.password_profile.force_password_change)

    def test_client_access_rejects_contract_from_another_client(self):
        other_client = Client.objects.create(
            client_name="Contract Owner",
            contact_person="Contract Contact",
            phone_number="0700000013",
            email="contract-owner@example.com",
            address="Entebbe",
        )
        other_contract = Contract.objects.create(
            client=other_client,
            contract_start_date=date(2026, 1, 1),
            contract_end_date=date(2027, 12, 31),
            day_shift_guards=1,
            night_shift_guards=0,
            rate_per_guard=Decimal("120000.00"),
            contract_status="active",
        )
        access = ClientUserAccess(
            user=get_user_model().objects.create_user(username="mismatched-contract-user"),
            client=self.client_record,
            contract=other_contract,
            can_view_service_reports=True,
        )

        with self.assertRaisesMessage(ValidationError, "belonging to the selected client"):
            access.full_clean()

    def test_client_report_requires_login_and_explicit_report_permission(self):
        anonymous_response = self.client.get(reverse("webroaster:client_service_report"))
        self.assertEqual(anonymous_response.status_code, 302)
        self.assertIn(reverse("webroaster:client_portal_login"), anonymous_response.url)

        unauthorized_user = get_user_model().objects.create_user(
            username="unapproved-customer",
            password="customer-password",
        )
        ClientUserAccess.objects.create(user=unauthorized_user, client=self.client_record)
        self.client.force_login(unauthorized_user)

        response = self.client.get(reverse("webroaster:client_service_report"))

        self.assertEqual(response.status_code, 403)

    def test_completed_supervisor_visit_requires_a_completion_time(self):
        with self.assertRaisesMessage(ValidationError, "Record the time the supervisor visit was completed."):
            SupervisorVisit.objects.create(site=self.site, status="completed")


class SiteContractDashboardTests(TestCase):
    def setUp(self):
        login_test_staff(self.client, "site-contract-dashboard")
        self.client_record = Client.objects.create(
            client_name="Dashboard Client",
            contact_person="Site Contact",
            phone_number="0700000000",
            email="site.contact@example.com",
            address="Kampala",
        )
        self.region = Region.objects.create(region_name="Dashboard Region")
        self.today = timezone.localdate()

    def make_contract(self, end_date, status="active", start_date=None):
        return Contract.objects.create(
            client=self.client_record,
            contract_start_date=start_date or self.today - timedelta(days=30),
            contract_end_date=end_date,
            contract_status=status,
        )

    def test_dashboard_separates_active_expiring_and_closed_contracts_and_sites(self):
        expiring = self.make_contract(self.today + timedelta(days=30))
        self.make_contract(self.today + timedelta(days=60))
        self.make_contract(self.today + timedelta(days=100), status="terminated")
        self.make_contract(self.today - timedelta(days=1))
        date_controls_status = self.make_contract(self.today + timedelta(days=60), status="expired")
        Site.objects.create(
            client=self.client_record,
            contract=expiring,
            region=self.region,
            site_name="Closed Site",
            site_address="Kampala",
            status="closed",
            status_reason="Client ended the service.",
        )
        Site.objects.create(
            client=self.client_record,
            contract=expiring,
            region=self.region,
            site_name="Terminated Site",
            site_address="Kampala",
            status="terminated",
            status_reason="Contract was terminated.",
        )

        response = self.client.get(reverse("webroaster:site_contract_dashboard"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["active_contract_count"], 3)
        self.assertEqual(response.context["expiring_contract_count"], 1)
        self.assertEqual(response.context["closed_contract_count"], 2)
        self.assertEqual(response.context["closed_site_count"], 2)
        self.assertEqual(date_controls_status.contract_display_status, "Active")
        self.assertEqual(response.context["closed_contracts"].filter(contract_end_date=self.today - timedelta(days=1)).get().contract_display_status, "Expired")
        self.assertContains(response, "Client ended the service.")
        self.assertContains(response, "Contract was terminated.")
        self.assertContains(response, 'class="status-badge expiring"')
        self.assertContains(response, 'class="status-badge active"')
        self.assertContains(response, 'class="status-badge closed"')

    def test_sites_module_shows_lifecycle_fields(self):
        config = get_config("sites")

        self.assertIn("status", config["fields"])
        self.assertIn("status_reason", config["fields"])

    def test_site_form_requires_reason_when_closing_or_terminating(self):
        form = SiteForm(data={
            "required_supervisor_visits_per_month": 1,
            "region": self.region.pk,
            "client": self.client_record.pk,
            "site_name": "Needs Closure Reason",
            "site_address": "Kampala",
            "status": "terminated",
            "status_reason": "",
            "day_shift_guards": 0,
            "night_shift_guards": 0,
        })

        self.assertFalse(form.is_valid())
        self.assertIn("status_reason", form.errors)

    @override_settings(
        EMAIL_HOST="smtp.example.test",
        EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    )
    def test_contract_report_and_dashboard_show_expiry_and_notify_once(self):
        expiring_contract = self.make_contract(self.today + timedelta(days=30))
        expired_contract = self.make_contract(self.today - timedelta(days=1))
        self.make_contract(self.today + timedelta(days=31))
        self.make_contract(self.today + timedelta(days=10), status="terminated")

        report = self.client.get(reverse("webroaster:contract_management_report"))

        self.assertEqual(report.status_code, 200)
        self.assertEqual(report.context["expiry_summary"]["expired"], 1)
        self.assertEqual(report.context["expiry_summary"]["expiring"], 1)
        self.assertContains(report, "Expired")
        self.assertContains(report, "Expiring in 30 days")
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [self.client_record.email])
        self.assertIn("30 days remaining", mail.outbox[0].body)

        expired_report = self.client.get(
            reverse("webroaster:contract_management_report"),
            {"status": "expired"},
        )
        self.assertEqual(
            [row["contract"] for row in expired_report.context["rows"]],
            [expired_contract],
        )
        expiring_report = self.client.get(
            reverse("webroaster:contract_management_report"),
            {"status": "expiring"},
        )
        self.assertEqual(
            [row["contract"] for row in expiring_report.context["rows"]],
            [expiring_contract],
        )

        dashboard = self.client.get(reverse("webroaster:home"))
        self.assertEqual(dashboard.status_code, 200)
        self.assertContains(dashboard, "Expiry Alerts")
        self.assertContains(dashboard, expiring_contract.contract_number)
        self.assertEqual(dashboard.context["expiring_contract_count"], 1)
        self.assertEqual(dashboard.context["expired_contract_count"], 1)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(
            Notification.objects.filter(
                category=f"client_contract_expiry_{expiring_contract.contract_end_date:%Y%m%d}",
                object_id=expiring_contract.pk,
            ).count(),
            1,
        )


class EmployeePhotoUploadTests(TestCase):
    def test_employee_form_saves_passport_photo(self):
        upload = SimpleUploadedFile(
            "passport.jpg",
            b"fake image bytes",
            content_type="image/jpeg",
        )
        data = {
            "organization": _fin13_fixture_org().pk,
            "first_name": "Photo",
            "last_name": "Upload",
            "date_of_birth": "1990-01-01",
            "gender": "M",
            "phone_number": "0777123456",
            "email": "photo.upload@example.com",
            "address": "Kampala",
            "national_id": "NIN-PHOTO-UPLOAD",
            "nssf_number": "",
            "role": "manager",
            "position": "operations_officer",
            "department": "operations",
            "qualification": "",
            "hire_date": "2026-10-10",
            "status": "active",
            "is_reliever": "",
            "payout_method": "mobile_money",
            "bank_name": "",
            "bank_account_name": "",
            "bank_account_number": "",
            "mobile_money_provider": "",
            "mobile_money_number": "",
            "deployment_area": "",
        }

        with TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            form = EmployeeForm(data=data, files={"passport_photo": upload})

            self.assertTrue(form.is_valid(), form.errors)
            employee = form.save()

            self.assertTrue(employee.passport_photo.name.startswith("employee_photos/"))
            self.assertTrue(employee.passport_photo.storage.exists(employee.passport_photo.name))

    def test_employee_profile_displays_passport_photo(self):
        upload = SimpleUploadedFile(
            "passport.jpg",
            b"fake image bytes",
            content_type="image/jpeg",
        )
        employee = Employee.objects.create(
            organization=_fin13_fixture_org(),
            first_name="Profile",
            last_name="Photo",
            date_of_birth=date(1990, 1, 1),
            gender="M",
            phone_number="0777654321",
            email="profile.photo@example.com",
            address="Kampala",
            national_id="NIN-PROFILE-PHOTO",
            role="manager",
            position="operations_officer",
            department="operations",
            hire_date=date(2026, 10, 10),
            status="active",
        )

        with TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            employee.passport_photo.save("passport.jpg", upload)
            login_test_staff(self.client, "profile-photo-staff")
            response = self.client.get(f"/employees/{employee.pk}/profile/")

            self.assertEqual(response.status_code, 200)
            self.assertContains(response, 'class="employee-photo"')
            self.assertContains(response, "data:image/jpeg;base64,")


class WorkflowNotificationAuthorizationTests(TestCase):
    def create_employee(self, first_name, email, role="guard", department="operations"):
        return Employee.objects.create(
            organization=_fin13_fixture_org(),
            first_name=first_name,
            last_name="Approver",
            date_of_birth=date(1990, 1, 1),
            gender="M",
            phone_number=f"0700{Employee.objects.count():06d}",
            email=email,
            address="Kampala",
            national_id=f"NIN-{first_name}-{Employee.objects.count()}",
            hire_date=date(2022, 1, 1),
            role=role,
            department=department,
            status="active",
        )

    def create_staff_user(self, username, email, group_name):
        user = get_user_model().objects.create_user(username=username, email=email, password="test-pass", is_staff=True)
        group, _created = Group.objects.get_or_create(name=group_name)
        user.groups.add(group)
        return user

    def test_leave_notification_action_requires_assigned_authorized_employee(self):
        requester = self.create_employee("Requester", "requester@example.com")
        assigned_supervisor = self.create_employee("Assigned", "assigned@example.com", role="supervisor")
        other_supervisor = self.create_employee("Other", "other@example.com", role="supervisor")
        leave = Leave.objects.create(
            employee=requester,
            leave_type="annual",
            start_date=date(2026, 10, 1),
            end_date=date(2026, 10, 3),
            reason="Annual leave",
            supervisor=assigned_supervisor,
            application_status="submitted",
        )
        leave.notify_submission()
        notification = LeaveNotification.objects.get(recipient=assigned_supervisor, notification_type="verification_requested")

        self.client.force_login(self.create_staff_user("other", other_supervisor.email, "Supervisor"))
        response = self.client.post(reverse("webroaster:leave_notification_action", args=[notification.pk, "verify"]))
        leave.refresh_from_db()
        notification.refresh_from_db()

        self.assertRedirects(response, reverse("webroaster:leave_notifications"))
        self.assertEqual(leave.operations_verification_status, "pending")
        self.assertEqual(notification.status, "pending")

        self.client.force_login(self.create_staff_user("assigned", assigned_supervisor.email, "Supervisor"))
        response = self.client.post(reverse("webroaster:leave_notification_action", args=[notification.pk, "verify"]))
        leave.refresh_from_db()
        notification.refresh_from_db()

        self.assertRedirects(response, reverse("webroaster:leave_notifications"))
        self.assertEqual(leave.operations_verification_status, "verified")
        self.assertEqual(leave.verified_by, assigned_supervisor)
        self.assertEqual(notification.status, "actioned")

    def test_advance_notification_action_requires_assigned_authorized_employee(self):
        requester = self.create_employee("AdvanceRequester", "advance-requester@example.com")
        assigned_supervisor = self.create_employee("AdvanceAssigned", "advance-assigned@example.com", role="manager")
        other_supervisor = self.create_employee("AdvanceOther", "advance-other@example.com", role="hr_officer", department="hr")
        advance = Advance.objects.create(employee=requester, amount_requested=Decimal("100000.00"))
        notification = advance.notify(
            assigned_supervisor,
            "Advance Workflow",
            "verification_requested",
            "Verify this salary advance.",
        )

        self.client.force_login(self.create_staff_user("advance-other", other_supervisor.email, "Human Resources"))
        response = self.client.post(reverse("webroaster:advance_notification_action", args=[notification.pk, "verify"]))
        advance.refresh_from_db()
        notification.refresh_from_db()

        self.assertEqual(response.status_code, 404)
        self.assertEqual(advance.verification_status, "pending")
        self.assertEqual(notification.status, "pending")

        self.client.force_login(self.create_staff_user("advance-assigned", assigned_supervisor.email, "Operations Manager"))
        response = self.client.post(reverse("webroaster:advance_notification_action", args=[notification.pk, "verify"]))
        advance.refresh_from_db()
        notification.refresh_from_db()

        self.assertRedirects(response, reverse("webroaster:advance_notifications"))
        self.assertEqual(advance.verification_status, "verified")
        self.assertEqual(advance.verified_by, assigned_supervisor)
        self.assertEqual(notification.status, "actioned")


class GuardRotationTests(SimpleTestCase):
    def test_schedules_required_guards_and_leaves_relief_guard_off(self):
        guards = list(range(1, 8))

        scheduled = rotating_scheduled_guards(
            guards,
            required_count=6,
            work_date=date(2026, 7, 20),
            cycle_start=date(2026, 7, 20),
        )

        self.assertEqual(scheduled, [1, 2, 3, 4, 5, 6])

    def test_rotates_off_guard_each_day(self):
        guards = list(range(1, 8))

        scheduled = rotating_scheduled_guards(
            guards,
            required_count=6,
            work_date=date(2026, 7, 21),
            cycle_start=date(2026, 7, 20),
        )

        self.assertEqual(scheduled, [2, 3, 4, 5, 6, 7])

class DutyRosterMatrixTests(TestCase):
    def test_monthly_period_uses_calendar_months(self):
        period_start, period_end = default_monthly_roster_period(date(2024, 2, 20))

        self.assertEqual((period_start, period_end), (date(2024, 2, 1), date(2024, 2, 29)))
        self.assertEqual(
            next_roster_period(period_start, period_end),
            (date(2024, 3, 1), date(2024, 3, 31)),
        )

    def test_parses_sample_period_with_extra_range(self):
        rows = [["Scheduled Period: 2023-02-26 to 2023-03-25", "2023.03.26 to", "2023.04.25"]]

        period_start, period_end = parse_scheduled_period(rows)

        self.assertEqual(period_start, date(2023, 2, 26))
        self.assertEqual(period_end, date(2023, 3, 25))

    def test_monthly_matrix_schedules_guard_rest_days(self):
        region = Region.objects.get(region_name="Central Three")
        site = Site.objects.create(
            region=region,
            site_name="BRAC Kasambya",
            site_address="Kasambya",
            day_shift_guards=3,
            night_shift_guards=3,
        )
        for index in range(7):
            guard = Employee.objects.create(
                organization=_fin13_fixture_org(),
                first_name=f"Guard{index}",
                last_name="Test",
                date_of_birth=date(1990, 1, 1),
                gender="M",
                phone_number=f"07000000{index}",
                email=f"guard{index}@example.com",
                address="Kampala",
                national_id=f"NIN{index}",
                hire_date=date(2022, 1, 1),
                role="guard",
                status="active",
            )
            DeploymentArea.objects.create(employee=guard, region=region, start_date=date(2023, 2, 1), status="active")
            site.guards.add(guard)

        dates, rows = build_monthly_roster_matrix(site, date(2023, 2, 26), date(2023, 2, 27))

        self.assertEqual(len(dates), 2)
        for work_date in dates:
            markers = [row["markers"][work_date] for row in rows]
            self.assertEqual(markers.count("D"), 3)
        self.assertEqual(markers.count("N"), 3)
        self.assertEqual(markers.count("O"), 1)

    def test_shared_reliever_covers_sites_for_up_to_six_days_per_week(self):
        region = Region.objects.get(region_name="Central Three")
        reliever = Employee.objects.create(
            organization=_fin13_fixture_org(),
            first_name="Shared",
            last_name="Reliever",
            date_of_birth=date(1990, 1, 1),
            gender="M",
            phone_number="0700000199",
            email="shared-reliever@example.com",
            address="Kampala",
            national_id="NIN-SHARED-RELIEVER",
            hire_date=date(2022, 1, 1),
            role="guard",
            status="active",
            is_reliever=True,
        )
        DeploymentArea.objects.create(
            employee=reliever,
            region=region,
            start_date=date(2026, 1, 1),
            status="active",
        )
        sites = []
        for index in range(7):
            site = Site.objects.create(
                region=region,
                site_name=f"Weekly Relief Site {index}",
                site_address="Kampala",
                day_shift_guards=1,
                night_shift_guards=0,
            )
            guard = Employee.objects.create(
                organization=_fin13_fixture_org(),
                first_name=f"Weekly{index}",
                last_name="Guard",
                date_of_birth=date(1990, 1, 1),
                gender="M",
                phone_number=f"07000002{index:02d}",
                email=f"weekly{index}@example.com",
                address="Kampala",
                national_id=f"NIN-WEEKLY-{index}",
                hire_date=date(2022, 1, 1),
                role="guard",
                status="active",
            )
            site.guards.add(guard)
            sites.append(site)

        period_start = date(2026, 3, 2)
        period_end = date(2026, 3, 8)
        reliever_days = set()
        reliever_sites = set()
        shortage_days = set()
        for site in sites:
            dates, rows = build_monthly_roster_matrix(site, period_start, period_end)
            guard_row = next(row for row in rows if row["employee"] and row["employee"].pk != reliever.pk)
            self.assertEqual(sum(guard_row["markers"][work_date] == "D" for work_date in dates), 6)
            self.assertEqual(sum(guard_row["markers"][work_date] == "O" for work_date in dates), 1)

            reliever_row = next((row for row in rows if row["employee"] and row["employee"].pk == reliever.pk), None)
            if reliever_row:
                reliever_sites.add(site.pk)
                reliever_days.update(
                    work_date for work_date in dates if reliever_row["markers"][work_date] == "D"
                )
            shortage_row = next((row for row in rows if row["name"] == "Shortage Guard"), None)
            if shortage_row:
                shortage_days.update(
                    work_date for work_date in dates if shortage_row["markers"][work_date] == "D"
                )

        self.assertEqual(len(reliever_days), 6)
        self.assertEqual(len(reliever_sites), 6)
        self.assertEqual(len(shortage_days), 1)


class DeploymentAutomationTests(TestCase):
    def create_guard(self, name, region):
        guard = Employee.objects.create(
            organization=_fin13_fixture_org(),
            first_name=name,
            last_name="Guard",
            date_of_birth=date(1990, 1, 1),
            gender="M",
            phone_number=f"070{name[:3]}{Employee.objects.count():05d}",
            email=f"{name.lower()}@example.com",
            address="Kampala",
            national_id=f"NIN-AUTO-{name}-{Employee.objects.count()}",
            hire_date=date(2022, 1, 1),
            role="guard",
            status="active",
        )
        DeploymentArea.objects.create(employee=guard, region=region, start_date=date(2026, 1, 1), status="active")
        return guard

    def test_roster_assignment_rejects_duplicate_guard_same_site_shift_type_and_date(self):
        work_date = date(2026, 3, 1)
        region = Region.objects.create(region_name="Duplicate Roster Region")
        site = Site.objects.create(
            region=region,
            site_name="Duplicate Roster Site",
            site_address="Kampala",
            day_shift_guards=1,
        )
        guard = self.create_guard("DuplicateRoster", region)
        roster = Roster.objects.create(
            period_start=work_date,
            period_end=work_date,
            deployment_area=region,
        )
        first_day_shift = Shift.objects.create(start_time=time(7, 0), end_time=time(18, 0), hours_per_shift=0)
        alternate_day_shift = Shift.objects.create(start_time=time(8, 0), end_time=time(17, 0), hours_per_shift=0)
        RosterAssignment.objects.create(
            roster=roster,
            guard=guard,
            site=site,
            shift=first_day_shift,
            date=work_date,
        )

        with self.assertRaisesMessage(ValidationError, "already assigned to this site"):
            RosterAssignment.objects.create(
                roster=roster,
                guard=guard,
                site=site,
                shift=alternate_day_shift,
                date=work_date,
            )

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                RosterAssignment.objects.bulk_create([
                    RosterAssignment(
                        roster=roster,
                        guard=guard,
                        site=site,
                        shift=alternate_day_shift,
                        shift_type="day",
                        date=work_date,
                    )
                ])

    def test_area_export_and_upload_round_trip_uses_site_code_blocks(self):
        region = Region.objects.get(region_name="Central Three")
        sites = []
        for index in range(2):
            site = Site.objects.create(
                region=region,
                site_name=f"Area Workbook Site {index}",
                site_address="Kampala",
                day_shift_guards=1,
                night_shift_guards=0,
            )
            Site.objects.filter(pk=site.pk).update(site_code=f"AREA-SITE-{index:03d}")
            site.refresh_from_db()
            site.guards.add(self.create_guard(f"AreaWorkbook{index}", region))
            sites.append(site)

        login_test_staff(self.client, "area-roster-round-trip")
        exported = self.client.post(
            reverse("webroaster:duty_roster_export"),
            {
                "deployment_area": region.pk,
                "site": "",
                "period_start": "2026-03-02",
                "period_end": "2026-03-08",
            },
        )

        self.assertEqual(exported.status_code, 200)
        self.assertEqual(
            exported["Content-Type"],
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        rows = read_xlsx_rows(exported.content)
        title_indices = [
            index
            for index, row in enumerate(rows)
            if row and "Site Roster for" in row[0]
        ]
        self.assertEqual(len(title_indices), 2)
        self.assertIn("AREA-SITE-000", rows[title_indices[0]][0])
        self.assertIn("AREA-SITE-001", rows[title_indices[1]][0])
        self.assertEqual(rows[title_indices[1] - 5 : title_indices[1]], [[], [], [], [], []])

        uploaded = self.client.post(
            reverse("webroaster:duty_roster_upload"),
            {
                "deployment_area": region.pk,
                "site": "",
                "roster_file": SimpleUploadedFile(
                    "area-roster.xlsx",
                    exported.content,
                    content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                ),
            },
        )

        self.assertRedirects(uploaded, reverse("webroaster:list", kwargs={"model_name": "deployments"}))
        self.assertEqual(
            Deployment.objects.filter(site__in=sites, status="active").count(),
            14,
        )
        self.assertEqual(RosterAssignment.objects.filter(site__in=sites).count(), 12)

    def test_uploaded_matrix_roster_creates_active_shift_coverage(self):
        region = Region.objects.get(region_name="Central Three")
        site = Site.objects.create(
            region=region,
            site_name="Uploaded Roster Coverage Site",
            site_address="Kampala",
            day_shift_guards=1,
            night_shift_guards=1,
        )
        day_guard = self.create_guard("UploadedDay", region)
        night_guard = self.create_guard("UploadedNight", region)
        rows = [
            ["Scheduled Period: 2026-03-01 to 2026-03-01"],
            ["Pers No", "Grade", "Name", "Contact", "Worked days", "Su/01"],
            [day_guard.employee_number, "", "UploadedDay Guard", "", "1", "D"],
            [night_guard.employee_number, "", "UploadedNight Guard", "", "1", "N"],
        ]

        saved_count = import_matrix_roster(rows, site)

        self.assertEqual(saved_count, 2)
        deployments = list(Deployment.objects.filter(site=site, status="active").order_by("shift_coverage"))
        self.assertEqual(len(deployments), 2)
        day_deployment = next(deployment for deployment in deployments if deployment.shift_coverage == "day")
        night_deployment = next(deployment for deployment in deployments if deployment.shift_coverage == "night")
        self.assertEqual(list(day_deployment.day_guards.all()), [day_guard])
        self.assertEqual(list(night_deployment.night_guards.all()), [night_guard])
        self.assertEqual(RosterAssignment.objects.filter(site=site, date=date(2026, 3, 1)).count(), 2)
        self.assertEqual(
            Attendance.objects.filter(site=site, date=date(2026, 3, 1), attendance_source="deployment_roster").count(),
            2,
        )

        import_matrix_roster(rows, site)

        self.assertEqual(Deployment.objects.filter(site=site, status="active").count(), 2)
        self.assertEqual(RosterAssignment.objects.filter(site=site, date=date(2026, 3, 1)).count(), 2)
        self.assertEqual(
            Attendance.objects.filter(site=site, date=date(2026, 3, 1), attendance_source="deployment_roster").count(),
            2,
        )

    def test_uploaded_flat_roster_creates_active_shift_coverage(self):
        region = Region.objects.get(region_name="Central Three")
        site = Site.objects.create(
            region=region,
            site_name="Uploaded Flat Roster Site",
            site_address="Kampala",
            day_shift_guards=1,
            night_shift_guards=0,
        )
        guard = self.create_guard("UploadedFlat", region)
        roster_csv = (
            "guard_id,shift_date,shift_type,start_time,end_time\n"
            f"{guard.pk},2026-03-02,day,07:00,18:00\n"
        )

        saved_count, _line_number = import_flat_roster(roster_csv, site)

        deployment = Deployment.objects.get(site=site, status="active")
        self.assertEqual(saved_count, 1)
        self.assertEqual(deployment.shift_coverage, "day")
        self.assertEqual(list(deployment.day_guards.all()), [guard])
        self.assertEqual(RosterAssignment.objects.filter(site=site, guard=guard).count(), 1)
        self.assertEqual(
            Attendance.objects.filter(site=site, scheduled_guard=guard, attendance_source="deployment_roster").count(),
            1,
        )

    def test_flat_roster_accepts_shortage_placeholder_identity(self):
        region = Region.objects.get(region_name="Central Three")
        site = Site.objects.create(
            region=region,
            site_name="Flat Shortage Placeholder Site",
            site_address="Kampala",
            day_shift_guards=1,
            night_shift_guards=0,
        )
        roster_csv = (
            "emp_id,name,shift_date,shift_type\n"
            "zz,shortage,2026-03-02,day\n"
        )

        saved_count, _line_number = import_flat_roster(roster_csv, site)

        deployment = Deployment.objects.get(site=site, status="active")
        self.assertEqual(saved_count, 1)
        self.assertEqual(deployment.shift_coverage, "day")
        self.assertFalse(deployment.day_guards.exists())
        self.assertFalse(Attendance.objects.filter(site=site, date=date(2026, 3, 2)).exists())

    def test_roster_upload_page_accepts_shortage_placeholder(self):
        region = Region.objects.get(region_name="Central Three")
        site = Site.objects.create(
            region=region,
            site_name="Roster Upload Placeholder Site",
            site_address="Kampala",
            day_shift_guards=1,
            night_shift_guards=0,
        )
        roster_csv = (
            "Scheduled Period: 2026-03-01 to 2026-03-01\n"
            "Pers No,Grade,Name,Contact,Worked days,Su/01\n"
            "zz,,shortage,,,D\n"
        )
        login_test_staff(self.client, "roster-placeholder-upload")

        response = self.client.post(
            reverse("webroaster:duty_roster_upload"),
            {
                "site": site.pk,
                "roster_file": SimpleUploadedFile(
                    "shortage-roster.csv",
                    roster_csv.encode("utf-8"),
                    content_type="text/csv",
                ),
            },
        )

        self.assertRedirects(response, reverse("webroaster:list", kwargs={"model_name": "deployments"}))
        deployment = Deployment.objects.get(site=site, status="active")
        self.assertEqual(deployment.shift_coverage, "day")
        self.assertFalse(deployment.day_guards.exists())

    def test_shortage_placeholder_upload_can_be_replaced_with_an_existing_guard(self):
        region = Region.objects.get(region_name="Central Three")
        site = Site.objects.create(
            region=region,
            site_name="Shortage Replacement Site",
            site_address="Kampala",
            day_shift_guards=1,
            night_shift_guards=0,
        )
        replacement_guard = self.create_guard("ShortageReplacement", region)
        replacement_guard.deployment_areas.all().delete()
        site.guards.add(replacement_guard)
        rows = [
            ["Scheduled Period: 2026-03-01 to 2026-03-01"],
            ["Pers No", "Grade", "Name", "Contact", "Worked days", "Su/01"],
            ["zz", "", "Shortage", "", "", "D"],
        ]

        saved_count = import_matrix_roster(rows, site)

        deployment = Deployment.objects.get(site=site, status="active")
        self.assertEqual(saved_count, 1)
        self.assertEqual(deployment.shift_coverage, "day")
        self.assertFalse(deployment.day_guards.exists())
        self.assertFalse(RosterAssignment.objects.filter(site=site, date=date(2026, 3, 1)).exists())

        form = DeploymentForm(
            data={
                "client": "",
                "site": site.pk,
                "shift_type": "day",
                "day_guards": [replacement_guard.pk],
                "night_guards": [],
                "start_date": "2026-03-01",
                "end_date": "2026-03-01",
                "status": "active",
            },
            instance=deployment,
        )
        self.assertIn(replacement_guard, form.fields["day_guards"].queryset)
        self.assertTrue(form.is_valid(), form.errors)
        form.save()

        self.assertEqual(list(deployment.day_guards.all()), [replacement_guard])
        self.assertEqual(
            RosterAssignment.objects.filter(site=site, guard=replacement_guard, date=date(2026, 3, 1)).count(),
            1,
        )
        self.assertEqual(
            Attendance.objects.filter(
                site=site,
                scheduled_guard=replacement_guard,
                date=date(2026, 3, 1),
                attendance_source="deployment_roster",
            ).count(),
            1,
        )

    def test_deployment_form_generates_roster_assignments_and_expected_attendance(self):
        region = Region.objects.create(region_name="Automation Region")
        site = Site.objects.create(
            region=region,
            site_name="Automation Site",
            site_address="Kampala",
            day_shift_guards=1,
            night_shift_guards=1,
        )
        day_guard = self.create_guard("AutoDay", region)
        night_guard = self.create_guard("AutoNight", region)

        form = DeploymentForm(
            data={
                "site": site.pk,
                "shift_type": "day_night",
                "day_guards": [day_guard.pk],
                "night_guards": [night_guard.pk],
                "start_date": "2026-02-01",
                "end_date": "2026-02-02",
                "status": "active",
            }
        )

        self.assertTrue(form.is_valid(), form.errors)
        deployment = form.save()

        self.assertEqual(RosterAssignment.objects.filter(deployment=deployment).count(), 4)
        self.assertEqual(Attendance.objects.filter(deployment=deployment, attendance_source="deployment_roster").count(), 4)
        self.assertEqual(Attendance.objects.filter(deployment=deployment, present=False).count(), 4)

    def test_deployment_generates_scheduled_patrol_sessions_for_active_routes(self):
        region = Region.objects.create(region_name="Patrol Automation Region")
        site = Site.objects.create(
            region=region,
            site_name="Patrol Automation Site",
            site_address="Kampala",
            day_shift_guards=1,
            night_shift_guards=0,
        )
        guard = self.create_guard("PatrolDay", region)
        route = PatrolRoute.objects.create(site=site, route_name="Main route", required_frequency_minutes=60, is_active=True)
        PatrolCheckpoint.objects.create(route=route, checkpoint_name="Gate", sequence=1, is_active=True)

        form = DeploymentForm(
            data={
                "site": site.pk,
                "shift_type": "day",
                "day_guards": [guard.pk],
                "night_guards": [],
                "start_date": "2026-03-01",
                "end_date": "2026-03-01",
                "status": "active",
            }
        )

        self.assertTrue(form.is_valid(), form.errors)
        form.save()

        self.assertEqual(PatrolSession.objects.filter(route=route, site=site, status="scheduled").count(), 11)

    def test_checkpoint_visit_completes_session_when_all_checkpoints_are_visited(self):
        region = Region.objects.create(region_name="Checkpoint Region")
        site = Site.objects.create(region=region, site_name="Checkpoint Site", site_address="Kampala")
        guard = self.create_guard("VisitGuard", region)
        route = PatrolRoute.objects.create(site=site, route_name="Short route", required_frequency_minutes=30, is_active=True)
        checkpoint = PatrolCheckpoint.objects.create(route=route, checkpoint_name="Reception", sequence=1, is_active=True)
        session = PatrolSession.objects.create(route=route, site=site, started_at=timezone.now(), status="scheduled")

        PatrolCheckpointVisit.objects.create(session=session, checkpoint=checkpoint, visited_by=guard, verification_method="manual")
        session.refresh_from_db()

        self.assertEqual(session.status, "completed")
        self.assertIsNotNone(session.completed_at)

    def test_mark_missed_patrols_command_marks_overdue_incomplete_sessions(self):
        region = Region.objects.create(region_name="Missed Patrol Region")
        site = Site.objects.create(region=region, site_name="Missed Patrol Site", site_address="Kampala")
        route = PatrolRoute.objects.create(site=site, route_name="Overdue route", required_frequency_minutes=15, is_active=True)
        PatrolCheckpoint.objects.create(route=route, checkpoint_name="Warehouse", sequence=1, is_active=True)
        session = PatrolSession.objects.create(
            route=route,
            site=site,
            started_at=timezone.now() - timedelta(hours=2),
            status="scheduled",
        )

        call_command("mark_missed_patrols")
        session.refresh_from_db()

        self.assertEqual(session.status, "missed")

    def test_export_layout_matches_monthly_roster_format(self):
        region = Region.objects.get(region_name="Central Three")
        site = Site.objects.create(
            region=region,
            site_name="BRAC Kasambya",
            site_address="Kasambya",
            day_shift_guards=1,
            night_shift_guards=0,
        )
        guard = Employee.objects.create(
            organization=_fin13_fixture_org(),
            first_name="Saimon",
            last_name="Baluku",
            date_of_birth=date(1990, 1, 1),
            gender="M",
            phone_number="0700000000",
            email="saimon@example.com",
            address="Kampala",
            national_id="NIN-LAYOUT",
            hire_date=date(2022, 1, 1),
            role="guard",
            status="active",
        )
        DeploymentArea.objects.create(employee=guard, region=region, start_date=date(2023, 2, 1), status="active")
        site.guards.add(guard)
        output = io.StringIO()

        write_monthly_roster_csv(output, site, date(2023, 2, 1), date(2023, 2, 28))

        rows = list(csv.reader(io.StringIO(output.getvalue())))
        self.assertIn("Site Roster for BRAC Kasambya", rows[0][0])
        self.assertEqual(rows[1], [])
        self.assertEqual(rows[2][0], "Deployment Area: Central Three")
        self.assertEqual(rows[4][0], "Scheduled Period: 2023-02-01 to 2023-02-28")
        self.assertEqual(rows[4][2], "2023.03.01 to")
        self.assertEqual(rows[4][3], "2023.03.31")
        self.assertEqual(rows[6][:6], ["Pers No", "Grade", "Name", "Contact", "Worked days", "We/01"])
        self.assertEqual(rows[7][2], "Saimon Baluku")
        self.assertEqual(rows[7][4], "25")

    def test_export_ignores_deployment_area_guards_not_assigned_to_site(self):
        region = Region.objects.get(region_name="Central Three")
        site = Site.objects.create(
            region=region,
            site_name="BRAC Unassigned",
            site_address="Kasambya",
            day_shift_guards=1,
            night_shift_guards=0,
        )
        guard = Employee.objects.create(
            organization=_fin13_fixture_org(),
            first_name="AreaOnly",
            last_name="Guard",
            date_of_birth=date(1990, 1, 1),
            gender="M",
            phone_number="0700000099",
            email="areaonly@example.com",
            address="Kampala",
            national_id="NIN-AREA-ONLY",
            hire_date=date(2022, 1, 1),
            role="guard",
            status="active",
        )
        DeploymentArea.objects.create(employee=guard, region=region, start_date=date(2023, 2, 1), status="active")

        _dates, rows = build_monthly_roster_matrix(site, date(2023, 2, 26), date(2023, 2, 26))

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["name"], "Shortage Guard")
class AttendanceRosterTests(TestCase):
    def test_attendance_page_handles_duplicate_default_shift_times(self):
        region = Region.objects.create(region_name="Duplicate Shift Attendance Region")
        site = Site.objects.create(
            region=region,
            site_name="Duplicate Shift Attendance Site",
            site_address="Kampala",
            day_shift_guards=1,
        )
        shifts = Shift.objects.bulk_create([
            Shift(start_time=time(7, 0), end_time=time(18, 0), hours_per_shift=Decimal("1.00"), shift_type="day"),
            Shift(start_time=time(7, 0), end_time=time(18, 0), hours_per_shift=Decimal("2.00"), shift_type="day"),
        ])
        Deployment.objects.create(
            site=site,
            shift=shifts[0],
            shift_coverage="day",
            start_date=date(2026, 7, 28),
            end_date=date(2026, 7, 28),
            status="active",
        )

        login_test_staff(self.client, "duplicate-shift-attendance")
        response = self.client.get(f"/attendance/?site={site.pk}&mark_date=2026-07-28")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(get_default_shift("day").pk, shifts[0].pk)

    def test_attendance_uses_site_assigned_guards_without_deployment_area(self):
        region = Region.objects.create(region_name="Attendance Region")
        site = Site.objects.create(
            region=region,
            site_name="Attendance Site",
            site_address="Kampala",
            day_shift_guards=1,
            night_shift_guards=0,
        )
        guard = Employee.objects.create(
            organization=_fin13_fixture_org(),
            first_name="Site",
            last_name="Guard",
            date_of_birth=date(1990, 1, 1),
            gender="M",
            phone_number="0711111111",
            email="siteguard@example.com",
            address="Kampala",
            national_id="NIN-SITE-GUARD",
            hire_date=date(2022, 1, 1),
            role="guard",
            status="active",
        )
        site.guards.add(guard)
        shift = Shift.objects.create(start_time=time(7, 0), end_time=time(18, 0), hours_per_shift=0)
        Deployment.objects.create(
            site=site,
            shift=shift,
            shift_coverage="day",
            start_date=date(2026, 7, 28),
            end_date=date(2026, 7, 28),
            status="active",
        )

        login_test_staff(self.client)
        response = self.client.get(f"/attendance/?site={site.pk}&mark_date=2026-07-28")

        self.assertContains(response, "Site Guard")
        self.assertContains(response, 'class="roster-data-row"')

    def test_site_assigned_guard_can_save_attendance_without_deployment_area_warning(self):
        region = Region.objects.create(region_name="Attendance Save Region")
        site = Site.objects.create(
            region=region,
            site_name="Attendance Save Site",
            site_address="Kampala",
            day_shift_guards=1,
            night_shift_guards=0,
        )
        guard = Employee.objects.create(
            organization=_fin13_fixture_org(),
            first_name="Save",
            last_name="Guard",
            date_of_birth=date(1990, 1, 1),
            gender="M",
            phone_number="0722222222",
            email="saveguard@example.com",
            address="Kampala",
            national_id="NIN-SAVE-GUARD",
            hire_date=date(2022, 1, 1),
            role="guard",
            status="active",
        )
        site.guards.add(guard)
        shift = Shift.objects.create(start_time=time(7, 0), end_time=time(18, 0), hours_per_shift=0)
        deployment = Deployment.objects.create(
            site=site,
            shift=shift,
            shift_coverage="day",
            start_date=date(2026, 7, 28),
            end_date=date(2026, 7, 28),
            status="active",
        )

        Attendance.objects.create(
            deployment=deployment,
            site=site,
            shift=shift,
            scheduled_guard=guard,
            attended_guard=guard,
            employee=guard,
            present=True,
            date=date(2026, 7, 28),
            time_in=shift.start_time,
            time_out=shift.end_time,
        )

        self.assertEqual(Attendance.objects.count(), 1)

    def test_replacement_guard_attendance_is_saved_and_kept_selected(self):
        region = Region.objects.create(region_name="Replacement Attendance Region")
        site = Site.objects.create(
            region=region,
            site_name="Replacement Attendance Site",
            site_address="Kampala",
            day_shift_guards=1,
            night_shift_guards=0,
        )
        scheduled_guard = Employee.objects.create(
            organization=_fin13_fixture_org(),
            first_name="Scheduled",
            last_name="Guard",
            date_of_birth=date(1990, 1, 1),
            gender="M",
            phone_number="0722222231",
            email="scheduled@example.com",
            address="Kampala",
            national_id="NIN-SCHEDULED-REPLACEMENT",
            hire_date=date(2022, 1, 1),
            role="guard",
            status="active",
        )
        replacement_guard = Employee.objects.create(
            organization=_fin13_fixture_org(),
            first_name="Replacement",
            last_name="Guard",
            date_of_birth=date(1990, 1, 1),
            gender="M",
            phone_number="0722222232",
            email="replacement@example.com",
            address="Kampala",
            national_id="NIN-REPLACEMENT-GUARD",
            hire_date=date(2022, 1, 1),
            role="guard",
            status="active",
        )
        site.guards.add(scheduled_guard, replacement_guard)
        shift = Shift.objects.create(start_time=time(8, 0), end_time=time(17, 0), hours_per_shift=0)
        deployment = Deployment.objects.create(
            site=site,
            shift=shift,
            shift_coverage="day",
            start_date=date(2026, 7, 28),
            end_date=date(2026, 7, 28),
            status="active",
        )
        Attendance.objects.create(
            deployment=deployment,
            site=site,
            shift=shift,
            scheduled_guard=scheduled_guard,
            employee=scheduled_guard,
            present=False,
            date=date(2026, 7, 28),
            time_in=shift.start_time,
        )
        row_key = f"{deployment.pk}_day_{scheduled_guard.pk}"

        legacy_user = login_test_staff(self.client, "unscoped-roster-negative")
        before = list(Attendance.objects.filter(site=site).values("pk", "present", "attended_guard_id", "recorded_by_id"))
        denied = self.client.post("/attendance/", {"site": site.pk, "mark_date": "2026-07-28", "row_key": row_key, f"deployment_id_{row_key}": deployment.pk, f"scheduled_guard_id_{row_key}": scheduled_guard.pk, f"shift_type_{row_key}": "day", f"present_{row_key}": "on", f"attended_guard_{row_key}": replacement_guard.pk})
        self.assertEqual(denied.status_code, 403)
        self.assertEqual(list(Attendance.objects.filter(site=site).values("pk", "present", "attended_guard_id", "recorded_by_id")), before)
        recorder = _fin13b_record_client(self.client, site)
        response = self.client.post(
            "/attendance/",
            data={
                "site": site.pk,
                "mark_date": "2026-07-28",
                "row_key": row_key,
                f"deployment_id_{row_key}": deployment.pk,
                f"scheduled_guard_id_{row_key}": scheduled_guard.pk,
                f"shift_type_{row_key}": "day",
                f"present_{row_key}": "on",
                f"attended_guard_{row_key}": replacement_guard.pk,
                f"reason_{row_key}": "Replaced",
            },
        )

        self.assertEqual(response.status_code, 302)
        attendance = Attendance.objects.get(deployment=deployment, scheduled_guard=scheduled_guard)
        self.assertTrue(attendance.present)
        self.assertEqual(attendance.attended_guard, replacement_guard)
        self.assertEqual(attendance.employee, replacement_guard)
        self.assertEqual(attendance.recorded_by, recorder)
        self.assertEqual(attendance.verification_status, "pending")
        attendance = _fin13b_verify(attendance)
        self.assertTrue(attendance.is_payable_shift)

        response = self.client.get(f"/attendance/?site={site.pk}&mark_date=2026-07-28")

        self.assertContains(response, f'<option value="{replacement_guard.pk}" selected>')

        other_site = Site.objects.create(
            region=region,
            site_name="Another Attendance Site",
            site_address="Kampala",
            day_shift_guards=1,
            night_shift_guards=0,
        )
        other_guard = Employee.objects.create(
            organization=_fin13_fixture_org(),
            first_name="Other",
            last_name="Guard",
            date_of_birth=date(1990, 1, 1),
            gender="M",
            phone_number="0722222233",
            email="otherguard@example.com",
            address="Kampala",
            national_id="NIN-OTHER-ATTENDANCE-GUARD",
            hire_date=date(2022, 1, 1),
            role="guard",
            status="active",
        )
        other_site.guards.add(other_guard)
        Deployment.objects.create(
            site=other_site,
            shift=shift,
            shift_coverage="day",
            start_date=date(2026, 7, 28),
            end_date=date(2026, 7, 28),
            status="active",
        )

        response = self.client.get(f"/attendance/?site={other_site.pk}&mark_date=2026-07-28")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Another Attendance Site")
        self.assertContains(response, "Other Guard")

    def test_attendance_query_filters_and_exports_report_records(self):
        region = Region.objects.create(region_name="Attendance Query Region")
        site = Site.objects.create(
            region=region,
            site_name="Attendance Query Site",
            site_address="Kampala",
            day_shift_guards=1,
            night_shift_guards=0,
        )
        scheduled_guard = Employee.objects.create(
            organization=_fin13_fixture_org(),
            first_name="Query",
            last_name="Scheduled",
            date_of_birth=date(1990, 1, 1),
            gender="M",
            phone_number="0722222241",
            email="queryscheduled@example.com",
            address="Kampala",
            national_id="NIN-QUERY-SCHEDULED",
            employee_number="QRY101",
            hire_date=date(2022, 1, 1),
            role="guard",
            status="active",
        )
        replacement_guard = Employee.objects.create(
            organization=_fin13_fixture_org(),
            first_name="Query",
            last_name="Replacement",
            date_of_birth=date(1990, 1, 1),
            gender="M",
            phone_number="0722222242",
            email="queryreplacement@example.com",
            address="Kampala",
            national_id="NIN-QUERY-REPLACEMENT",
            employee_number="QRY102",
            hire_date=date(2022, 1, 1),
            role="guard",
            status="active",
        )
        site.guards.add(scheduled_guard, replacement_guard)
        shift = Shift.objects.create(start_time=time(7, 0), end_time=time(18, 0), hours_per_shift=0)
        deployment = Deployment.objects.create(
            site=site,
            shift=shift,
            shift_coverage="day",
            start_date=date(2026, 7, 28),
            end_date=date(2026, 7, 28),
            status="active",
        )
        recorder = login_test_staff(self.client, "attendance-query")
        Attendance.objects.create(
            deployment=deployment,
            site=site,
            shift=shift,
            scheduled_guard=scheduled_guard,
            attended_guard=replacement_guard,
            verified_by=scheduled_guard,
            recorded_by=recorder,
            employee=replacement_guard,
            present=True,
            date=date(2026, 7, 28),
            time_in=shift.start_time,
            time_out=shift.end_time,
        )

        query = (
            f"?run=1&employee_number={replacement_guard.employee_number}"
            "&start_date=2026-07-28&end_date=2026-07-28"
        )
        response = self.client.get(f"/attendance/query/{query}")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Attendance Query Site")
        self.assertContains(response, scheduled_guard.employee_number)
        self.assertContains(response, replacement_guard.employee_number)
        self.assertContains(response, "Recorded by")
        self.assertContains(response, "attendance-query")
        self.assertContains(response, "Date recorded")
        self.assertContains(response, "1 record")

        csv_response = self.client.get(f"/attendance/query/{query}&export=csv")

        self.assertEqual(csv_response.status_code, 200)
        self.assertIn("text/csv", csv_response["Content-Type"])
        self.assertIn(scheduled_guard.employee_number.encode(), csv_response.content)
        self.assertIn(replacement_guard.employee_number.encode(), csv_response.content)
        self.assertIn(b"attendance-query", csv_response.content)

    def test_attendance_query_rejects_reversed_period(self):
        login_test_staff(self.client, "attendance-query-invalid-period")

        response = self.client.get(
            "/attendance/query/?run=1&start_date=2026-07-29&end_date=2026-07-28"
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "The start date must be on or before the end date.")

    def test_attendance_cannot_exceed_required_guards_per_shift(self):
        region = Region.objects.create(region_name="Attendance Capacity Region")
        site = Site.objects.create(
            region=region,
            site_name="Attendance Capacity Site",
            site_address="Kampala",
            day_shift_guards=1,
            night_shift_guards=0,
        )
        shift = Shift.objects.create(start_time=time(7, 0), end_time=time(18, 0), hours_per_shift=0)
        guards = []
        for index in range(2):
            guard = Employee.objects.create(
                organization=_fin13_fixture_org(),
                first_name=f"Capacity{index}",
                last_name="Guard",
                date_of_birth=date(1990, 1, 1),
                gender="M",
                phone_number=f"073333333{index}",
                email=f"capacity{index}@example.com",
                address="Kampala",
                national_id=f"NIN-CAPACITY-{index}",
                hire_date=date(2022, 1, 1),
                role="guard",
                status="active",
            )
            site.guards.add(guard)
            guards.append(guard)
        deployment = Deployment.objects.create(
            site=site,
            shift=shift,
            shift_coverage="day",
            start_date=date(2026, 7, 28),
            end_date=date(2026, 7, 28),
            status="active",
        )
        Attendance.objects.create(
            deployment=deployment,
            site=site,
            shift=shift,
            scheduled_guard=guards[0],
            attended_guard=guards[0],
            employee=guards[0],
            present=True,
            date=date(2026, 7, 28),
            time_in=shift.start_time,
            time_out=shift.end_time,
        )

        with self.assertRaisesMessage(ValidationError, "cannot mark more than 1 present guard"):
            Attendance.objects.create(
                deployment=deployment,
                site=site,
                shift=shift,
                scheduled_guard=guards[1],
                attended_guard=guards[1],
                employee=guards[1],
                present=True,
                date=date(2026, 7, 28),
                time_in=shift.start_time,
                time_out=shift.end_time,
            )

        self.assertEqual(Attendance.objects.filter(site=site, date=date(2026, 7, 28), present=True).count(), 1)

    def test_roster_post_does_not_save_more_present_guards_than_required(self):
        region = Region.objects.create(region_name="Attendance Roster Capacity Region")
        site = Site.objects.create(
            region=region,
            site_name="Attendance Roster Capacity Site",
            site_address="Kampala",
            day_shift_guards=1,
            night_shift_guards=0,
        )
        shift = Shift.objects.create(start_time=time(7, 0), end_time=time(18, 0), hours_per_shift=0)
        guards = []
        for index in range(2):
            guard = Employee.objects.create(
                organization=_fin13_fixture_org(),
                first_name=f"RosterCapacity{index}",
                last_name="Guard",
                date_of_birth=date(1990, 1, 1),
                gender="M",
                phone_number=f"074444444{index}",
                email=f"rostercapacity{index}@example.com",
                address="Kampala",
                national_id=f"NIN-ROSTER-CAPACITY-{index}",
                hire_date=date(2022, 1, 1),
                role="guard",
                status="active",
            )
            site.guards.add(guard)
            guards.append(guard)
        deployment = Deployment.objects.create(
            site=site,
            shift=shift,
            shift_coverage="day",
            start_date=date(2026, 7, 28),
            end_date=date(2026, 7, 28),
            status="active",
        )
        row_keys = [f"{deployment.pk}_day_{guard.pk}" for guard in guards]

        _fin13b_record_client(self.client, site)
        response = self.client.post(
            "/attendance/",
            data={
                "site": site.pk,
                "mark_date": "2026-07-28",
                "row_key": row_keys,
                f"deployment_id_{row_keys[0]}": deployment.pk,
                f"scheduled_guard_id_{row_keys[0]}": guards[0].pk,
                f"shift_type_{row_keys[0]}": "day",
                f"present_{row_keys[0]}": "on",
                f"attended_guard_{row_keys[0]}": guards[0].pk,
                f"reason_{row_keys[0]}": "",
                f"deployment_id_{row_keys[1]}": deployment.pk,
                f"scheduled_guard_id_{row_keys[1]}": guards[1].pk,
                f"shift_type_{row_keys[1]}": "day",
                f"present_{row_keys[1]}": "on",
                f"attended_guard_{row_keys[1]}": guards[1].pk,
                f"reason_{row_keys[1]}": "",
            },
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(Attendance.objects.filter(site=site, date=date(2026, 7, 28), present=True).count(), 1)
        attendance = Attendance.objects.get(site=site, date=date(2026, 7, 28), present=True)
        self.assertEqual(attendance.verification_status, "pending")
        _fin13b_verify(attendance)
        credited_salaries = [salary for salary in Salary.objects.filter(employee__in=guards) if salary.shifts_worked == 1]
        self.assertEqual(len(credited_salaries), 1)
class InvoiceContractSyncTests(TestCase):
    def test_invoice_picks_contract_information(self):
        client = Client.objects.create(
            client_name="Equity Bank",
            contact_person="Jane Doe",
            phone_number="0700000000",
            email="client@example.com",
            address="Kampala Road",
        )
        contract = Contract.objects.create(
            client=client,
            contract_start_date=date(2023, 2, 26),
            contract_end_date=date(2023, 3, 25),
            day_shift_guards=5,
            night_shift_guards=2,
            rate_per_guard=Decimal("150000.00"),
            contract_status="active",
        )

        invoice = Invoice.objects.create(contract=contract, client=client)

        self.assertEqual(invoice.client, client)
        self.assertEqual(invoice.invoice_date, contract.contract_start_date)
        self.assertEqual(invoice.due_date, contract.contract_end_date)
        self.assertEqual(invoice.billing_start_date, contract.contract_start_date)
        self.assertEqual(invoice.billing_end_date, contract.contract_end_date)
        self.assertEqual(invoice.deployed_guards, 7)
        self.assertEqual(invoice.rate_per_guard, contract.rate_per_guard)
        self.assertEqual(invoice.contract_amount, contract.number_of_guards * contract.rate_per_guard)
        self.assertEqual(invoice.tax_amount, Decimal("189000.00"))
        self.assertEqual(invoice.total_amount, Decimal("1239000.00"))
        self.assertIn(contract.contract_number, invoice.description)

    def test_contract_updates_refresh_draft_invoice(self):
        client = Client.objects.create(
            client_name="Equity Bank",
            contact_person="Jane Doe",
            phone_number="0700000000",
            email="client@example.com",
            address="Kampala Road",
        )
        contract = Contract.objects.create(
            client=client,
            contract_start_date=date(2023, 2, 26),
            contract_end_date=date(2023, 3, 25),
            day_shift_guards=5,
            night_shift_guards=2,
            rate_per_guard=Decimal("150000.00"),
            contract_status="active",
        )
        invoice = Invoice.objects.create(contract=contract, client=client, status="draft")

        contract.day_shift_guards = 6
        contract.rate_per_guard = Decimal("175000.00")
        contract.save()
        invoice.refresh_from_db()

        self.assertEqual(invoice.deployed_guards, 8)
        self.assertEqual(invoice.rate_per_guard, contract.rate_per_guard)
        self.assertEqual(invoice.contract_amount, contract.number_of_guards * contract.rate_per_guard)

    def test_invoice_numbering_and_billable_products_share_one_invoice(self):
        client = Client.objects.create(
            client_name="Equity Bank",
            contact_person="Jane Doe",
            phone_number="0700000000",
            email="client-products@example.com",
            address="Kampala Road",
        )
        contract = Contract.objects.create(
            client=client,
            contract_start_date=date(2023, 2, 26),
            contract_end_date=date(2023, 3, 25),
            day_shift_guards=2,
            night_shift_guards=1,
            rate_per_guard=Decimal("150000.00"),
            contract_status="active",
        )
        gun = ContractDeliverable.objects.create(
            contract=contract,
            item_name="gun",
            quantity=2,
            unit_price=Decimal("50000.00"),
        )
        dog = ContractDeliverable.objects.create(
            contract=contract,
            item_name="dog",
            quantity=1,
            unit_price=Decimal("80000.00"),
        )

        invoice = Invoice.objects.create(contract=contract, client=client)
        second_invoice = Invoice.objects.create(contract=contract, client=client)
        lines = invoice.invoice_line_items()

        self.assertEqual(invoice.invoice_number, "INV001")
        self.assertEqual(second_invoice.invoice_number, "INV002")
        self.assertEqual(invoice.contract_amount, Decimal("630000.00"))
        self.assertEqual(invoice.tax_amount, Decimal("113400.00"))
        self.assertEqual(invoice.total_amount, Decimal("743400.00"))
        self.assertEqual([line["category"] for line in lines], ["Guarding Services", "Contract Billable Item", "Contract Billable Item"])
        self.assertIn(gun.amount, [line["amount"] for line in lines])
        self.assertIn(dog.amount, [line["amount"] for line in lines])

    def test_invoice_form_rejects_products_outside_selected_contract(self):
        client = Client.objects.create(
            client_name="Equity Bank",
            contact_person="Jane Doe",
            phone_number="0700000000",
            email="client-invalid-products@example.com",
            address="Kampala Road",
        )
        other_client = Client.objects.create(
            client_name="Centenary Bank",
            contact_person="John Doe",
            phone_number="0711111111",
            email="other-products@example.com",
            address="Entebbe Road",
        )
        contract = Contract.objects.create(
            client=client,
            contract_start_date=date(2023, 2, 26),
            contract_end_date=date(2023, 3, 25),
            day_shift_guards=1,
            night_shift_guards=1,
            rate_per_guard=Decimal("150000.00"),
            contract_status="active",
        )
        other_contract = Contract.objects.create(
            client=other_client,
            contract_start_date=date(2023, 2, 26),
            contract_end_date=date(2023, 3, 25),
            day_shift_guards=1,
            night_shift_guards=0,
            rate_per_guard=Decimal("120000.00"),
            contract_status="active",
        )
        detector = ContractDeliverable.objects.create(
            contract=other_contract,
            item_name="walk_through_detector",
            quantity=1,
            unit_price=Decimal("250000.00"),
        )

        form = InvoiceForm(data={
            "contract": str(contract.pk),
            "billable_products": [str(detector.pk)],
            "invoice_date": "2026-07-01",
            "due_date": "2026-07-31",
            "billing_start_date": "2026-07-01",
            "billing_end_date": "2026-07-31",
            "amendment_amount": "0",
            "amendment_reason": "",
            "status": "draft",
        })

        self.assertFalse(form.is_valid())
        self.assertIn("billable_products", form.errors)
    def test_invoice_can_bill_selected_sites_under_one_contract(self):
        client = Client.objects.create(
            client_name="Equity Bank",
            contact_person="Jane Doe",
            phone_number="0700000000",
            email="client-sites@example.com",
            address="Kampala Road",
        )
        contract = Contract.objects.create(
            client=client,
            contract_start_date=date(2023, 2, 26),
            contract_end_date=date(2023, 3, 25),
            day_shift_guards=5,
            night_shift_guards=2,
            rate_per_guard=Decimal("150000.00"),
            contract_status="active",
        )
        site_one = Site.objects.create(
            client=client,
            contract=contract,
            site_name="Equity Head Office",
            site_address="Kampala Road",
            day_shift_guards=2,
            night_shift_guards=1,
        )
        site_two = Site.objects.create(
            client=client,
            contract=contract,
            site_name="Equity Branch",
            site_address="Jinja Road",
            day_shift_guards=3,
            night_shift_guards=1,
        )
        invoice = Invoice.objects.create(contract=contract, client=client)
        invoice.sites.set([site_one, site_two])
        invoice.save()

        self.assertEqual(invoice.deployed_guards, 7)
        self.assertEqual(invoice.contract_amount, Decimal("1050000.00"))
        self.assertEqual(len(invoice.invoice_line_items()), 2)

    def test_invoice_site_options_are_tagged_and_filtered_by_contract(self):
        client = Client.objects.create(
            client_name="Equity Bank",
            contact_person="Jane Doe",
            phone_number="0700000000",
            email="client-site-filter@example.com",
            address="Kampala Road",
        )
        other_client = Client.objects.create(
            client_name="Centenary Bank",
            contact_person="John Doe",
            phone_number="0711111111",
            email="other-site-filter@example.com",
            address="Entebbe Road",
        )
        contract = Contract.objects.create(
            client=client,
            contract_start_date=date(2023, 2, 26),
            contract_end_date=date(2023, 3, 25),
            day_shift_guards=1,
            night_shift_guards=1,
            rate_per_guard=Decimal("150000.00"),
            contract_status="active",
        )
        other_contract = Contract.objects.create(
            client=other_client,
            contract_start_date=date(2023, 2, 26),
            contract_end_date=date(2023, 3, 25),
            day_shift_guards=1,
            night_shift_guards=1,
            rate_per_guard=Decimal("120000.00"),
            contract_status="active",
        )
        site = Site.objects.create(
            client=client,
            contract=contract,
            site_name="Equity Head Office",
            site_address="Kampala Road",
            day_shift_guards=1,
            night_shift_guards=1,
        )
        other_site = Site.objects.create(
            client=other_client,
            contract=other_contract,
            site_name="Centenary Branch",
            site_address="Entebbe Road",
            day_shift_guards=1,
            night_shift_guards=1,
        )

        initial_form = InvoiceForm()
        selected_form = InvoiceForm(data={"contract": str(contract.pk)})
        outside_contract_form = InvoiceForm(data={
            "contract": str(contract.pk),
            "sites": [str(other_site.pk)],
        })

        site_options = initial_form["sites"].as_widget()
        self.assertIn(f'data-contract-id="{contract.pk}"', site_options)
        self.assertIn(f'data-contract-id="{other_contract.pk}"', site_options)
        self.assertEqual(list(selected_form.fields["sites"].queryset), [site])
        self.assertFalse(outside_contract_form.is_valid())
        self.assertIn("sites", outside_contract_form.errors)

    def test_invoice_add_view_accepts_provisional_billable_items_with_vat(self):
        client = Client.objects.create(
            client_name="Equity Bank",
            contact_person="Jane Doe",
            phone_number="0700000000",
            email="client-provisional@example.com",
            address="Kampala Road",
        )
        contract = Contract.objects.create(
            client=client,
            contract_start_date=date(2023, 2, 26),
            contract_end_date=date(2023, 3, 25),
            day_shift_guards=1,
            night_shift_guards=1,
            rate_per_guard=Decimal("150000.00"),
            contract_status="active",
        )

        login_test_staff(self.client)
        response = self.client.post("/invoices/add/", data={
            "contract": str(contract.pk),
            "invoice_date": "2026-07-01",
            "due_date": "2026-07-31",
            "billing_start_date": "2026-07-01",
            "billing_end_date": "2026-07-31",
            "amendment_amount": "0",
            "amendment_reason": "",
            "tax_rate": "18",
            "status": "draft",
            "items-TOTAL_FORMS": "1",
            "items-INITIAL_FORMS": "0",
            "items-MIN_NUM_FORMS": "0",
            "items-MAX_NUM_FORMS": "1000",
            "items-0-item_name": "vehicle",
            "items-0-description": "Patrol vehicle hire",
            "items-0-quantity": "2",
            "items-0-unit": "vehicle(s)",
            "items-0-unit_price": "100000",
            "items-0-taxable": "on",
        })

        self.assertEqual(response.status_code, 302)
        invoice = Invoice.objects.get()
        item = InvoiceBillableItem.objects.get(invoice=invoice)
        self.assertEqual(item.amount, Decimal("200000.00"))
        self.assertEqual(invoice.contract_amount, Decimal("500000.00"))
        self.assertEqual(invoice.tax_amount, Decimal("90000.00"))
        self.assertEqual(invoice.total_amount, Decimal("590000.00"))
        self.assertEqual(invoice.status, "sent")
        self.assertEqual(invoice.get_status_display(), "Issued")

    @override_settings(
        EMAIL_HOST="smtp.example.test",
        EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    )
    def test_invoice_creation_issues_invoice_and_emails_client_contact(self):
        client_record = Client.objects.create(
            client_name="Invoice Email Client",
            contact_person="Invoice Contact",
            phone_number="0700000000",
            email="invoice-notice@example.com",
            address="Kampala Road",
        )
        contract = Contract.objects.create(
            client=client_record,
            contract_start_date=date(2026, 1, 1),
            contract_end_date=date(2027, 12, 31),
            day_shift_guards=1,
            night_shift_guards=1,
            rate_per_guard=Decimal("150000.00"),
            contract_status="active",
        )
        login_test_staff(self.client, "invoice-issuer")

        response = self.client.post("/invoices/add/", data={
            "contract": str(contract.pk),
            "invoice_date": "2026-07-01",
            "due_date": "2026-07-31",
            "billing_start_date": "2026-07-01",
            "billing_end_date": "2026-07-31",
            "amendment_amount": "0",
            "amendment_reason": "",
            "tax_rate": "18",
            "status": "draft",
        })

        self.assertEqual(response.status_code, 302)
        invoice = Invoice.objects.get(contract=contract)
        self.assertEqual(invoice.status, "sent")
        self.assertEqual(invoice.get_status_display(), "Issued")
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [client_record.email])
        self.assertIn(invoice.invoice_number, mail.outbox[0].subject)
        self.assertIn(f"UGX {invoice.total_amount:,.2f}", mail.outbox[0].body)
        self.assertTrue(Notification.objects.filter(
            category="client_invoice_issued",
            object_id=invoice.pk,
            status="sent",
        ).exists())

    @override_settings(
        EMAIL_HOST="smtp.example.test",
        EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    )
    def test_existing_draft_invoice_emails_client_when_issued(self):
        client_record = Client.objects.create(
            client_name="Draft Invoice Client",
            contact_person="Invoice Contact",
            phone_number="0700000000",
            email="draft-invoice@example.com",
            address="Kampala Road",
        )
        contract = Contract.objects.create(
            client=client_record,
            contract_start_date=date(2026, 1, 1),
            contract_end_date=date(2027, 12, 31),
            day_shift_guards=1,
            night_shift_guards=1,
            rate_per_guard=Decimal("150000.00"),
            contract_status="active",
        )
        invoice = Invoice.objects.create(
            contract=contract,
            client=client_record,
            invoice_date=date(2026, 7, 1),
            due_date=date(2026, 7, 31),
            billing_start_date=date(2026, 7, 1),
            billing_end_date=date(2026, 7, 31),
            status="draft",
        )
        login_test_staff(self.client, "invoice-editor")

        response = self.client.post(
            reverse("webroaster:update", args=["invoices", invoice.pk]),
            data={
                "contract": str(contract.pk),
                "invoice_date": "2026-07-01",
                "due_date": "2026-07-31",
                "billing_start_date": "2026-07-01",
                "billing_end_date": "2026-07-31",
                "amendment_amount": "0",
                "amendment_reason": "",
                "tax_rate": "18",
                "status": "sent",
            },
        )

        self.assertEqual(response.status_code, 302)
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, "sent")
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [client_record.email])

    def test_invoice_add_view_can_split_contract_sites_into_separate_invoices(self):
        client = Client.objects.create(
            client_name="Equity Bank",
            contact_person="Jane Doe",
            phone_number="0700000000",
            email="client-split@example.com",
            address="Kampala Road",
        )
        contract = Contract.objects.create(
            client=client,
            contract_start_date=date(2023, 2, 26),
            contract_end_date=date(2023, 3, 25),
            day_shift_guards=5,
            night_shift_guards=2,
            rate_per_guard=Decimal("150000.00"),
            contract_status="active",
        )
        region = Region.objects.get(region_name="Central Region")
        site_one = Site.objects.create(client=client, contract=contract, region=region, site_name="Head Office", site_address="A", day_shift_guards=2, night_shift_guards=1)
        site_two = Site.objects.create(client=client, contract=contract, region=region, site_name="Branch", site_address="B", day_shift_guards=3, night_shift_guards=1)

        login_test_staff(self.client)
        response = self.client.post("/invoices/add/", data={
            "invoice_mode": "split_sites",
            "contract": str(contract.pk),
            "invoice_date": "2026-07-01",
            "due_date": "2026-07-31",
            "billing_start_date": "2026-07-01",
            "billing_end_date": "2026-07-31",
            "amendment_amount": "0",
            "amendment_reason": "",
            "tax_rate": "18",
            "status": "draft",
            "items-TOTAL_FORMS": "1",
            "items-INITIAL_FORMS": "0",
            "items-MIN_NUM_FORMS": "0",
            "items-MAX_NUM_FORMS": "1000",
            "items-0-item_name": "dog",
            "items-0-quantity": "1",
            "items-0-unit_price": "100000",
            "items-0-taxable": "on",
        })

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, "/invoices/")
        invoices = list(Invoice.objects.order_by("invoice_number"))
        self.assertEqual([invoice.invoice_number for invoice in invoices], ["INV001", "INV002"])
        self.assertEqual([invoice.status for invoice in invoices], ["sent", "sent"])
        self.assertEqual(InvoiceBillableItem.objects.count(), 0)
        self.assertEqual([invoice.sites.count() for invoice in invoices], [1, 1])
        totals_by_site = {invoice.sites.get().site_name: invoice for invoice in invoices}
        self.assertEqual(totals_by_site[site_one.site_name].contract_amount, Decimal("450000.00"))
        self.assertEqual(totals_by_site[site_one.site_name].total_amount, Decimal("531000.00"))
        self.assertEqual(totals_by_site[site_two.site_name].contract_amount, Decimal("600000.00"))
        self.assertEqual(totals_by_site[site_two.site_name].total_amount, Decimal("708000.00"))
    def test_invoice_formset_create_does_not_require_save_m2m_method(self):
        client = Client.objects.create(
            client_name="Equity Bank",
            contact_person="Jane Doe",
            phone_number="0700000000",
            email="client-formset@example.com",
            address="Kampala Road",
        )
        contract = Contract.objects.create(
            client=client,
            contract_start_date=date(2023, 2, 26),
            contract_end_date=date(2023, 3, 25),
            day_shift_guards=2,
            night_shift_guards=1,
            rate_per_guard=Decimal("150000.00"),
            contract_status="active",
        )
        InvoiceFormSet = modelformset_factory(
            Invoice,
            form=InvoiceForm,
            fields=("contract", "sites", "invoice_date", "due_date", "billing_start_date", "billing_end_date", "amendment_amount", "amendment_reason", "status"),
            extra=1,
            can_delete=False,
        )
        formset = InvoiceFormSet(
            data={
                "records-TOTAL_FORMS": "1",
                "records-INITIAL_FORMS": "0",
                "records-MIN_NUM_FORMS": "0",
                "records-MAX_NUM_FORMS": "1000",
                "records-0-contract": str(contract.pk),
                "records-0-invoice_date": "2026-07-01",
                "records-0-due_date": "2026-07-31",
                "records-0-billing_start_date": "2026-07-01",
                "records-0-billing_end_date": "2026-07-31",
                "records-0-amendment_amount": "0",
                "records-0-amendment_reason": "",
                "records-0-status": "draft",
            },
            queryset=Invoice.objects.none(),
            prefix="records",
        )

        self.assertTrue(formset.is_valid(), formset.errors)
        invoices = formset.save()

        self.assertEqual(len(invoices), 1)
        self.assertEqual(invoices[0].client, client)
        self.assertEqual(invoices[0].deployed_guards, 3)

    def test_invoice_add_view_creates_one_invoice_for_multiple_sites(self):
        client = Client.objects.create(
            client_name="Equity Bank",
            contact_person="Jane Doe",
            phone_number="0700000000",
            email="client-view@example.com",
            address="Kampala Road",
        )
        contract = Contract.objects.create(
            client=client,
            contract_start_date=date(2023, 2, 26),
            contract_end_date=date(2023, 3, 25),
            day_shift_guards=5,
            night_shift_guards=2,
            rate_per_guard=Decimal("150000.00"),
            contract_status="active",
        )
        region = Region.objects.get(region_name="Central Region")
        site_one = Site.objects.create(client=client, contract=contract, region=region, site_name="Head Office", site_address="A", day_shift_guards=2, night_shift_guards=1)
        site_two = Site.objects.create(client=client, contract=contract, region=region, site_name="Branch", site_address="B", day_shift_guards=3, night_shift_guards=1)

        login_test_staff(self.client)
        response = self.client.post("/invoices/add/", data={
            "contract": str(contract.pk),
            "sites": [str(site_one.pk), str(site_two.pk)],
            "invoice_date": "2026-07-01",
            "due_date": "2026-07-31",
            "billing_start_date": "2026-07-01",
            "billing_end_date": "2026-07-31",
            "amendment_amount": "0",
            "amendment_reason": "",
            "status": "draft",
        })

        self.assertEqual(response.status_code, 302)
        invoice = Invoice.objects.get()
        self.assertEqual(invoice.sites.count(), 2)
        self.assertEqual(invoice.invoiced_site_count, 2)
        self.assertEqual(invoice.deployed_guards, 7)


class LeaveReviewWorkflowTests(TestCase):
    def make_employee(self, first_name, role, department, email):
        return Employee.objects.create(
            organization=_fin13_fixture_org(),
            first_name=first_name,
            last_name="Tester",
            date_of_birth=date(1990, 1, 1),
            gender="M",
            phone_number=f"07{Employee.objects.count():08d}",
            email=email,
            address="Kampala",
            national_id=f"NIN-{first_name}",
            hire_date=date(2022, 1, 1),
            role=role,
            department=department,
            status="active",
        )

    def test_operations_verified_leave_can_be_approved_by_hr_with_feedback(self):
        employee = self.make_employee("Applicant", "guard", "operations", "applicant@example.com")
        operations_manager = self.make_employee("Ops", "manager", "operations", "ops@example.com")
        hr_manager = self.make_employee("Hr", "manager", "hr", "hr@example.com")
        leave = Leave.objects.create(
            employee=employee,
            leave_type="annual",
            start_date=date(2026, 8, 1),
            end_date=date(2026, 8, 5),
            reason="Family appointment",
        )

        leave.process_review(
            operations_manager=operations_manager,
            operations_status="verified",
            operations_feedback="Deployment cover is available.",
            hr_manager=hr_manager,
            hr_decision="approved",
            feedback="Approved. Report back on 2026-08-06.",
        )

        leave.refresh_from_db()
        self.assertEqual(leave.operations_verification_status, "verified")
        self.assertEqual(leave.approval_status, "approved")
        self.assertEqual(leave.verified_by, operations_manager)
        self.assertEqual(leave.approved_by, hr_manager)
        self.assertIn("Report back", leave.feedback)
        self.assertIsNotNone(leave.operations_verified_at)
        self.assertIsNotNone(leave.hr_decided_at)

    def test_operations_rejection_rejects_leave_and_records_employee_feedback(self):
        employee = self.make_employee("Rejected", "guard", "operations", "rejected@example.com")
        operations_manager = self.make_employee("OpsReject", "manager", "operations", "opsreject@example.com")
        leave = Leave.objects.create(
            employee=employee,
            leave_type="medical",
            start_date=date(2026, 8, 1),
            end_date=date(2026, 8, 2),
            reason="Clinic visit",
        )

        leave.process_review(
            operations_manager=operations_manager,
            operations_status="rejected",
            operations_feedback="Staffing level is below minimum.",
        )

        leave.refresh_from_db()
        self.assertEqual(leave.operations_verification_status, "rejected")
        self.assertEqual(leave.approval_status, "rejected")
        self.assertEqual(leave.feedback, "Staffing level is below minimum.")

    def test_leave_submission_creates_actionable_notifications(self):
        employee = self.make_employee("NoticeApplicant", "guard", "operations", "notice-applicant@example.com")
        supervisor = self.make_employee("NoticeSupervisor", "supervisor", "operations", "notice-supervisor@example.com")
        hod = self.make_employee("NoticeHod", "manager", "operations", "notice-hod@example.com")
        stand_in = self.make_employee("NoticeStandIn", "guard", "operations", "notice-standin@example.com")
        leave = Leave.objects.create(
            employee=employee,
            leave_type="annual",
            start_date=date(2026, 9, 20),
            end_date=date(2026, 9, 22),
            reason="Family appointment",
            address_while_away="Kampala",
            emergency_contact="0700000000",
            supervisor=supervisor,
            hod=hod,
            stand_in_coworker=stand_in,
            application_status="submitted",
        )

        leave.notify_submission()

        self.assertTrue(LeaveNotification.objects.filter(leave=leave, recipient=supervisor, recipient_group="Verifier").exists())
        self.assertTrue(LeaveNotification.objects.filter(leave=leave, recipient=hod, recipient_group="Approver").exists())
        self.assertTrue(LeaveNotification.objects.filter(leave=leave, recipient=stand_in, recipient_group="Stand-In").exists())

        login_test_staff(self.client, "leave-notification-staff")
        verifier_notification = leave.notifications.get(recipient=supervisor, recipient_group="Verifier")
        response = self.client.post(reverse("webroaster:leave_notification_action", args=[verifier_notification.pk, "verify"]))
        self.assertEqual(response.status_code, 302)
        leave.refresh_from_db()
        self.assertEqual(leave.operations_verification_status, "verified")
        self.assertEqual(leave.verified_by, supervisor)

        approver_notification = leave.notifications.get(recipient=hod, recipient_group="Approver")
        response = self.client.post(reverse("webroaster:leave_notification_action", args=[approver_notification.pk, "approve"]))
        self.assertEqual(response.status_code, 302)
        leave.refresh_from_db()
        self.assertEqual(leave.approval_status, "approved")
        self.assertEqual(leave.approved_by, hod)
        self.assertTrue(LeaveNotification.objects.filter(leave=leave, recipient=employee, notification_type="leave_approved").exists())

class EmployeeNumberTests(TestCase):
    def make_employee(self, first_name, role, department, national_id):
        return Employee.objects.create(
            organization=_fin13_fixture_org(),
            first_name=first_name,
            last_name="Numbering",
            date_of_birth=date(1995, 1, 1),
            gender="M",
            phone_number=f"0788{Employee.objects.count():06d}",
            email=f"{first_name.lower()}@example.com",
            address="Kampala",
            national_id=national_id,
            hire_date=date(2026, 7, 1),
            role=role,
            department=department,
            status="active",
        )

    def test_non_security_staff_use_incrementing_adm_numbers(self):
        manager = self.make_employee("AdminOne", "manager", "admin", "NIN-ADM-001")
        hr_officer = self.make_employee("AdminTwo", "hr_officer", "hr", "NIN-ADM-002")

        self.assertEqual(manager.employee_number, "ADM 001")
        self.assertEqual(hr_officer.employee_number, "ADM 002")

    def test_security_guards_keep_seniority_employee_numbers(self):
        guard = self.make_employee("GuardNumber", "guard", "operations", "NIN-GUARD-001")

        self.assertEqual(guard.employee_number, "TE001")

    def test_supervisors_use_incrementing_sup_numbers(self):
        supervisor_one = self.make_employee("SupervisorOne", "supervisor", "operations", "NIN-SUP-001")
        supervisor_two = self.make_employee("SupervisorTwo", "supervisor", "operations", "NIN-SUP-002")

        self.assertEqual(supervisor_one.employee_number, "SUP 001")
        self.assertEqual(supervisor_two.employee_number, "SUP 002")

class SiteDeploymentAreaTests(TestCase):
    def test_site_infers_central_region_from_kampala_location(self):
        site = Site.objects.create(
            site_name="Equity Bank Kampala Road",
            site_address="Kampala Road",
            day_shift_guards=1,
            night_shift_guards=1,
        )

        self.assertEqual(site.region.region_name, "Central Region")

    def test_site_infers_western_region_from_mbarara_location(self):
        site = Site.objects.create(
            site_name="Equity Bank Mbarara",
            site_address="Mbarara town",
            day_shift_guards=1,
            night_shift_guards=1,
        )

        self.assertEqual(site.region.region_name, "Western Region")

    def make_employee(self, first_name, is_reliever=False):
        return Employee.objects.create(
            organization=_fin13_fixture_org(),
            first_name=first_name,
            last_name="Assignment",
            date_of_birth=date(1995, 1, 1),
            gender="M",
            phone_number=f"0700{Employee.objects.count():06d}",
            email=f"{first_name.lower()}@example.com",
            address="Kampala",
            national_id=f"NIN-SITE-{first_name}",
            hire_date=date(2026, 1, 1),
            role="guard",
            department="operations",
            status="active",
            is_reliever=is_reliever,
        )

    def make_contract(self):
        client = Client.objects.create(
            client_name="Assignment Client",
            contact_person="Ops",
            phone_number="0700000000",
            email="ops@example.com",
            address="Kampala",
        )
        return Contract.objects.create(
            client=client,
            contract_start_date=date(2026, 1, 1),
            contract_end_date=date(2026, 12, 31),
            day_shift_guards=4,
            night_shift_guards=0,
            rate_per_guard=Decimal("1000.00"),
        )

    def test_site_form_uses_deployment_area_and_assigned_guards(self):
        form = SiteForm()

        self.assertIn("region", form.fields)
        self.assertEqual(form.fields["region"].label, "Deployment Area")
        self.assertIn("guards", form.fields)

    def test_site_form_allows_creation_without_available_guards(self):
        region = Region.objects.create(region_name="No Guards Region")
        contract = self.make_contract()

        form = SiteForm(data={
            "required_supervisor_visits_per_month": 1,
            "region": region.pk,
            "client": contract.client.pk,
            "contract": contract.pk,
            "site_name": "Unstaffed Site",
            "site_address": "Kampala",
            "day_shift_guards": 2,
            "night_shift_guards": 0,
        })

        self.assertTrue(form.is_valid(), form.errors)

    def test_site_code_is_generated_from_contract_number(self):
        region = Region.objects.create(region_name="Code Region")
        contract = self.make_contract()

        site_one = Site.objects.create(
            client=contract.client,
            contract=contract,
            region=region,
            site_name="Code Site One",
            site_address="Kampala",
            day_shift_guards=1,
            night_shift_guards=0,
        )
        site_two = Site.objects.create(
            client=contract.client,
            contract=contract,
            region=region,
            site_name="Code Site Two",
            site_address="Kampala",
            day_shift_guards=1,
            night_shift_guards=0,
        )

        self.assertEqual(site_one.site_code, f"{contract.contract_number}-S001")
        self.assertEqual(site_two.site_code, f"{contract.contract_number}-S002")

    def test_site_form_rejects_duplicate_site_name_for_client(self):
        region = Region.objects.create(region_name="Duplicate Site Region")
        contract = self.make_contract()
        Site.objects.create(
            client=contract.client,
            contract=contract,
            region=region,
            site_name="Equity Head Office",
            site_address="Kampala",
            day_shift_guards=1,
            night_shift_guards=0,
        )

        form = SiteForm(data={
            "required_supervisor_visits_per_month": 1,
            "region": region.pk,
            "client": contract.client.pk,
            "contract": contract.pk,
            "site_name": "equity head office",
            "site_address": "Makerere",
            "day_shift_guards": 1,
            "night_shift_guards": 0,
        })

        self.assertFalse(form.is_valid())
        self.assertIn("already has a site", str(form.errors["site_name"]))

    def test_deployment_form_allows_fewer_day_guards_than_site_day_shift(self):
        region = Region.objects.create(region_name="Deployment Without Guard Region")
        contract = self.make_contract()
        site = Site.objects.create(
            client=contract.client,
            contract=contract,
            region=region,
            site_name="Deployment Without Guard Site",
            site_address="Kampala",
            day_shift_guards=1,
            night_shift_guards=0,
        )

        form = DeploymentForm(data={
            "client": contract.client.pk,
            "site": site.pk,
            "shift_type": "day",
            "start_date": date(2026, 1, 1),
            "end_date": date(2026, 12, 31),
            "status": "active",
        })

        self.assertTrue(form.is_valid(), form.errors)

    def test_deployment_form_rejects_day_guards_above_site_day_shift(self):
        region = Region.objects.create(region_name="Deployment Guard Limit Region")
        contract = self.make_contract()
        site = Site.objects.create(
            client=contract.client,
            contract=contract,
            region=region,
            site_name="Deployment Guard Limit Site",
            site_address="Kampala",
            day_shift_guards=2,
            night_shift_guards=0,
        )
        guards = [self.make_employee(f"LimitGuard{index}") for index in range(3)]
        for guard in guards:
            DeploymentArea.objects.create(employee=guard, region=region, start_date=timezone.localdate(), status="active")

        form = DeploymentForm(data={
            "client": contract.client.pk,
            "site": site.pk,
            "shift_type": "day",
            "day_guards": [guard.pk for guard in guards],
            "start_date": date(2026, 1, 1),
            "end_date": date(2026, 12, 31),
            "status": "active",
        })

        self.assertFalse(form.is_valid())
        self.assertIn("Assign no more than 2 day shift guard", str(form.errors["day_guards"]))

    def test_deployment_form_uses_employee_guards_filtered_by_deployment_area(self):
        region = Region.objects.create(region_name="Deployment Area Guard Region")
        other_region = Region.objects.create(region_name="Deployment Other Guard Region")
        contract = self.make_contract()
        site = Site.objects.create(
            client=contract.client,
            contract=contract,
            region=region,
            site_name="Deployment Area Guard Site",
            site_address="Kampala",
            day_shift_guards=1,
            night_shift_guards=0,
        )
        area_guard = self.make_employee("AreaDeploymentGuard")
        other_area_guard = self.make_employee("OtherDeploymentGuard")
        site_only_guard = self.make_employee("SiteOnlyDeploymentGuard")
        supervisor = Employee.objects.create(
            organization=_fin13_fixture_org(),
            first_name="DeploymentSupervisor",
            last_name="Assignment",
            date_of_birth=date(1995, 1, 1),
            gender="M",
            phone_number="0700999999",
            email="deployment-supervisor@example.com",
            address="Kampala",
            national_id="NIN-SITE-DeploymentSupervisor",
            hire_date=date(2026, 1, 1),
            role="supervisor",
            department="operations",
            status="active",
        )
        DeploymentArea.objects.create(employee=area_guard, region=region, start_date=timezone.localdate(), status="active")
        DeploymentArea.objects.create(employee=other_area_guard, region=other_region, start_date=timezone.localdate(), status="active")
        DeploymentArea.objects.create(employee=supervisor, region=region, start_date=timezone.localdate(), status="active")
        site.guards.add(site_only_guard)

        form = DeploymentForm(data={"site": site.pk})

        self.assertIn(area_guard, form.fields["day_guards"].queryset)
        self.assertNotIn(other_area_guard, form.fields["day_guards"].queryset)
        self.assertNotIn(site_only_guard, form.fields["day_guards"].queryset)
        self.assertNotIn(supervisor, form.fields["day_guards"].queryset)

    def test_deployment_form_assigns_day_and_night_guards_by_shift_count(self):
        region = Region.objects.create(region_name="Deployment Shift Guard Region")
        client = Client.objects.create(
            client_name="Shift Assignment Client",
            contact_person="Ops",
            phone_number="0700000000",
            email="shift-assignment@example.com",
            address="Kampala",
        )
        contract = Contract.objects.create(
            client=client,
            contract_start_date=date(2026, 1, 1),
            contract_end_date=date(2026, 12, 31),
            day_shift_guards=2,
            night_shift_guards=1,
            rate_per_guard=Decimal("1000.00"),
        )
        site = Site.objects.create(
            client=client,
            contract=contract,
            region=region,
            site_name="Deployment Shift Guard Site",
            site_address="Kampala",
            day_shift_guards=2,
            night_shift_guards=1,
        )
        day_guard_one = self.make_employee("DayDeploymentOne")
        day_guard_two = self.make_employee("DayDeploymentTwo")
        night_guard = self.make_employee("NightDeployment")
        for guard in (day_guard_one, day_guard_two, night_guard):
            DeploymentArea.objects.create(employee=guard, region=region, start_date=timezone.localdate(), status="active")

        form = DeploymentForm(data={
            "client": client.pk,
            "site": site.pk,
            "shift_type": "day_night",
            "day_guards": [day_guard_one.pk, day_guard_two.pk],
            "night_guards": [night_guard.pk],
            "start_date": date(2026, 1, 1),
            "end_date": date(2026, 12, 31),
            "status": "active",
        })

        self.assertTrue(form.is_valid(), form.errors)
        deployment = form.save()
        self.assertEqual(list(deployment.day_guards.order_by("pk")), [day_guard_one, day_guard_two])
        self.assertEqual(list(deployment.night_guards.all()), [night_guard])

    def test_supervisor_checklist_creates_unique_shortage_rows_for_unassigned_site(self):
        region = Region.objects.create(region_name="Checklist Shortage Region")
        contract = self.make_contract()
        site = Site.objects.create(
            client=contract.client,
            contract=contract,
            region=region,
            site_name="Checklist Shortage Site",
            site_address="Kampala",
            day_shift_guards=3,
            night_shift_guards=0,
        )
        shift = Shift.objects.create(start_time=time(7, 0), end_time=time(18, 0), hours_per_shift=0, shift_type="day")
        Deployment.objects.create(
            client=contract.client,
            site=site,
            shift=shift,
            shift_coverage="day",
            start_date=date(2026, 1, 1),
            end_date=date(2026, 12, 31),
            status="active",
        )

        rows, shortage_rows, _deployments = build_supervisor_checklist_rows(region, "day", date(2026, 1, 2))

        self.assertEqual(len(rows), 3)
        self.assertEqual([row["employee_number"] for row in rows], ["zz001", "zz002", "zz003"])
        self.assertTrue(all(row["is_shortage"] for row in rows))
        self.assertEqual(rows[0]["guard_name"], "Shortage Guard")
        self.assertEqual(shortage_rows[0]["shortage_count"], 3)


    def test_site_form_guard_choices_are_limited_to_selected_deployment_area(self):
        selected_region = Region.objects.create(region_name="Selected Guard Area")
        other_region = Region.objects.create(region_name="Other Guard Area")
        selected_guard = self.make_employee("SelectedAreaGuard")
        other_guard = self.make_employee("OtherAreaGuard")
        selected_supervisor = Employee.objects.create(
            organization=_fin13_fixture_org(),
            first_name="SelectedSupervisor",
            last_name="Assignment",
            date_of_birth=date(1995, 1, 1),
            gender="M",
            phone_number="0700888888",
            email="selected-supervisor@example.com",
            address="Kampala",
            national_id="NIN-SITE-SelectedSupervisor",
            hire_date=date(2026, 1, 1),
            role="supervisor",
            department="operations",
            status="active",
        )
        DeploymentArea.objects.create(employee=selected_guard, region=selected_region, start_date=timezone.localdate(), status="active")
        DeploymentArea.objects.create(employee=other_guard, region=other_region, start_date=timezone.localdate(), status="active")
        DeploymentArea.objects.create(employee=selected_supervisor, region=selected_region, start_date=timezone.localdate(), status="active")

        form = SiteForm(data={"region": selected_region.pk})

        self.assertIn(selected_guard, form.fields["guards"].queryset)
        self.assertNotIn(other_guard, form.fields["guards"].queryset)
        self.assertNotIn(selected_supervisor, form.fields["guards"].queryset)

    def test_site_form_rejects_guard_outside_selected_deployment_area(self):
        selected_region = Region.objects.create(region_name="Reject Selected Area")
        other_region = Region.objects.create(region_name="Reject Other Area")
        contract = self.make_contract()
        guard = self.make_employee("WrongAreaGuard")
        DeploymentArea.objects.create(employee=guard, region=other_region, start_date=timezone.localdate(), status="active")

        form = SiteForm(data={
            "required_supervisor_visits_per_month": 1,
            "region": selected_region.pk,
            "client": contract.client.pk,
            "contract": contract.pk,
            "site_name": "Wrong Area Site",
            "site_address": "Kampala",
            "day_shift_guards": 1,
            "night_shift_guards": 0,
            "guards": [guard.pk],
        })

        self.assertFalse(form.is_valid())
        self.assertIn("Select a valid choice", str(form.errors["guards"]))

    def test_site_form_blocks_non_reliever_assigned_to_another_site(self):
        region = Region.objects.create(region_name="Assignment Region")
        contract = self.make_contract()
        guard = self.make_employee("NormalGuard")
        DeploymentArea.objects.create(employee=guard, region=region, start_date=timezone.localdate(), status="active")
        existing_site = Site.objects.create(
            client=contract.client,
            contract=contract,
            region=region,
            site_name="Existing Site",
            site_address="Kampala",
            day_shift_guards=1,
            night_shift_guards=0,
        )
        existing_site.guards.add(guard)

        form = SiteForm(data={
            "required_supervisor_visits_per_month": 1,
            "region": region.pk,
            "client": contract.client.pk,
            "contract": contract.pk,
            "site_name": "New Site",
            "site_address": "Kampala",
            "day_shift_guards": 1,
            "night_shift_guards": 0,
            "guards": [guard.pk],
        })

        self.assertFalse(form.is_valid())
        self.assertIn("Only relievers may be assigned to more than one site", str(form.errors["guards"]))

    def test_reliever_can_be_assigned_to_multiple_sites(self):
        region = Region.objects.create(region_name="Reliever Region")
        contract = self.make_contract()
        guard = self.make_employee("RelieverGuard", is_reliever=True)
        DeploymentArea.objects.create(employee=guard, region=region, start_date=timezone.localdate(), status="active")
        existing_site = Site.objects.create(
            client=contract.client,
            contract=contract,
            region=region,
            site_name="Existing Reliever Site",
            site_address="Kampala",
            day_shift_guards=1,
            night_shift_guards=0,
        )
        existing_site.guards.add(guard)

        form = SiteForm(data={
            "required_supervisor_visits_per_month": 1,
            "region": region.pk,
            "client": contract.client.pk,
            "contract": contract.pk,
            "site_name": "New Reliever Site",
            "site_address": "Kampala",
            "day_shift_guards": 1,
            "night_shift_guards": 0,
            "guards": [guard.pk],
        })

        self.assertTrue(form.is_valid(), form.errors)

    def test_direct_site_assignment_blocks_non_reliever_on_second_site(self):
        region = Region.objects.create(region_name="Direct Assignment Region")
        contract = self.make_contract()
        guard = self.make_employee("DirectGuard")
        site_one = Site.objects.create(
            client=contract.client,
            contract=contract,
            region=region,
            site_name="Direct Site One",
            site_address="Kampala",
            day_shift_guards=1,
            night_shift_guards=0,
        )
        site_two = Site.objects.create(
            client=contract.client,
            contract=contract,
            region=region,
            site_name="Direct Site Two",
            site_address="Kampala",
            day_shift_guards=1,
            night_shift_guards=0,
        )
        site_one.guards.add(guard)

        with self.assertRaises(ValidationError):
            site_two.guards.add(guard)
class DisciplinaryActionWorkflowTests(TestCase):
    def make_employee(self, first_name, role="guard", department="operations"):
        return Employee.objects.create(
            organization=_fin13_fixture_org(),
            first_name=first_name,
            last_name="Discipline",
            date_of_birth=date(1990, 1, 1),
            gender="M",
            phone_number=f"0777{Employee.objects.count():06d}",
            email=f"{first_name.lower()}@example.com",
            address="Kampala",
            national_id=f"NIN-DISC-{first_name}",
            hire_date=date(2023, 1, 1),
            role=role,
            department=department,
            status="active",
        )

    def test_disciplinary_action_tracks_steps_to_conclusion(self):
        employee = self.make_employee("Offender")
        manager = self.make_employee("Handler", role="manager", department="hr")

        action = Disciplinary_Action.objects.create(
            employee=employee,
            offence_committed="Absconding from duty post",
            offence_date=date(2026, 7, 1),
            action_date=date(2026, 7, 2),
            reported_by=manager,
            description="Employee left the assigned site before shift handover.",
            investigation_notes="Supervisor statement and attendance record reviewed.",
            hearing_date=date(2026, 7, 3),
            hearing_notes="Employee admitted leaving early without permission.",
            steps_taken="Written warning issued and redeployment briefing completed.",
            outcome="written_warning",
            conclusion="Case closed after warning and counselling.",
            concluded_on=date(2026, 7, 4),
            handled_by=manager,
            approval_status="approved",
        )

        self.assertEqual(action.status, "concluded")
        self.assertIn("Offence committed: Absconding from duty post", action.reason)
        self.assertIn("Steps taken: Written warning issued", action.reason)
        self.assertIn("Conclusion: Case closed", action.reason)


    def test_disciplinary_add_view_returns_form_error_when_steps_are_missing(self):
        employee = self.make_employee("ViewNoSteps")

        login_test_staff(self.client)
        response = self.client.post("/disciplinary-actions/add/", data={
            "records-TOTAL_FORMS": "1",
            "records-INITIAL_FORMS": "0",
            "records-MIN_NUM_FORMS": "0",
            "records-MAX_NUM_FORMS": "1000",
            "records-0-employee": str(employee.pk),
            "records-0-offence_committed": "Late reporting",
            "records-0-offence_date": "2026-07-01",
            "records-0-action_date": "2026-07-02",
            "records-0-description": "Reported late for duty.",
            "records-0-investigation_notes": "Attendance reviewed.",
            "records-0-hearing_date": "",
            "records-0-hearing_notes": "",
            "records-0-steps_taken": "",
            "records-0-outcome": "written_warning",
            "records-0-conclusion": "",
            "records-0-concluded_on": "",
            "records-0-handled_by": "",
            "records-0-reported_by": "",
            "records-0-approval_status": "approved",
        })

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "State the disciplinary steps taken")
        self.assertFalse(Disciplinary_Action.objects.exists())


    def test_disciplinary_feedback_notification_is_created_for_employee(self):
        employee = self.make_employee("NotifyVictim")
        action = Disciplinary_Action.objects.create(
            employee=employee,
            offence_committed="Sleeping on duty",
            offence_date=date(2026, 7, 1),
            action_date=date(2026, 7, 2),
            steps_taken="Written warning issued.",
            outcome="written_warning",
            conclusion="Employee warned and retained.",
            concluded_on=date(2026, 7, 3),
        )

        notification = notify_disciplinary_employee(action)

        self.assertIsNotNone(notification)
        self.assertEqual(notification.recipient, employee)
        self.assertIn("Sleeping on duty", notification.message)
        self.assertIn("Written warning issued", notification.message)
        self.assertEqual(DisciplinaryNotification.objects.count(), 1)

    def test_disciplinary_add_view_creates_feedback_notification(self):
        employee = self.make_employee("ViewNotify")

        login_test_staff(self.client)
        response = self.client.post("/disciplinary-actions/add/", data={
            "records-TOTAL_FORMS": "1",
            "records-INITIAL_FORMS": "0",
            "records-MIN_NUM_FORMS": "0",
            "records-MAX_NUM_FORMS": "1000",
            "records-0-employee": str(employee.pk),
            "records-0-offence_committed": "Uniform misconduct",
            "records-0-offence_date": "2026-07-01",
            "records-0-action_date": "2026-07-02",
            "records-0-description": "Uniform not worn correctly.",
            "records-0-investigation_notes": "Supervisor report reviewed.",
            "records-0-hearing_date": "",
            "records-0-hearing_notes": "",
            "records-0-steps_taken": "Verbal warning issued.",
            "records-0-outcome": "verbal_warning",
            "records-0-conclusion": "Employee corrected the issue.",
            "records-0-concluded_on": "2026-07-03",
            "records-0-handled_by": "",
            "records-0-reported_by": "",
            "records-0-approval_status": "approved",
        })

        self.assertEqual(response.status_code, 302)
        notification = DisciplinaryNotification.objects.get()
        self.assertEqual(notification.recipient, employee)
        self.assertIn("Uniform misconduct", notification.message)

    def test_disciplinary_form_requires_steps_before_outcome(self):
        employee = self.make_employee("NoSteps")
        form = DisciplinaryActionForm(data={
            "employee": str(employee.pk),
            "offence_committed": "Late reporting",
            "offence_date": "2026-07-01",
            "action_date": "2026-07-02",
            "description": "Reported late for duty.",
            "investigation_notes": "Attendance reviewed.",
            "hearing_date": "",
            "hearing_notes": "",
            "steps_taken": "",
            "outcome": "verbal_warning",
            "conclusion": "",
            "concluded_on": "",
            "handled_by": "",
            "reported_by": "",
            "approval_status": "pending",
        })

        self.assertFalse(form.is_valid())
        self.assertIn("steps_taken", form.errors)





class PerformanceEvaluationStandardTests(TestCase):
    def make_employee(self, first_name, role="guard", department="operations"):
        return Employee.objects.create(
            organization=_fin13_fixture_org(),
            first_name=first_name,
            last_name="Performance",
            date_of_birth=date(1990, 1, 1),
            gender="M",
            phone_number=f"0766{Employee.objects.count():06d}",
            email=f"{first_name.lower()}@example.com",
            address="Kampala",
            national_id=f"NIN-PERF-{first_name}",
            hire_date=date(2023, 1, 1),
            role=role,
            department=department,
            status="active",
        )

    def test_evaluated_by_dropdown_only_shows_supervisors_and_admin_staff_numbers(self):
        guard = self.make_employee("EvaluatorGuard", role="guard", department="operations")
        supervisor = self.make_employee("EvaluatorSupervisor", role="supervisor", department="operations")
        manager = self.make_employee("EvaluatorManager", role="manager", department="admin")
        form = PerformanceEvaluationForm()

        evaluator_ids = set(form.fields["evaluated_by"].queryset.values_list("pk", flat=True))
        self.assertNotIn(guard.pk, evaluator_ids)
        self.assertIn(supervisor.pk, evaluator_ids)
        self.assertIn(manager.pk, evaluator_ids)
        self.assertEqual(form.fields["evaluated_by"].label_from_instance(supervisor), supervisor.employee_number_name)


    def test_evaluation_calculates_overall_score_and_rating(self):
        employee = self.make_employee("Rated")
        reviewer = self.make_employee("Reviewer", role="manager", department="hr")

        evaluation = Performance_Evaluation.objects.create(
            employee=employee,
            date=date(2026, 7, 20),
            review_period_start=date(2026, 1, 1),
            review_period_end=date(2026, 6, 30),
            evaluated_by=reviewer,
            job_knowledge=5,
            quality_of_work=4,
            productivity=4,
            reliability_attendance=5,
            communication=4,
            teamwork=4,
            discipline_compliance=5,
            customer_service=4,
            initiative_problem_solving=4,
            safety_security_awareness=5,
            strengths="Reliable and disciplined.",
            areas_for_improvement="More radio procedure practice.",
            goals="Prepare for supervisor relief duties.",
        )

        self.assertEqual(evaluation.overall_score, Decimal("4.40"))
        self.assertEqual(evaluation.rating, "4")
        self.assertIn("Overall score: 4.40", evaluation.comments)
        self.assertIn("Strengths: Reliable", evaluation.comments)

    def test_evaluation_form_rejects_invalid_review_period(self):
        employee = self.make_employee("BadPeriod")
        form = PerformanceEvaluationForm(data={
            "employee": str(employee.pk),
            "date": "2026-07-20",
            "review_period_start": "2026-06-30",
            "review_period_end": "2026-01-01",
            "evaluated_by": "",
            "job_knowledge": "3",
            "quality_of_work": "3",
            "productivity": "3",
            "reliability_attendance": "3",
            "communication": "3",
            "teamwork": "3",
            "discipline_compliance": "3",
            "customer_service": "3",
            "initiative_problem_solving": "3",
            "safety_security_awareness": "3",
            "strengths": "",
            "areas_for_improvement": "",
            "goals": "",
            "training_recommendations": "",
            "supervisor_comments": "",
            "employee_comments": "",
            "status": "reviewed",
        })

        self.assertFalse(form.is_valid())
        self.assertIn("review_period_end", form.errors)

class ReceivablesLedgerTests(TestCase):
    def make_invoice(self):
        client = Client.objects.create(
            client_name="Equity Bank",
            contact_person="Jane Doe",
            phone_number="0700000000",
            email="receivables@example.com",
            address="Kampala Road",
        )
        contract = Contract.objects.create(
            client=client,
            contract_start_date=date(2026, 7, 1),
            contract_end_date=date(2026, 7, 31),
            day_shift_guards=2,
            night_shift_guards=1,
            rate_per_guard=Decimal("100000.00"),
            contract_status="active",
        )
        return Invoice.objects.create(
            contract=contract,
            client=client,
            invoice_date=date(2026, 7, 1),
            due_date=date(2026, 7, 31),
            status="sent",
        )

    def test_payment_entry_saves_without_optional_remarks(self):
        invoice = self.make_invoice()
        login_test_staff(self.client, "payment-entry-remarks")

        response = self.client.post("/payments/add/", data={
            "records-TOTAL_FORMS": "1",
            "records-INITIAL_FORMS": "0",
            "records-MIN_NUM_FORMS": "0",
            "records-MAX_NUM_FORMS": "1000",
            "records-0-payment_id": "",
            "records-0-invoice": str(invoice.pk),
            "records-0-payment_date": "2026-07-10",
            "records-0-amount": "400000",
            "records-0-payment_method": "bank_transfer",
            "records-0-transaction_ref": "",
            "records-0-remarks": "",
        })

        self.assertEqual(response.status_code, 302)
        payment = Payment.objects.get(invoice=invoice)
        self.assertEqual(payment.remarks, "")
        self.assertEqual(payment.transaction_ref, f"PAY-{invoice.invoice_number}-{payment.payment_id:06d}")
        self.assertIn("remarks", get_config("payments")["entry_fields"])
        self.assertIn("transaction_ref", get_config("payments")["entry_fields"])

    def test_payment_reference_is_generated_for_direct_payment_creation(self):
        invoice = self.make_invoice()
        payment = Payment.objects.create(
            invoice=invoice,
            payment_date=date(2026, 7, 10),
            amount=Decimal("100000.00"),
            payment_method="cash",
        )

        self.assertEqual(payment.transaction_ref, f"PAY-{invoice.invoice_number}-{payment.payment_id:06d}")

    def test_payment_dynamically_creates_receivable(self):
        invoice = self.make_invoice()

        Payment.objects.create(
            invoice=invoice,
            payment_date=date(2026, 7, 10),
            amount=Decimal("100000.00"),
            payment_method="bank_transfer",
        )

        receivable = Paymee.objects.get(invoice=invoice)
        self.assertEqual(receivable.client, invoice.client)
        self.assertEqual(receivable.total_amount, invoice.total_amount)
        self.assertEqual(receivable.amount_paid, Decimal("100000.00"))
        self.assertEqual(receivable.balance_amount, invoice.total_amount - Decimal("100000.00"))
        self.assertEqual(receivable.last_payment_date, date(2026, 7, 10))
        self.assertEqual(receivable.status, "partial")

    def test_payment_receipt_updates_receivable_status(self):
        invoice = self.make_invoice()
        receivable = Paymee.objects.create(invoice=invoice)

        Payment.objects.create(
            invoice=invoice,
            payment_date=date(2026, 7, 10),
            amount=Decimal("100000.00"),
            payment_method="bank_transfer",
        )
        receivable.refresh_from_db()
        self.assertEqual(receivable.amount_paid, Decimal("100000.00"))
        self.assertEqual(receivable.balance_amount, invoice.total_amount - Decimal("100000.00"))
        self.assertEqual(receivable.last_payment_date, date(2026, 7, 10))
        self.assertEqual(receivable.status, "partial")

        Payment.objects.create(
            invoice=invoice,
            payment_date=date(2026, 7, 12),
            amount=invoice.total_amount - Decimal("100000.00"),
            payment_method="cash",
        )
        receivable.refresh_from_db()
        self.assertEqual(receivable.amount_paid, invoice.total_amount)
        self.assertEqual(receivable.balance_amount, Decimal("0.00"))
        self.assertEqual(receivable.status, "paid")

    def test_receivables_list_syncs_from_existing_payments_and_is_read_only(self):
        invoice = self.make_invoice()
        Payment.objects.create(
            invoice=invoice,
            payment_date=date(2026, 7, 10),
            amount=Decimal("100000.00"),
            payment_method="bank_transfer",
        )
        Paymee.objects.filter(invoice=invoice).delete()

        login_test_staff(self.client)
        response = self.client.get("/paymees/")

        self.assertEqual(response.status_code, 200)
        self.assertTrue(Paymee.objects.filter(invoice=invoice).exists())
        self.assertContains(response, invoice.invoice_number)
        self.assertNotContains(response, ">Add</a>")
        self.assertNotContains(response, ">Edit</a>")
        self.assertNotContains(response, ">Delete</a>")

    def test_receivable_create_redirects_to_payment_captured_ledger(self):
        login_test_staff(self.client)
        response = self.client.get("/paymees/add/")

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, "/paymees/")

class PaymentDocumentTests(TestCase):
    def make_payment(self):
        client = Client.objects.create(
            client_name="Equity Bank",
            contact_person="Jane Doe",
            phone_number="0700000000",
            email="payment-docs@example.com",
            address="Kampala Road",
        )
        contract = Contract.objects.create(
            client=client,
            contract_start_date=date(2026, 7, 1),
            contract_end_date=date(2026, 7, 31),
            day_shift_guards=2,
            night_shift_guards=1,
            rate_per_guard=Decimal("100000.00"),
            contract_status="active",
        )
        invoice = Invoice.objects.create(
            contract=contract,
            client=client,
            invoice_date=date(2026, 7, 1),
            due_date=date(2026, 7, 31),
            status="sent",
        )
        return Payment.objects.create(
            invoice=invoice,
            payment_date=date(2026, 7, 10),
            amount=Decimal("100000.00"),
            payment_method="bank_transfer",
            transaction_ref="BNK-001",
        )

    def test_payment_receipt_document_renders(self):
        payment = self.make_payment()

        login_test_staff(self.client)
        response = self.client.get(f"/payments/{payment.pk}/receipt/")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "RECEIPT")
        self.assertContains(response, "RCT-")
        self.assertContains(response, "Amount Received")
        self.assertContains(response, "BNK-001")

    def test_payment_reconciliation_document_renders(self):
        payment = self.make_payment()

        login_test_staff(self.client)
        response = self.client.get(f"/payments/{payment.pk}/reconciliation/")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "RECONCILIATION")
        self.assertContains(response, "Payment Ledger")
        self.assertContains(response, "Balance After Current Payment")

    def test_payment_list_has_receipt_and_reconciliation_buttons(self):
        self.make_payment()

        login_test_staff(self.client)
        response = self.client.get("/payments/")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Receipt")
        self.assertContains(response, "Reconciliation")


class BudgetAccountabilityTests(TestCase):
    def make_employee(self, role, index, department=None):
        defaults = {
            "finance_officer": "finance",
            "hr_officer": "hr",
            "administrator": "admin",
            "manager": "operations",
        }
        return Employee.objects.create(
            organization=_fin13_fixture_org(),
            first_name=f"{role}{index}",
            last_name="User",
            date_of_birth=date(1990, 1, 1),
            gender="M",
            phone_number=f"0777000{index:03d}",
            email=f"{role}{index}@example.com",
            address="Kampala",
            national_id=f"NIN-{role}-{index}",
            hire_date=date(2022, 1, 1),
            role=role,
            department=department or defaults.get(role, "operations"),
            status="active",
        )

    def test_expense_reduces_budget_and_notifies_finance_at_threshold(self):
        finance = self.make_employee("finance_officer", 1)
        requester = self.make_employee("manager", 2)
        budget = Budget.objects.create(
            budget_title="Operations Fuel",
            department="operations",
            budget_category="operations",
            fiscal_year=2026,
            requested_amount=Decimal("200000.00"),
            allocated_amount=Decimal("200000.00"),
            requested_by=requester,
            verified_by=finance,
            approved_by=finance,
            verification_status="verified",
            approval_status="approved",
        )

        Expense.objects.create(
            budget=budget,
            requisition_title="Fuel for patrol vehicles",
            category="operations",
            requested_amount=Decimal("100000.00"),
            amount=Decimal("100000.00"),
            expense_date=date(2026, 7, 20),
            description="Fuel accountability with receipt.",
            spent_by=requester,
        )
        budget.refresh_from_db()

        self.assertEqual(budget.spent_amount, Decimal("100000.00"))
        self.assertEqual(budget.remaining_amount, Decimal("100000.00"))
        self.assertTrue(BudgetNotification.objects.filter(
            budget=budget,
            recipient=finance,
            recipient_group="Finance",
            notification_type="low_balance",
            status="sent",
        ).exists())

    def test_overdue_expense_accountability_notifies_hr_for_action(self):
        hr = self.make_employee("hr_officer", 3)
        approver = self.make_employee("manager", 4)
        budget = Budget.objects.create(
            budget_title="Training Materials",
            department="hr",
            budget_category="training",
            fiscal_year=2026,
            requested_amount=Decimal("500000.00"),
            allocated_amount=Decimal("500000.00"),
            verified_by=approver,
            approved_by=approver,
            verification_status="verified",
            approval_status="approved",
        )
        expense = Expense.objects.create(
            budget=budget,
            requisition_title="Training handouts",
            category="training",
            requested_amount=Decimal("250000.00"),
            amount=Decimal("0.00"),
            expense_date=date(2026, 7, 20),
            description="Materials approved for training.",
            requested_by=approver,
            verified_by=approver,
            approved_by=approver,
            verification_status="verified",
            approval_status="approved",
        )
        expense.approved_at = timezone.now() - timedelta(hours=13)
        expense.save()

        self.assertEqual(expense.accountability_status, "overdue")
        self.assertTrue(ExpenseNotification.objects.filter(
            expense=expense,
            recipient=hr,
            recipient_group="Human Resources",
            notification_type="missing_accountability",
            status="sent",
        ).exists())

    def test_budget_report_replaces_budget_alert_page(self):
        finance = self.make_employee("finance_officer", 5)
        requester = self.make_employee("manager", 6)
        budget = Budget.objects.create(
            budget_title="Operations Fuel",
            department="operations",
            budget_category="operations",
            fiscal_year=2026,
            requested_amount=Decimal("200000.00"),
            allocated_amount=Decimal("200000.00"),
            requested_by=requester,
            verified_by=finance,
            approved_by=finance,
            verification_status="verified",
            approval_status="approved",
        )
        Expense.objects.create(
            budget=budget,
            requisition_title="Fuel for patrol vehicles",
            category="operations",
            requested_amount=Decimal("100000.00"),
            amount=Decimal("100000.00"),
            expense_date=date(2026, 7, 20),
            description="Fuel accountability with receipt.",
            spent_by=requester,
        )

        login_test_staff(self.client)
        report_response = self.client.get("/budgets/report/")
        list_response = self.client.get("/budgets/")

        self.assertEqual(report_response.status_code, 200)
        self.assertContains(report_response, "Budget Report")
        self.assertContains(report_response, "Operations Fuel")
        self.assertContains(report_response, "Remaining")
        self.assertNotContains(report_response, "Budget Accountability Notifications")
        self.assertContains(list_response, "Budget Report")
        self.assertNotContains(list_response, "Budget Alerts")

    def test_budget_edit_page_renders_without_expense_budget_autofill(self):
        finance = self.make_employee("finance_officer", 13)
        budget = Budget.objects.create(
            budget_title="Operations Fuel",
            department="operations",
            budget_category="operations",
            fiscal_year=2026,
            requested_amount=Decimal("300000.00"),
            allocated_amount=Decimal("250000.00"),
            verified_by=finance,
            approved_by=finance,
            verification_status="verified",
            approval_status="approved",
        )

        login_test_staff(self.client)
        response = self.client.get(f"/budgets/{budget.pk}/edit/")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Edit Budgets")
        self.assertContains(response, "Operations Fuel")

    def test_budget_table_displays_spent_amount_from_linked_expense(self):
        finance = self.make_employee("finance_officer", 14)
        requester = self.make_employee("manager", 15)
        budget = Budget.objects.create(
            budget_title="Uniform Budget",
            department="operations",
            budget_category="other",
            fiscal_year=2026,
            requested_amount=Decimal("300000.00"),
            allocated_amount=Decimal("300000.00"),
            requested_by=requester,
            verified_by=finance,
            approved_by=finance,
            verification_status="verified",
            approval_status="approved",
        )
        Expense.objects.create(
            budget=budget,
            requisition_title="uniform",
            category="other",
            requested_amount=Decimal("300000.00"),
            amount=Decimal("300000.00"),
            expense_date=date(2026, 10, 9),
            payment_method="cash",
            description="Uniform purchase.",
            spent_by=requester,
        )

        login_test_staff(self.client)
        response = self.client.get("/budgets/")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Uniform Budget")
        self.assertContains(response, "300,000.00")

    def test_expense_form_only_picks_approved_budgets_from_budget_table(self):
        finance = self.make_employee("finance_officer", 9)
        approved_budget = Budget.objects.create(
            budget_title="Approved Fuel",
            department="operations",
            budget_category="operations",
            fiscal_year=2026,
            requested_amount=Decimal("300000.00"),
            allocated_amount=Decimal("250000.00"),
            verified_by=finance,
            approved_by=finance,
            verification_status="verified",
            approval_status="approved",
        )
        pending_budget = Budget.objects.create(
            budget_title="Pending Fuel",
            department="finance",
            budget_category="operations",
            fiscal_year=2026,
            requested_amount=Decimal("300000.00"),
            allocated_amount=Decimal("0.00"),
            approval_status="pending",
        )

        form = ExpenseForm()
        budget_ids = set(form.fields["budget"].queryset.values_list("pk", flat=True))
        approved_label = form.fields["budget"].label_from_instance(approved_budget)

        self.assertIn(approved_budget.pk, budget_ids)
        self.assertNotIn(pending_budget.pk, budget_ids)
        self.assertTrue(form.fields["budget"].required)
        self.assertIn("Approved Fuel", approved_label)
        self.assertIn("Allocated: 250,000.00", approved_label)
        self.assertIn("Spent: 0.00", approved_label)
        self.assertIn("Remaining: 250,000.00", approved_label)

    def test_expense_form_uses_active_verifier_and_approver_dropdowns(self):
        budget_verifier = self.make_employee("finance_officer", 10)
        budget_approver = self.make_employee("manager", 11)
        selected_user = self.make_employee("manager", 12)
        budget = Budget.objects.create(
            budget_title="Approved Fuel",
            department="operations",
            budget_category="operations",
            fiscal_year=2026,
            requested_amount=Decimal("300000.00"),
            allocated_amount=Decimal("250000.00"),
            verified_by=budget_verifier,
            approved_by=budget_approver,
            verification_status="verified",
            approval_status="approved",
        )
        form = ExpenseForm(data={
            "budget": str(budget.pk),
            "requisition_title": "Fuel for patrol vehicles",
            "category": "operations",
            "requested_amount": "100000.00",
            "expense_date": "2026-07-20",
            "vendor_payee": "Fuel Station",
            "payment_method": "cash",
            "requisition_reason": "Patrol vehicle fuel.",
            "requested_by": str(selected_user.pk),
            "verified_by": str(selected_user.pk),
            "approved_by": str(selected_user.pk),
            "verification_status": "verified",
            "approval_status": "approved",
            "amount": "0.00",
            "description": "Fuel requisition.",
            "receipt_reference": "",
            "accountability_notes": "",
            "spent_by": "",
            "status": "requisition",
        })

        self.assertFalse(form.fields["verified_by"].disabled)
        self.assertFalse(form.fields["approved_by"].disabled)
        self.assertTrue(form.is_valid(), form.errors)
        expense = form.save()
        self.assertEqual(expense.verified_by, selected_user)
        self.assertEqual(expense.approved_by, selected_user)

    def test_expense_accountability_report_uses_budget_and_expense_data(self):
        finance = self.make_employee("finance_officer", 7)
        requester = self.make_employee("manager", 8)
        budget = Budget.objects.create(
            budget_title="Operations Fuel",
            department="operations",
            budget_category="operations",
            fiscal_year=2026,
            requested_amount=Decimal("300000.00"),
            allocated_amount=Decimal("300000.00"),
            requested_by=requester,
            verified_by=finance,
            approved_by=finance,
            verification_status="verified",
            approval_status="approved",
        )
        Expense.objects.create(
            budget=budget,
            requisition_title="Fuel for patrol vehicles",
            category="operations",
            requested_amount=Decimal("120000.00"),
            amount=Decimal("100000.00"),
            expense_date=date(2026, 7, 20),
            description="Fuel accountability with receipt.",
            receipt_reference="RCT-001",
            spent_by=requester,
            approval_status="approved",
            approved_by=finance,
        )

        login_test_staff(self.client)
        report_response = self.client.get("/expenses/report/")
        list_response = self.client.get("/expenses/")

        self.assertEqual(report_response.status_code, 200)
        self.assertContains(report_response, "Expense Accountability Report")
        self.assertContains(report_response, "Operations Fuel")
        self.assertContains(report_response, "Fuel for patrol vehicles")
        self.assertContains(report_response, "RCT-001")
        self.assertContains(report_response, "Budget Remaining")
        self.assertNotContains(report_response, "Expense Accountability Notifications")
        self.assertContains(list_response, "Accountability Report")
        self.assertNotContains(list_response, "Accountability Alerts")


class PublicWebsiteTests(TestCase):
    def test_advance_asset_and_accountability_pages_open(self):
        login_test_staff(self.client, "asset-advance-pages")

        self.assertEqual(self.client.get("/assets/").status_code, 403)
        self.assertEqual(self.client.get("/assets/add/").status_code, 403)
        _fin13_scoped_fixture(self.client, ("view_asset", "add_asset"))
        paths = [
            "/advances/",
            "/advances/add/",
            "/assets/",
            "/assets/add/",
            "/assets/report/",
            "/asset-assignments/",
            "/asset-assignments/add/",
            "/asset-assignments/report/",
        ]

        for path in paths:
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)

    def test_public_home_replaces_root_and_dashboard_moves(self):
        WebsiteAdvertisement.objects.create(title="Recruitment Drive", message="New guard roles open.", call_to_action="Apply")
        CompanyEvent.objects.create(title="Community Safety Day", event_date=date(2026, 8, 1), location="Kampala", summary="Client and community safety briefing.")
        WebsiteResource.objects.create(title="Client Safety Guide", resource_type="Guide", summary="Preparedness notes.")
        AssociatedLink.objects.create(title="Uganda Police", category="Authority", url="https://www.upf.go.ug", description="Security authority.")
        JobPosting.objects.create(title="Security Guard", department="Operations", location="Kampala", employment_type="Full-time", summary="Guard client premises.")

        home_response = self.client.get("/")
        dashboard_response = self.client.get("/dashboard/")

        self.assertEqual(home_response.status_code, 200)
        self.assertContains(home_response, "SECURE360")
        self.assertContains(home_response, "Recruitment Drive")
        self.assertContains(home_response, "New guard roles open")
        self.assertContains(home_response, "Community Safety Day")
        self.assertContains(home_response, "Security Guard")
        self.assertEqual(dashboard_response.status_code, 302)
        self.assertIn("/staff/login/", dashboard_response.url)

        login_test_staff(self.client)
        dashboard_response = self.client.get("/dashboard/")
        self.assertEqual(dashboard_response.status_code, 200)
        self.assertContains(dashboard_response, "Dashboard")

    def test_public_seed_images_are_served_by_django(self):
        response = self.client.get("/site-images/security-hero.png")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["Content-Type"], "image/png")
        self.assertTrue(response.streaming)
        self.assertEqual(self.client.get("/site-images/missing.png").status_code, 404)

    def test_careers_accepts_online_application(self):
        job = JobPosting.objects.create(
            title="Security Guard",
            department="Operations",
            location="Kampala",
            employment_type="Full-time",
            summary="Guard client premises.",
            requirements="National ID and security discipline.",
        )

        response = self.client.post(f"/careers/{job.pk}/", data={
            "applicant_name": "Jane Applicant",
            "phone_number": "0700000001",
            "email": "jane@example.com",
            "address": "Kampala",
            "qualification": "S.4",
            "experience_summary": "Two years guarding experience.",
            "cover_note": "Ready to work.",
        })

        self.assertEqual(response.status_code, 302)
        application = JobApplication.objects.get()
        self.assertEqual(application.job, job)
        self.assertEqual(application.application_mode, "online")
        self.assertEqual(application.applicant_name, "Jane Applicant")

    def test_physical_application_can_be_recorded_from_dashboard_form(self):
        receiver = Employee.objects.create(
            organization=_fin13_fixture_org(),
            first_name="HR",
            last_name="Receiver",
            date_of_birth=date(1990, 1, 1),
            gender="F",
            phone_number="0700000002",
            email="hr@example.com",
            address="Kampala",
            national_id="NIN-HR-001",
            hire_date=date(2024, 1, 1),
            role="hr_officer",
            department="hr",
            status="active",
        )
        job = JobPosting.objects.create(title="Supervisor", department="Operations", location="Mukono", employment_type="Full-time", summary="Supervise guards.")

        login_test_staff(self.client)
        response = self.client.post("/job-applications/add/", data={
            "records-TOTAL_FORMS": "1",
            "records-INITIAL_FORMS": "0",
            "records-MIN_NUM_FORMS": "0",
            "records-MAX_NUM_FORMS": "1000",
            "records-0-job": str(job.pk),
            "records-0-application_mode": "physical",
            "records-0-applicant_name": "Physical Applicant",
            "records-0-phone_number": "0700000003",
            "records-0-email": "",
            "records-0-address": "Kampala",
            "records-0-qualification": "S.6",
            "records-0-experience_summary": "Delivered documents to office.",
            "records-0-cover_note": "Physical application received.",
            "records-0-received_by": str(receiver.pk),
            "records-0-status": "received",
        })

        self.assertEqual(response.status_code, 302)
        application = JobApplication.objects.get()
        self.assertEqual(application.application_mode, "physical")
        self.assertEqual(application.received_by, receiver)



class RoleAccessControlTests(TestCase):
    def make_role_user(self, username, group_name, superuser=False):
        user = get_user_model().objects.create_user(username=username, password="test-pass", is_staff=True, is_superuser=superuser)
        group, _created = Group.objects.get_or_create(name=group_name)
        user.groups.add(group)
        self.client.force_login(user)
        return user

    def test_supervisor_can_only_open_attendance(self):
        self.make_role_user("supervisor-role", "Supervisor")

        attendance_response = self.client.get("/attendance/")
        employees_response = self.client.get("/employees/")

        self.assertEqual(attendance_response.status_code, 200)
        self.assertEqual(employees_response.status_code, 403)
        self.assertContains(attendance_response, "Attendance", status_code=200)
        self.assertNotContains(attendance_response, "Employees")

    def test_supervisor_can_open_schedule_guards_form(self):
        self.make_role_user("supervisor-scheduler", "Supervisor")

        response = self.client.get("/deployments/add/")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Day Shift Guards")

    def test_hr_can_open_employees_and_payroll_but_not_finance_payments(self):
        self.make_role_user("hr-role", "Human Resources")

        self.assertEqual(self.client.get("/employees/").status_code, 200)
        self.assertEqual(self.client.get("/payroll/").status_code, 403)
        _fin13_scoped_fixture(self.client, ("view_employee", "view_salary", "view_payrollperiod", "view_payrollrun"))
        self.assertEqual(self.client.get("/payroll/", {"organization_id": _fin13_fixture_org().pk}).status_code, 200)
        self.assertEqual(self.client.get("/payments/").status_code, 403)
        self.assertEqual(self.client.get("/payroll/", {"organization_id": __import__("enterprise.models", fromlist=["Organization"]).Organization.objects.get(code="FIN13-OUTSIDE").pk}).status_code, 403)

    def test_finance_officer_can_open_finance_but_not_employees(self):
        self.make_role_user("finance-role", "Finance Officer")

        self.assertEqual(self.client.get("/payments/").status_code, 200)
        self.assertEqual(self.client.get("/employees/").status_code, 403)

    def test_head_of_finance_has_full_access(self):
        self.make_role_user("head-finance-role", "Head of Finance", superuser=True)

        self.assertEqual(self.client.get("/employees/").status_code, 200)
        self.assertEqual(self.client.get("/payments/").status_code, 200)

class AccessControlAndAuditTests(TestCase):
    def test_non_staff_user_cannot_open_staff_dashboard(self):
        user = get_user_model().objects.create_user(username="regular", password="test-pass")
        self.client.force_login(user)

        response = self.client.get("/dashboard/")

        self.assertEqual(response.status_code, 302)
        self.assertIn("/staff/login/", response.url)

    def test_staff_write_request_is_audited(self):
        user = get_user_model().objects.create_user(username="auditor", password="test-pass", is_staff=True)
        request = RequestFactory().post("/clients/add/", HTTP_USER_AGENT="unit-test", REMOTE_ADDR="127.0.0.1")
        request.user = user
        middleware = RequestAuditMiddleware(lambda request: HttpResponse(status=302))

        response = middleware(request)

        self.assertEqual(response.status_code, 302)
        audit_log = AuditLog.objects.get()
        self.assertEqual(audit_log.user, user)
        self.assertEqual(audit_log.username, "auditor")
        self.assertEqual(audit_log.action, "create")
        self.assertEqual(audit_log.path, "/clients/add/")
        self.assertEqual(audit_log.method, "POST")
        self.assertEqual(audit_log.status_code, 302)

    def test_audit_logs_are_immutable(self):
        user = get_user_model().objects.create_user(username="immutable", password="test-pass", is_staff=True)
        audit_log = AuditLog.objects.create(
            user=user,
            username="immutable",
            action="create",
            path="/clients/add/",
            method="POST",
            status_code=302,
        )
        audit_log.status_code = 200

        with self.assertRaisesMessage(Exception, "Audit log records are immutable"):
            audit_log.save()

class AdvanceWorkflowTests(TestCase):
    def make_employee(self, first_name, role, department):
        return Employee.objects.create(
            organization=_fin13_fixture_org(),
            first_name=first_name,
            last_name="Advance",
            date_of_birth=date(1990, 1, 1),
            gender="M",
            phone_number=f"0788{Employee.objects.count():06d}",
            email=f"{first_name.lower()}@advance.example.com",
            address="Kampala",
            national_id=f"NIN-ADV-{first_name}",
            hire_date=date(2024, 1, 1),
            role=role,
            department=department,
            status="active",
        )

    def test_advance_submission_notifies_hr(self):
        employee = self.make_employee("AdvanceRequester", "guard", "operations")
        hr_officer = self.make_employee("AdvanceHR", "hr_officer", "hr")
        operations = self.make_employee("AdvanceVerifier", "manager", "operations")
        self.create_role_user(operations, "Operations Manager", "verify_advance")
        self.create_role_user(hr_officer, "Human Resources", "approve_advance")
        advance = Advance.objects.create(employee=employee, amount_requested=Decimal("120000.00"))

        advance.notify_submission()

        notification = AdvanceNotification.objects.get(advance=advance, recipient=operations)
        self.assertEqual(notification.notification_type, "verification_requested")
        self.assertFalse(notification.can_approve)
        self.assertFalse(AdvanceNotification.objects.filter(advance=advance, recipient=hr_officer).exists())
        self.assertEqual(advance.verification_status, "pending")

    def create_role_user(self, employee, group_name, permission_codename):
        user = get_user_model().objects.create_user(
            username=employee.employee_number,
            email=employee.email,
            password="test-pass",
            is_staff=True,
        )
        group, _created = Group.objects.get_or_create(name=group_name)
        permission = Permission.objects.get(
            content_type__app_label="webroaster",
            codename=permission_codename,
        )
        group.permissions.add(permission)
        user.groups.add(group)
        return user

    def test_salary_advance_workflow_enforces_roles_and_survives_missing_hr_notification(self):
        employee = self.make_employee("AdvanceRequester", "guard", "operations")
        operations_employee = self.make_employee("AdvanceOperations", "manager", "operations")
        hr_officer = self.make_employee("AdvanceApprover", "hr_officer", "hr")
        finance_officer = self.make_employee("AdvanceFinance", "finance_officer", "finance")
        operations_user = self.create_role_user(
            operations_employee,
            "Operations Manager",
            "verify_advance",
        )
        hr_user = self.create_role_user(hr_officer, "Human Resources", "approve_advance")
        finance_user = self.create_role_user(finance_officer, "Finance Officer", "pay_advance")
        head = self.make_employee("AdvanceHeadFinance", "manager", "finance")
        head_user = self.create_role_user(head, "Head of Finance", "pay_advance")
        advance = Advance.objects.create(employee=employee, amount_requested=Decimal("120000.00"))
        advance.notify_submission()

        self.client.force_login(hr_user)
        response = self.client.post(
            reverse("webroaster:advance_workflow_action", args=[advance.pk, "verify"])
        )
        advance.refresh_from_db()
        self.assertEqual(response.status_code, 403)
        self.assertEqual(advance.verification_status, "pending")

        self.client.force_login(operations_user)
        response = self.client.post(
            reverse("webroaster:advance_workflow_action", args=[advance.pk, "verify"])
        )
        advance.refresh_from_db()
        self.assertEqual(advance.verification_status, "verified")

        AdvanceNotification.objects.filter(
            advance=advance,
            recipient=hr_officer, notification_type="approval_requested",
        ).delete()
        self.client.force_login(hr_user)
        response = self.client.get(reverse("webroaster:advance_notifications"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "AdvanceRequester")
        self.assertContains(response, "Approve")

        self.client.force_login(finance_user)
        response = self.client.post(
            reverse("webroaster:advance_workflow_action", args=[advance.pk, "approve"])
        )
        advance.refresh_from_db()
        self.assertEqual(response.status_code, 403)
        self.assertEqual(advance.approval_status, "pending")

        self.client.force_login(hr_user)
        response = self.client.post(
            reverse("webroaster:advance_workflow_action", args=[advance.pk, "approve"])
        )
        advance.refresh_from_db()
        self.assertEqual(advance.approval_status, "approved")
        self.assertEqual(advance.status, "pending")

        self.client.force_login(operations_user)
        response = self.client.post(
            reverse("webroaster:advance_workflow_action", args=[advance.pk, "pay"])
        )
        advance.refresh_from_db()
        self.assertEqual(response.status_code, 403)
        self.assertEqual(advance.status, "pending")

        self.client.force_login(finance_user)
        forbidden = self.client.post(reverse("webroaster:advance_workflow_action", args=[advance.pk, "pay"]))
        self.assertEqual(forbidden.status_code, 403)
        advance.refresh_from_db()
        self.assertEqual(advance.status, "pending")
        self.client.force_login(head_user)
        authorized = self.client.post(reverse("webroaster:advance_workflow_action", args=[advance.pk, "authorize"]))
        self.assertEqual(authorized.status_code, 302)
        advance.refresh_from_db()
        self.assertEqual(advance.payment_authorized_by, head)
        self.client.force_login(finance_user)
        response = self.client.post(
            reverse("webroaster:advance_workflow_action", args=[advance.pk, "pay"])
        )

        self.assertEqual(response.status_code, 302)
        advance.refresh_from_db()
        self.assertEqual(advance.approval_status, "approved")
        self.assertEqual(advance.status, "disbursed")
        self.assertEqual(advance.approved_by, hr_officer)
        self.assertTrue(AdvanceNotification.objects.filter(advance=advance, recipient=head, notification_type="finance_update").exists())
        self.assertTrue(AdvanceNotification.objects.filter(advance=advance, recipient=finance_officer, notification_type="payment_requested").exists())
        self.assertTrue(AdvanceNotification.objects.filter(advance=advance, recipient=employee, notification_type="advance_approved").exists())

    def test_hr_user_cannot_approve_their_own_advance(self):
        requester = self.make_employee("HRRequester", "hr_officer", "hr")
        hr_user = self.create_role_user(requester, "Human Resources", "approve_advance")
        advance = Advance.objects.create(
            employee=requester,
            amount_requested=Decimal("80000.00"),
            verification_status="verified",
            routing_path="staff",
        )
        self.client.force_login(hr_user)

        response = self.client.post(
            reverse("webroaster:advance_workflow_action", args=[advance.pk, "approve"])
        )

        advance.refresh_from_db()
        self.assertEqual(response.status_code, 403)
        self.assertEqual(advance.approval_status, "pending")
        self.assertIsNone(advance.approved_by)


class PayrollProcessingTests(TestCase):
    def make_employee(self, first_name, role):
        return Employee.objects.create(
            organization=_fin13_fixture_org(),
            first_name=first_name,
            last_name="Payroll",
            date_of_birth=date(1990, 1, 1),
            gender="M",
            phone_number=f"0799{Employee.objects.count():06d}",
            email=f"{first_name.lower()}@example.com",
            address="Kampala",
            national_id=f"NIN-PAY-{first_name}",
            hire_date=date(2024, 1, 1),
            role=role,
            status="active",
        )

    def test_supervisor_salary_is_attendance_based(self):
        region = Region.objects.create(region_name="Payroll Region")
        site = Site.objects.create(
            region=region,
            site_name="Payroll Site",
            site_address="Kampala",
            day_shift_guards=1,
            night_shift_guards=0,
        )
        shift = Shift.objects.create(start_time=time(7, 0), end_time=time(18, 0), hours_per_shift=0)
        supervisor = self.make_employee("SupervisorAttendance", "supervisor")
        DeploymentArea.objects.create(employee=supervisor, region=region, start_date=timezone.localdate(), status="active")
        deployment = Deployment.objects.create(
            site=site,
            shift=shift,
            shift_coverage="day",
            start_date=timezone.localdate(),
            status="active",
        )
        attendance = Attendance.objects.create(
            deployment=deployment,
            site=site,
            shift=shift,
            scheduled_guard=supervisor,
            attended_guard=supervisor,
            present=True,
            employee=supervisor,
            date=timezone.localdate(),
            time_in=shift.start_time,
            time_out=shift.end_time,
        )
        _fin13b_verify(attendance)
        salary = supervisor.salary
        salary.update_basic_salary()

        self.assertFalse(supervisor.uses_fixed_monthly_salary)
        self.assertEqual(salary.shifts_worked, 1)
        self.assertEqual(salary.cumulative_shifts_worked, 1)
        self.assertEqual(salary.basic_salary, Decimal("30000.00"))
        self.assertEqual(salary.overtime_pay, Decimal("0.00"))

    def test_attendance_paid_staff_use_latest_attendance_month(self):
        region = Region.objects.create(region_name="July Payroll Region")
        site = Site.objects.create(
            region=region,
            site_name="July Payroll Site",
            site_address="Kampala",
            day_shift_guards=1,
            night_shift_guards=0,
        )
        shift = Shift.objects.create(start_time=time(7, 0), end_time=time(18, 0), hours_per_shift=0)
        guard = self.make_employee("JulyPayrollGuard", "guard")
        DeploymentArea.objects.create(employee=guard, region=region, start_date=date(2026, 7, 1), status="active")
        deployment = Deployment.objects.create(
            site=site,
            shift=shift,
            shift_coverage="day",
            start_date=date(2026, 7, 1),
            status="active",
        )
        attendance = Attendance.objects.create(
            deployment=deployment,
            site=site,
            shift=shift,
            scheduled_guard=guard,
            attended_guard=guard,
            present=True,
            employee=guard,
            date=date(2026, 7, 15),
            time_in=shift.start_time,
            time_out=shift.end_time,
        )
        _fin13b_verify(attendance)
        salary = guard.salary
        salary.update_basic_salary()

        self.assertEqual(salary.period_start_date, date(2026, 7, 1))
        self.assertEqual(salary.period_end_date, date(2026, 7, 31))
        self.assertEqual(salary.shifts_worked, 1)
        self.assertEqual(salary.basic_salary, guard.daily_rate)
        self.assertEqual(salary.net_pay, salary.gross_pay - salary.total_deductions)

    def test_attendance_save_processes_payroll_and_payslip(self):
        region = Region.objects.create(region_name="Attendance Payroll Region")
        site = Site.objects.create(
            region=region,
            site_name="Attendance Payroll Site",
            site_address="Kampala",
            day_shift_guards=1,
            night_shift_guards=0,
        )
        shift = Shift.objects.create(start_time=time(7, 0), end_time=time(18, 0), hours_per_shift=0)
        guard = self.make_employee("AttendancePayrollGuard", "guard")
        DeploymentArea.objects.create(employee=guard, region=region, start_date=date(2026, 9, 1), status="active")
        Advance.objects.create(
            employee=guard,
            amount_requested=Decimal("100000.00"),
            approval_status="approved",
            disbursement_date=date(2026, 9, 1),
            status="disbursed",
        )
        deployment = Deployment.objects.create(
            site=site,
            shift=shift,
            shift_coverage="day",
            start_date=date(2026, 9, 1),
            status="active",
        )

        attendance = Attendance.objects.create(
            deployment=deployment,
            site=site,
            shift=shift,
            scheduled_guard=guard,
            attended_guard=guard,
            present=True,
            employee=guard,
            date=date(2026, 9, 18),
            time_in=shift.start_time,
            time_out=shift.end_time,
        )
        _fin13b_verify(attendance)

        salary = Salary.objects.get(employee=guard)
        expected_recovery = (salary.gross_pay * Decimal("0.33")).quantize(Decimal("0.01"))
        self.assertEqual(salary.shifts_worked, 1)
        self.assertEqual(salary.basic_salary, guard.daily_rate)
        self.assertEqual(salary.advance_recovery, expected_recovery)
        self.assertEqual(salary.net_pay, salary.gross_pay - salary.total_deductions)

        from enterprise.models import Organization
        from django.test import Client as TestClient
        from django.contrib.auth import get_user_model
        # An ordinary staff account needs both tenant-scoped view permissions.
        reader = get_user_model().objects.create_user(username="payroll-payslip", is_staff=True)
        self.client.force_login(reader)
        local_url = f"/salaries/{salary.pk}/payslip/"
        local_pdf = local_url + "pdf/"
        for url in (local_url, local_pdf):
            self.assertEqual(self.client.get(url).status_code, 403)
        _fin13b_grant(reader, ("view_employee", "view_salary"))
        foreign_org = Organization.objects.create(
            code="FIN13E-FOREIGN", name="FIN13E foreign tenant", is_active=True)
        foreign = Employee.objects.create(
            organization=foreign_org, first_name="Foreign", last_name="Payslip",
            date_of_birth=date(1990, 1, 1), gender="M", phone_number="0799000011",
            email="foreign-payslip@example.test", address="Synthetic",
            national_id="FIN13E-FOREIGN", hire_date=date(2024, 1, 1),
            role="guard", status="active")
        foreign_salary = Salary.objects.get(employee=foreign)
        foreign_url = f"/salaries/{foreign_salary.pk}/payslip/"
        before = list(Salary.objects.order_by("pk").values())
        advances = list(Advance.objects.order_by("pk").values())
        response = self.client.get(local_url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Payslip")
        self.assertContains(response, guard.employee_number)
        self.assertNotContains(response, foreign.employee_number)
        self.assertIn("no-store", response["Cache-Control"])
        pdf_response = self.client.get(local_pdf)
        self.assertEqual(pdf_response.status_code, 200)
        self.assertEqual(pdf_response["Content-Type"], "application/pdf")
        self.assertTrue(pdf_response.content.startswith(b"%PDF-"))
        self.assertIn("no-store", pdf_response["Cache-Control"])
        for url in (foreign_url, foreign_url + "pdf/"):
            self.assertEqual(self.client.get(url).status_code, 403)
            self.assertEqual(self.client.get(url, {"organization_id": guard.organization_id}).status_code, 403)
        for url in (local_url, local_pdf):
            self.assertEqual(self.client.get(url, {"organization_id": foreign_org.pk}).status_code, 403)
            self.assertEqual(self.client.post(url).status_code, 405)
        unscoped = TestClient()
        admin = get_user_model().objects.create_superuser(username="fin13e-unscoped-admin", password=None)
        unscoped.force_login(admin)
        for url in (local_url, local_pdf):
            self.assertEqual(unscoped.get(url).status_code, 403)
        self.assertEqual(list(Salary.objects.order_by("pk").values()), before)
        self.assertEqual(list(Advance.objects.order_by("pk").values()), advances)

    def test_roster_attendance_uses_deployment_guards_for_payroll(self):
        region = Region.objects.create(region_name="Roster Payroll Region")
        site = Site.objects.create(
            region=region,
            site_name="Roster Payroll Site",
            site_address="Kampala",
            day_shift_guards=1,
            night_shift_guards=0,
        )
        shift = Shift.objects.create(start_time=time(7, 0), end_time=time(18, 0), hours_per_shift=0)
        guard = self.make_employee("RosterPayrollGuard", "guard")
        DeploymentArea.objects.create(employee=guard, region=region, start_date=date(2026, 9, 1), status="active")
        deployment = Deployment.objects.create(
            site=site,
            shift=shift,
            shift_coverage="day",
            start_date=date(2026, 9, 1),
            status="active",
        )
        deployment.day_guards.add(guard)

        _fin13b_record_client(self.client, site)
        response = self.client.get(f"/attendance/?site={site.pk}&mark_date=2026-09-18")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, guard.employee_number_name)

        row_key = f"{deployment.pk}_day_{guard.pk}"
        response = self.client.post("/attendance/", data={
            "site": site.pk,
            "mark_date": "2026-09-18",
            "row_key": row_key,
            f"deployment_id_{row_key}": deployment.pk,
            f"scheduled_guard_id_{row_key}": guard.pk,
            f"shift_type_{row_key}": "day",
            f"present_{row_key}": "on",
            f"attended_guard_{row_key}": guard.pk,
            f"reason_{row_key}": "",
        })

        self.assertEqual(response.status_code, 302)
        attendance = Attendance.objects.filter(scheduled_guard=guard, date=date(2026, 9, 18)).first()
        self.assertIsNotNone(attendance)
        self.assertTrue(attendance.present)
        self.assertEqual(attendance.verification_status, "pending")
        attendance = _fin13b_verify(attendance)
        self.assertTrue(attendance.is_payable_shift)
        salary = Salary.objects.get(employee=guard)
        self.assertEqual(salary.shifts_worked, 1)
        self.assertEqual(salary.basic_salary, guard.daily_rate)

    def test_administrator_salary_is_fixed_not_attendance_based(self):
        administrator = self.make_employee("AdminFixed", "administrator")
        salary = administrator.salary
        salary.update_basic_salary()

        self.assertTrue(administrator.uses_fixed_monthly_salary)
        self.assertEqual(administrator.department, "admin")
        self.assertEqual(salary.basic_salary, Decimal("780000.00"))

    def test_loan_medical_and_salary_advance_reduce_net_pay(self):
        employee = self.make_employee("DeductionStaff", "administrator")
        salary = employee.salary
        PayrollDeduction.objects.create(employee=employee, category="loan", description="Staff loan", amount=Decimal("50000.00"), start_date=timezone.localdate())
        PayrollDeduction.objects.create(employee=employee, category="medical", description="Medical bill", amount=Decimal("25000.00"), start_date=timezone.localdate())
        Advance.objects.create(
            employee=employee,
            amount_requested=Decimal("100000.00"),
            approval_status="approved",
            disbursement_date=timezone.localdate(),
            status="disbursed",
        )
        salary.update_basic_salary()
        salary.save(update_fields=["basic_salary", "overtime_pay", "updated_at"])
        salary.recover_advances()

        self.assertEqual(salary.loan_deduction, Decimal("50000.00"))
        self.assertEqual(salary.medical_deduction, Decimal("25000.00"))
        self.assertEqual(salary.advance_recovery, Decimal("100000.00"))

    def test_approved_pending_salary_advance_is_recovered_and_shown_on_payslip(self):
        employee = self.make_employee("AdvancePayslip", "administrator")
        salary = employee.salary
        advance = Advance.objects.create(
            employee=employee,
            amount_requested=Decimal("150000.00"),
            approval_status="approved",
            disbursement_date=timezone.localdate(),
            status="pending",
        )

        salary.recover_advances()
        self.assertEqual(salary.advance_recovery, Decimal("0.00"))
        self.assertFalse(advance.recoveries.exists())
        advance.status = "disbursed"
        advance.save(update_fields=["status"])
        salary.recover_advances()

        self.assertEqual(salary.advance_recovery, min(advance.amount_requested, salary.advance_recovery_limit))
        self.assertIn(advance, employee.advances.filter(approval_status="approved"))

        context = salary_payslip_context(salary)
        self.assertIn("Advance Recovery", [label for label, _ in context["deductions"]])
        self.assertEqual(context["advance_balance"], salary.ledger_advance_balance)

    def test_paye_uses_july_2026_resident_rates(self):
        employee = self.make_employee("PayeStaff", "administrator")
        salary = employee.salary
        salary.allowances = Decimal("0.00")
        salary.bonus = Decimal("0.00")
        salary.deductions = Decimal("0.00")
        salary.basic_salary = Decimal("500000.00")
        salary.overtime_pay = Decimal("0.00")

        self.assertEqual(salary.paye_tax_year_basis, "Uganda resident PAYE rates effective 1 July 2026")
        self.assertEqual(salary.paye, Decimal("38250.00"))
        self.assertEqual(salary.total_deductions, salary.deductions + salary.staff_deductions + salary.advance_recovery + salary.nssf_employee + salary.paye)
        self.assertEqual(salary.net_pay, salary.gross_pay - salary.total_deductions)













class PurchaseOrderLpoReportTests(TestCase):
    def test_lpo_report_renders_supplier_purchase_order(self):
        preparer = Employee.objects.create(
            organization=_fin13_fixture_org(),
            first_name="Procurement",
            last_name="Officer",
            date_of_birth=date(1990, 1, 1),
            gender="F",
            phone_number="0788000001",
            email="procurement@example.com",
            address="Kampala",
            national_id="NIN-LPO-PREP",
            hire_date=date(2024, 1, 1),
            role="finance_officer",
            department="finance",
            status="active",
        )
        supplier = Supplier.objects.create(
            supplier_name="Office Supplies Ltd",
            contact_person="Jane Supplier",
            phone_number="0700000001",
            email="supplier@example.com",
            address="Kampala Road",
            tax_identification_number="TIN123",
        )
        requisition = ProcurementRequisition.objects.create(
            title="Office stationery",
            category="admin",
            description="Procure stationery for operations office",
            requested_by=preparer,
            approval_assigned_to=preparer,
            preferred_supplier=supplier,
            department="admin",
            required_date=date(2026, 8, 15),
            estimated_amount=Decimal("150000.00"),
            status="approved",
        )
        purchase_order = PurchaseOrder.objects.create(
            requisition=requisition,
            supplier=supplier,
            order_date=date(2026, 7, 29),
            expected_delivery_date=date(2026, 8, 15),
            subtotal_amount=Decimal("100000.00"),
            tax_amount=Decimal("18000.00"),
            payment_terms="net_15",
            status="issued",
            prepared_by=preparer,
            notes="Deliver to head office.",
        )

        login_test_staff(self.client)
        response = self.client.get(f"/purchase-orders/{purchase_order.pk}/lpo/")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "LOCAL PURCHASE ORDER")
        self.assertContains(response, purchase_order.po_number)
        self.assertContains(response, "Office Supplies Ltd")
        self.assertContains(response, "Print LPO")

class ProcurementApiTests(TestCase):
    def setUp(self):
        self.preparer = Employee.objects.create(
            organization=_fin13_fixture_org(),
            first_name="Api",
            last_name="Officer",
            date_of_birth=date(1990, 1, 1),
            gender="F",
            phone_number="0788000099",
            email="api-officer@example.com",
            address="Kampala",
            national_id="NIN-API-PREP",
            hire_date=date(2024, 1, 1),
            role="finance_officer",
            department="finance",
            status="active",
        )
        self.supplier = Supplier.objects.create(
            supplier_name="Api Supplies Ltd",
            contact_person="Api Contact",
            phone_number="0700000099",
            email="api-supplier@example.com",
            address="Industrial Area",
            tax_identification_number="TIN-API",
        )
        self.requisition = ProcurementRequisition.objects.create(
            title="API stationery",
            category="admin",
            description="Procure stationery through API test",
            requested_by=self.preparer,
            approval_assigned_to=self.preparer,
            preferred_supplier=self.supplier,
            department="admin",
            required_date=date(2026, 8, 20),
            estimated_amount=Decimal("200000.00"),
            status="approved",
        )
        self.purchase_order = PurchaseOrder.objects.create(
            requisition=self.requisition,
            supplier=self.supplier,
            order_date=date(2026, 7, 29),
            expected_delivery_date=date(2026, 8, 20),
            subtotal_amount=Decimal("120000.00"),
            tax_amount=Decimal("21600.00"),
            payment_terms="net_15",
            status="issued",
            prepared_by=self.preparer,
        )
        login_test_staff(self.client)

    def test_procurement_api_index_returns_modules(self):
        response = self.client.get("/api/procurement/")

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["api"], "procurement")
        self.assertEqual(payload["version"], "1.1")
        self.assertIn("purchase-orders", {module["name"] for module in payload["modules"]})

    def test_procurement_api_list_supports_search_fields_and_pagination(self):
        response = self.client.get("/api/procurement/suppliers/?q=Api&page_size=1&fields=supplier_name,status")

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["pagination"]["page_size"], 1)
        self.assertEqual(payload["pagination"]["count"], 1)
        self.assertEqual(payload["results"][0]["attributes"]["supplier_name"], "Api Supplies Ltd")
        self.assertIn("status", payload["results"][0]["attributes"])

    def test_purchase_order_api_detail_includes_lpo_report_link(self):
        response = self.client.get(f"/api/procurement/purchase-orders/{self.purchase_order.pk}/")

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["result"]["id"], self.purchase_order.pk)
        self.assertIn("lpo_report", payload["result"]["links"])
        self.assertIn(f"/purchase-orders/{self.purchase_order.pk}/lpo/", payload["result"]["links"]["lpo_report"])

class FinancePayoutApiTests(TestCase):
    def setUp(self):
        self.employee = Employee.objects.create(
            organization=_fin13_fixture_org(),
            first_name="Payout",
            last_name="Officer",
            date_of_birth=date(1990, 1, 1),
            gender="F",
            phone_number="0777000001",
            email="payout@example.com",
            address="Kampala",
            national_id="NIN-PAYOUT-EMP",
            hire_date=date(2024, 1, 1),
            role="finance_officer",
            department="finance",
            status="active",
            payout_method="mobile_money",
            mobile_money_provider="MTN Mobile Money",
            mobile_money_number="0777000001",
        )
        self.salary = self.employee.salary
        self.salary.allowances = Decimal("50000.00")
        self.salary.save()
        login_test_staff(self.client)

    def test_payout_api_index_lists_batches(self):
        response = self.client.get("/api/payouts/")

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["api"], "finance-payouts")
        self.assertIn("salaries", {batch["name"] for batch in payload["batches"]})
        self.assertIn("client-payments", {batch["name"] for batch in payload["batches"]})

    def test_salary_payout_api_returns_mobile_money_ready_record(self):
        response = self.client.get("/api/payouts/salaries/?method=mobile_money&ready=true")

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertGreaterEqual(payload["pagination"]["count"], 1)
        record = next(item for item in payload["results"] if item["id"] == self.salary.pk)
        self.assertEqual(record["channel"], "mobile_money")
        self.assertTrue(record["ready_for_export"])
        self.assertEqual(record["mobile_money"]["provider"], "MTN Mobile Money")
        self.assertEqual(record["mobile_money"]["number"], "0777000001")

    def test_client_payment_api_returns_inbound_bank_reference(self):
        client = Client.objects.create(
            client_name="Bank Client Ltd",
            contact_person="Client Contact",
            phone_number="0312000000",
            email="client@example.com",
            address="Kampala",
        )
        invoice = Invoice.objects.create(
            client=client,
            invoice_date=date(2026, 7, 1),
            due_date=date(2026, 7, 31),
            total_amount=Decimal("250000.00"),
            status="sent",
        )
        payment = Payment.objects.create(
            invoice=invoice,
            payment_date=date(2026, 7, 29),
            amount=Decimal("250000.00"),
            payment_method="bank_transfer",
            transaction_ref="BANK-REF-001",
        )

        response = self.client.get("/api/payouts/client-payments/?method=bank_transfer&ready=true")

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        record = next(item for item in payload["results"] if item["id"] == payment.pk)
        self.assertEqual(record["direction"], "inbound")
        self.assertEqual(record["reference"], "BANK-REF-001")
        self.assertTrue(record["ready_for_export"])

class ProcurementDashboardTests(TestCase):
    def test_procurement_dashboard_uses_common_workflow(self):
        login_test_staff(self.client)

        response = self.client.get("/procurement/")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "New Request")
        self.assertContains(response, "Record Quote")
        self.assertContains(response, "Create LPO")
        self.assertContains(response, "To Approve")
        self.assertContains(response, "Registers")

class ProcurementApprovalPrefillTests(TestCase):
    def test_dashboard_approve_prefills_pending_requisition(self):
        approver = Employee.objects.create(
            organization=_fin13_fixture_org(),
            first_name="Approval",
            last_name="Officer",
            date_of_birth=date(1990, 1, 1),
            gender="F",
            phone_number="0788555001",
            email="approval@example.com",
            address="Kampala",
            national_id="NIN-APPROVAL-PREFILL",
            hire_date=date(2024, 1, 1),
            role="finance_officer",
            department="finance",
            status="active",
        )
        supplier = Supplier.objects.create(supplier_name="Prefill Supplier", phone_number="0700555001")
        requisition = ProcurementRequisition.objects.create(
            title="Prefill uniforms",
            category="admin",
            description="Procure uniforms for deployment staff",
            requested_by=approver,
            approval_assigned_to=approver,
            preferred_supplier=supplier,
            department="admin",
            required_date=date(2026, 8, 20),
            estimated_amount=Decimal("300000.00"),
            status="submitted",
        )
        login_test_staff(self.client)

        dashboard_response = self.client.get("/procurement/")
        approval_response = self.client.get(f"/procurement-approvals/add/?requisition={requisition.pk}")

        self.assertContains(dashboard_response, f"/procurement-approvals/add/?requisition={requisition.pk}")
        self.assertContains(approval_response, "Prefill uniforms")
        self.assertContains(approval_response, "300,000.00")
        self.assertContains(approval_response, f'value="{requisition.pk}" selected')


class ProcurementRequestSaveTests(TestCase):
    def test_request_submission_auto_fills_requester_and_saves(self):
        requester = Employee.objects.create(
            organization=_fin13_fixture_org(),
            first_name="Request",
            last_name="Submitter",
            date_of_birth=date(1990, 1, 1),
            gender="F",
            phone_number="0788555111",
            email="request-submitter@example.com",
            address="Kampala",
            national_id="NIN-REQUEST-SUBMITTER",
            hire_date=date(2024, 1, 1),
            role="finance_officer",
            department="finance",
            status="active",
        )
        approver = Employee.objects.create(
            organization=_fin13_fixture_org(),
            first_name="Request",
            last_name="Approver",
            date_of_birth=date(1990, 1, 1),
            gender="M",
            phone_number="0788555222",
            email="request-approver@example.com",
            address="Kampala",
            national_id="NIN-REQUEST-APPROVER",
            hire_date=date(2024, 1, 1),
            role="finance_officer",
            department="finance",
            status="active",
        )
        supplier = Supplier.objects.create(supplier_name="Request Save Supplier", phone_number="0700555111")
        user = login_test_staff(self.client, "request-submitter")
        user.email = requester.email
        user.save(update_fields=["email"])

        response = self.client.post("/procurement-requisitions/add/", {
            "records-TOTAL_FORMS": "1",
            "records-INITIAL_FORMS": "0",
            "records-MIN_NUM_FORMS": "0",
            "records-MAX_NUM_FORMS": "1000",
            "records-0-budget": "",
            "records-0-title": "Save patrol radios",
            "records-0-category": "equipment",
            "records-0-description": "Procure radios for patrol supervisors.",
            "records-0-approval_assigned_to": str(approver.pk),
            "records-0-viewer": "",
            "records-0-preferred_supplier": str(supplier.pk),
            "records-0-department": "operations",
            "records-0-required_date": "2026-10-15",
            "records-0-estimated_amount": "450000.00",
            "records-0-justification": "Improve patrol response.",
        })

        self.assertEqual(response.status_code, 302)
        requisition = ProcurementRequisition.objects.get(title="Save patrol radios")
        self.assertEqual(requisition.requested_by, requester)
        self.assertEqual(requisition.status, "submitted")
        self.assertTrue(
            ProcurementNotification.objects.filter(
                recipient=approver,
                notification_type="requisition_submitted",
                related_object_id=requisition.pk,
            ).exists()
        )


class ProcurementNotificationAutomationTests(TestCase):
    def setUp(self):
        self.approver = Employee.objects.create(
            organization=_fin13_fixture_org(),
            first_name="Auto",
            last_name="Approver",
            date_of_birth=date(1990, 1, 1),
            gender="F",
            phone_number="0788999001",
            email="auto-procurement@example.com",
            address="Kampala",
            national_id="NIN-AUTO-PROCUREMENT",
            hire_date=date(2024, 1, 1),
            role="finance_officer",
            department="finance",
            status="active",
        )
        self.supplier = Supplier.objects.create(
            supplier_name="Automated Workflow Supplier",
            phone_number="0700999001",
            bank_name="Test Bank",
            bank_account_name="Automated Workflow Supplier",
            bank_account_number="123456789",
        )
        self.requisition = ProcurementRequisition.objects.create(
            title="Automated procurement package",
            category="admin",
            description="Procurement request to test full notification automation.",
            requested_by=self.approver,
            approval_assigned_to=self.approver,
            viewer=self.approver,
            preferred_supplier=self.supplier,
            department="admin",
            required_date=timezone.localdate() + timedelta(days=14),
            estimated_amount=Decimal("250000.00"),
            status="submitted",
        )
        self.user = login_test_staff(self.client, "auto-procurement")
        self.user.email = self.approver.email
        self.user.save(update_fields=["email"])

    def post_notification_action(self, notification_type, action):
        notification = ProcurementNotification.objects.get(
            recipient=self.approver,
            notification_type=notification_type,
            related_model="procurementrequisition",
            related_object_id=self.requisition.pk,
        )
        response = self.client.post(reverse("webroaster:procurement_notification_action", args=[notification.pk, action]))
        self.assertEqual(response.status_code, 302)
        notification.refresh_from_db()
        self.assertEqual(notification.status, "read")

    def test_notification_buttons_advance_procurement_to_supplier_payment(self):
        dashboard_response = self.client.get("/procurement/")
        self.assertContains(dashboard_response, "Workflow Notifications")
        self.assertContains(dashboard_response, "Approve")

        self.post_notification_action("requisition_submitted", "approve_request")
        self.requisition.refresh_from_db()
        self.assertEqual(self.requisition.status, "supplier_contacted")
        self.assertEqual(self.requisition.approved_amount, Decimal("250000.00"))

        self.post_notification_action("supplier_contacted", "create_lpo")
        purchase_order = PurchaseOrder.objects.get(requisition=self.requisition)
        self.assertEqual(purchase_order.status, "issued")
        self.assertEqual(purchase_order.total_amount, Decimal("250000.00"))
        self.assertEqual(SupplierProformaInvoice.objects.get(requisition=self.requisition).status, "accepted")

        self.post_notification_action("lpo_generated", "receive_goods")
        grn = GoodsReceivedNote.objects.get(purchase_order=purchase_order)
        self.assertEqual(grn.status, "accepted")

        self.post_notification_action("goods_received", "approve_invoice")
        invoice = SupplierInvoice.objects.get(purchase_order=purchase_order)
        self.assertEqual(invoice.status, "approved")
        payment = invoice.payments.get()
        self.assertEqual(payment.amount, Decimal("250000.00"))
        self.assertEqual(payment.approval_status, "pending")

        self.post_notification_action("payment_initiated", "pay_supplier")
        payment.refresh_from_db()
        invoice.refresh_from_db()
        self.assertEqual(payment.approval_status, "approved")
        self.assertEqual(payment.payment_status, "paid")
        self.assertEqual(invoice.status, "paid")
        self.assertEqual(invoice.amount_paid, Decimal("250000.00"))




class SupplierPaymentApprovedAmountTests(TestCase):
    def make_procurement_chain(self):
        approver = Employee.objects.create(
            organization=_fin13_fixture_org(),
            first_name="Pay",
            last_name="Approver",
            date_of_birth=date(1990, 1, 1),
            gender="F",
            phone_number="0788666001",
            email="pay-approver@example.com",
            address="Kampala",
            national_id="NIN-PAY-APPROVER",
            hire_date=date(2024, 1, 1),
            role="finance_officer",
            department="finance",
            status="active",
        )
        supplier = Supplier.objects.create(supplier_name="Approved Amount Supplier", phone_number="0700666001")
        requisition = ProcurementRequisition.objects.create(
            title="Approved amount purchase",
            category="admin",
            description="Procurement approved below invoice amount",
            requested_by=approver,
            approval_assigned_to=approver,
            preferred_supplier=supplier,
            department="admin",
            required_date=date(2026, 8, 20),
            estimated_amount=Decimal("500000.00"),
            status="submitted",
        )
        ProcurementApproval.objects.create(
            requisition=requisition,
            approved_by=approver,
            decision="approved",
            approved_amount=Decimal("300000.00"),
            comments="Approve partial amount.",
        )
        purchase_order = PurchaseOrder.objects.create(
            requisition=requisition,
            supplier=supplier,
            order_date=date(2026, 7, 29),
            expected_delivery_date=date(2026, 8, 20),
            subtotal_amount=Decimal("500000.00"),
            tax_amount=Decimal("0.00"),
            payment_terms="net_15",
            status="issued",
            prepared_by=approver,
        )
        grn = GoodsReceivedNote.objects.create(
            purchase_order=purchase_order,
            received_date=date(2026, 8, 1),
            received_by=approver,
            quantity_summary="All items received",
            status="accepted",
        )
        return approver, supplier, requisition, purchase_order, grn

    def test_approved_supplier_invoice_creates_payment_for_requisition_approved_amount(self):
        approver, supplier, _requisition, purchase_order, grn = self.make_procurement_chain()

        invoice = SupplierInvoice.objects.create(
            invoice_number="SUP-APPROVED-001",
            purchase_order=purchase_order,
            goods_received_note=grn,
            supplier=supplier,
            invoice_date=date(2026, 8, 2),
            due_date=date(2026, 8, 20),
            subtotal_amount=Decimal("500000.00"),
            tax_amount=Decimal("0.00"),
            status="approved",
            approved_by=approver,
        )

        payment = invoice.payments.get()
        self.assertEqual(invoice.approved_payable_amount, Decimal("300000.00"))
        self.assertEqual(payment.amount, Decimal("300000.00"))

    def test_pending_payment_syncs_to_requisition_approved_amount_when_paid(self):
        approver, supplier, _requisition, purchase_order, grn = self.make_procurement_chain()
        invoice = SupplierInvoice.objects.create(
            invoice_number="SUP-APPROVED-002",
            purchase_order=purchase_order,
            goods_received_note=grn,
            supplier=supplier,
            invoice_date=date(2026, 8, 2),
            due_date=date(2026, 8, 20),
            subtotal_amount=Decimal("500000.00"),
            tax_amount=Decimal("0.00"),
            status="approved",
            approved_by=approver,
        )
        payment = invoice.payments.get()
        SupplierPayment.objects.filter(pk=payment.pk).update(amount=Decimal("500000.00"))
        payment.refresh_from_db()
        payment.approval_status = "approved"
        payment.approved_by = approver
        payment.paid_by = approver
        payment.save()

        payment.refresh_from_db()
        self.assertEqual(payment.amount, Decimal("300000.00"))
        self.assertEqual(payment.payment_status, "paid")


class SupplierProformaValidationTests(TestCase):
    def test_over_approved_amount_returns_form_error_without_crashing(self):
        approver = Employee.objects.create(
            organization=_fin13_fixture_org(),
            first_name="Proforma",
            last_name="Approver",
            date_of_birth=date(1990, 1, 1),
            gender="F",
            phone_number="0788777001",
            email="proforma-approver@example.com",
            address="Kampala",
            national_id="NIN-PROFORMA-APPROVER",
            hire_date=date(2024, 1, 1),
            role="finance_officer",
            department="finance",
            status="active",
        )
        supplier = Supplier.objects.create(supplier_name="Over Limit Supplier", phone_number="0700777001")
        requisition = ProcurementRequisition.objects.create(
            title="Limited purchase",
            category="admin",
            description="Supplier quote should not exceed approved amount",
            requested_by=approver,
            approval_assigned_to=approver,
            preferred_supplier=supplier,
            department="admin",
            required_date=date(2026, 8, 20),
            estimated_amount=Decimal("500000.00"),
            status="submitted",
        )
        ProcurementApproval.objects.create(
            requisition=requisition,
            approved_by=approver,
            decision="approved",
            approved_amount=Decimal("300000.00"),
        )
        requisition.mark_supplier_contacted()
        item = SupplierProformaItemPrice.objects.create(
            item_name="Uniform Set",
            unit_price=Decimal("120000.00"),
            tax_rate=Decimal("18.00"),
            discount_allowed=False,
            active=True,
        )
        login_test_staff(self.client)

        response = self.client.post("/supplier-proformas/add/?popup=1", {
            "requisition": str(requisition.pk),
            "supplier": str(supplier.pk),
            "proforma_date": "2026-07-29",
            "valid_until": "2026-07-31",
            "supplier_reference": "",
            "status": "accepted",
            "proforma_items-TOTAL_FORMS": "1",
            "proforma_items-INITIAL_FORMS": "0",
            "proforma_items-MIN_NUM_FORMS": "0",
            "proforma_items-MAX_NUM_FORMS": "1000",
            "proforma_items-0-item_id": "",
            "proforma_items-0-proforma": "",
            "proforma_items-0-catalog_item": str(item.pk),
            "proforma_items-0-quantity": "4",
            "proforma_items-0-unit_price": "120000.00",
            "proforma_items-0-discount_amount": "0.00",
            "proforma_items-0-tax_rate": "18.00",
        })

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "exceeds the approved requisition amount")
        self.assertEqual(SupplierProformaInvoice.objects.count(), 0)
        self.assertEqual(PurchaseOrder.objects.count(), 0)


class PasswordManagementTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.admin = User.objects.create_superuser(
            username="system-admin",
            email="admin@example.com",
            password="Admin-Password-2026!",
        )
        self.staff_user = User.objects.create_user(
            username="staff-user",
            email="staff@example.com",
            password="Old-Password-2026!",
            is_staff=True,
            is_active=False,
        )

    def test_superuser_can_open_password_management(self):
        self.client.force_login(self.admin)

        response = self.client.get(reverse("webroaster:password_management"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Password Management")
        self.assertContains(response, "Create Client Portal Account")
        self.assertContains(response, "secure password-setup link")
        self.assertContains(response, "chooses a password")
        self.assertContains(response, "Set temporary password")
        self.assertContains(response, "Confirm temporary password")
        self.assertNotContains(response, 'name="temporary_password"')
        self.assertNotContains(response, 'name="confirm_temporary_password"')
        self.assertContains(response, "staff-user")

    @override_settings(
        EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
        EMAIL_HOST="smtp.example.test",
    )
    def test_superuser_creates_client_account_with_password_setup_link(self):
        client_record = Client.objects.create(
            client_name="Portal Customer",
            contact_person="Portal Contact",
            phone_number="0700000191",
            email="portal-contact@example.com",
            address="Kampala",
        )
        staff_user = get_user_model().objects.create_user(
            username="portal-contact-staff",
            email=client_record.email,
            password="Staff-Password-2026!",
            is_staff=True,
        )
        self.client.force_login(self.admin)

        response = self.client.post(
            reverse("webroaster:password_management"),
            {
                "action": "create_client_account",
                "client": client_record.pk,
            },
            follow=True,
        )

        self.assertRedirects(response, reverse("webroaster:password_management"))
        client_user = get_user_model().objects.get(
            email=client_record.email,
            client_access__client=client_record,
        )
        self.assertNotEqual(client_user.pk, staff_user.pk)
        self.assertFalse(client_user.is_staff)
        self.assertFalse(client_user.is_superuser)
        self.assertFalse(client_user.has_usable_password())
        self.assertTrue(
            ClientUserAccess.objects.filter(
                user=client_user,
                client=client_record,
                is_active=True,
                can_view_all_contracts=True,
                can_view_service_reports=True,
                can_view_invoices=True,
            ).exists()
        )
        self.assertFalse(staff_user.client_access.exists())
        self.assertContains(response, "password setup link was sent")
        self.assertNotContains(response, "Temporary password:")
        self.assertContains(response, "Setup required")
        self.assertContains(response, client_record.client_name)
        self.assertContains(response, "Client portal")
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("client portal account has been created", mail.outbox[0].body)
        link = next(line for line in mail.outbox[0].body.splitlines() if line.startswith("http"))
        set_password_response = self.client.post(
            link,
            {
                "new_password1": "S3cure-Client-Password-2026!",
                "new_password2": "S3cure-Client-Password-2026!",
            },
        )
        self.assertRedirects(set_password_response, reverse("webroaster:client_portal_login"))
        client_user.refresh_from_db()
        self.assertTrue(client_user.check_password("S3cure-Client-Password-2026!"))
        self.assertFalse(client_user.password_profile.force_password_change)

    @override_settings(EMAIL_HOST="smtp.example.test")
    @patch("webroaster.accounts.send_mail", side_effect=ConnectionRefusedError)
    def test_client_account_remains_unusable_when_setup_email_fails(self, _send_mail):
        client_record = Client.objects.create(
            client_name="Mail Failure Client",
            contact_person="Portal Contact",
            phone_number="0700000192",
            email="portal.mail.failure@example.com",
            address="Kampala",
        )
        self.client.force_login(self.admin)

        response = self.client.post(
            reverse("webroaster:password_management"),
            {
                "action": "create_client_account",
                "client": client_record.pk,
            },
            follow=True,
        )

        self.assertContains(response, "password setup link could not be emailed")
        self.assertContains(response, "Send password setup link")
        client_user = get_user_model().objects.get(
            email=client_record.email,
            client_access__client=client_record,
        )
        self.assertFalse(client_user.has_usable_password())
        _send_mail.side_effect = None
        _send_mail.return_value = 1
        resend_response = self.client.post(
            reverse("webroaster:password_management_action", args=[client_user.pk]),
            {"action": "reset_password"},
            follow=True,
        )
        self.assertContains(resend_response, "password setup link was sent")
        self.assertEqual(_send_mail.call_count, 2)

    @override_settings(
        EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
        EMAIL_HOST="smtp.example.test",
    )
    def test_superuser_can_activate_and_send_password_reset_link(self):
        self.client.force_login(self.admin)

        activate_response = self.client.post(
            reverse("webroaster:password_management_action", args=[self.staff_user.pk]),
            {"action": "activate"},
        )
        self.assertRedirects(activate_response, reverse("webroaster:password_management"))
        self.staff_user.refresh_from_db()
        self.assertTrue(self.staff_user.is_active)

        reset_response = self.client.post(
            reverse("webroaster:password_management_action", args=[self.staff_user.pk]),
            {
                "action": "reset_password",
                "new_password": "New-Password-2026!",
                "confirm_password": "New-Password-2026!",
            },
        )
        self.assertRedirects(reset_response, reverse("webroaster:password_management"))
        self.staff_user.refresh_from_db()
        self.assertFalse(self.staff_user.check_password("New-Password-2026!"))
        self.assertEqual(len(mail.outbox), 1)
        link = next(
            line for line in mail.outbox[0].body.splitlines() if line.startswith("http")
        )
        token = link.rstrip("/").split("/")[-1]
        self.assertEqual(self.client.get(link).status_code, 200)
        response = self.client.post(
            link,
            {
                "new_password1": "S3cure-New-Password-2026!",
                "new_password2": "S3cure-New-Password-2026!",
            },
        )
        self.assertRedirects(response, reverse("webroaster:login"))
        self.staff_user.refresh_from_db()
        self.assertTrue(self.staff_user.check_password("S3cure-New-Password-2026!"))
        self.assertTrue(
            AuditLog.objects.filter(path="/staff/set-password/[redacted]/").exists()
        )
        self.assertFalse(AuditLog.objects.filter(path__contains=token).exists())

    def test_admin_temporary_password_requires_change_at_first_staff_login(self):
        self.staff_user.is_active = True
        self.staff_user.save(update_fields=["is_active"])
        temporary_password = "Staff-Temporary-Password-2026!"
        self.client.force_login(self.admin)

        invalid_response = self.client.post(
            reverse("webroaster:password_management_action", args=[self.staff_user.pk]),
            {
                "action": "set_temporary_password",
                "new_password1": "123",
                "new_password2": "123",
            },
            follow=True,
        )
        self.assertContains(invalid_response, "Temporary password was not set")
        self.staff_user.refresh_from_db()
        self.assertTrue(self.staff_user.check_password("Old-Password-2026!"))

        response = self.client.post(
            reverse("webroaster:password_management_action", args=[self.staff_user.pk]),
            {
                "action": "set_temporary_password",
                "new_password1": temporary_password,
                "new_password2": temporary_password,
            },
            follow=True,
        )
        self.assertContains(response, "They must change it at first login.")
        self.staff_user.refresh_from_db()
        self.assertTrue(self.staff_user.check_password(temporary_password))
        self.assertTrue(self.staff_user.password_profile.force_password_change)
        self.assertIsNotNone(self.staff_user.password_profile.last_admin_reset_at)

        self.client.logout()
        login_response = self.client.post(
            reverse("webroaster:login"),
            {"username": self.staff_user.username, "password": temporary_password},
        )
        self.assertEqual(login_response.status_code, 302)
        enforced_response = self.client.get(login_response.url)
        self.assertRedirects(
            enforced_response,
            reverse("webroaster:password_expired"),
            fetch_redirect_response=False,
        )

        updated_password = "Staff-Updated-Password-2026!"
        change_response = self.client.post(
            reverse("webroaster:password_expired"),
            {
                "current_password": temporary_password,
                "new_password": updated_password,
                "confirm_password": updated_password,
            },
        )
        self.assertRedirects(change_response, reverse("webroaster:home"), fetch_redirect_response=False)
        self.staff_user.refresh_from_db()
        self.assertTrue(self.staff_user.check_password(updated_password))
        self.assertFalse(self.staff_user.password_profile.force_password_change)

    def test_admin_cannot_set_temporary_password_for_unmanaged_user(self):
        ordinary_user = get_user_model().objects.create_user(
            username="ordinary-user",
            email="ordinary@example.com",
            password="Original-Password-2026!",
        )
        self.client.force_login(self.admin)

        response = self.client.post(
            reverse("webroaster:password_management_action", args=[ordinary_user.pk]),
            {
                "action": "set_temporary_password",
                "new_password1": "Temporary-Password-2026!",
                "new_password2": "Temporary-Password-2026!",
            },
            follow=True,
        )

        self.assertContains(response, "no staff or active client-portal access")
        ordinary_user.refresh_from_db()
        self.assertTrue(ordinary_user.check_password("Original-Password-2026!"))

    @override_settings(
        EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
        EMAIL_HOST="smtp.example.test",
    )
    def test_inviting_employee_uses_one_time_password_setup_link(self):
        employee = Employee.objects.create(
            organization=_fin13_fixture_org(),
            first_name="Invited",
            last_name="Employee",
            date_of_birth=date(1990, 1, 1),
            gender="F",
            phone_number="0700000098",
            email="invite.employee@example.com",
            address="Kampala",
            national_id="NAT-INVITE-001",
            role="finance_officer",
            position="finance_officer",
            department="finance",
            hire_date=date(2020, 1, 1),
            status="active",
        )
        group = Group.objects.get(name="Finance Officer")
        self.client.force_login(self.admin)

        response = self.client.post(
            reverse("webroaster:password_management"),
            {
                "action": "create_user",
                "employee": employee.pk,
                "groups": group.pk,
                "permissions": [],
            },
        )

        self.assertRedirects(response, reverse("webroaster:password_management"))
        user = get_user_model().objects.get(username=employee.employee_number)
        self.assertTrue(user.is_staff)
        self.assertTrue(user.is_active)
        self.assertFalse(user.is_superuser)
        self.assertFalse(user.has_usable_password())
        self.assertTrue(user.groups.filter(pk=group.pk).exists())
        self.assertTrue(
            AccessChangeLog.objects.filter(
                action="invite_user",
                actor=self.admin,
                affected_user=user,
            ).exists()
        )
        link = next(line for line in mail.outbox[0].body.splitlines() if line.startswith("http"))
        response = self.client.post(
            link,
            {
                "new_password1": "S3cure-Invite-Password-2026!",
                "new_password2": "S3cure-Invite-Password-2026!",
            },
        )
        self.assertRedirects(response, reverse("webroaster:login"))
        user.refresh_from_db()
        self.assertTrue(user.check_password("S3cure-Invite-Password-2026!"))

    @override_settings(EMAIL_HOST="")
    def test_password_link_rejects_missing_smtp_configuration(self):
        request = RequestFactory().get("/")

        with self.assertRaises(AccountEmailDeliveryError):
            send_account_password_link(request, self.staff_user)

    @override_settings(EMAIL_HOST="")
    def test_forgot_password_stays_generic_when_email_is_not_configured(self):
        self.staff_user.is_active = True
        self.staff_user.save(update_fields=["is_active"])

        response = self.client.post(
            reverse("webroaster:forgot_password"),
            {
                "username": self.staff_user.username,
                "email": self.staff_user.email,
            },
            follow=True,
        )

        self.assertRedirects(response, reverse("webroaster:forgot_password"))
        self.assertContains(response, "Delivery is not confirmed")
        self.assertNotContains(response, self.staff_user.email)

    @override_settings(EMAIL_HOST="smtp.example.test")
    @patch("webroaster.accounts.send_mail", side_effect=ConnectionRefusedError)
    def test_invitation_smtp_failure_is_reported_without_losing_created_account(self, _send_mail):
        employee = Employee.objects.create(
            organization=_fin13_fixture_org(),
            first_name="Mail",
            last_name="Failure",
            date_of_birth=date(1990, 1, 1),
            gender="F",
            phone_number="0700000096",
            email="invite.mail.failure@example.com",
            address="Kampala",
            national_id="NAT-INVITE-MAIL-FAIL",
            role="finance_officer",
            position="finance_officer",
            department="finance",
            hire_date=date(2020, 1, 1),
            status="active",
        )
        group = Group.objects.get(name="Finance Officer")
        self.client.force_login(self.admin)

        response = self.client.post(
            reverse("webroaster:password_management"),
            {
                "action": "create_user",
                "employee": employee.pk,
                "groups": group.pk,
                "permissions": [],
            },
            follow=True,
        )

        self.assertRedirects(response, reverse("webroaster:password_management"))
        user = get_user_model().objects.get(username=employee.employee_number)
        self.assertFalse(user.has_usable_password())
        self.assertContains(response, "could not be emailed")

    def test_bulk_deactivates_users_linked_to_terminated_staff(self):
        self.staff_user.is_active = True
        self.staff_user.save(update_fields=["is_active"])
        Employee.objects.create(
            organization=_fin13_fixture_org(),
            first_name="Terminated",
            last_name="Staff",
            date_of_birth=date(1990, 1, 1),
            gender="M",
            phone_number="0700000000",
            email="staff@example.com",
            address="Kampala",
            national_id="NAT-TERM-001",
            role="guard",
            position="security_guard",
            department="operations",
            hire_date=date(2020, 1, 1),
            status="terminated",
        )
        self.client.force_login(self.admin)

        response = self.client.post(
            reverse("webroaster:password_management"),
            {"action": "deactivate_terminated"},
        )

        self.assertRedirects(response, reverse("webroaster:password_management"))
        self.staff_user.refresh_from_db()
        self.assertFalse(self.staff_user.is_active)
        self.assertTrue(
            AccessChangeLog.objects.filter(
                action="deactivate_terminated_employee",
                affected_user=self.staff_user,
            ).exists()
        )

    def test_separated_employee_save_deactivates_linked_user(self):
        self.staff_user.is_active = True
        self.staff_user.save(update_fields=["is_active"])
        employee = Employee.objects.create(
            organization=_fin13_fixture_org(),
            first_name="Separated",
            last_name="Staff",
            date_of_birth=date(1990, 1, 1),
            gender="M",
            phone_number="0700000001",
            email="staff@example.com",
            address="Kampala",
            national_id="NAT-TERM-002",
            role="hr_officer",
            position="hr_officer",
            department="hr",
            hire_date=date(2020, 1, 1),
            status="active",
        )

        employee.status = "terminated"
        employee.save(update_fields=["status"])

        self.staff_user.refresh_from_db()
        self.assertFalse(self.staff_user.is_active)

    def test_active_employee_save_does_not_provision_a_user(self):
        employee = Employee.objects.create(
            organization=_fin13_fixture_org(),
            first_name="Finance",
            last_name="Access",
            date_of_birth=date(1990, 1, 1),
            gender="F",
            phone_number="0700000002",
            email="finance.access@example.com",
            address="Kampala",
            national_id="NAT-ACTIVE-001",
            role="finance_officer",
            position="finance_officer",
            department="finance",
            hire_date=date(2020, 1, 1),
            status="active",
        )

        self.assertFalse(
            get_user_model().objects.filter(username=employee.employee_number).exists()
        )

    def test_employee_profile_save_preserves_linked_user_access(self):
        employee = Employee.objects.create(
            organization=_fin13_fixture_org(),
            first_name="Human",
            last_name="Resources",
            date_of_birth=date(1990, 1, 1),
            gender="F",
            phone_number="0700000099",
            email="hr.persist@example.com",
            address="Kampala",
            national_id="NAT-HR-PERSIST",
            role="hr_officer",
            position="hr_officer",
            department="hr",
            hire_date=date(2020, 1, 1),
            status="active",
        )
        user = get_user_model().objects.create_user(
            username=employee.employee_number,
            email=employee.email,
            password="Original-Password-2026!",
            is_staff=True,
        )
        group, _created = Group.objects.get_or_create(name="Human Resources")
        user.groups.add(group)

        employee.last_name = "Updated"
        employee.save(update_fields=["last_name"])
        user.refresh_from_db()

        self.assertEqual(user.last_name, "Updated")
        self.assertTrue(user.is_active)
        self.assertFalse(user.is_superuser)
        self.assertTrue(user.groups.filter(name="Human Resources").exists())
        self.assertTrue(user.check_password("Original-Password-2026!"))

    def test_guard_employee_does_not_receive_unrestricted_staff_login(self):
        employee = Employee.objects.create(
            organization=_fin13_fixture_org(),
            first_name="Guard",
            last_name="NoLogin",
            date_of_birth=date(1990, 1, 1),
            gender="M",
            phone_number="0700000003",
            email="guard.nologin@example.com",
            address="Kampala",
            national_id="NAT-GUARD-NOLOGIN",
            role="guard",
            position="security_guard",
            department="operations",
            hire_date=date(2020, 1, 1),
            status="active",
        )

        self.assertFalse(get_user_model().objects.filter(username=employee.employee_number).exists())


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
