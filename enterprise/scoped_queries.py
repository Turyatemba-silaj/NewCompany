from django.db.models import Exists, OuterRef, Q, F
from django.utils import timezone
from django.db.models.functions import Now

from enterprise.authorization import active_user

from enterprise.models import (
    Organization,
    Branch,
    Department,
    EmployeeAssignment,
    UserScopeGrant,
)

from enterprise.role_services import (
    available_role_permissions,
)

from webroaster.models import Employee


def eligible_grants(user, permission):

    actor = active_user(user)

    empty = UserScopeGrant.objects.none()

    if actor is None:
        return empty

    if not isinstance(permission, str):
        return empty

    parts = permission.split(".")

    if len(parts) != 2:
        return empty

    app_label, codename = parts

    if not app_label or not codename:
        return empty

    permissions = list(
        available_role_permissions().filter(
            content_type__app_label=app_label,
            codename=codename
        ).values_list("pk", "content_type__model")[:2]
    )

    if len(permissions) != 1:
        return empty

    permission_id, permission_model = permissions[0]
    from enterprise.saas_services import denied_organizations, module_for_permission


    grants = UserScopeGrant.objects.filter(
        user_id=actor.pk,
        user__is_active=True,
        organization__is_active=True,
        is_active=True,
        revoked_at__isnull=True,
        revoked_by__isnull=True,
        valid_from__lte=Now(),
        role__name__startswith="SECURE360 | ",
        role__enterprise_role__is_active=True,
        role__enterprise_role__permissions__pk=permission_id,
    )

    grants = grants.filter(
        Q(valid_until__isnull=True)
        | Q(valid_until__gt=Now())
    )

    grants = grants.filter(
        Q(branch__isnull=True)
        | Q(
            branch__is_active=True,
            branch__organization_id=F("organization_id")
        )
    )

    grants = grants.filter(
        Q(department__isnull=True)
        | Q(
            department__is_active=True,
            department__organization_id=F("organization_id")
        )
    )

    grants = grants.exclude(
        role__permissions__isnull=False
    ).exclude(
        role__user__isnull=False
    )

    return grants.exclude(organization_id__in=denied_organizations(module_for_permission(app_label, permission_model, codename)))


def scoped_organizations(user):

    grants = eligible_grants(
        user,
        "enterprise.view_organization"
    ).filter(
        organization_id=OuterRef("pk"),
        branch__isnull=True,
        department__isnull=True
    )

    return Organization.objects.filter(
        is_active=True
    ).filter(
        Exists(grants)
    )


def scoped_branches(user):

    grants = eligible_grants(
        user,
        "enterprise.view_branch"
    ).filter(
        organization_id=OuterRef("organization_id"),
        department__isnull=True
    ).filter(
        Q(branch__isnull=True)
        | Q(branch_id=OuterRef("pk"))
    )

    return Branch.objects.filter(
        is_active=True,
        organization__is_active=True
    ).filter(
        Exists(grants)
    )


def scoped_departments(user):

    grants = eligible_grants(
        user,
        "enterprise.view_department"
    ).filter(
        organization_id=OuterRef("organization_id"),
        branch__isnull=True
    ).filter(
        Q(department__isnull=True)
        | Q(department_id=OuterRef("pk"))
    )

    return Department.objects.filter(
        is_active=True,
        organization__is_active=True
    ).filter(
        Exists(grants)
    )


def scoped_employee_assignments(user):

    grants = eligible_grants(
        user,
        "webroaster.view_employee"
    ).filter(
        organization_id=OuterRef(
            "branch__organization_id"
        )
    )

    grants = grants.filter(
        Q(branch__isnull=True)
        | Q(branch_id=OuterRef("branch_id"))
    )

    grants = grants.filter(
        Q(department__isnull=True)
        | Q(department_id=OuterRef("department_id"))
    )

    assignments = EmployeeAssignment.objects.filter(
        is_current=True,
        end_date__isnull=True,
        start_date__lte=timezone.localdate(),
        branch__is_active=True,
        department__is_active=True,
        branch__organization__is_active=True,
        department__organization__is_active=True,
        branch__organization_id=F(
            "department__organization_id"
        )
    )

    return assignments.filter(
        Exists(grants)
    )


def scoped_employees(user):

    assignments = scoped_employee_assignments(
        user
    ).filter(
        employee_id=OuterRef("pk")
    )

    return Employee.objects.filter(
        Exists(assignments)
    )
