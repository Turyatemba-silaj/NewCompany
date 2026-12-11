from django.db import models


class Organization(models.Model):
    name = models.CharField(max_length=200)
    code = models.CharField(max_length=30, unique=True)
    registration_number = models.CharField(
        max_length=100, blank=True
    )
    email = models.EmailField(blank=True)
    phone = models.CharField(max_length=30, blank=True)
    address = models.TextField(blank=True)
    logo = models.FileField(
        upload_to="organization/logos/",
        blank=True
    )
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return self.name


class Branch(models.Model):
    organization = models.ForeignKey(
        Organization,
        on_delete=models.PROTECT,
        related_name="branches"
    )
    region = models.ForeignKey(
        "webroaster.Region",
        on_delete=models.PROTECT,
        related_name="enterprise_branches",
        null=True,
        blank=True
    )
    name = models.CharField(max_length=150)
    code = models.CharField(max_length=30)
    address = models.TextField(blank=True)
    email = models.EmailField(blank=True)
    phone = models.CharField(max_length=30, blank=True)
    is_headquarters = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name_plural = "Branches"
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "code"],
                name="enterprise_unique_branch_code"
            )
        ]

    def __str__(self):
        return f"{self.code} - {self.name}"


class Department(models.Model):
    organization = models.ForeignKey(
        Organization,
        on_delete=models.PROTECT,
        related_name="departments"
    )
    name = models.CharField(max_length=150)
    code = models.CharField(max_length=30)
    description = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "code"],
                name="enterprise_unique_department_code"
            )
        ]

    def __str__(self):
        return self.name
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db.models import Q, F


class EmployeeAssignment(models.Model):

    employee = models.ForeignKey(
        "webroaster.Employee",
        on_delete=models.PROTECT,
        related_name="enterprise_assignments"
    )

    branch = models.ForeignKey(
        Branch,
        on_delete=models.PROTECT,
        related_name="employee_assignments"
    )

    department = models.ForeignKey(
        Department,
        on_delete=models.PROTECT,
        related_name="employee_assignments"
    )

    start_date = models.DateField()

    end_date = models.DateField(
        null=True,
        blank=True
    )

    is_current = models.BooleanField(default=True)

    assignment_reason = models.TextField(blank=True)

    assigned_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="enterprise_assignments_created"
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:

        ordering = ["-start_date", "-pk"]

        indexes = [
            models.Index(fields=["employee", "start_date"]),
            models.Index(fields=["branch", "is_current"]),
            models.Index(fields=["department", "is_current"]),
        ]

        constraints = [
            models.UniqueConstraint(
                fields=["employee"],
                condition=Q(is_current=True),
                name="enterprise_one_current_assignment"
            ),
            models.CheckConstraint(
                condition=(
                    Q(end_date__isnull=True) |
                    Q(end_date__gte=F("start_date"))
                ),
                name="enterprise_valid_assignment_dates"
            ),
            models.CheckConstraint(
                condition=(
                    Q(is_current=True, end_date__isnull=True) |
                    Q(is_current=False, end_date__isnull=False)
                ),
                name="enterprise_assignment_status_dates"
            ),
        ]

    def clean(self):

        super().clean()

        if self.branch_id and self.department_id:

            if self.branch.organization_id != self.department.organization_id:
                raise ValidationError(
                    "Branch and department must belong to the same organization."
                )

        if self.end_date and self.start_date:

            if self.end_date < self.start_date:
                raise ValidationError(
                    "End date cannot precede start date."
                )

        if self.is_current and self.end_date:
            raise ValidationError(
                "Current assignments cannot have an end date."
            )

        if not self.is_current and not self.end_date:
            raise ValidationError(
                "Historical assignments require an end date."
            )

    def __str__(self):

        return (
            f"{self.employee} - "
            f"{self.branch} - "
            f"{self.department}"
        )

class UserScopeGrant(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="enterprise_scope_grants"
    )

    role = models.ForeignKey(
        "auth.Group",
        on_delete=models.PROTECT,
        related_name="enterprise_scope_grants"
    )

    organization = models.ForeignKey(
        Organization,
        on_delete=models.PROTECT,
        related_name="access_grants"
    )

    branch = models.ForeignKey(
        Branch,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="access_grants"
    )

    department = models.ForeignKey(
        Department,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="access_grants"
    )

    valid_from = models.DateTimeField()
    valid_until = models.DateTimeField(null=True, blank=True)
    is_active = models.BooleanField(default=True)

    granted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="enterprise_grants_issued"
    )

    grant_reason = models.TextField()

    revoked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="enterprise_grants_revoked"
    )

    revoked_at = models.DateTimeField(null=True, blank=True)
    revocation_reason = models.TextField(blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

        indexes = [
            models.Index(fields=["user", "is_active"]),
            models.Index(fields=["organization", "is_active"]),
            models.Index(fields=["branch", "is_active"]),
            models.Index(fields=["department", "is_active"]),
        ]

        constraints = [
            models.CheckConstraint(
                condition=(
                    Q(valid_until__isnull=True) |
                    Q(valid_until__gt=F("valid_from"))
                ),
                name="enterprise_valid_scope_period"
            ),
            models.CheckConstraint(
                condition=(
                    Q(
                        is_active=True,
                        revoked_at__isnull=True,
                        revoked_by__isnull=True
                    ) |
                    Q(
                        is_active=False,
                        revoked_at__isnull=False,
                        revoked_by__isnull=False
                    )
                ),
                name="enterprise_scope_revocation_state"
            ),
        ]

    def clean(self):
        super().clean()

        if self.branch_id and self.organization_id:
            if self.branch.organization_id != self.organization_id:
                raise ValidationError(
                    "Branch must belong to the selected organization."
                )

        if self.department_id and self.organization_id:
            if self.department.organization_id != self.organization_id:
                raise ValidationError(
                    "Department must belong to the selected organization."
                )

        if self.valid_from and self.valid_until:
            if self.valid_until <= self.valid_from:
                raise ValidationError(
                    "Expiry must follow the start date."
                )

        if not (self.grant_reason or "").strip():
            raise ValidationError(
                "An access grant reason is required."
            )

        if self.is_active:
            if self.revoked_by_id or self.revoked_at:
                raise ValidationError(
                    "Active grants cannot contain revocation details."
                )
        else:
            if not self.revoked_by_id or not self.revoked_at:
                raise ValidationError(
                    "Revocation requires an actor and timestamp."
                )

            if not (self.revocation_reason or "").strip():
                raise ValidationError(
                    "A revocation reason is required."
                )

    def __str__(self):
        return f"{self.user} - {self.role} - {self.organization}"

class EnterpriseRole(models.Model):

    group = models.OneToOneField(
        "auth.Group",
        on_delete=models.PROTECT,
        related_name="enterprise_role"
    )

    display_name = models.CharField(
        max_length=150,
        unique=True
    )

    description = models.TextField(blank=True)

    permissions = models.ManyToManyField(
        "auth.Permission",
        blank=True,
        related_name="enterprise_roles"
    )

    is_active = models.BooleanField(default=False)

    created_at = models.DateTimeField(auto_now_add=True)

    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["display_name"]

    def clean(self):
        super().clean()

        if self.group_id:
            if not self.group.name.startswith("SECURE360 | "):
                raise ValidationError(
                    "Enterprise roles require a dedicated group."
                )

            if self.group.permissions.exists():
                raise ValidationError(
                    "Enterprise groups must not contain global permissions."
                )

            if self.group.user_set.exists():
                raise ValidationError(
                    "Enterprise groups must not contain direct memberships."
                )

    def __str__(self):
        return self.display_name
