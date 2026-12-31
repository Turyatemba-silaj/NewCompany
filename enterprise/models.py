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

# SECURE360 CENTRAL BUSINESS WORKFLOW FOUNDATION

class WorkflowPolicy(models.Model):

    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        PUBLISHED = "published", "Published"
        RETIRED = "retired", "Retired"

    organization = models.ForeignKey(
        Organization,
        on_delete=models.PROTECT,
        related_name="workflow_policies"
    )

    code = models.SlugField(max_length=80)

    name = models.CharField(max_length=200)

    description = models.TextField(blank=True)

    version = models.PositiveIntegerField(default=1)

    target_model = models.ForeignKey(
        "contenttypes.ContentType",
        on_delete=models.PROTECT,
        related_name="enterprise_workflow_policies"
    )

    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.DRAFT
    )

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="workflow_policies_created"
    )

    published_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="workflow_policies_published"
    )

    published_at = models.DateTimeField(
        null=True,
        blank=True
    )

    created_at = models.DateTimeField(
        auto_now_add=True
    )

    updated_at = models.DateTimeField(
        auto_now=True
    )

    class Meta:

        ordering = ["organization", "code", "-version"]

        verbose_name_plural = "Workflow policies"

        constraints = [
            models.UniqueConstraint(
                fields=["organization", "code", "version"],
                name="enterprise_unique_workflow_version"
            ),
            models.CheckConstraint(
                condition=Q(version__gte=1),
                name="enterprise_workflow_version_positive"
            ),
            models.CheckConstraint(
                condition=(
                    Q(
                        status="draft",
                        published_at__isnull=True,
                        published_by__isnull=True
                    )
                    | Q(
                        status__in=["published", "retired"],
                        published_at__isnull=False,
                        published_by__isnull=False
                    )
                ),
                name="enterprise_workflow_publication_valid"
            ),
            models.UniqueConstraint(
                fields=["organization", "code"],
                condition=Q(status="published"),
                name="enterprise_one_published_workflow"
            ),
        ]

        indexes = [
            models.Index(
                fields=["organization", "status"]
            ),
            models.Index(
                fields=["target_model", "status"]
            ),
        ]

    def __str__(self):
        return f"{self.name} (v{self.version})"

    def clean(self):

        super().clean()

        if self.target_model_id:
            if self.target_model.app_label not in (
                "webroaster", "banking", "enterprise"
            ):
                raise ValidationError(
                    "Unsupported workflow target application."
                )

        if not self.name.strip():
            raise ValidationError(
                "Workflow name is required."
            )


class WorkflowStage(models.Model):

    policy = models.ForeignKey(
        WorkflowPolicy,
        on_delete=models.PROTECT,
        related_name="stages"
    )

    code = models.SlugField(max_length=80)

    name = models.CharField(max_length=150)

    sequence = models.PositiveIntegerField()

    description = models.TextField(blank=True)

    responsible_role = models.ForeignKey(
        EnterpriseRole,
        on_delete=models.PROTECT,
        related_name="workflow_stages"
    )

    required_permission = models.ForeignKey(
        "auth.Permission",
        on_delete=models.PROTECT,
        related_name="enterprise_workflow_stages"
    )

    prevent_self_approval = models.BooleanField(
        default=True
    )

    require_distinct_actor = models.BooleanField(
        default=True
    )

    require_comments = models.BooleanField(
        default=False
    )

    deadline_hours = models.PositiveIntegerField(
        null=True,
        blank=True
    )

    created_at = models.DateTimeField(
        auto_now_add=True
    )

    updated_at = models.DateTimeField(
        auto_now=True
    )

    class Meta:

        ordering = ["policy", "sequence"]

        constraints = [
            models.UniqueConstraint(
                fields=["policy", "code"],
                name="enterprise_unique_stage_code"
            ),
            models.UniqueConstraint(
                fields=["policy", "sequence"],
                name="enterprise_unique_stage_sequence"
            ),
            models.CheckConstraint(
                condition=Q(sequence__gte=1),
                name="enterprise_stage_sequence_positive"
            ),
            models.CheckConstraint(
                condition=(
                    Q(deadline_hours__isnull=True)
                    | Q(deadline_hours__gte=1)
                ),
                name="enterprise_stage_deadline_positive"
            ),
        ]

    def __str__(self):
        return f"{self.policy.code}: {self.name}"

    def clean(self):

        super().clean()

        if self.policy_id:

            if self.policy.status != "draft":
                raise ValidationError(
                    "Only draft workflow stages may be configured."
                )

        if self.required_permission_id:

            from enterprise.role_services import (
                available_role_permissions
            )

            if not available_role_permissions().filter(
                pk=self.required_permission_id
            ).exists():

                raise ValidationError(
                    "Permission is not available for workflow use."
                )

        if (
            self.responsible_role_id
            and self.required_permission_id
        ):

            if not self.responsible_role.permissions.filter(
                pk=self.required_permission_id
            ).exists():

                raise ValidationError(
                    "The responsible role must contain "
                    "the required permission."
                )

        if not self.name.strip():

            raise ValidationError(
                "Workflow stage name is required."
            )

# SECURE360 BUSINESS WORKFLOW TRANSITIONS

class WorkflowTransition(models.Model):

    class Outcome(models.TextChoices):
        CONTINUE = "continue", "Continue Workflow"
        COMPLETED = "completed", "Completed"
        REJECTED = "rejected", "Rejected"
        CANCELLED = "cancelled", "Cancelled"

    policy = models.ForeignKey(
        WorkflowPolicy,
        on_delete=models.PROTECT,
        related_name="transitions"
    )

    from_stage = models.ForeignKey(
        WorkflowStage,
        on_delete=models.PROTECT,
        related_name="outgoing_transitions"
    )

    to_stage = models.ForeignKey(
        WorkflowStage,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="incoming_transitions"
    )

    action = models.SlugField(
        max_length=80
    )

    label = models.CharField(
        max_length=150
    )

    description = models.TextField(
        blank=True
    )

    outcome = models.CharField(
        max_length=20,
        choices=Outcome.choices,
        default=Outcome.CONTINUE
    )

    require_comments = models.BooleanField(
        default=False
    )

    created_at = models.DateTimeField(
        auto_now_add=True
    )

    updated_at = models.DateTimeField(
        auto_now=True
    )

    class Meta:

        ordering = [
            "policy",
            "from_stage",
            "action"
        ]

        constraints = [

            models.UniqueConstraint(
                fields=[
                    "policy",
                    "from_stage",
                    "action"
                ],
                name="enterprise_unique_workflow_action"
            ),

            models.CheckConstraint(
                condition=(
                    Q(
                        outcome="continue",
                        to_stage__isnull=False
                    )
                    | Q(
                        outcome__in=[
                            "completed",
                            "rejected",
                            "cancelled"
                        ],
                        to_stage__isnull=True
                    )
                ),
                name="enterprise_transition_destination_valid"
            ),

            models.CheckConstraint(
                condition=(
                    Q(to_stage__isnull=True)
                    | ~Q(to_stage=F("from_stage"))
                ),
                name="enterprise_transition_no_self_loop"
            ),

            models.CheckConstraint(
                condition=(
                    ~Q(outcome__in=["rejected", "cancelled"])
                    | Q(require_comments=True)
                ),
                name="enterprise_transition_reason_required"
            ),
        ]

        indexes = [

            models.Index(
                fields=[
                    "policy",
                    "from_stage"
                ]
            ),
        ]

    def __str__(self):

        return (
            f"{self.policy.code}: "
            f"{self.from_stage.code} - {self.action}"
        )

    def clean(self):

        super().clean()

        if not self.label.strip():

            raise ValidationError(
                "Transition label is required."
            )

        if self.policy_id:

            if self.policy.status != "draft":

                raise ValidationError(
                    "Only draft workflow transitions "
                    "may be configured."
                )

        if self.pk:

            previous = (
                WorkflowTransition.objects
                .filter(pk=self.pk)
                .select_related("policy")
                .first()
            )

            if previous:

                if previous.policy.status != "draft":

                    raise ValidationError(
                        "Published or retired workflow "
                        "transitions cannot be modified."
                    )

                if previous.policy_id != self.policy_id:

                    raise ValidationError(
                        "A transition cannot be moved "
                        "to another workflow policy."
                    )

        if self.policy_id and self.from_stage_id:

            if self.from_stage.policy_id != self.policy_id:

                raise ValidationError(
                    "Source stage must belong to "
                    "the same workflow policy."
                )

        if self.policy_id and self.to_stage_id:

            if self.to_stage.policy_id != self.policy_id:

                raise ValidationError(
                    "Destination stage must belong to "
                    "the same workflow policy."
                )

        if self.from_stage_id and self.to_stage_id:

            if self.from_stage_id == self.to_stage_id:

                raise ValidationError(
                    "A transition cannot return "
                    "to the same stage."
                )

            if (
                self.to_stage.sequence
                <= self.from_stage.sequence
            ):

                raise ValidationError(
                    "Destination stage must follow "
                    "the source stage."
                )

        if self.outcome == "continue":

            if not self.to_stage_id:

                raise ValidationError(
                    "Continuing transitions require "
                    "a destination stage."
                )

        elif self.to_stage_id:

            raise ValidationError(
                "Terminal transitions cannot have "
                "a destination stage."
            )

        if self.outcome in ("rejected", "cancelled"):

            if not self.require_comments:

                raise ValidationError(
                    "Rejection and cancellation "
                    "require decision comments."
                )

# SECURE360 BUSINESS WORKFLOW INSTANCES

class WorkflowInstance(models.Model):

    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        COMPLETED = "completed", "Completed"
        REJECTED = "rejected", "Rejected"
        CANCELLED = "cancelled", "Cancelled"

    policy = models.ForeignKey(
        WorkflowPolicy,
        on_delete=models.PROTECT,
        related_name="instances"
    )

    content_type = models.ForeignKey(
        "contenttypes.ContentType",
        on_delete=models.PROTECT,
        related_name="enterprise_workflow_instances"
    )

    object_id = models.PositiveBigIntegerField()

    organization = models.ForeignKey(
        Organization,
        on_delete=models.PROTECT,
        related_name="workflow_instances"
    )

    branch = models.ForeignKey(
        Branch,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="workflow_instances"
    )

    department = models.ForeignKey(
        Department,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="workflow_instances"
    )

    current_stage = models.ForeignKey(
        WorkflowStage,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="current_instances"
    )

    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="business_workflows_requested"
    )

    subject_employee = models.ForeignKey(
        "webroaster.Employee",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="business_workflows"
    )

    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.ACTIVE
    )

    revision = models.PositiveBigIntegerField(
        default=1
    )

    stage_entered_at = models.DateTimeField()

    completed_at = models.DateTimeField(
        null=True,
        blank=True
    )

    created_at = models.DateTimeField(
        auto_now_add=True
    )

    updated_at = models.DateTimeField(
        auto_now=True
    )

    class Meta:

        ordering = ["-created_at", "-pk"]

        permissions = (
            ("submit_workflow", "Can submit business workflows"),
            ("verify_workflow", "Can verify business workflows"),
            ("review_workflow", "Can review business workflows"),
            ("approve_workflow", "Can approve business workflows"),
            ("reject_workflow", "Can reject business workflows"),
            ("authorize_workflow", "Can authorize financial commitments"),
            ("disburse_workflow", "Can disburse authorized payments"),
            ("cancel_workflow", "Can cancel business workflows"),
            ("audit_workflow", "Can audit business workflows"),
            ("delegate_workflow", "Can delegate workflow authority"),
            ("configure_workflow", "Can configure workflow policies"),
            ("publish_workflow", "Can publish workflow policies"),
        )


        constraints = [

            models.UniqueConstraint(
                fields=["content_type", "object_id"],
                name="enterprise_unique_workflow_object"
            ),

            models.CheckConstraint(
                condition=Q(object_id__gte=1),
                name="enterprise_workflow_object_positive"
            ),

            models.CheckConstraint(
                condition=Q(revision__gte=1),
                name="enterprise_workflow_revision_positive"
            ),

            models.CheckConstraint(
                condition=(
                    Q(
                        status="active",
                        current_stage__isnull=False,
                        completed_at__isnull=True
                    )
                    | Q(
                        status__in=[
                            "completed",
                            "rejected",
                            "cancelled"
                        ],
                        current_stage__isnull=True,
                        completed_at__isnull=False
                    )
                ),
                name="enterprise_instance_status_valid"
            ),

            models.CheckConstraint(
                condition=(
                    Q(completed_at__isnull=True)
                    | Q(
                        completed_at__gte=F(
                            "stage_entered_at"
                        )
                    )
                ),
                name="enterprise_instance_completion_valid"
            ),
        ]

        indexes = [

            models.Index(
                fields=["organization", "status"]
            ),

            models.Index(
                fields=["branch", "status"]
            ),

            models.Index(
                fields=["department", "status"]
            ),

            models.Index(
                fields=["current_stage", "status"]
            ),

            models.Index(
                fields=["requested_by", "status"]
            ),

            models.Index(
                fields=["status", "stage_entered_at"]
            ),
        ]

    def __str__(self):

        return (
            f"{self.policy.code} - "
            f"{self.object_id} - {self.status}"
        )

    def clean(self):

        super().clean()

        if self.policy_id:

            if (
                self.policy.organization_id
                != self.organization_id
            ):
                raise ValidationError(
                    "Workflow policy and instance "
                    "must belong to the same organization."
                )

            if (
                self.policy.target_model_id
                != self.content_type_id
            ):
                raise ValidationError(
                    "Business record type does not "
                    "match the workflow policy."
                )

            if self._state.adding:

                if self.policy.status != "published":

                    raise ValidationError(
                        "New workflow instances require "
                        "a published policy."
                    )

            elif self.policy.status not in (
                "published", "retired"
            ):

                raise ValidationError(
                    "Invalid workflow policy status."
                )

        if self._state.adding:

            if self.status != "active":

                raise ValidationError(
                    "New workflow instances must be active."
                )

            if self.revision != 1:

                raise ValidationError(
                    "New workflows must start at revision one."
                )

            if self.policy_id and self.current_stage_id:

                first_stage = (
                    self.policy.stages
                    .order_by("sequence")
                    .first()
                )

                if (
                    first_stage is None
                    or first_stage.pk != self.current_stage_id
                ):

                    raise ValidationError(
                        "New workflows must start "
                        "at the initial stage."
                    )

        if self.current_stage_id and self.policy_id:

            if (
                self.current_stage.policy_id
                != self.policy_id
            ):

                raise ValidationError(
                    "Current stage must belong "
                    "to the assigned workflow policy."
                )

        if self.branch_id:

            if (
                self.branch.organization_id
                != self.organization_id
            ):

                raise ValidationError(
                    "Branch belongs to another organization."
                )

        if self.department_id:

            if (
                self.department.organization_id
                != self.organization_id
            ):

                raise ValidationError(
                    "Department belongs to another organization."
                )

        if self._state.adding:

            if self.organization_id:

                if not self.organization.is_active:

                    raise ValidationError(
                        "Organization is inactive."
                    )

            if self.branch_id and not self.branch.is_active:

                raise ValidationError(
                    "Branch is inactive."
                )

            if (
                self.department_id
                and not self.department.is_active
            ):

                raise ValidationError(
                    "Department is inactive."
                )

            if (
                self.requested_by_id
                and not self.requested_by.is_active
            ):

                raise ValidationError(
                    "Requesting user is inactive."
                )

        if self.content_type_id and self.object_id:

            model = self.content_type.model_class()

            if model is None:

                raise ValidationError(
                    "Business record model is unavailable."
                )

            if not model._base_manager.filter(
                pk=self.object_id
            ).exists():

                raise ValidationError(
                    "Referenced business record does not exist."
                )

        if self.pk:

            previous = (
                WorkflowInstance.objects
                .filter(pk=self.pk)
                .first()
            )

            if previous:

                immutable_fields = (
                    "policy_id",
                    "content_type_id",
                    "object_id",
                    "organization_id",
                    "branch_id",
                    "department_id",
                    "requested_by_id",
                    "subject_employee_id",
                )

                for field in immutable_fields:

                    if (
                        getattr(previous, field)
                        != getattr(self, field)
                    ):

                        raise ValidationError(
                            "Workflow identity and original "
                            "scope cannot be changed."
                        )

                if previous.status != "active":

                    raise ValidationError(
                        "Closed workflow instances "
                        "cannot be modified."
                    )

                if self.revision != previous.revision + 1:

                    raise ValidationError(
                        "Workflow revision must increase "
                        "by exactly one."
                    )


import uuid

from django.core.validators import RegexValidator


class WorkflowExecutionRecord(models.Model):

    execution_id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )

    workflow = models.ForeignKey(
        WorkflowInstance,
        on_delete=models.PROTECT,
        related_name="execution_records",
    )

    transition = models.ForeignKey(
        WorkflowTransition,
        on_delete=models.PROTECT,
        related_name="execution_records",
    )

    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="workflow_executions",
    )

    idempotency_key = models.UUIDField(
        unique=True,
        editable=False,
    )

    request_fingerprint = models.CharField(
        max_length=64,
        validators=[
            RegexValidator(
                regex=r"^[0-9a-f]{64}$",
                message="Invalid SHA-256 fingerprint.",
            )
        ],
    )

    action = models.CharField(max_length=80)

    expected_revision = models.PositiveBigIntegerField()

    resulting_revision = models.PositiveBigIntegerField()

    resulting_status = models.CharField(
        max_length=20,
        choices=WorkflowInstance.Status.choices,
    )

    created_at = models.DateTimeField(auto_now_add=True)

    completed_at = models.DateTimeField()

    class Meta:

        ordering = ["-created_at"]

        default_permissions = ()

        constraints = [

            models.UniqueConstraint(
                fields=["workflow", "expected_revision"],
                name="enterprise_exec_unique_revision",
            ),

            models.CheckConstraint(
                condition=Q(expected_revision__gte=1),
                name="enterprise_exec_positive_revision",
            ),

            models.CheckConstraint(
                condition=Q(
                    resulting_revision=F("expected_revision") + 1
                ),
                name="enterprise_exec_revision_increment",
            ),

            models.CheckConstraint(
                condition=Q(
                    resulting_status__in=[
                        "active",
                        "completed",
                        "rejected",
                        "cancelled",
                    ]
                ),
                name="enterprise_exec_valid_status",
            ),

            models.CheckConstraint(
                condition=Q(
                    action__in=[
                        "submit",
                        "verify",
                        "review",
                        "approve",
                        "reject",
                        "authorize",
                        "disburse",
                        "cancel",
                    ]
                ),
                name="enterprise_exec_valid_action",
            ),

            models.CheckConstraint(
                condition=Q(
                    request_fingerprint__regex=r"^[0-9a-f]{64}$"
                ),
                name="enterprise_exec_valid_fingerprint",
            ),

        ]

        indexes = [

            models.Index(
                fields=["workflow", "created_at"],
                name="ent_exec_workflow_time_idx",
            ),

            models.Index(
                fields=["actor", "created_at"],
                name="ent_exec_actor_time_idx",
            ),

            models.Index(
                fields=["action", "created_at"],
                name="ent_exec_action_time_idx",
            ),

        ]

    def __str__(self):
        return str(self.execution_id)

    def clean(self):

        super().clean()

        if not self._state.adding:
            raise ValidationError(
                "Execution records cannot be modified."
            )

        if self.workflow_id and self.transition_id:

            if (
                self.workflow.policy_id
                != self.transition.policy_id
            ):
                raise ValidationError(
                    "Transition and workflow policies differ."
                )

            if self.action != self.transition.action:
                raise ValidationError(
                    "Execution action does not match transition."
                )

            expected_status = (
                "active"
                if self.transition.outcome == "continue"
                else self.transition.outcome
            )

            if self.resulting_status != expected_status:
                raise ValidationError(
                    "Resulting status does not match transition."
                )

            if (
                self.resulting_revision
                != self.workflow.revision
            ):
                raise ValidationError(
                    "Execution revision does not match workflow."
                )

            if self.resulting_status != self.workflow.status:
                raise ValidationError(
                    "Execution status does not match workflow."
                )

            if (
                self.workflow.current_stage_id
                != self.transition.to_stage_id
            ):
                raise ValidationError(
                    "Execution destination does not match workflow."
                )

    def save(self, *args, **kwargs):

        if not self._state.adding:
            raise ValidationError(
                "Execution records cannot be modified."
            )

        kwargs["force_insert"] = True

        self.full_clean()

        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):

        raise ValidationError(
            "Execution records cannot be deleted."
        )



# SECURE360 VERIFIED EMPLOYEE IDENTITY FOUNDATION

from django.conf import settings as identity_settings
from django.core.exceptions import ValidationError as IdentityValidationError
from django.db import models as identity_models


class EmployeeIdentity(identity_models.Model):

    employee = identity_models.OneToOneField(
        "webroaster.Employee",
        on_delete=identity_models.PROTECT,
        related_name="enterprise_identity",
    )

    user = identity_models.OneToOneField(
        identity_settings.AUTH_USER_MODEL,
        on_delete=identity_models.PROTECT,
        related_name="enterprise_employee_identity",
    )

    is_active = identity_models.BooleanField(
        default=False,
    )

    verified_by = identity_models.ForeignKey(
        identity_settings.AUTH_USER_MODEL,
        on_delete=identity_models.PROTECT,
        related_name="verified_employee_identities",
        null=True,
        blank=True,
    )

    verified_at = identity_models.DateTimeField(
        null=True,
        blank=True,
    )

    verification_reason = identity_models.TextField(
        blank=True,
    )

    revoked_by = identity_models.ForeignKey(
        identity_settings.AUTH_USER_MODEL,
        on_delete=identity_models.PROTECT,
        related_name="revoked_employee_identities",
        null=True,
        blank=True,
    )

    revoked_at = identity_models.DateTimeField(
        null=True,
        blank=True,
    )

    revocation_reason = identity_models.TextField(
        blank=True,
    )

    created_at = identity_models.DateTimeField(
        auto_now_add=True,
    )

    updated_at = identity_models.DateTimeField(
        auto_now=True,
    )

    class Meta:

        ordering = ["employee_id"]

        default_permissions = ()

        constraints = [

            identity_models.CheckConstraint(
                condition=(
                    identity_models.Q(
                        is_active=False
                    )
                    |
                    identity_models.Q(
                        is_active=True,
                        verified_by__isnull=False,
                        verified_at__isnull=False,
                        revoked_by__isnull=True,
                        revoked_at__isnull=True,
                    )
                ),
                name="ent_identity_active_verified",
            ),

            identity_models.CheckConstraint(
                condition=(
                    identity_models.Q(
                        verified_by__isnull=True,
                        verified_at__isnull=True,
                    )
                    |
                    identity_models.Q(
                        verified_by__isnull=False,
                        verified_at__isnull=False,
                    )
                ),
                name="ent_identity_verification_pair",
            ),

            identity_models.CheckConstraint(
                condition=(
                    identity_models.Q(
                        revoked_by__isnull=True,
                        revoked_at__isnull=True,
                    )
                    |
                    identity_models.Q(
                        revoked_by__isnull=False,
                        revoked_at__isnull=False,
                        is_active=False,
                        verified_at__isnull=False,
                    )
                ),
                name="ent_identity_revocation_pair",
            ),

            identity_models.CheckConstraint(
                condition=(
                    identity_models.Q(
                        verified_by__isnull=True
                    )
                    |
                    ~identity_models.Q(
                        verified_by=identity_models.F(
                            "user"
                        )
                    )
                ),
                name="ent_identity_no_self_verify",
            ),

            identity_models.CheckConstraint(
                condition=(
                    identity_models.Q(
                        revoked_at__isnull=True
                    )
                    |
                    identity_models.Q(
                        revoked_at__gte=identity_models.F(
                            "verified_at"
                        )
                    )
                ),
                name="ent_identity_revocation_order",
            ),

        ]

    def clean(self):

        super().clean()

        errors = {}

        if self.is_active:

            if not self.verified_by_id:
                errors["verified_by"] = (
                    "An active identity requires verification."
                )

            if not self.verified_at:
                errors["verified_at"] = (
                    "Verification timestamp is required."
                )

            if not self.verification_reason.strip():
                errors["verification_reason"] = (
                    "Verification reason is required."
                )

            if self.revoked_at or self.revoked_by_id:
                errors["is_active"] = (
                    "A revoked identity cannot be active."
                )

            if self.user_id and not self.user.is_active:
                errors["user"] = (
                    "Inactive user accounts cannot be linked actively."
                )

        if (
            self.user_id
            and self.verified_by_id == self.user_id
        ):
            errors["verified_by"] = (
                "Users cannot verify their own identity."
            )

        if self.revoked_at:

            if not self.revoked_by_id:
                errors["revoked_by"] = (
                    "Revocation officer is required."
                )

            if not self.revocation_reason.strip():
                errors["revocation_reason"] = (
                    "Revocation reason is required."
                )

        if self.pk:

            previous = type(self).objects.filter(
                pk=self.pk
            ).values(
                "employee_id",
                "user_id",
                "revoked_at",
            ).first()

            if previous:

                if previous["employee_id"] != self.employee_id:
                    errors["employee"] = (
                        "Employee identity cannot be reassigned."
                    )

                if previous["user_id"] != self.user_id:
                    errors["user"] = (
                        "Linked user cannot be reassigned."
                    )

                if previous["revoked_at"] and self.is_active:
                    errors["is_active"] = (
                        "Revoked identities cannot be reactivated."
                    )

        if errors:
            raise IdentityValidationError(errors)

    def save(self, *args, **kwargs):

        self.full_clean()

        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):

        raise IdentityValidationError(
            "Identity records must be retained for auditing."
        )

    def __str__(self):

        return (
            f"EmployeeIdentity("
            f"employee={self.employee_id}, "
            f"user={self.user_id})"
        )

# SECURE360 centralized configuration models
from enterprise.configuration_models import (
    ConfigurationCategory,
    ConfigurationDefinition,
    OrganizationConfiguration,
    BranchConfiguration,
    ConfigurationChangeLog,
)

# Attendance recording delegation is a distinct, narrowly scoped authority.
# It never creates a Django group permission or an organization-wide scope grant.
class AttendanceRecorderDelegation(models.Model):
    id = models.BigAutoField(primary_key=True)
    identity = models.ForeignKey("enterprise.EmployeeIdentity", on_delete=models.PROTECT,
                                 related_name="attendance_recording_delegations")
    organization = models.ForeignKey("enterprise.Organization", on_delete=models.PROTECT,
                                     related_name="+")
    site = models.ForeignKey("webroaster.Site", on_delete=models.PROTECT, related_name="+")
    approved_by = models.ForeignKey(identity_settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
                                   related_name="+")
    approved_at = models.DateTimeField()
    approval_reason = models.TextField()
    valid_from = models.DateTimeField()
    valid_until = models.DateTimeField()
    work_date_from = models.DateField()
    work_date_until = models.DateField()
    is_active = models.BooleanField(default=True)
    revoked_by = models.ForeignKey(identity_settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
                                  null=True, blank=True, related_name="+")
    revoked_at = models.DateTimeField(null=True, blank=True)
    revocation_reason = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        default_permissions = ()
        constraints = [
            models.CheckConstraint(condition=models.Q(valid_until__gt=models.F("valid_from")),
                                   name="ent_attdel_valid_window"),
            models.CheckConstraint(condition=models.Q(work_date_until__gte=models.F("work_date_from")),
                                   name="ent_attdel_work_window"),
            models.CheckConstraint(
                condition=(models.Q(is_active=True, revoked_by__isnull=True, revoked_at__isnull=True)
                           | models.Q(is_active=False, revoked_by__isnull=False, revoked_at__isnull=False)),
                name="ent_attdel_revocation_state"),
            models.UniqueConstraint(fields=["identity", "organization", "site"],
                                    condition=models.Q(is_active=True), name="ent_attdel_one_active"),
        ]

    def clean(self):
        from django.utils import timezone
        super().clean()
        if not (self.approval_reason or "").strip():
            raise ValidationError("Delegation approval evidence is required.")
        if self.approved_at and self.approved_at > timezone.now():
            raise ValidationError("Delegation approval cannot be future-dated.")
        if self.valid_from and self.approved_at and self.valid_from < self.approved_at:
            raise ValidationError("Recording authority cannot be backdated.")
        if self.valid_from and self.valid_until and self.valid_until <= self.valid_from:
            raise ValidationError("Delegation expiry must follow activation.")
        if self.work_date_from and self.work_date_until and self.work_date_until < self.work_date_from:
            raise ValidationError("Invalid authorized attendance date range.")
        if self.identity_id and self.approved_by_id and self.identity.user_id == self.approved_by_id:
            raise ValidationError("A recorder cannot approve their own delegation.")
        if self.is_active and self.approved_by_id:
            if not (self.approved_by.is_active and self.approved_by.is_staff and self.approved_by.is_superuser):
                raise ValidationError("An independent active platform administrator is required.")
        if self.is_active and self.identity_id and self.organization_id:
            ident = self.identity
            if not (ident.is_active and ident.verified_by_id and ident.verified_at
                    and ident.verified_by_id != ident.user_id and ident.verification_reason.strip()
                    and ident.verified_at <= timezone.now() and ident.revoked_by_id is None
                    and ident.revoked_at is None and ident.user.is_active and ident.user.is_staff
                    and ident.employee.organization_id == self.organization_id
                    and ident.employee.status == "active" and ident.employee.role == "hr_officer"
                    and self.organization.is_active):
                raise ValidationError("Verified active HR identity in the same organization required.")
        if self.is_active and self.site_id and self.organization_id:
            site = self.site
            client = site.client
            if site.contract_id:
                contract_client = site.contract.client
                if client is not None and client.pk != contract_client.pk:
                    raise ValidationError("Ambiguous site ownership.")
                client = contract_client
            if not client or client.organization_id != self.organization_id or site.status != "active":
                raise ValidationError("Active site in the same organization required.")
        if self.is_active and (self.revoked_by_id or self.revoked_at):
            raise ValidationError("Active delegation cannot be revoked.")
        if not self.is_active:
            if not (self.revoked_by_id and self.revoked_at and (self.revocation_reason or "").strip()):
                raise ValidationError("Revocation actor, timestamp and reason are required.")
            if self.approved_at and self.revoked_at < self.approved_at:
                raise ValidationError("Revocation precedes approval.")
            if self.identity_id and self.revoked_by_id == self.identity.user_id:
                raise ValidationError("Independent delegation revoker required.")
        if self.pk:
            previous = type(self).objects.filter(pk=self.pk).first()
            if previous is None:
                raise ValidationError("Delegation history is unavailable.")
            immutable = ("identity_id", "organization_id", "site_id", "approved_by_id",
                         "approved_at", "approval_reason", "valid_from", "valid_until",
                         "work_date_from", "work_date_until")
            if any(getattr(previous, name) != getattr(self, name) for name in immutable):
                raise ValidationError("Delegation approval and scope are immutable.")
            if not previous.is_active:
                raise ValidationError("Revoked delegations cannot be altered or reactivated.")

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("Delegation evidence must be retained.")


# MT.1 explicit platform administration models
from .platform_models import PlatformAuthority, TenantAdministrator, TenantSubscription

# MT.2 jurisdiction and currency reference configuration
from .localization_models import LocalizationCountry, LocalizationCurrency, TenantLocalization, TenantStatutoryRule, TenantExchangeRate

# MT.3 field capture and reconciliation
from .field_models import FieldSitePolicy, FieldDevice, FieldSubject, FieldCapture, FieldReconciliation, FieldDisposition

# MT.5 separate platform subscription billing
from .saas_models import SaasPlan, SaasAccount, SaasTerm, SaasInvoice, SaasReceipt

from enterprise.saas_automation_models import SaasAutomationPolicy, SaasPaymentAttempt, SaasBillingNotice
