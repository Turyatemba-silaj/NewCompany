
import csv
import io
import hashlib

from decimal import Decimal

from django.core.exceptions import (
    PermissionDenied,
    ValidationError,
)
from django.db import transaction
from django.utils import timezone

from banking.models import (
    Account,
    Statement,
    Entry,
    PayrollWorkflow,
    PayrollWorkflowEvent,
    PayrollPayment,
    PayrollPaymentLine,
    PayrollPaymentBatch,
    PayrollPaymentBatchLine,
    PayrollPaymentAttempt,
    PayrollBankReconciliation,
    PayrollBatchEvent,
)

from banking.payment_batch_services import (
    require,
    require_permission,
    lock_actor,
    batch_event,
    payment_destination,
)

from webroaster.models import PayrollRun


def validate_reason(reason):

    require(
        isinstance(reason, str),
        "A reason is required."
    )

    reason = reason.strip()

    require(
        bool(reason) and len(reason) <= 2000,
        "Invalid reason."
    )

    return reason


def check_permissions(actor, organization_id, permissions):

    for permission in permissions:

        require_permission(
            actor,
            permission,
            organization_id,
        )


def locked_batch(
    user,
    organization_id,
    batch_id,
    role,
    permissions,
):

    actor = lock_actor(
        user,
        organization_id,
        role,
    )

    check_permissions(
        actor,
        organization_id,
        permissions,
    )

    require_permission(
        actor,
        "banking.view_account",
        organization_id,
    )

    require_permission(
        actor,
        "webroaster.view_payrollrun",
        organization_id,
    )

    initial = PayrollPaymentBatch.objects.filter(
        pk=batch_id,
        organization_id=organization_id,
    ).first()

    if initial is None:
        raise PermissionDenied(
            "Payment batch unavailable."
        )

    account = Account.objects.select_for_update().filter(
        pk=initial.account_id,
        organization_id=organization_id,
        currency="UGX",
    ).first()

    if account is None:
        raise PermissionDenied(
            "Funding account unavailable."
        )

    workflow = PayrollWorkflow.objects.select_for_update().get(
        pk=initial.workflow_id
    )

    run = PayrollRun.objects.select_for_update().get(
        pk=workflow.run_id
    )

    batch = PayrollPaymentBatch.objects.select_for_update().get(
        pk=batch_id
    )

    require(
        batch.organization_id == organization_id
        and batch.account_id == account.pk
        and batch.workflow_id == workflow.pk
        and run.organization_id == organization_id
        and run.period.organization_id == organization_id,
        "Payment ownership mismatch."
    )

    require(
        workflow.stage == "approved"
        and run.status == "approved",
        "Payroll is not awaiting settlement."
    )

    require(
        not PayrollPayment.objects.filter(
            run=run
        ).exists(),
        "Payroll already settled."
    )

    lines = list(
        batch.lines.select_for_update()
        .select_related(
            "snapshot__salary__employee",
            "employee",
        )
        .order_by("pk")
    )

    require(
        len(lines) == batch.employee_count
        and bool(lines),
        "Payment instruction count mismatch."
    )

    require(
        sum(
            (line.amount for line in lines),
            Decimal("0.00"),
        ) == batch.total_amount == run.total_net,
        "Payment batch total mismatch."
    )

    require(
        {line.snapshot_id for line in lines}
        ==
        set(
            workflow.lines.values_list(
                "pk", flat=True
            )
        ),
        "Payment snapshot membership mismatch."
    )

    require(
        {line.snapshot.salary_id for line in lines}
        ==
        set(
            run.salaries.values_list(
                "pk", flat=True
            )
        ),
        "Payroll salary membership mismatch."
    )

    for line in lines:

        require(
            line.snapshot.workflow_id == workflow.pk
            and line.employee_id
                == line.snapshot.salary.employee_id
            and line.employee.organization_id
                == organization_id
            and line.amount == line.snapshot.net
            and line.amount > 0
            and line.payment_method == "bank_transfer",
            "Invalid payment instruction."
        )

    return actor, account, workflow, run, batch, lines


def instruction_digest(batch, lines):

    payload = [
        [
            batch.reference,
            batch.organization_id,
            batch.account_id,
            str(batch.total_amount),
        ]
    ]

    for line in lines:

        payload.append([
            line.reference,
            line.snapshot_id,
            line.employee_id,
            line.employee_number,
            line.employee_name,
            str(line.amount),
            line.payment_method,
            line.destination_provider,
            line.destination_name,
            line.destination_number,
        ])

    import json

    return hashlib.sha256(
        json.dumps(
            payload,
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()


def verify_authorized_instructions(batch, lines):

    events = list(
        batch.events.filter(action="authorized")
    )

    require(
        len(events) == 1,
        "Authorization evidence missing."
    )

    require(
        batch.authorized_by_id is not None
        and batch.authorized_at is not None
        and batch.authorized_by_id
            != batch.generated_by_id
        and events[0].actor_id
            == batch.authorized_by_id,
        "Invalid independent authorization."
    )

    digest = instruction_digest(batch, lines)

    require(
        events[0].note.startswith(
            digest + "|"
        ),
        "Authorized payment instructions changed."
    )


@transaction.atomic
def authorize_payment_batch(
    *,
    user,
    organization_id,
    batch_id,
    reason,
    destinations_verified=False,
):

    reason = validate_reason(reason)

    permissions = (
        "banking.view_payrollpaymentbatch",
        "banking.view_payrollpaymentbatchline",
        "banking.change_payrollpaymentbatch",
        "banking.add_payrollbatchevent",
    )

    actor, account, workflow, run, batch, lines = (
        locked_batch(
            user,
            organization_id,
            batch_id,
            "Head of Finance",
            permissions,
        )
    )

    require(
        batch.status == "generated",
        "Batch is not awaiting authorization."
    )

    if actor.pk == batch.generated_by_id:

        raise PermissionDenied(
            "Batch generator cannot authorize the batch."
        )

    require(
        destinations_verified is True,
        "Independent destination verification required."
    )

    for line in lines:

        current = payment_destination(
            line.employee
        )

        expected = (
            line.payment_method,
            line.destination_provider,
            line.destination_name,
            line.destination_number,
        )

        require(
            current == expected,
            "Employee payment destination changed."
        )

    digest = instruction_digest(batch, lines)

    batch.status = "authorized"
    batch.authorized_by = actor
    batch.authorized_at = timezone.now()

    batch.save(
        update_fields=[
            "status",
            "authorized_by",
            "authorized_at",
        ]
    )

    batch_event(
        batch,
        actor,
        "authorized",
        digest + "|" + reason,
    )

    check_permissions(
        actor,
        organization_id,
        permissions,
    )

    return batch


def safe_csv_value(value):

    value = str(value)

    require(
        not value.lstrip().startswith(
            ("=", "+", "-", "@")
        )
        and not any(
            character in value
            for character in ("\r", "\n", "\t")
        ),
        "Unsafe payment export field."
    )

    return value


@transaction.atomic
def export_payment_batch(
    *,
    user,
    organization_id,
    batch_id,
):

    permissions = (
        "banking.view_payrollpaymentbatch",
        "banking.view_payrollpaymentbatchline",
        "banking.change_payrollpaymentbatch",
        "banking.add_payrollbatchevent",
    )

    actor, account, workflow, run, batch, lines = (
        locked_batch(
            user,
            organization_id,
            batch_id,
            "Cashier",
            permissions,
        )
    )

    require(
        batch.status == "authorized",
        "Only authorized batches can be exported."
    )

    if actor.pk in {
        batch.generated_by_id,
        batch.authorized_by_id,
    }:

        raise PermissionDenied(
            "Independent payment exporter required."
        )

    verify_authorized_instructions(
        batch,
        lines,
    )

    output = io.StringIO(newline="")

    writer = csv.writer(
        output,
        lineterminator="\r\n",
    )

    writer.writerow([
        "reference",
        "employee_number",
        "bank",
        "account_name",
        "account_number",
        "amount",
        "currency",
    ])

    for line in lines:

        writer.writerow([
            safe_csv_value(line.reference),
            safe_csv_value(line.employee_number),
            safe_csv_value(line.destination_provider),
            safe_csv_value(line.destination_name),
            safe_csv_value(line.destination_number),
            format(line.amount, ".2f"),
            "UGX",
        ])

    content = output.getvalue().encode("utf-8")

    digest = hashlib.sha256(
        content
    ).hexdigest()

    batch.status = "exported"
    batch.exported_at = timezone.now()
    batch.export_digest = digest

    batch.save(
        update_fields=[
            "status",
            "exported_at",
            "export_digest",
        ]
    )

    batch_event(
        batch,
        actor,
        "exported",
        digest,
    )

    check_permissions(
        actor,
        organization_id,
        permissions,
    )

    return {
        "filename": batch.reference + ".csv",
        "content": content,
        "sha256": digest,
    }


@transaction.atomic
def record_batch_submission(
    *,
    user,
    organization_id,
    batch_id,
    provider_reference,
):

    provider_reference = validate_reason(
        provider_reference
    )

    require(
        len(provider_reference) <= 150,
        "Provider reference too long."
    )

    permissions = (
        "banking.view_payrollpaymentbatch",
        "banking.view_payrollpaymentbatchline",
        "banking.change_payrollpaymentbatch",
        "banking.add_payrollpaymentattempt",
        "banking.add_payrollbatchevent",
    )

    actor, account, workflow, run, batch, lines = (
        locked_batch(
            user,
            organization_id,
            batch_id,
            "Cashier",
            permissions,
        )
    )

    require(
        batch.status == "exported",
        "Batch must be exported first."
    )

    if actor.pk in {
        batch.generated_by_id,
        batch.authorized_by_id,
    }:

        raise PermissionDenied(
            "Independent submission officer required."
        )

    verify_authorized_instructions(
        batch,
        lines,
    )

    require(
        bool(batch.export_digest),
        "Export evidence missing."
    )

    for line in lines:

        require(
            not line.attempts.exists(),
            "Payment attempt already exists."
        )

        PayrollPaymentAttempt.objects.create(
            line=line,
            attempt_number=1,
            reference=line.reference + "-A1",
            provider_reference=provider_reference,
            status="submitted",
            created_by=actor,
        )

    batch.status = "submitted"

    batch.save(
        update_fields=["status"]
    )

    batch_event(
        batch,
        actor,
        "submitted",
        provider_reference,
    )

    check_permissions(
        actor,
        organization_id,
        permissions,
    )

    return batch


@transaction.atomic
def reconcile_payment_batch(
    *,
    user,
    organization_id,
    batch_id,
):

    permissions = (
        "banking.view_payrollpaymentbatch",
        "banking.view_payrollpaymentbatchline",
        "banking.change_payrollpaymentbatch",
        "banking.view_statement",
        "banking.view_entry",
        "banking.change_entry",
        "banking.change_payrollpaymentattempt",
        "banking.add_payrollbankreconciliation",
        "banking.add_payrollbatchevent",
    )

    actor, account, workflow, run, batch, lines = (
        locked_batch(
            user,
            organization_id,
            batch_id,
            "Finance Officer",
            permissions,
        )
    )

    require(
        batch.status in (
            "submitted",
            "partial",
        ),
        "Batch is not awaiting reconciliation."
    )

    if actor.pk in {
        batch.generated_by_id,
        batch.authorized_by_id,
    }:

        raise PermissionDenied(
            "Independent reconciliation officer required."
        )

    verify_authorized_instructions(
        batch,
        lines,
    )

    matched = 0
    exceptions = []

    for line in lines:

        if PayrollBankReconciliation.objects.filter(
            line=line
        ).exists():
            continue

        attempt = line.attempts.select_for_update().filter(
            status="submitted"
        ).first()

        if attempt is None:

            exceptions.append({
                "reference": line.reference,
                "reason": "No submitted payment attempt.",
            })

            continue

        candidate = Entry.objects.filter(
            account=account,
            reference=line.reference,
        ).first()

        if candidate is None:

            exceptions.append({
                "reference": line.reference,
                "reason": "Bank transaction unavailable.",
            })

            continue

        statement = Statement.objects.select_for_update().get(
            pk=candidate.statement_id
        )

        entry = Entry.objects.select_for_update().get(
            pk=candidate.pk
        )

        valid = (
            statement.account_id == account.pk
            and entry.account_id == account.pk
            and entry.statement_id == statement.pk
            and statement.state == "imported"
            and statement.period_start is not None
            and statement.period_end is not None
            and statement.period_start
                <= entry.date
                <= statement.period_end
            and entry.date
                >= timezone.localtime(
                    batch.exported_at
                ).date()
            and entry.date <= timezone.localdate()
            and entry.reference == line.reference
            and entry.amount == -line.amount
            and not entry.kind
            and not entry.target
            and not entry.allocations.exists()
            and not PayrollBankReconciliation.objects.filter(
                entry=entry
            ).exists()
        )

        if not valid:

            exceptions.append({
                "reference": line.reference,
                "reason": "Bank evidence mismatch.",
            })

            continue

        if statement.uploaded_by_id == actor.pk:

            exceptions.append({
                "reference": line.reference,
                "reason": "Independent statement review required.",
            })

            continue

        PayrollBankReconciliation.objects.create(
            line=line,
            entry=entry,
            amount=line.amount,
            matched_by=actor,
        )

        entry.kind = "payroll_batch"
        entry.target = f"payroll_batch:{line.pk}"

        entry.save(
            update_fields=["kind", "target"]
        )

        attempt.status = "confirmed"

        attempt.save(
            update_fields=["status"]
        )

        matched += 1

    reconciliations = (
        PayrollBankReconciliation.objects.filter(
            line__batch=batch
        )
    )

    confirmed_count = reconciliations.count()

    confirmed_amount = sum(
        reconciliations.values_list(
            "amount",
            flat=True,
        ),
        Decimal("0.00"),
    )

    require(
        confirmed_amount <= batch.total_amount,
        "Excess reconciliation amount."
    )

    if confirmed_count == batch.employee_count:

        require(
            confirmed_amount == batch.total_amount,
            "Reconciled total mismatch."
        )

        batch.status = "reconciled"

    elif confirmed_count:

        batch.status = "partial"

    batch.save(
        update_fields=["status"]
    )

    batch_event(
        batch,
        actor,
        "reconciliation",
        f"New matches: {matched}; "
        f"Confirmed: {confirmed_count}; "
        f"Amount: {confirmed_amount}",
    )

    check_permissions(
        actor,
        organization_id,
        permissions,
    )

    return {
        "status": batch.status,
        "new_matches": matched,
        "confirmed_count": confirmed_count,
        "confirmed_amount": confirmed_amount,
        "outstanding_amount": (
            batch.total_amount - confirmed_amount
        ),
        "exceptions": exceptions,
    }


@transaction.atomic
def settle_payment_batch(
    *,
    user,
    organization_id,
    batch_id,
    reason,
):

    reason = validate_reason(reason)

    permissions = (
        "webroaster.change_payrollrun",
        "banking.view_payrollpaymentbatch",
        "banking.view_payrollpaymentbatchline",
        "banking.view_payrollbankreconciliation",
        "banking.view_statement",
        "banking.view_entry",
        "banking.add_payrollpayment",
        "banking.add_payrollpaymentline",
        "banking.add_payrollbatchevent",
    )

    actor, account, workflow, run, batch, lines = (
        locked_batch(
            user,
            organization_id,
            batch_id,
            "Head of Finance",
            permissions,
        )
    )

    require(
        batch.status == "reconciled",
        "Complete reconciliation required."
    )

    if actor.pk == batch.generated_by_id:

        raise PermissionDenied(
            "Independent settlement officer required."
        )

    verify_authorized_instructions(
        batch,
        lines,
    )

    payment_dates = []
    total = Decimal("0.00")

    for line in lines:

        reconciliation = (
            PayrollBankReconciliation.objects
            .select_for_update()
            .filter(line=line)
            .first()
        )

        require(
            reconciliation is not None,
            "Payment evidence missing."
        )

        initial = Entry.objects.get(
            pk=reconciliation.entry_id
        )

        statement = Statement.objects.select_for_update().get(
            pk=initial.statement_id
        )

        entry = Entry.objects.select_for_update().get(
            pk=initial.pk
        )

        require(
            reconciliation.amount == line.amount
            and entry.amount == -line.amount
            and entry.account_id == account.pk
            and statement.account_id == account.pk
            and entry.statement_id == statement.pk
            and entry.reference == line.reference
            and entry.kind == "payroll_batch"
            and entry.target
                == f"payroll_batch:{line.pk}"
            and not entry.allocations.exists()
            and statement.period_start is not None
            and statement.period_end is not None
            and statement.period_start
                <= entry.date
                <= statement.period_end
            and entry.date
                >= timezone.localtime(
                    batch.exported_at
                ).date()
            and entry.date <= timezone.localdate()
            and line.attempts.filter(
                status="confirmed"
            ).count() == 1,
            "Settlement evidence mismatch."
        )

        if actor.pk == reconciliation.matched_by_id:

            raise PermissionDenied(
                "Reconciler cannot approve settlement."
            )

        payment_dates.append(entry.date)

        total += reconciliation.amount

    require(
        total == batch.total_amount == run.total_net,
        "Settlement total mismatch."
    )

    payment = PayrollPayment.objects.create(
        run=run,
        account=account,
        date=max(payment_dates),
        reference=batch.reference,
        amount=total,
        mode="lines",
    )

    for line in lines:

        PayrollPaymentLine.objects.create(
            payment=payment,
            salary_id=line.snapshot.salary_id,
            amount=line.amount,
        )

    workflow.stage = "paid"

    workflow.save(
        update_fields=["stage"]
    )

    run.status = "paid"

    run.save(
        update_fields=["status"]
    )

    PayrollWorkflowEvent.objects.create(
        workflow=workflow,
        actor=actor,
        actor_name=actor.get_username(),
        action="pay",
        note=(
            "Evidence-based settlement: "
            + batch.reference
        ),
    )

    batch_event(
        batch,
        actor,
        "settled",
        reason,
    )

    check_permissions(
        actor,
        organization_id,
        permissions,
    )

    return payment
