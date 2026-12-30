import calendar
import copy
from decimal import Decimal

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST
from django.utils import timezone

from webroaster.models import Attendance, PayrollPeriod, PayrollRun, Salary

from .forms import PayrollForm
from .models import PayrollPayment, PayrollPaymentLine, PayrollRunLine, PayrollWorkflow, SalaryForPeriod
from .views import allowed, check, lock_accounts

from enterprise.authorization import authorize
from enterprise.tenant_writes import _lock_authorization
from .tenant_security import require_active_staff, require_account_permission


def require_payroll_scope(user, run, action="view"):
    require_active_staff(user)

    organization_id = run.organization_id

    if not organization_id:
        raise PermissionDenied("Payroll organization required.")

    if run.period.organization_id != organization_id:
        raise PermissionDenied("Payroll ownership mismatch.")

    decision = authorize(
        user=user,
        permission=f"webroaster.{action}_payrollrun",
        organization_id=organization_id,
    )

    if not decision.allowed:
        raise PermissionDenied("Payroll scope authorization denied.")

    return organization_id


HR_PAYROLL_ROLE = "Human Resources"
WORKFLOW_ROLES = (HR_PAYROLL_ROLE, "Finance Officer", "Finance Manager", "Head of Finance", "Cashier")
TRANSITIONS = {
    "submit": (HR_PAYROLL_ROLE, "calculated", "submitted", "calculated"),
    "verify": (HR_PAYROLL_ROLE, "submitted", "verified", "reviewed"),
    "approve": ("Head of Finance", "verified", "approved", "approved"),
    "pay": ("Cashier", "approved", "paid", "paid"),
    "return_verification": (HR_PAYROLL_ROLE, "submitted", "calculated", "calculated"),
    "return_approval": ("Head of Finance", "verified", "calculated", "calculated"),
    "recalculate": (HR_PAYROLL_ROLE, "calculated", "calculated", "calculated"),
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
    if (workflow.stage != "calculated" or run.status != "calculated"
            or run.period.status in {"approved", "paid", "locked"}):
        raise ValidationError("Only a calculated, unapproved payroll can be calculated.")
    start, end = run.period.start_date, run.period.end_date
    lines = []
    for salary in salaries:
        employee = salary.employee
        if (employee.role == "supervisor"
                and employee.supervisor_pay_basis_effective_from
                and start < employee.supervisor_pay_basis_effective_from):
            raise ValidationError(f"{employee.employee_number}: payroll predates the current pay profile; historical review required.")
        if employee.uses_fixed_monthly_salary and salary.pay_period != "monthly":
            raise ValidationError(f"{employee.employee_number}: fixed monthly salary requires a monthly pay period.")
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
        lines.append(PayrollRunLine(
            workflow=workflow,
            salary_id=salary.pk,
            gross=gross,
            deductions=deductions,
            net=net,
            payable_shifts=salary.run_shifts,
            rate=salary.daily_rate,
        ))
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
    form.fields["salaries"].queryset = Salary.objects.none()
    if request.method == "POST":
        check(request.user, HR_PAYROLL_ROLE)
        raise PermissionDenied(
            "Organization-scoped payroll creation is not yet enabled."
        )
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

    require_active_staff(request.user)

    permitted = [
        organization_id
        for organization_id in queue.exclude(
            run__organization_id__isnull=True
        ).values_list(
            "run__organization_id", flat=True
        ).distinct()
        if authorize(
            user=request.user,
            permission="webroaster.view_payrollrun",
            organization_id=organization_id,
        ).allowed
    ]

    queue = queue.filter(run__organization_id__in=permitted)
    selected = request.GET.get("stage")
    query = request.GET.copy()
    query.pop("page", None)
    if selected in dict(PayrollWorkflow._meta.get_field("stage").choices):
        queue = queue.filter(stage=selected)
    return render(request, "banking/payroll_workflow.html", {
        "form": form, "can_create": False,
        "page": Paginator(queue, 30).get_page(request.GET.get("page")),
        "stages": PayrollWorkflow._meta.get_field("stage").choices, "selected": selected,
        "my_stages": [stage for action, (role, stage, _, _) in TRANSITIONS.items()
                      if action in {"submit", "verify", "approve", "pay"} and allowed(request.user, role)],
        "query": query.urlencode(),
    })


def visible_forward_actions(user, workflow):
    """Presentation only; fin13e_action and action recheck every mutation."""
    if not authorize(user=user, permission="webroaster.change_payrollrun",
                     organization_id=workflow.run.organization_id).allowed:
        return []
    actions = [
        name for name, (role, stage, _, _) in TRANSITIONS.items()
        if name in {"submit", "verify", "approve"} and workflow.stage == stage and allowed(user, role)
    ]
    if any(name in actions for name in ("verify", "approve")):
        submission = workflow.events.filter(action="submit").order_by("-pk").first()
        if (submission is None or workflow.events.filter(actor=user, action="calculate").exists()
                or workflow.events.filter(pk__gte=submission.pk, actor=user,
                                          action__in=["submit", "verify", "approve"]).exists()):
            actions = [name for name in actions if name not in {"verify", "approve"}]
    return actions


@login_required
def detail(request, pk):
    check(request.user, *WORKFLOW_ROLES)
    workflow = get_object_or_404(PayrollWorkflow.objects.select_related("run__period"), pk=pk)
    require_payroll_scope(request.user, workflow.run)
    return render(request, "banking/payroll_workflow_detail.html", {
        "workflow": workflow, "run": workflow.run, "active_model": "payroll",
        "actions": visible_forward_actions(request.user, workflow),
        "lines": workflow.lines.select_related("salary__employee").order_by("salary__employee__employee_number"),
        "history": workflow.events.order_by("-created", "-pk"),
        "payment_form": None,
        "can_bank": False,
    })


@login_required
def reconciliation(request, pk):
    check(request.user, *WORKFLOW_ROLES)
    workflow = get_object_or_404(
        PayrollWorkflow.objects.select_related("run__period"),
        pk=pk,
    )
    require_payroll_scope(request.user, workflow.run)
    lines = list(
        workflow.lines.select_related("salary__employee")
        .order_by("salary__employee__employee_number")
    )
    employee_ids = {line.salary.employee_id for line in lines}
    attendance_by_employee = {employee_id: [] for employee_id in employee_ids}
    organization_id = workflow.run.organization_id
    from webroaster.historical_payroll_services import historical_attendance_rows
    sealed = historical_attendance_rows(
        organization_id=organization_id,
        start_date=workflow.period_start, end_date=workflow.period_end,
    )
    eligible_ids = {pk for pk, worker, scheduled, actual, day, category, present in sealed
                    if present and actual == worker and actual in employee_ids}
    attendances = Attendance.objects.filter(
        date__range=(workflow.period_start, workflow.period_end),
    ).filter(
        Q(site__client__organization_id=organization_id) | Q(pk__in=eligible_ids),
    ).filter(
        Q(scheduled_guard__isnull=True) | Q(scheduled_guard__organization_id=organization_id),
        Q(attended_guard__isnull=True) | Q(attended_guard__organization_id=organization_id),
    ).filter(
        Q(scheduled_guard_id__in=employee_ids) | Q(attended_guard_id__in=employee_ids),
    ).select_related(
        "scheduled_guard", "attended_guard", "site", "shift",
    ).order_by("date", "shift__shift_type", "attendance_id")
    for attendance in attendances:
        attendance.currently_payable = attendance.pk in eligible_ids
        employee_ids_for_record = {
            employee_id for employee_id in (
                attendance.scheduled_guard_id, attendance.attended_guard_id,
            ) if employee_id in attendance_by_employee
        }
        for employee_id in employee_ids_for_record:
            attendance_by_employee[employee_id].append(attendance)

    for line in lines:
        employee = line.salary.employee
        records = [copy.copy(record) for record in attendance_by_employee[employee.pk]]
        line.attendance_records = records
        payable_keys = set()
        for attendance in records:
            attendance.payable_for_employee = bool(
                attendance.attended_guard_id == employee.pk
                and attendance.currently_payable
                and not employee.uses_fixed_monthly_salary
                and attendance.date not in payable_keys
            )
            attendance.exceptions = []
            if not attendance.present:
                attendance.exceptions.append("Marked absent")
            if not attendance.scheduled_guard_id:
                attendance.exceptions.append("Scheduled guard not recorded")
            elif not attendance.attended_guard_id:
                attendance.exceptions.append("Actual guard not recorded")
            elif (
                attendance.scheduled_guard_id
                and attendance.scheduled_guard_id != attendance.attended_guard_id
            ):
                attendance.exceptions.append("Actual guard differs from scheduled guard")
            if attendance.verification_status != "verified":
                attendance.exceptions.append(
                    f"Attendance {attendance.get_verification_status_display().lower()}"
                )
            if attendance.present and not attendance.currently_payable:
                attendance.exceptions.append("Attendance is not payable")
            if attendance.reason:
                attendance.exceptions.append(attendance.reason)
            if attendance.remarks:
                attendance.exceptions.append(attendance.remarks)
            if attendance.payable_for_employee:
                payable_keys.add(attendance.date)
            elif (
                attendance.currently_payable
                and attendance.attended_guard_id == employee.pk
                and not employee.uses_fixed_monthly_salary
                and attendance.date in payable_keys
            ):
                attendance.exceptions.append("Additional verified shift; daily wage already counted")

        line.current_payable_shifts = len(payable_keys)
        line.shifts_snapshot_available = line.payable_shifts is not None
        line.display_payable_shifts = (
            line.payable_shifts
            if line.payable_shifts is not None
            else line.current_payable_shifts
        )
        line.current_rate = employee.daily_rate
        line.rate_snapshot_available = line.rate is not None
        line.display_rate = line.rate if line.rate is not None else line.current_rate
        line.exceptions = []
        attendance_exception_count = sum(bool(record.exceptions) for record in records)
        if attendance_exception_count:
            line.exceptions.append(
                f"{attendance_exception_count} attendance record(s) have exceptions; expand the records"
            )
        if employee.role in {"guard", "supervisor"} and not employee.uses_fixed_monthly_salary and not records:
            line.exceptions.append("No attendance records for this period")
        if line.payable_shifts is None:
            line.exceptions.append("Payable-shift snapshot unavailable for this run")
        if (
            line.payable_shifts is not None
            and line.current_payable_shifts != line.payable_shifts
        ):
            line.exceptions.append(
                f"Attendance now shows {line.current_payable_shifts} payable shift(s); "
                f"payroll was calculated on {line.payable_shifts}"
            )
        if line.rate is None:
            line.exceptions.append("Rate snapshot unavailable for this run")
        if line.rate is not None and line.current_rate != line.rate:
            line.exceptions.append(
                f"Rate changed since calculation (UGX {line.rate} to UGX {line.current_rate})"
            )

    return render(request, "banking/payroll_reconciliation.html", {
        "workflow": workflow,
        "run": workflow.run,
        "active_model": "payroll",
        "lines": lines,
        "can_approve": "approve" in visible_forward_actions(request.user, workflow),
    })


def record_payment(workflow, values):
    from django.core.exceptions import PermissionDenied
    raise PermissionDenied(
        "Direct payroll payment is disabled. "
        "Use evidence-based payment batch settlement."
    )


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
            initial = get_object_or_404(
                PayrollWorkflow.objects.select_related("run__period"),
                pk=pk,
            )

            organization_id = require_payroll_scope(
                request.user, initial.run, "change"
            )

            actor, organization = _lock_authorization(
                user=request.user,
                model=PayrollRun,
                action="change",
                organization_id=organization_id,
            )

            require_active_staff(actor)
            check(actor, role)

            if operation == "pay":
                lock_accounts()
            workflow = get_object_or_404(PayrollWorkflow.objects.select_for_update(), pk=pk)
            run = PayrollRun.objects.select_for_update().get(pk=workflow.run_id)

            if run.organization_id != organization.pk:
                raise PermissionDenied("Payroll ownership changed.")

            require_payroll_scope(actor, run, "change")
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
                if (operation in {"verify", "approve"} and current_cycle.filter(
                    actor=actor, action="calculate",
                ).exists()):
                    raise ValidationError("The payroll preparer cannot independently verify or approve the same run.")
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
            if operation in {"submit", "verify", "approve"}:
                # Old calculated/submitted runs with a changed payable-day count must
                # stop for controlled reconciliation; never silently rewrite snapshots.
                for line in workflow.lines.select_related("salary__employee").order_by("pk"):
                    salary = line.salary
                    employee = salary.employee
                    if employee.organization_id != organization_id:
                        raise PermissionDenied("Foreign payroll member.")
                    if (employee.role == "supervisor"
                            and employee.supervisor_pay_basis_effective_from
                            and workflow.period_start < employee.supervisor_pay_basis_effective_from):
                        raise ValidationError("Payroll predates the current supervisor pay profile.")
                    expected_days = (salary.attendance_shift_count(
                        start_date=workflow.period_start, end_date=workflow.period_end,
                    ) if salary.is_attendance_paid_employee() else 0)
                    if line.payable_shifts is None or line.payable_shifts != expected_days:
                        raise ValidationError("Payroll payable days differ from the verified snapshot. Controlled reconciliation required.")
                    if line.rate is None or line.rate != salary.daily_rate:
                        raise ValidationError("Payroll rate differs from the saved snapshot. Controlled reconciliation required.")
            if operation == "pay":
                form = BankPaymentForm(request.POST)
                if not form.is_valid():
                    raise ValidationError("Enter a valid bank account, payment date, reference and payment mode.")
                account = form.cleaned_data["account"]

                if account.organization_id != organization.pk:
                    raise PermissionDenied("Foreign payroll bank account.")

                require_account_permission(
                    user=actor,
                    account=account,
                    action="change",
                )

                record_payment(workflow, form.cleaned_data)
            workflow.stage = next_stage
            workflow.save(update_fields=["stage"])
            PayrollRun.objects.filter(pk=run.pk).update(status=run_status)
            require_payroll_scope(actor, run, "change")
            event(workflow, actor, operation, note)
        messages.success(request, workflow.get_stage_display())
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
    except IntegrityError:
        messages.error(request, "The payroll record changed. Reload and review its current stage.")
    return redirect("banking:workflow_detail", pk=pk)


# FIN.13c.2b.1e: narrowly scoped candidate routes, no creation/export/payment.
def _fin13e_workflow_gate(request, pk, *, mutation=False):
    from webroaster.scoped_attendance_views import lock_scope

    require_active_staff(request.user)
    check(request.user, *WORKFLOW_ROLES)
    if type(pk) is not int or pk <= 0:
        raise PermissionDenied("Payroll workflow unavailable.")
    owner = PayrollWorkflow.objects.filter(pk=pk).values_list(
        "run__organization_id", flat=True).first()
    if not owner:
        raise PermissionDenied("Payroll workflow unavailable.")
    permissions = ("webroaster.view_payrollrun", "webroaster.view_employee", "webroaster.view_salary")
    if mutation:
        permissions += ("webroaster.change_payrollrun",)
    if not all(authorize(user=request.user, permission=p, organization_id=owner).allowed
               for p in permissions):
        raise PermissionDenied("Payroll workflow unavailable.")
    lock_scope(request.user, owner, permissions)
    workflow = PayrollWorkflow.objects.select_for_update().filter(pk=pk, run__organization_id=owner).first()
    if workflow is None:
        raise PermissionDenied("Payroll workflow unavailable.")
    run = PayrollRun.objects.select_for_update().get(pk=workflow.run_id)
    if require_payroll_scope(request.user, run, "change" if mutation else "view") != owner:
        raise PermissionDenied("Payroll ownership changed.")
    if workflow.lines.exclude(salary__employee__organization_id=owner).exists():
        raise PermissionDenied("Payroll snapshot ownership mismatch.")
    if run.salaries.exclude(employee__organization_id=owner).exists():
        raise PermissionDenied("Payroll membership ownership mismatch.")
    if set(workflow.lines.values_list("salary_id", flat=True)) != set(run.salaries.values_list("pk", flat=True)):
        raise PermissionDenied("Payroll membership and snapshots differ.")
    return workflow


from django.views.decorators.cache import never_cache as _fin13e_never_cache
from django.views.decorators.http import require_safe as _fin13e_require_safe
from django.views.decorators.csrf import csrf_protect as _fin13e_csrf_protect

@_fin13e_never_cache
@login_required
@_fin13e_require_safe
@transaction.atomic
def fin13e_detail(request, pk):
    _fin13e_workflow_gate(request, pk)
    return detail(request, pk)


@_fin13e_never_cache
@login_required
@_fin13e_require_safe
@transaction.atomic
def fin13e_reconciliation(request, pk):
    _fin13e_workflow_gate(request, pk)
    return reconciliation(request, pk)


@_fin13e_never_cache
@login_required
@_fin13e_csrf_protect
@require_POST
@transaction.atomic
def fin13e_action(request, pk):
    # Only the forward non-payment transitions reviewed in this stage.
    if (request.FILES or request.GET or set(request.POST) - {"action", "note", "csrfmiddlewaretoken"}
            or any(len(values) != 1 for _, values in request.POST.lists())
            or request.POST.getlist("action") not in (["submit"], ["verify"], ["approve"])):
        raise PermissionDenied("Payroll operation requires separate integration.")
    _fin13e_workflow_gate(request, pk, mutation=True)
    return action(request, pk)
