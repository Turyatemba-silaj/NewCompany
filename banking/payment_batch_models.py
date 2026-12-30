
from django.conf import settings
from django.db import models
from django.db.models import Q


class PayrollPaymentBatch(models.Model):

    STATUS_CHOICES = [
        ("generated", "Generated"),
        ("authorized", "Authorized"),
        ("exported", "Exported"),
        ("submitted", "Submitted"),
        ("partial", "Partially reconciled"),
        ("reconciled", "Reconciled"),
        ("failed", "Failed"),
        ("cancelled", "Cancelled"),
    ]

    workflow = models.OneToOneField(
        "banking.PayrollWorkflow",
        on_delete=models.PROTECT,
        related_name="payment_batch",
    )

    organization = models.ForeignKey(
        "enterprise.Organization",
        on_delete=models.PROTECT,
    )

    account = models.ForeignKey(
        "banking.Account",
        on_delete=models.PROTECT,
    )

    reference = models.CharField(
        max_length=100,
        unique=True,
    )

    currency = models.CharField(
        max_length=3,
        default="UGX",
    )

    total_amount = models.DecimalField(
        max_digits=16,
        decimal_places=2,
    )

    employee_count = models.PositiveIntegerField()

    status = models.CharField(
        max_length=16,
        choices=STATUS_CHOICES,
        default="generated",
    )

    generated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="generated_payroll_batches",
    )

    authorized_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="authorized_payroll_batches",
    )

    created_at = models.DateTimeField(
        auto_now_add=True
    )

    authorized_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    exported_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    export_digest = models.CharField(
        max_length=64,
        blank=True,
    )

    class Meta:

        app_label = "banking"

        constraints = [

            models.CheckConstraint(
                condition=Q(total_amount__gt=0),
                name="s360_batch_positive_total",
            ),

            models.CheckConstraint(
                condition=Q(employee_count__gt=0),
                name="s360_batch_employee_count",
            ),

            models.CheckConstraint(
                condition=Q(currency="UGX"),
                name="s360_batch_ugx_currency",
            ),

            models.CheckConstraint(
                condition=Q(
                    status__in=[
                        "generated",
                        "authorized",
                        "exported",
                        "submitted",
                        "partial",
                        "reconciled",
                        "failed",
                        "cancelled",
                    ]
                ),
                name="s360_batch_valid_status",
            ),
        ]

    def __str__(self):
        return self.reference


class PayrollPaymentBatchLine(models.Model):

    batch = models.ForeignKey(
        PayrollPaymentBatch,
        on_delete=models.PROTECT,
        related_name="lines",
    )

    snapshot = models.OneToOneField(
        "banking.PayrollRunLine",
        on_delete=models.PROTECT,
    )

    employee = models.ForeignKey(
        "webroaster.Employee",
        on_delete=models.PROTECT,
    )

    employee_number = models.CharField(
        max_length=100,
    )

    employee_name = models.CharField(
        max_length=250,
    )

    reference = models.CharField(
        max_length=100,
        unique=True,
    )

    amount = models.DecimalField(
        max_digits=14,
        decimal_places=2,
    )

    payment_method = models.CharField(
        max_length=20,
    )

    destination_provider = models.CharField(
        max_length=150,
    )

    destination_name = models.CharField(
        max_length=250,
    )

    destination_number = models.CharField(
        max_length=100,
    )

    class Meta:

        app_label = "banking"

        constraints = [

            models.UniqueConstraint(
                fields=["batch", "employee"],
                name="s360_batch_employee_unique",
            ),

            models.CheckConstraint(
                condition=Q(amount__gt=0),
                name="s360_batch_line_positive",
            ),

            models.CheckConstraint(
                condition=Q(
                    payment_method__in=[
                        "bank_transfer",
                        "mobile_money",
                    ]
                ),
                name="s360_batch_payment_method",
            ),
        ]


class PayrollPaymentAttempt(models.Model):

    line = models.ForeignKey(
        PayrollPaymentBatchLine,
        on_delete=models.PROTECT,
        related_name="attempts",
    )

    attempt_number = models.PositiveIntegerField()

    reference = models.CharField(
        max_length=100,
        unique=True,
    )

    provider_reference = models.CharField(
        max_length=150,
        blank=True,
    )

    status = models.CharField(
        max_length=20,
        default="pending",
        choices=[
            ("pending", "Pending"),
            ("submitted", "Submitted"),
            ("confirmed", "Confirmed"),
            ("failed", "Failed"),
            ("unknown", "Unknown outcome"),
        ],
    )

    failure_reason = models.TextField(blank=True)

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
    )

    created_at = models.DateTimeField(
        auto_now_add=True
    )

    class Meta:

        app_label = "banking"

        constraints = [

            models.UniqueConstraint(
                fields=["line", "attempt_number"],
                name="s360_payment_attempt_unique",
            ),

            models.CheckConstraint(
                condition=Q(attempt_number__gt=0),
                name="s360_attempt_positive_number",
            ),

            models.UniqueConstraint(
                fields=["line"],
                condition=Q(
                    status__in=[
                        "pending",
                        "submitted",
                        "confirmed",
                        "unknown",
                    ]
                ),
                name="s360_single_active_attempt",
            ),
        ]


class PayrollBankReconciliation(models.Model):

    line = models.OneToOneField(
        PayrollPaymentBatchLine,
        on_delete=models.PROTECT,
        related_name="reconciliation",
    )

    entry = models.OneToOneField(
        "banking.Entry",
        on_delete=models.PROTECT,
        related_name="payroll_reconciliation",
    )

    amount = models.DecimalField(
        max_digits=14,
        decimal_places=2,
    )

    matched_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
    )

    matched_at = models.DateTimeField(
        auto_now_add=True
    )

    class Meta:

        app_label = "banking"

        constraints = [

            models.CheckConstraint(
                condition=Q(amount__gt=0),
                name="s360_reconciliation_positive",
            ),
        ]


class PayrollBatchEvent(models.Model):

    batch = models.ForeignKey(
        PayrollPaymentBatch,
        on_delete=models.PROTECT,
        related_name="events",
    )

    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
    )

    actor_name = models.CharField(
        max_length=150,
    )

    action = models.CharField(
        max_length=40,
    )

    note = models.TextField(blank=True)

    created_at = models.DateTimeField(
        auto_now_add=True
    )

    class Meta:
        app_label = "banking"
