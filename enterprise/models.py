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
