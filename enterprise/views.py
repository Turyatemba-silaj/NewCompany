from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.shortcuts import render

from .models import Organization, Branch, Department
from webroaster.models import Employee, Region, Site


@login_required
def dashboard(request):

    if not request.user.is_superuser:
        raise PermissionDenied

    context = {
        "organization_count": Organization.objects.count(),
        "branch_count": Branch.objects.count(),
        "active_branch_count": Branch.objects.filter(
            is_active=True
        ).count(),
        "department_count": Department.objects.count(),
        "employee_count": Employee.objects.count(),
        "region_count": Region.objects.count(),
        "site_count": Site.objects.count(),
        "organizations": Organization.objects.order_by("name"),
        "branches": Branch.objects.select_related(
            "organization", "region"
        ).order_by("name")[:10],
        "departments": Department.objects.select_related(
            "organization"
        ).order_by("name")[:10],
    }

    return render(
        request,
        "enterprise/dashboard.html",
        context
    )
from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect
from django.core.paginator import Paginator
from django.db.models import Q
from django.views.decorators.http import require_http_methods

from .forms import OrganizationForm, BranchForm, DepartmentForm


MANAGEMENT_MODELS = {
    "organizations": (Organization, OrganizationForm, "Organization"),
    "branches": (Branch, BranchForm, "Branch"),
    "departments": (Department, DepartmentForm, "Department"),
}


@login_required
def manage_records(request, section):

    if not request.user.is_superuser:
        raise PermissionDenied

    if section not in MANAGEMENT_MODELS:
        from django.http import Http404
        raise Http404

    model, form_class, label = MANAGEMENT_MODELS[section]

    records = model.objects.order_by("name")

    if section == "branches":
        records = records.select_related("organization", "region")
    elif section == "departments":
        records = records.select_related("organization")

    search = request.GET.get("q", "").strip()
    status = request.GET.get("status", "")

    if search:
        records = records.filter(
            Q(name__icontains=search) |
            Q(code__icontains=search)
        )

    if status == "active":
        records = records.filter(is_active=True)
    elif status == "inactive":
        records = records.filter(is_active=False)

    page = Paginator(records, 25).get_page(
        request.GET.get("page")
    )

    return render(request, "enterprise/records.html", {
        "section": section,
        "label": label,
        "page": page,
        "search": search,
        "status": status,
    })


@login_required
@require_http_methods(["GET", "POST"])
def edit_record(request, section, pk=None):

    if not request.user.is_superuser:
        raise PermissionDenied

    if section not in MANAGEMENT_MODELS:
        from django.http import Http404
        raise Http404

    model, form_class, label = MANAGEMENT_MODELS[section]

    record = (
        get_object_or_404(model, pk=pk)
        if pk is not None else None
    )

    if request.method == "POST":
        form = form_class(
            request.POST,
            request.FILES,
            instance=record
        )

        if form.is_valid():
            form.save()

            messages.success(
                request,
                f"{label} saved successfully."
            )

            return redirect(
                "enterprise:records",
                section=section
            )
    else:
        form = form_class(instance=record)

    return render(request, "enterprise/form.html", {
        "form": form,
        "section": section,
        "label": label,
        "record": record,
    })

from django.core.exceptions import ValidationError
from django.db import IntegrityError
from .models import EmployeeAssignment
from .forms import EmployeeAssignmentForm
from .services import assign_employee


@login_required
@require_http_methods(["GET", "POST"])
def employee_assignments(request):

    if not request.user.is_superuser:
        raise PermissionDenied

    if request.method == "POST":

        form = EmployeeAssignmentForm(request.POST)

        if form.is_valid():

            data = form.cleaned_data

            try:

                assignment = assign_employee(
                    employee_id=data["employee"].pk,
                    branch_id=data["branch"].pk,
                    department_id=data["department"].pk,
                    effective_date=data["effective_date"],
                    actor=request.user,
                    reason=data["reason"],
                )

            except ValidationError as exc:

                form.add_error(None, exc)

            except (
                Employee.DoesNotExist,
                Branch.DoesNotExist,
                Department.DoesNotExist,
            ):

                form.add_error(
                    None,
                    "A selected record no longer exists."
                )

            except IntegrityError:

                form.add_error(
                    None,
                    "Assignment conflict. Refresh and try again."
                )

            else:

                messages.success(
                    request,
                    "Employee assignment saved successfully."
                )

                return redirect(
                    "enterprise:employee_assignments"
                )

    else:

        form = EmployeeAssignmentForm()

    records = EmployeeAssignment.objects.select_related(
        "employee",
        "branch",
        "department",
        "assigned_by",
    ).order_by("-start_date", "-pk")

    search = request.GET.get("q", "").strip()
    status = request.GET.get("status", "")

    if search:

        records = records.filter(
            Q(employee__employee_number__icontains=search) |
            Q(employee__first_name__icontains=search) |
            Q(employee__last_name__icontains=search) |
            Q(branch__name__icontains=search) |
            Q(department__name__icontains=search)
        )

    if status == "current":

        records = records.filter(is_current=True)

    elif status == "historical":

        records = records.filter(is_current=False)

    page = Paginator(records, 25).get_page(
        request.GET.get("page")
    )

    employee_count = Employee.objects.count()

    assigned_count = EmployeeAssignment.objects.filter(
        is_current=True
    ).values("employee_id").distinct().count()

    return render(
        request,
        "enterprise/employee_assignments.html",
        {
            "form": form,
            "page": page,
            "search": search,
            "status": status,
            "employee_count": employee_count,
            "assigned_count": assigned_count,
            "unassigned_count": employee_count - assigned_count,
        }
    )

