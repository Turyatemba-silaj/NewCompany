"""Restricted transactional customer receipt allocation."""

from decimal import Decimal

from django.core.exceptions import (
    PermissionDenied,
    ValidationError,
)

from django.db import transaction
from django.db.models import Sum, F
from django.utils import timezone

from enterprise.authorization import require_scoped_permission
from enterprise.tenant_application import positive_identifier

from .models import Entry, ReceiptAllocation

from .erp_financial_security import (
    model,
    require_financial_context,
)

from .tenant_reconciliation import (
    locked_entries,
    require_permissions,
    save_resolution,
)

from .views import audit


RECEIPT_PERMISSIONS = (
    "webroaster.view_client",
    "webroaster.view_contract",
    "webroaster.view_invoice",
    "webroaster.view_payment",
    "webroaster.add_payment",
    "webroaster.change_invoice",
)


def require_receipt_authority(user, organization_id):
    if not (
        user.is_authenticated
        and user.is_active
        and user.is_staff
    ):
        raise PermissionDenied("Active finance staff required.")

    if not user.groups.filter(
        name="Finance Officer"
    ).exists():
        raise PermissionDenied("Finance Officer required.")

    for permission in RECEIPT_PERMISSIONS:
        require_scoped_permission(
            user=user,
            permission=permission,
            organization_id=organization_id,
        )


def validate_note(note):
    if not isinstance(note, str):
        raise ValidationError("Receipt reason required.")

    note = note.strip()

    if not note or len(note) > 2000:
        raise ValidationError("Invalid receipt reason.")

    return note


def outstanding(invoice):
    applied = invoice.payments.aggregate(
        total=Sum("amount", default=Decimal("0.00"))
    )["total"]

    return invoice.total_amount - applied


def lock_invoice(invoice_id, organization_id):
    Invoice = model("Invoice")
    Client = model("Client")
    Contract = model("Contract")

    invoice = Invoice.objects.select_for_update().filter(
        pk=invoice_id,
        client__organization_id=organization_id,
        contract__client_id=F("client_id"),
    ).first()

    if invoice is None:
        raise PermissionDenied("Invoice unavailable.")

    client = Client.objects.select_for_update().filter(
        pk=invoice.client_id,
        organization_id=organization_id,
    ).first()

    if client is None:
        raise PermissionDenied("Client unavailable.")

    contract = Contract.objects.select_for_update().filter(
        pk=invoice.contract_id,
        client_id=client.pk,
    ).first()

    if contract is None:
        raise PermissionDenied("Contract unavailable.")

    return invoice


@transaction.atomic
def allocate_customer_receipt(
    *,
    user,
    entry_id,
    invoice_id,
    note,
):
    entry_id = positive_identifier(entry_id)
    invoice_id = positive_identifier(invoice_id)
    note = validate_note(note)

    initial = require_financial_context(
        user,
        entry_id,
    )

    organization_id = initial.account.organization_id

    require_receipt_authority(
        user,
        organization_id,
    )

    actor, records = locked_entries(
        user,
        initial,
    )

    entry = records[entry_id]

    if entry.account.organization_id != organization_id:
        raise PermissionDenied("Organization changed.")

    require_receipt_authority(
        actor,
        organization_id,
    )

    if (
        entry.kind
        or entry.target
        or entry.allocations.exists()
    ):
        raise ValidationError(
            "Bank entry already resolved."
        )

    if entry.amount <= 0:
        raise ValidationError(
            "Only positive bank credits are supported."
        )

    if entry.account.currency != "UGX":
        raise ValidationError("Unsupported currency.")

    if (
        not entry.reference
        or entry.reference != entry.reference.strip()
    ):
        raise ValidationError(
            "Valid bank reference required."
        )

    invoice = lock_invoice(
        invoice_id,
        organization_id,
    )

    if invoice.status not in {"sent", "overdue"}:
        raise ValidationError(
            "Invoice is not eligible for receipt allocation."
        )

    before = outstanding(invoice)

    if before <= 0 or entry.amount > before:
        raise ValidationError(
            "Receipt exceeds outstanding invoice balance."
        )

    Payment = model("Payment")

    # Conservatively reject duplicate bank references,
    # including existing ERP payments.
    if Payment.objects.filter(
        transaction_ref__iexact=entry.reference
    ).exists():
        raise ValidationError(
            "Bank reference already exists."
        )

    require_permissions(actor, entry.account)

    require_receipt_authority(
        actor,
        organization_id,
    )

    payment = Payment(
        invoice=invoice,
        payment_date=entry.date,
        amount=entry.amount,
        payment_method="bank_transfer",
        transaction_ref=entry.reference,
        remarks=(
            f"Secure bank receipt for entry {entry.pk}"
        ),
    )

    payment.full_clean()
    payment.save()

    allocation = ReceiptAllocation.objects.create(
        entry=entry,
        payment=payment,
    )

    save_resolution(
        entry,
        "client_payment",
        f"client_payment:{payment.pk}",
        note,
    )

    invoice.refresh_from_db()

    after = outstanding(invoice)

    if after != before - entry.amount:
        raise ValidationError(
            "Receivables reconciliation failed."
        )

    # Synchronize invoice settlement inside the same
    # authorized and locked financial transaction.

    require_receipt_authority(
        actor,
        organization_id,
    )

    if after == Decimal("0.00"):
        updated = model("Invoice").objects.filter(
            pk=invoice.pk,
            client__organization_id=organization_id,
            status__in=("sent", "overdue"),
        ).update(
            status="paid",
            updated_at=timezone.now(),
        )

        if updated != 1:
            raise ValidationError(
                "Invoice settlement synchronization failed."
            )

        invoice.refresh_from_db()

        if invoice.status != "paid":
            raise ValidationError(
                "Settled invoice status verification failed."
            )

    elif invoice.status not in {"sent", "overdue"}:
        raise ValidationError(
            "Unexpected partial invoice status."
        )

    receivable = model("Paymee").objects.filter(
        invoice_id=invoice.pk,
        client_id=invoice.client_id,
    ).first()

    if receivable is None:
        raise ValidationError(
            "Receivables record unavailable."
        )

    if (
        receivable.total_amount != invoice.total_amount
        or receivable.amount_paid
        != invoice.total_amount - after
        or receivable.balance_amount != after
        or receivable.currency != entry.account.currency
    ):
        raise ValidationError(
            "Receivables synchronization failed."
        )

    expected_receivable_status = (
        "paid" if after == 0 else "partial"
    )

    if receivable.status != expected_receivable_status:
        raise ValidationError(
            "Receivables settlement status inconsistent."
        )

    audit(
        entry.statement,
        actor,
        "receipt",
        (
            f"Entry {entry.pk}; "
            f"invoice {invoice.pk}; "
            f"payment {payment.pk}; "
            f"allocation {allocation.pk}; "
            f"amount {entry.amount}; "
            f"outstanding before {before}; "
            f"outstanding after {after}; "
            f"{note}"
        ),
    )

    require_receipt_authority(
        actor,
        organization_id,
    )

    require_permissions(
        actor,
        entry.account,
    )

    return {
        "organization_id": organization_id,
        "entry_id": entry.pk,
        "invoice_id": invoice.pk,
        "payment_id": payment.pk,
        "allocation_id": allocation.pk,
        "amount": str(entry.amount),
        "outstanding_before": str(before),
        "outstanding_after": str(after),
    }


REVERSAL_PERMISSIONS = (
    "banking.view_account",
    "banking.change_account",
    "webroaster.view_client",
    "webroaster.view_contract",
    "webroaster.view_invoice",
    "webroaster.view_payment",
    "webroaster.add_payment",
    "webroaster.change_invoice",
)


def require_reversal_authority(user, organization_id):
    if not (
        user.is_authenticated
        and user.is_active
        and user.is_staff
    ):
        raise PermissionDenied(
            "Active finance staff required."
        )

    if not user.groups.filter(
        name="Head of Finance"
    ).exists():
        raise PermissionDenied(
            "Head of Finance authorization required."
        )

    for permission in REVERSAL_PERMISSIONS:
        require_scoped_permission(
            user=user,
            permission=permission,
            organization_id=organization_id,
        )


@transaction.atomic
def reverse_customer_receipt(
    *,
    user,
    payment_id,
    reason,
):
    from enterprise.tenant_writes import (
        _lock_authorization,
    )

    from .models import (
        Account,
        Statement,
        ReceiptReversal,
    )

    from .tenant_security import (
        entry_queryset,
    )

    payment_id = positive_identifier(payment_id)
    reason = validate_note(reason)

    Payment = model("Payment")
    Invoice = model("Invoice")
    Paymee = model("Paymee")

    # Locate the receipt through an authorized
    # bank entry rather than an unrestricted payment.

    visible_entries = entry_queryset(user=user)

    initial = ReceiptAllocation.objects.filter(
        payment_id=payment_id,
        entry_id__in=visible_entries.values("pk"),
    ).select_related(
        "entry__account"
    ).first()

    if initial is None:
        raise PermissionDenied(
            "Receipt unavailable."
        )

    organization_id = (
        initial.entry.account.organization_id
    )

    if not organization_id:
        raise PermissionDenied(
            "Unowned receipt unavailable."
        )

    require_reversal_authority(
        user,
        organization_id,
    )

    actor, organization = _lock_authorization(
        user=user,
        model=Account,
        action="change",
        organization_id=organization_id,
    )

    require_reversal_authority(
        actor,
        organization_id,
    )

    account = Account.objects.select_for_update().filter(
        pk=initial.entry.account_id,
        organization_id=organization_id,
    ).first()

    if account is None:
        raise PermissionDenied(
            "Bank account unavailable."
        )

    require_permissions(actor, account)

    statement = Statement.objects.select_for_update().filter(
        pk=initial.entry.statement_id,
        account_id=account.pk,
    ).first()

    if statement is None:
        raise PermissionDenied(
            "Bank statement unavailable."
        )

    # Approved statements must be reopened
    # through the separate approval workflow.

    if statement.state != "imported":
        raise ValidationError(
            "Statement must be reopened before reversal."
        )

    entry = Entry.objects.select_for_update().filter(
        pk=initial.entry_id,
        account_id=account.pk,
        statement_id=statement.pk,
    ).first()

    if entry is None:
        raise PermissionDenied(
            "Bank entry unavailable."
        )

    allocation = ReceiptAllocation.objects.select_for_update().filter(
        pk=initial.pk,
        entry_id=entry.pk,
        payment_id=payment_id,
    ).first()

    if allocation is None:
        raise PermissionDenied(
            "Receipt allocation unavailable."
        )

    if ReceiptReversal.objects.filter(
        allocation_id=allocation.pk
    ).exists():
        raise ValidationError(
            "Receipt already reversed."
        )

    if account.currency != "UGX":
        raise ValidationError(
            "Unsupported account currency."
        )

    if (
        entry.kind != "client_payment"
        or entry.target != f"client_payment:{payment_id}"
        or entry.amount <= 0
    ):
        raise ValidationError(
            "Original receipt linkage inconsistent."
        )

    original = Payment.objects.filter(
        pk=payment_id,
        invoice__client__organization_id=organization_id,
    ).first()

    if original is None:
        raise PermissionDenied(
            "Original payment unavailable."
        )

    invoice = lock_invoice(
        original.invoice_id,
        organization_id,
    )

    original = Payment.objects.select_for_update().filter(
        pk=payment_id,
        invoice_id=invoice.pk,
    ).first()

    if original is None:
        raise PermissionDenied(
            "Original payment changed."
        )

    if (
        original.amount != entry.amount
        or original.amount <= 0
        or original.payment_method != "bank_transfer"
        or original.transaction_ref != entry.reference
        or original.payment_date != entry.date
    ):
        raise ValidationError(
            "Original payment does not match bank receipt."
        )

    if invoice.status not in {
        "sent", "overdue", "paid"
    }:
        raise ValidationError(
            "Invoice not eligible for reversal."
        )

    before = outstanding(invoice)

    if (
        before < 0
        or before + original.amount > invoice.total_amount
    ):
        raise ValidationError(
            "Invalid reversal accounting balance."
        )

    if (
        before == 0
        and invoice.status != "paid"
    ) or (
        before > 0
        and invoice.status == "paid"
    ):
        raise ValidationError(
            "Original invoice settlement inconsistent."
        )

    reference = f"S360-REV-{allocation.pk}"

    if Payment.objects.filter(
        transaction_ref__iexact=reference
    ).exists():
        raise ValidationError(
            "Compensating reference already exists."
        )

    require_reversal_authority(
        actor,
        organization_id,
    )

    # Preserve the original receipt. Record a
    # separate negative accounting adjustment.

    compensation = Payment(
        invoice=invoice,
        payment_date=timezone.localdate(),
        amount=-original.amount,
        payment_method="other",
        transaction_ref=reference,
        remarks=(
            f"Accounting reversal of payment {original.pk}. "
            f"No bank refund initiated. Reason: {reason}"
        ),
    )

    compensation.full_clean()
    compensation.save()

    reversal = ReceiptReversal.objects.create(
        allocation=allocation,
        compensating_payment=compensation,
        actor=actor,
        amount=original.amount,
        reason=reason,
    )

    invoice.refresh_from_db()

    after = outstanding(invoice)

    if after != before + original.amount:
        raise ValidationError(
            "Reversal arithmetic failed."
        )

    new_status = (
        "overdue"
        if invoice.due_date < timezone.localdate()
        else "sent"
    )

    updated = Invoice.objects.filter(
        pk=invoice.pk,
        client__organization_id=organization_id,
        status__in=("sent", "overdue", "paid"),
    ).update(
        status=new_status,
        updated_at=timezone.now(),
    )

    if updated != 1:
        raise ValidationError(
            "Invoice reopening failed."
        )

    invoice.refresh_from_db()

    receivable = Paymee.objects.select_for_update().filter(
        invoice_id=invoice.pk,
        client_id=invoice.client_id,
    ).first()

    if receivable is None:
        raise ValidationError(
            "Receivables record unavailable."
        )

    paid = invoice.total_amount - after

    expected_status = (
        "partial"
        if paid > 0
        else (
            "overdue"
            if new_status == "overdue"
            else "pending"
        )
    )

    if (
        receivable.total_amount != invoice.total_amount
        or receivable.amount_paid != paid
        or receivable.balance_amount != after
        or receivable.status != expected_status
        or receivable.currency != account.currency
    ):
        raise ValidationError(
            "Reversal receivables synchronization failed."
        )

    # Preserve the original bank resolution.
    # The reversal ledger records its correction.
    # Reallocation requires a separate workflow.

    audit(
        statement,
        actor,
        "receipt_reversal",
        (
            f"Original payment {original.pk}; "
            f"compensation {compensation.pk}; "
            f"reversal {reversal.pk}; "
            f"amount {original.amount}; "
            f"outstanding before {before}; "
            f"outstanding after {after}; "
            f"{reason}"
        ),
    )

    require_reversal_authority(
        actor,
        organization_id,
    )

    require_permissions(actor, account)

    return {
        "organization_id": organization_id,
        "invoice_id": invoice.pk,
        "original_payment_id": original.pk,
        "compensating_payment_id": compensation.pk,
        "reversal_id": reversal.pk,
        "amount": str(original.amount),
        "outstanding_before": str(before),
        "outstanding_after": str(after),
        "invoice_status": invoice.status,
        "receivable_status": receivable.status,
    }

