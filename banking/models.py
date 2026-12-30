from django.db import models
from django.conf import settings

from webroaster.models import Salary

class Account(models.Model):
    organization = models.ForeignKey(
        "enterprise.Organization",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
        db_index=True,
    )

    name = models.CharField(max_length=120)
    number = models.CharField(max_length=80, unique=True)
    currency = models.CharField(max_length=3, default='UGX')
    def __str__(self): return f'{self.name} ({self.number[-4:]})'

class Statement(models.Model):
    account = models.ForeignKey(Account, on_delete=models.PROTECT)
    digest = models.CharField(max_length=64)
    filename = models.CharField(max_length=255)
    period_start = models.DateField(null=True, blank=True)
    period_end = models.DateField(null=True, blank=True)
    opening_balance = models.DecimalField(max_digits=16, decimal_places=2, null=True, blank=True)
    closing_balance = models.DecimalField(max_digits=16, decimal_places=2, null=True, blank=True)
    book_balance = models.DecimalField(max_digits=16, decimal_places=2, null=True, blank=True)
    state = models.CharField(max_length=20, default='imported')
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created = models.DateTimeField(auto_now_add=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['account','digest'], name='bank_statement_unique')]

class Entry(models.Model):
    statement = models.ForeignKey(Statement, on_delete=models.PROTECT, related_name='entries')
    account = models.ForeignKey(Account, on_delete=models.PROTECT)
    date = models.DateField()
    reference = models.CharField(max_length=100)
    description = models.CharField(max_length=500, blank=True)
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    kind = models.CharField(max_length=30, blank=True)
    target = models.CharField(max_length=80, null=True, blank=True, unique=True)
    note = models.TextField(blank=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['account','reference'], name='bank_entry_reference_unique')]

class Audit(models.Model):
    statement = models.ForeignKey(Statement, on_delete=models.PROTECT, related_name='events')
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    actor_name = models.CharField(max_length=150)
    action = models.CharField(max_length=40)
    detail = models.TextField(blank=True)
    created = models.DateTimeField(auto_now_add=True)


class ReceiptAllocation(models.Model):
    entry = models.ForeignKey(Entry, on_delete=models.PROTECT, related_name="allocations")
    payment = models.OneToOneField("webroaster.Payment", on_delete=models.PROTECT)


class PayrollPayment(models.Model):
    run = models.OneToOneField("webroaster.PayrollRun", on_delete=models.PROTECT)
    account = models.ForeignKey(Account, on_delete=models.PROTECT)
    date = models.DateField()
    reference = models.CharField(max_length=100)
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    mode = models.CharField(max_length=5)


class PayrollPaymentLine(models.Model):
    payment = models.ForeignKey(PayrollPayment, on_delete=models.PROTECT, related_name="lines")
    salary = models.ForeignKey("webroaster.Salary", on_delete=models.PROTECT)
    amount = models.DecimalField(max_digits=14, decimal_places=2)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["payment", "salary"], name="bank_payroll_salary_unique"),
        ]


class PayrollWorkflow(models.Model):
    run = models.OneToOneField("webroaster.PayrollRun", on_delete=models.PROTECT, related_name="payment_workflow")
    period_start = models.DateField()
    period_end = models.DateField()
    stage = models.CharField(max_length=16, default="calculated", choices=[
        ("calculated", "Calculated"),
        ("submitted", "Awaiting verification"),
        ("verified", "Awaiting approval"),
        ("approved", "Awaiting bank payment"),
        ("paid", "Payment recorded"),
    ])


class PayrollRunLine(models.Model):
    workflow = models.ForeignKey(PayrollWorkflow, on_delete=models.PROTECT, related_name="lines")
    salary = models.ForeignKey("webroaster.Salary", on_delete=models.PROTECT)
    gross = models.DecimalField(max_digits=14, decimal_places=2)
    deductions = models.DecimalField(max_digits=14, decimal_places=2)
    net = models.DecimalField(max_digits=14, decimal_places=2)
    payable_shifts = models.PositiveIntegerField(null=True, blank=True)
    rate = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["workflow", "salary"], name="bank_payroll_run_salary_unique"),
        ]


class PayrollWorkflowEvent(models.Model):
    workflow = models.ForeignKey(PayrollWorkflow, on_delete=models.PROTECT, related_name="events")
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    actor_name = models.CharField(max_length=150)
    action = models.CharField(max_length=20)
    note = models.TextField(blank=True)
    created = models.DateTimeField(auto_now_add=True)


class SalaryForPeriod(Salary):
    class Meta:
        proxy = True
        app_label = "banking"

    def get_period_dates(self):
        return self.run_dates

    @property
    def shifts_worked(self):
        return self.run_shifts


class ReceiptReversal(models.Model):
    allocation = models.OneToOneField(
        ReceiptAllocation,
        on_delete=models.PROTECT,
        related_name="reversal",
    )
    compensating_payment = models.OneToOneField(
        "webroaster.Payment",
        on_delete=models.PROTECT,
        related_name="bank_receipt_reversal",
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="+",
    )
    amount = models.DecimalField(
        max_digits=14,
        decimal_places=2,
    )
    reason = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(amount__gt=0),
                name="bank_reversal_positive_amount",
            ),
        ]


class StatementDecision(models.Model):
    ACTIONS = [
        ("review", "Review"),
        ("verify", "Verify"),
        ("approve", "Approve"),
        ("reopen", "Reopen"),
    ]

    statement = models.ForeignKey(
        Statement,
        on_delete=models.PROTECT,
        related_name="secure_decisions",
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="+",
    )
    cycle = models.PositiveIntegerField(default=1)
    action = models.CharField(
        max_length=16,
        choices=ACTIONS,
    )
    previous_state = models.CharField(max_length=20)
    resulting_state = models.CharField(max_length=20)
    snapshot_digest = models.CharField(max_length=64)
    reason = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["statement_id", "cycle", "pk"]

        constraints = [
            models.UniqueConstraint(
                fields=["statement", "cycle", "action"],
                name="bank_unique_statement_decision",
            ),
            models.CheckConstraint(
                condition=models.Q(cycle__gte=1),
                name="bank_decision_positive_cycle",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(
                        action="review",
                        previous_state="imported",
                        resulting_state="reviewed",
                    )
                    | models.Q(
                        action="verify",
                        previous_state="reviewed",
                        resulting_state="verified",
                    )
                    | models.Q(
                        action="approve",
                        previous_state="verified",
                        resulting_state="closed",
                    )
                    | models.Q(
                        action="reopen",
                        previous_state__in=[
                            "reviewed",
                            "verified",
                            "closed",
                        ],
                        resulting_state="imported",
                    )
                ),
                name="bank_valid_decision_transition",
            ),
        ]


# SECURE360 payroll-to-banking integration models
from .payment_batch_models import (
    PayrollPaymentBatch,
    PayrollPaymentBatchLine,
    PayrollPaymentAttempt,
    PayrollBankReconciliation,
    PayrollBatchEvent,
)
