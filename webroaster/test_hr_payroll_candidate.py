"""Targeted Django regression cases; run only under an isolated test settings profile."""
from datetime import date
from decimal import Decimal
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.test import SimpleTestCase
from django.urls import resolve, reverse

from banking.models import SalaryForPeriod
from banking.payroll_workflow import TRANSITIONS
from banking.tenant_views import restricted_workflow
from webroaster.historical_payroll_services import (
    historical_shift_count, historical_shift_keys, payable_dates_by_employee,
)
from webroaster.models import Employee
from webroaster.views import DEPARTMENTS

D = Decimal
START = date(2026, 11, 1)
END = date(2026, 11, 30)


class PayrollCandidateRegression(SimpleTestCase):
    def test_sealed_rows_count_actual_employee_once_per_date(self):
        rows = [
            (1, 10, 10, 10, START, "day", True),
            (2, 10, 11, 10, START, "night", True),
            (3, 11, 11, None, END, "day", False),
        ]
        with patch("webroaster.historical_payroll_services.historical_attendance_rows", return_value=rows):
            self.assertEqual(historical_shift_count(
                organization_id=1, employee_id=10, start_date=START, end_date=END), 1)
            self.assertEqual(len(historical_shift_keys(
                organization_id=1, employee_id=10, start_date=START, end_date=END)), 2)
            self.assertEqual(historical_shift_count(
                organization_id=1, employee_id=11, start_date=START, end_date=END), 0)
        self.assertEqual(payable_dates_by_employee(rows), {10: {START}})

    def test_fixed_monthly_supervisor_not_attendance_paid(self):
        employee = Employee(employee_id=10, organization_id=1, role="supervisor",
                            supervisor_pay_basis="monthly", supervisor_monthly_salary=D("270000"),
                            supervisor_pay_basis_effective_from=START, hire_date=START)
        salary = SalaryForPeriod(employee=employee)
        salary.run_dates, salary.run_shifts = (START, END), 28
        self.assertFalse(salary.is_attendance_paid_employee())
        salary.update_basic_salary()
        self.assertEqual(salary.basic_salary, D("270000"))
        self.assertEqual(salary.overtime_pay, D("0"))

    def test_wage_supervisor_uses_existing_daily_rate(self):
        employee = Employee(employee_id=10, organization_id=1, role="supervisor",
                            supervisor_pay_basis="wage", hire_date=START)
        salary = SalaryForPeriod(employee=employee)
        salary.run_dates, salary.run_shifts = (START, END), 2
        self.assertTrue(salary.is_attendance_paid_employee())
        salary.update_basic_salary()
        self.assertEqual(salary.basic_salary, employee.daily_rate * 2)

    def test_invalid_monthly_amount_is_not_inferred(self):
        employee = Employee(role="supervisor", supervisor_pay_basis="monthly")
        with self.assertRaises(ValidationError):
            _ = employee.fixed_monthly_salary

    def test_hr_navigation_and_finance_controls(self):
        owners = [group["name"] for group in DEPARTMENTS if "payroll" in group["items"]]
        self.assertEqual(owners, ["Human Resources"])
        self.assertEqual([TRANSITIONS[key][0] for key in ("submit", "verify", "approve", "pay")],
                         ["Human Resources", "Human Resources", "Head of Finance", "Cashier"])
        self.assertEqual(resolve(reverse("banking:workflow")).func, restricted_workflow)
        self.assertEqual(resolve(reverse("webroaster:hr_payroll_workflow")).url_name, "hr_payroll_workflow")
        self.assertEqual(resolve(reverse("webroaster:hr_payroll_verify_queue")).url_name, "hr_payroll_verify_queue")
