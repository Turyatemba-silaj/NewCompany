
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import RegexValidator
from django.db import models


configuration_code_validator = RegexValidator(
    regex=r"^[a-z][a-z0-9_]*(?:[.][a-z][a-z0-9_]*)*$",
    message="Use lowercase configuration identifiers.",
)


class ConfigurationCategory(models.Model):

    code = models.CharField(
        max_length=80,
        unique=True,
        validators=[configuration_code_validator],
    )

    name = models.CharField(max_length=150)

    description = models.TextField(blank=True)

    display_order = models.PositiveIntegerField(default=0)

    is_active = models.BooleanField(default=True)

    created_at = models.DateTimeField(auto_now_add=True)

    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        default_permissions = ()
        ordering = ["display_order", "name"]

    def __str__(self):
        return self.name


class ConfigurationDefinition(models.Model):

    class ValueType(models.TextChoices):
        BOOLEAN = "boolean", "Boolean"
        INTEGER = "integer", "Integer"
        DECIMAL = "decimal", "Decimal string"
        STRING = "string", "String"
        CHOICE = "choice", "Choice"
        JSON = "json", "Structured JSON"

    category = models.ForeignKey(
        "enterprise.ConfigurationCategory",
        on_delete=models.PROTECT,
        related_name="definitions",
    )

    key = models.CharField(
        max_length=150,
        unique=True,
        validators=[configuration_code_validator],
    )

    name = models.CharField(max_length=150)

    description = models.TextField(blank=True)

    value_type = models.CharField(
        max_length=20,
        choices=ValueType.choices,
    )

    default_value = models.JSONField()

    validation_rules = models.JSONField(
        default=dict,
        blank=True,
    )

    allow_organization_override = models.BooleanField(
        default=False
    )

    allow_branch_override = models.BooleanField(
        default=False
    )

    is_security_critical = models.BooleanField(
        default=False
    )

    is_active = models.BooleanField(default=False)

    schema_version = models.PositiveIntegerField(default=1)

    created_at = models.DateTimeField(auto_now_add=True)

    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        default_permissions = ()

        ordering = ["category_id", "key"]

        constraints = [
            models.CheckConstraint(
                condition=models.Q(schema_version__gte=1),
                name="cfg_definition_version_positive",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(allow_branch_override=False)
                    | models.Q(
                        allow_organization_override=True
                    )
                ),
                name="cfg_branch_requires_org_override",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(is_security_critical=False)
                    | models.Q(allow_branch_override=False)
                ),
                name="cfg_critical_no_branch_override",
            ),

            models.CheckConstraint(
                condition=(
                    models.Q(is_security_critical=False)
                    | models.Q(allow_organization_override=False)
                ),
                name="cfg_critical_no_org_override",
            ),
        ]

    def __str__(self):
        return self.key


class OrganizationConfiguration(models.Model):

    organization = models.ForeignKey(
        "enterprise.Organization",
        on_delete=models.PROTECT,
        related_name="configuration_values",
    )

    definition = models.ForeignKey(
        "enterprise.ConfigurationDefinition",
        on_delete=models.PROTECT,
        related_name="organization_values",
    )

    value = models.JSONField()

    version = models.PositiveIntegerField(default=1)

    definition_version = models.PositiveIntegerField(default=1)

    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="organization_configuration_updates",
    )

    created_at = models.DateTimeField(auto_now_add=True)

    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        default_permissions = ()

        constraints = [
            models.UniqueConstraint(
                fields=["organization", "definition"],
                name="cfg_unique_organization_definition",
            ),
            models.CheckConstraint(
                condition=models.Q(version__gte=1),
                name="cfg_org_version_positive",
            ),
            models.CheckConstraint(
                condition=models.Q(definition_version__gte=1),
                name="cfg_org_schema_version_positive",
            ),
        ]

    def clean(self):
        super().clean()

        if self.definition_id:

            if not self.definition.allow_organization_override:
                raise ValidationError({
                    "definition":
                    "Organization overrides are not permitted."
                })

            if not self.definition.is_active:
                raise ValidationError({
                    "definition":
                    "Configuration definition is inactive."
                })

            if self.definition_version != self.definition.schema_version:
                raise ValidationError({
                    "definition_version":
                    "Configuration schema version mismatch."
                })

    def __str__(self):
        return f"{self.organization_id}: {self.definition_id}"


class BranchConfiguration(models.Model):

    branch = models.ForeignKey(
        "enterprise.Branch",
        on_delete=models.PROTECT,
        related_name="configuration_values",
    )

    definition = models.ForeignKey(
        "enterprise.ConfigurationDefinition",
        on_delete=models.PROTECT,
        related_name="branch_values",
    )

    value = models.JSONField()

    version = models.PositiveIntegerField(default=1)

    definition_version = models.PositiveIntegerField(default=1)

    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="branch_configuration_updates",
    )

    created_at = models.DateTimeField(auto_now_add=True)

    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        default_permissions = ()

        constraints = [
            models.UniqueConstraint(
                fields=["branch", "definition"],
                name="cfg_unique_branch_definition",
            ),
            models.CheckConstraint(
                condition=models.Q(version__gte=1),
                name="cfg_branch_version_positive",
            ),
            models.CheckConstraint(
                condition=models.Q(definition_version__gte=1),
                name="cfg_branch_schema_version_positive",
            ),
        ]

    def clean(self):
        super().clean()

        if self.definition_id:

            if (
                not self.definition.allow_branch_override
                or not self.definition.allow_organization_override
                or self.definition.is_security_critical
            ):
                raise ValidationError({
                    "definition":
                    "Branch overrides are not permitted."
                })

            if not self.definition.is_active:
                raise ValidationError({
                    "definition":
                    "Configuration definition is inactive."
                })

            if self.definition_version != self.definition.schema_version:
                raise ValidationError({
                    "definition_version":
                    "Configuration schema version mismatch."
                })

    def __str__(self):
        return f"{self.branch_id}: {self.definition_id}"


class ConfigurationChangeLog(models.Model):

    class Action(models.TextChoices):
        CREATE = "create", "Create"
        UPDATE = "update", "Update"
        RESET = "reset", "Reset"

    organization = models.ForeignKey(
        "enterprise.Organization",
        on_delete=models.PROTECT,
        related_name="configuration_changes",
    )

    branch = models.ForeignKey(
        "enterprise.Branch",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="configuration_changes",
    )

    definition = models.ForeignKey(
        "enterprise.ConfigurationDefinition",
        on_delete=models.PROTECT,
        related_name="change_history",
    )

    action = models.CharField(
        max_length=20,
        choices=Action.choices,
    )

    previous_value = models.JSONField(
        null=True,
        blank=True,
    )

    new_value = models.JSONField(
        null=True,
        blank=True,
    )

    previous_version = models.PositiveIntegerField(default=0)

    new_version = models.PositiveIntegerField()

    definition_version = models.PositiveIntegerField()

    changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="configuration_change_history",
    )

    reason = models.TextField()

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:

        ordering = ["-created_at", "-pk"]

        default_permissions = ()

        indexes = [
            models.Index(
                fields=["organization", "definition", "created_at"],
                name="cfg_log_org_def_date_idx",
            ),
            models.Index(
                fields=["branch", "created_at"],
                name="cfg_log_branch_date_idx",
            ),
        ]

        constraints = [
            models.CheckConstraint(
                condition=models.Q(
                    new_version__gt=models.F("previous_version")
                ),
                name="cfg_log_version_increases",
            ),
            models.CheckConstraint(
                condition=models.Q(definition_version__gte=1),
                name="cfg_log_schema_version_positive",
            ),
            models.CheckConstraint(
                condition=~models.Q(reason=""),
                name="cfg_log_reason_required",
            ),

            models.UniqueConstraint(
                fields=[
                    "organization",
                    "branch",
                    "definition",
                    "new_version",
                ],
                nulls_distinct=False,
                name="cfg_log_unique_revision",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    new_version=models.F("previous_version") + 1
                ),
                name="cfg_log_exact_revision",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(
                        action="create",
                        previous_value__isnull=True,
                        new_value__isnull=False,
                    )
                    | models.Q(
                        action="update",
                        previous_value__isnull=False,
                        new_value__isnull=False,
                    )
                    | models.Q(
                        action="reset",
                        previous_value__isnull=False,
                        new_value__isnull=True,
                    )
                ),
                name="cfg_log_action_values",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(previous_version__gt=0)
                    | models.Q(action="create")
                ),
                name="cfg_log_initial_create",
            ),
            models.CheckConstraint(
                condition=(
                    ~models.Q(action="update")
                    | ~models.Q(
                        previous_value=models.F("new_value")
                    )
                ),
                name="cfg_log_value_changed",
            ),
        ]

    def clean(self):
        super().clean()

        if self.branch_id and self.organization_id:

            if self.branch.organization_id != self.organization_id:
                raise ValidationError({
                    "branch":
                    "Branch does not belong to the organization."
                })

        if not self.reason or not self.reason.strip():
            raise ValidationError({
                "reason": "A change reason is required."
            })

    def save(self, *args, **kwargs):

        if not self._state.adding:
            raise ValidationError(
                "Configuration history cannot be edited."
            )

        self.full_clean()

        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError(
            "Configuration history cannot be deleted."
        )

    def __str__(self):
        return f"{self.definition_id}: {self.action}"
