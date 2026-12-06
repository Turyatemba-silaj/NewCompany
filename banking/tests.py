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
        )
        finance_group, _ = Group.objects.get_or_create(name="Head of Finance")
        self.user.groups.add(finance_group)
        self.client.force_login(self.user)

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
        Attendance.objects.create(
            site=self.site,
            shift=shift,
            scheduled_guard=self.scheduled_guard,
            attended_guard=self.actual_guard,
            present=True,
            verification_status="verified",
            employee=self.actual_guard,
            date=date(2026, 1, 5),
            time_in=time(8),
        )

        period = PayrollPeriod.objects.create(
            name="January 2026",
            start_date=date(2026, 1, 1),
            end_date=date(2026, 1, 31),
        )
        run = PayrollRun.objects.create(period=period, status="reviewed")
        run.salaries.set([
            Salary.objects.get(employee=self.scheduled_guard),
            Salary.objects.get(employee=self.actual_guard),
        ])
        self.workflow = PayrollWorkflow.objects.create(
            run=run,
            period_start=period.start_date,
            period_end=period.end_date,
            stage="verified",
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

    def create_guard(self, first_name):
        return Employee.objects.create(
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
        self.assertContains(response, "Approve Payment")
        lines_by_employee = {
            line.salary.employee_id: line for line in response.context["lines"]
        }
        self.assertTrue(
            lines_by_employee[self.actual_guard.pk].attendance_records[0].payable_for_employee
        )
        self.assertFalse(
            lines_by_employee[self.scheduled_guard.pk].attendance_records[0].payable_for_employee
        )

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
