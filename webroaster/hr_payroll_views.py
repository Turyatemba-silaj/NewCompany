"""HR payroll preparation and pay-profile configuration; tenant scoped."""
from decimal import Decimal
from django import forms
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_http_methods, require_POST

from banking.models import PayrollWorkflow
from banking.payroll_workflow import HR_PAYROLL_ROLE, WORKFLOW_ROLES, RunForm
from banking.secure_payroll_creation import create_scoped_payroll
from banking.views import allowed
from enterprise.authorization import authorize
from enterprise.models import Organization
from webroaster.models import AccessChangeLog, Employee, PayrollRun, Salary
from webroaster.scoped_attendance_views import lock_scope
from webroaster.secure_attendance_services import locked_identity

VIEW = ("webroaster.view_employee", "webroaster.view_salary", "webroaster.view_payrollrun")
CREATE = VIEW + ("webroaster.add_payrollrun", "webroaster.add_payrollperiod", "webroaster.view_payrollperiod")
PROFILE = ("webroaster.view_employee", "webroaster.view_salary", "webroaster.change_employee", "webroaster.change_salary")


def scoped_permissions(user, organization_id, permissions):
    return all(authorize(user=user, organization_id=organization_id, permission=p).allowed
               for p in permissions)


def organization_selection(request, permissions):
    user = request.user
    if not (user.is_authenticated and user.is_active and user.is_staff):
        raise PermissionDenied("Active staff required.")
    organizations = [
        org for org in Organization.objects.filter(is_active=True).order_by("name", "pk")
        if scoped_permissions(user, org.pk, permissions)
    ]
    if not organizations:
        raise PermissionDenied("No authorized payroll organization.")
    raw = request.GET.getlist("organization_id")
    if not raw:
        if request.method != "GET":
            raise PermissionDenied("Explicit payroll organization required.")
        return organizations, None
    if (len(raw) != 1 or not raw[0].isascii() or not raw[0].isdecimal()
            or not 1 <= len(raw[0]) <= 18):
        raise PermissionDenied("Invalid organization.")
    selected = next((org for org in organizations if org.pk == int(raw[0])), None)
    if selected is None:
        raise PermissionDenied("Payroll organization outside authorized scope.")
    return organizations, selected


@never_cache
@login_required
@csrf_protect
@require_http_methods(["GET", "POST"])
@transaction.atomic
def workflow(request):
    if not allowed(request.user, *WORKFLOW_ROLES):
        raise PermissionDenied("Payroll role required.")
    organizations, selected = organization_selection(request, VIEW)
    form = None
    page = None
    can_create = False
    can_profile = False
    if selected is not None:
        actor = lock_scope(request.user, selected.pk, VIEW)
        if not allowed(actor, *WORKFLOW_ROLES):
            raise PermissionDenied("Payroll role changed.")
        can_create = allowed(actor, HR_PAYROLL_ROLE) and scoped_permissions(actor, selected.pk, CREATE)
        can_profile = allowed(actor, HR_PAYROLL_ROLE) and scoped_permissions(actor, selected.pk, PROFILE)
        form = RunForm(request.POST if request.method == "POST" else None)
        form.fields["salaries"].queryset = Salary.objects.none()
        if can_create:
            form.fields["salaries"].queryset = Salary.objects.filter(
                employee__organization_id=selected.pk,
            ).select_related("employee").order_by("employee__employee_number", "pk")
        if request.method == "POST":
            if not can_create or request.FILES:
                raise PermissionDenied("HR payroll preparation permission required.")
            expected = {"name", "start", "end", "salaries"}
            if set(request.POST) - expected - {"csrfmiddlewaretoken"} or expected - set(request.POST):
                raise PermissionDenied("Unexpected payroll fields.")
            if any(len(request.POST.getlist(key)) != 1 for key in ("name", "start", "end")):
                raise PermissionDenied("Ambiguous payroll fields.")
            ids = request.POST.getlist("salaries")
            if not ids or len(ids) > 500 or len(ids) != len(set(ids)):
                raise PermissionDenied("Invalid payroll salary selection.")
            if form.is_valid():
                try:
                    with transaction.atomic():
                        values = form.cleaned_data
                        created = create_scoped_payroll(
                            user=actor, organization_id=selected.pk, name=values["name"],
                            start=values["start"], end=values["end"],
                            salary_ids=[salary.pk for salary in values["salaries"]],
                        )
                    return redirect("banking:workflow_detail", pk=created.pk)
                except ValidationError as exc:
                    form.add_error(None, exc)
                except IntegrityError:
                    form.add_error(None, "Payroll records changed. Review and try again.")
        queue = PayrollWorkflow.objects.filter(
            run__organization_id=selected.pk, run__period__organization_id=selected.pk,
        ).select_related("run__period").order_by("-pk")
        page = Paginator(queue, 30).get_page(request.GET.get("page"))
    query = request.GET.copy()
    query.pop("page", None)
    return render(request, "webroaster/hr_payroll_workflow.html", {
        "active_model": "payroll", "organizations": organizations, "selected": selected,
        "form": form, "page": page, "can_create": can_create, "can_profile": can_profile,
        "query": query.urlencode(),
    })


class SupervisorPayProfileForm(forms.Form):
    employee = forms.ModelChoiceField(queryset=Employee.objects.none())
    basis = forms.ChoiceField(choices=[("wage", "Daily wage"), ("monthly", "Fixed monthly salary")])
    amount = forms.DecimalField(label="Fixed monthly amount (UGX)", max_digits=10, decimal_places=2,
                                min_value=Decimal("0.01"), required=False)
    reason = forms.CharField(max_length=1000, widget=forms.Textarea(attrs={"rows": 2}))

    def clean(self):
        values = super().clean()
        if values.get("basis") == "monthly" and values.get("amount") is None:
            self.add_error("amount", "Enter the agreed fixed monthly amount.")
        if values.get("basis") == "wage" and values.get("amount") is not None:
            self.add_error("amount", "Leave the monthly amount blank for wage-based supervisors.")
        return values


def profile_values(employee):
    return {"employee_id": employee.pk, "organization_id": employee.organization_id,
            "basis": employee.supervisor_pay_basis,
            "amount": str(employee.supervisor_monthly_salary) if employee.supervisor_monthly_salary is not None else None,
            "effective_from": employee.supervisor_pay_basis_effective_from.isoformat()
                              if employee.supervisor_pay_basis_effective_from else None}


@never_cache
@login_required
@csrf_protect
@require_http_methods(["GET", "POST"])
@transaction.atomic
def profiles(request):
    if not allowed(request.user, HR_PAYROLL_ROLE):
        raise PermissionDenied("Human Resources required.")
    organizations, selected = organization_selection(request, PROFILE)
    form = None
    supervisors = []
    if selected is not None:
        actor = lock_scope(request.user, selected.pk, PROFILE)
        if not allowed(actor, HR_PAYROLL_ROLE):
            raise PermissionDenied("Human Resources role changed.")
        form = SupervisorPayProfileForm(request.POST if request.method == "POST" else None)
        scope = Employee.objects.filter(organization_id=selected.pk, role="supervisor").order_by("employee_number", "pk")
        form.fields["employee"].queryset = scope
        if request.method == "POST":
            required = {"employee", "basis", "amount", "reason"}
            if (request.FILES or set(request.POST) - required - {"csrfmiddlewaretoken"}
                    or required - set(request.POST)
                    or any(len(request.POST.getlist(k)) != 1 for k in required)):
                raise PermissionDenied("Unexpected or duplicated profile fields.")
            if form.is_valid():
                values = form.cleaned_data
                actor, hr_employee, _identity = locked_identity(user=actor, organization_id=selected.pk)
                if hr_employee.role != "hr_officer" or hr_employee.pk == values["employee"].pk:
                    raise PermissionDenied("Verified HR employee identity required; self-configuration prohibited.")
                employee = scope.select_for_update().get(pk=values["employee"].pk)
                # Current month only. Old approved amounts are not recalculated.
                effective = timezone.localdate().replace(day=1)
                if PayrollRun.objects.filter(
                    organization_id=selected.pk, salaries__employee_id=employee.pk,
                    period__end_date__gte=effective,
                ).exists():
                    form.add_error(None, "A current/future payroll run exists. Use controlled reconciliation before changing the profile.")
                else:
                    before = profile_values(employee)
                    employee.supervisor_pay_basis = values["basis"]
                    employee.supervisor_monthly_salary = values["amount"]
                    employee.supervisor_pay_basis_effective_from = effective
                    # Form validates the chosen fields; database constraint enforces basis/amount.
                    # Update only profile columns; do not trigger salary/recovery or user-access sync.
                    Employee.objects.filter(pk=employee.pk, organization_id=selected.pk).update(
                        supervisor_pay_basis=employee.supervisor_pay_basis,
                        supervisor_monthly_salary=employee.supervisor_monthly_salary,
                        supervisor_pay_basis_effective_from=effective,
                        updated_at=timezone.now(),
                    )
                    after = profile_values(employee)
                    after["reason"] = values["reason"]
                    if not scoped_permissions(actor, selected.pk, PROFILE):
                        raise PermissionDenied("Profile authorization changed.")
                    AccessChangeLog.objects.create(actor=actor, action="hr_supervisor_pay_profile",
                                                   previous_values=before, new_values=after)
                    return redirect(request.path + "?organization_id=" + str(selected.pk))
        supervisors = list(scope)
    return render(request, "webroaster/hr_payroll_profiles.html", {
        "active_model": "payroll", "organizations": organizations, "selected": selected,
        "form": form, "supervisors": supervisors, "effective": timezone.localdate().replace(day=1),
    })
