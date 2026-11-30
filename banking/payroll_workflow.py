import calendar
from decimal import Decimal

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST
from django.utils import timezone

from webroaster.models import PayrollPeriod, PayrollRun, Salary

from .forms import PayrollForm
from .models import PayrollPayment, PayrollPaymentLine, PayrollRunLine, PayrollWorkflow, SalaryForPeriod
from .views import allowed, check, lock_accounts

WORKFLOW_ROLES = ("Finance Officer", "Finance Manager", "Head of Finance", "Cashier")
TRANSITIONS = {
    "submit": ("Finance Officer", "calculated", "submitted", "calculated"),
    "verify": ("Finance Manager", "submitted", "verified", "reviewed"),
    "approve": ("Head of Finance", "verified", "approved", "approved"),
    "pay": ("Cashier", "approved", "paid", "paid"),
    "return_verification": ("Finance Manager", "submitted", "calculated", "calculated"),
    "return_approval": ("Head of Finance", "verified", "calculated", "calculated"),
    "recalculate": ("Finance Officer", "calculated", "calculated", "calculated"),
}


class RunForm(forms.Form):
    name = forms.CharField(max_length=120, label="Payroll period name")
    start = forms.DateField(widget=forms.DateInput(attrs={"type": "date"}))
    end = forms.DateField(widget=forms.DateInput(attrs={"type": "date"}))
    salaries = forms.ModelMultipleChoiceField(
        queryset=Salary.objects.select_related("employee").order_by("employee__employee_number"),
        label="Salary records",
        help_text="Select the employees to include for this pay period.",
    )

    def clean(self):
        values = super().clean()
        start, end = values.get("start"), values.get("end")
        if start and end and start > end:
            self.add_error("end", "End must be on or after start.")
        return values


class BankPaymentForm(PayrollForm):
    run = None

    def clean_date(self):
        day = self.cleaned_data["date"]
        if day > timezone.localdate():
            raise ValidationError("Enter the actual payment date, which cannot be in the future.")
        return day


def period_matches(salary, start, end):
    days = (end - start).days + 1
    if salary.pay_period == "monthly":
        return start.day == 1 and start.year == end.year and start.month == end.month and end.day == calendar.monthrange(end.year, end.month)[1]
    return start.weekday() == 0 and (
        (salary.pay_period == "weekly" and days == 7)
        or (salary.pay_period == "biweekly" and days == 14 and start.isocalendar().week % 2 == 0)
    )


def calculate(workflow, salaries):
    run = workflow.run
    start, end = run.period.start_date, run.period.end_date
    lines = []
    for salary in salaries:
        employee = salary.employee
        if not period_matches(salary, start, end):
            raise ValidationError(f"{employee.employee_number}: payroll dates do not match the salary pay frequency.")
        if employee.hire_date and employee.hire_date > end:
            raise ValidationError(f"{employee.employee_number}: the hire date is after the payroll period.")
        salary.run_dates = start, end
        salary.run_shifts = (
            salary.attendance_shift_count(start_date=start, end_date=end)
            if salary.is_attendance_paid_employee() else 0
        )
        salary.update_basic_salary()
        gross, deductions = (value.quantize(Decimal("0.01")) for value in (salary.gross_pay, salary.total_deductions))
        net = gross - deductions
        if net < 0 or gross < 0 or deductions < 0:
            raise ValidationError(f"{employee.employee_number}: review the salary and deductions before calculating.")
        lines.append(PayrollRunLine(workflow=workflow, salary_id=salary.pk, gross=gross, deductions=deductions, net=net))
    run.total_gross = sum(line.gross for line in lines)
    run.total_deductions = sum(line.deductions for line in lines)
    run.total_net = sum(line.net for line in lines)
    if run.total_net <= 0:
        raise ValidationError("The run needs a positive net total.")
    PayrollRun.objects.filter(pk=run.pk).update(
        total_gross=run.total_gross, total_deductions=run.total_deductions, total_net=run.total_net,
    )
    workflow.lines.all().delete()
    PayrollRunLine.objects.bulk_create(lines)


def event(workflow, user, action, note=""):
    workflow.events.create(actor=user, actor_name=user.get_username(), action=action, note=note)


def locked_salaries(ids):
    return list(SalaryForPeriod.objects.select_for_update().select_related("employee").filter(pk__in=ids).order_by("pk"))


@login_required
def index(request):
    check(request.user, *WORKFLOW_ROLES)
    form = RunForm(request.POST or None)
    if request.method == "POST":
        check(request.user, "Finance Officer")
        if form.is_valid():
            try:
                with transaction.atomic():
                    data = form.cleaned_data
                    ids = [salary.pk for salary in data["salaries"]]
                    salaries = locked_salaries(ids)
                    if len(salaries) != len(ids):
                        raise ValidationError("A selected salary record is no longer available.")
                    start, end = data["start"], data["end"]
                    if PayrollRun.objects.filter(
                        period__start_date__lte=end, period__end_date__gte=start,
                        salaries__pk__in=ids,
                    ).exists():
                        raise ValidationError("At least one selected employee is already in an overlapping payroll run.")
                    period, _ = PayrollPeriod.objects.get_or_create(
                        start_date=start, end_date=end, defaults={"name": data["name"]},
                    )
                    if period.is_locked:
                        raise ValidationError("This payroll period is locked.")
                    run = PayrollRun.objects.create(period=period, status="calculated")
                    run.salaries.set(ids)
                    workflow = PayrollWorkflow.objects.create(run=run, period_start=start, period_end=end)
                    calculate(workflow, salaries)
                    event(workflow, request.user, "calculate")
                return redirect("banking:workflow_detail", pk=workflow.pk)
            except ValidationError as exc:
                form.add_error(None, exc)
            except IntegrityError:
                form.add_error(None, "A record changed during setup. Reload the queue and try again.")
    queue = PayrollWorkflow.objects.select_related("run__period").order_by("-pk")
    selected = request.GET.get("stage")
    query = request.GET.copy()
    query.pop("page", None)
    if selected in dict(PayrollWorkflow._meta.get_field("stage").choices):
        queue = queue.filter(stage=selected)
    return render(request, "banking/payroll_workflow.html", {
        "form": form, "can_create": allowed(request.user, "Finance Officer"),
        "page": Paginator(queue, 30).get_page(request.GET.get("page")),
        "stages": PayrollWorkflow._meta.get_field("stage").choices, "selected": selected,
        "my_stages": [stage for action, (role, stage, _, _) in TRANSITIONS.items()
                      if action in {"submit", "verify", "approve", "pay"} and allowed(request.user, role)],
        "query": query.urlencode(),
    })


@login_required
def detail(request, pk):
    check(request.user, *WORKFLOW_ROLES)
    workflow = get_object_or_404(PayrollWorkflow.objects.select_related("run__period"), pk=pk)
    actions = [
        name for name, (role, stage, _, _) in TRANSITIONS.items()
        if workflow.stage == stage and allowed(request.user, role)
    ]
    return render(request, "banking/payroll_workflow_detail.html", {
        "workflow": workflow, "run": workflow.run, "actions": actions,
        "lines": workflow.lines.select_related("salary__employee").order_by("salary__employee__employee_number"),
        "history": workflow.events.order_by("-created", "-pk"),
        "payment_form": BankPaymentForm() if "pay" in actions else None,
        "can_bank": allowed(request.user, "Finance Officer", "Head of Finance"),
    })


def record_payment(workflow, values):
    payment = PayrollPayment.objects.create(
        run=workflow.run, account=values["account"], date=values["date"], reference=values["reference"],
        amount=workflow.run.total_net, mode=values["mode"],
    )
    if payment.mode == "lines":
        PayrollPaymentLine.objects.bulk_create([
            PayrollPaymentLine(payment=payment, salary_id=line.salary_id, amount=line.net)
            for line in workflow.lines.filter(net__gt=0)
        ])


@login_required
@require_POST
def action(request, pk):
    operation = request.POST.get("action", "")
    if operation not in TRANSITIONS:
        raise PermissionDenied
    role, expected, next_stage, run_status = TRANSITIONS[operation]
    check(request.user, role)
    note = request.POST.get("note", "").strip()
    try:
        with transaction.atomic():
            if operation == "pay":
                lock_accounts()
            workflow = get_object_or_404(PayrollWorkflow.objects.select_for_update(), pk=pk)
            run = PayrollRun.objects.select_for_update().get(pk=workflow.run_id)
            if workflow.stage != expected:
                raise ValidationError("The run has already moved to another stage.")
            expected_status = {"calculated": "calculated", "submitted": "calculated", "verified": "reviewed", "approved": "approved"}[expected]
            if (
                run.status != expected_status or run.period.is_locked
                or (run.period.start_date, run.period.end_date) != (workflow.period_start, workflow.period_end)
                or PayrollPayment.objects.filter(run=run).exists()
            ):
                raise ValidationError("The ERP run or period changed outside this workflow.")
            if len(note) > 2000 or (operation.startswith("return") and not note):
                raise ValidationError("Enter a reason of up to 2,000 characters to return a run.")
            if operation in {"verify", "approve", "pay"}:
                current_cycle = workflow.events.order_by("-pk")
                submission = current_cycle.filter(action="submit").first()
                if submission is None or current_cycle.filter(
                    pk__gte=submission.pk, actor=request.user, action__in=["submit", "verify", "approve"],
                ).exists():
                    raise ValidationError("A different user must perform each stage of this payroll run.")
            if operation == "recalculate":
                calculate(workflow, locked_salaries(workflow.lines.values_list("salary_id", flat=True)))
            else:
                lines = list(workflow.lines.all())
                amounts = tuple(sum(getattr(line, field) for line in lines) for field in ("gross", "deductions", "net"))
                if amounts != (run.total_gross, run.total_deductions, run.total_net) or (
                    {line.salary_id for line in lines} != set(run.salaries.values_list("pk", flat=True))
                ):
                    raise ValidationError("The ERP salary list or totals differ from the saved calculation.")
            if operation == "pay":
                form = BankPaymentForm(request.POST)
                if not form.is_valid():
                    raise ValidationError("Enter a valid bank account, payment date, reference and payment mode.")
                record_payment(workflow, form.cleaned_data)
            workflow.stage = next_stage
            workflow.save(update_fields=["stage"])
            PayrollRun.objects.filter(pk=run.pk).update(status=run_status)
            event(workflow, request.user, operation, note)
        messages.success(request, workflow.get_stage_display())
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
    except IntegrityError:
        messages.error(request, "The payroll record changed. Reload and review its current stage.")
    return redirect("banking:workflow_detail", pk=pk)
