
from django.contrib.auth.decorators import login_required
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.shortcuts import render
from django.views.decorators.http import require_safe
from django.urls import reverse

from enterprise.models import (
    Organization,
    Branch,
    Department,
    EmployeeAssignment,
    EnterpriseRole,
    UserScopeGrant,
)


@login_required
@require_safe
def settings_center(request):

    user = request.user

    if not get_user_model().objects.filter(
        pk=user.pk,
        is_active=True,
        is_staff=True,
        is_superuser=True,
    ).exists():
        raise PermissionDenied

    from webroaster.views import build_navigation

    statistics = [
        ("Organizations", Organization.objects.count()),
        ("Branches", Branch.objects.count()),
        ("Departments", Department.objects.count()),
        ("Current assignments", EmployeeAssignment.objects.filter(
            is_current=True
        ).count()),
        ("Enterprise roles", EnterpriseRole.objects.count()),
        ("Active roles", EnterpriseRole.objects.filter(
            is_active=True
        ).count()),
        ("Enabled grant records", UserScopeGrant.objects.filter(
            is_active=True
        ).count()),
    ]

    sections = [
        {
            "title": "Organization Management",
            "description": "Manage enterprise structure and employee assignments.",
            "links": [
                ("Organizations", reverse(
                    "enterprise:records",
                    args=["organizations"]
                )),
                ("Branches", reverse(
                    "enterprise:records",
                    args=["branches"]
                )),
                ("Departments", reverse(
                    "enterprise:records",
                    args=["departments"]
                )),
                ("Employee Assignments", reverse(
                    "enterprise:employee_assignments"
                )),
            ],
            "status": "Available",
        },
    ]

    planned = [
        ("User and Access Management",
         "Roles, permissions, access scopes and identities."),
        ("Module Configuration",
         "Module activation and departmental allocation."),
        ("Workflow and Automation",
         "Approval policies, escalation and automation."),
        ("Device and IoT Management",
         "Device registration, security and health."),
        ("Biometric Configuration",
         "Attendance devices and enrollment policies."),
        ("Guard Tour Configuration",
         "Patrol schedules, checkpoints and compliance."),
        ("Fleet Configuration",
         "GPS tracking, fuel, mileage and maintenance."),
        ("Financial Configuration",
         "Payroll policies and financial controls."),
        ("Reporting and Notifications",
         "Integrated reports and notification rules."),
        ("Integration and Offline Settings",
         "APIs, hybrid operations and synchronization."),
        ("System Security and Maintenance",
         "Audit, backup, recovery and system health."),
    ]

    for title, description in planned:
        sections.append({
            "title": title,
            "description": description,
            "links": [],
            "status": "Pending integration",
        })

    context = {
        "page_title": "System Settings",
        "sidebar_departments": build_navigation(user),
        "active_model": "system-settings",
        "statistics": statistics,
        "sections": sections,
    }

    return render(
        request,
        "enterprise/settings_center.html",
        context,
    )
