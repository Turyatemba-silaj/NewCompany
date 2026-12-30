from datetime import timedelta

from django.apps import apps
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from enterprise.models import (
    EnterpriseRole,
    Organization,
    UserScopeGrant,
)

from .secure_attendance_services import (
    locked_identity,
    require,
    require_scope,
)


TRANSFER_PERMISSIONS = (
    "webroaster.view_employee",
    "webroaster.change_employee",
    "webroaster.view_deploymentarea",
    "webroaster.change_deploymentarea",
    "webroaster.add_deploymentarea",
)


def require_transfer_permissions(user, organization_id):

    for permission in TRANSFER_PERMISSIONS:
        require_scope(user, organization_id, permission)


@transaction.atomic
def transfer_employee(
    *,
    user,
    organization_id,
    employee_id,
    from_area_id,
    to_region_id,
    effective_date,
    reason,
):

    actor, hr_employee, identity = locked_identity(
        user=user,
        organization_id=organization_id,
    )

    require(
        hr_employee.role in ("hr_officer", "manager"),
        "Authorized HR employee required.",
    )

    require(
        hr_employee.pk != employee_id,
        "Self-transfer prohibited.",
    )

    grants = UserScopeGrant.objects.filter(
        user_id=actor.pk,
        organization_id=organization_id,
    )

    list(
        EnterpriseRole.objects.select_for_update().filter(
            group_id__in=grants.values("role_id")
        ).order_by("pk")
    )

    list(
        grants.select_for_update().order_by("pk")
    )

    Organization.objects.select_for_update().get(
        pk=organization_id,
        is_active=True,
    )

    require_transfer_permissions(actor, organization_id)

    reason = str(reason or "").strip()

    if not reason or len(reason) > 1000:
        raise ValidationError(
            "A transfer reason of up to 1000 characters is required."
        )

    if effective_date != timezone.localdate():
        raise ValidationError(
            "Transfers must take effect today."
        )

    Employee = apps.get_model("webroaster", "Employee")
    Area = apps.get_model("webroaster", "DeploymentArea")
    Region = apps.get_model("webroaster", "Region")
    Attendance = apps.get_model("webroaster", "Attendance")
    Site = apps.get_model("webroaster", "Site")

    employee = Employee.objects.select_for_update().filter(
        pk=employee_id,
        organization_id=organization_id,
        role__in=("guard", "supervisor"),
        status="active",
    ).first()

    require(
        employee is not None,
        "Employee is outside authorized transfer scope.",
    )

    if effective_date < employee.hire_date:
        raise ValidationError(
            "Transfer cannot precede employment."
        )

    areas = list(
        Area.objects.select_for_update().filter(
            employee_id=employee.pk
        ).order_by("pk")
    )

    previous = next(
        (area for area in areas if area.pk == from_area_id),
        None,
    )

    require(
        previous is not None,
        "Previous deployment is outside employee scope.",
    )

    if previous.status != "active":
        raise ValidationError(
            "Previous deployment is no longer active."
        )

    if previous.start_date >= effective_date:
        raise ValidationError(
            "Transfer must follow the previous deployment start date."
        )

    if previous.end_date and previous.end_date < effective_date:
        raise ValidationError(
            "Previous deployment has already ended."
        )

    if previous.region_id == to_region_id:
        raise ValidationError(
            "Choose a different deployment region."
        )

    for area in areas:

        if area.pk == previous.pk:
            continue

        if area.status == "cancelled":
            continue

        if area.end_date is None or area.end_date >= effective_date:
            raise ValidationError(
                "Another deployment overlaps the transfer period."
            )

    region = Region.objects.select_for_update().filter(
        pk=to_region_id
    ).first()

    if region is None:
        raise ValidationError(
            "Destination region does not exist."
        )

    # Do not silently remove or retain conflicting direct
    # site assignments. Require explicit reassignment.
    through = Site._meta.get_field("guards").remote_field.through

    direct_assignments = list(
        through.objects.select_for_update().filter(
            employee_id=employee.pk
        ).values_list("pk", flat=True)
    )

    if direct_assignments:
        raise ValidationError(
            "Resolve direct site assignments before regional transfer."
        )

    attendance_filter = (
        Q(employee_id=employee.pk)
        | Q(scheduled_guard_id=employee.pk)
        | Q(attended_guard_id=employee.pk)
        | Q(verified_by_id=employee.pk)
    )

    if Attendance.objects.filter(
        attendance_filter,
        date__gte=effective_date,
    ).exists():
        raise ValidationError(
            "Resolve attendance on or after the transfer date first."
        )

    previous.end_date = effective_date - timedelta(days=1)
    previous.status = "completed"

    previous.save(
        update_fields=[
            "end_date",
            "status",
            "updated_at",
        ]
    )

    new_area = Area.objects.create(
        employee=employee,
        region=region,
        start_date=effective_date,
        status="active",
        transferred_by_hr_manager=hr_employee,
        transfer_notes=reason,
    )

    require_transfer_permissions(actor, organization_id)

    return new_area
