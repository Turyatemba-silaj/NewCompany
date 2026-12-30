
"""Transactional matching of existing ERP financial payments."""

from django.core.exceptions import (
    PermissionDenied,
    ValidationError,
)

from django.db import transaction

from enterprise.authorization import (
    require_scoped_permission,
)

from enterprise.tenant_application import (
    positive_identifier,
)

from .models import Entry

from .erp_financial_security import (
    model,
    require_financial_context,
    validate_existing_payment,
)

from .tenant_reconciliation import (
    locked_entries,
    require_reconciler,
    require_permissions,
    save_resolution,
)

from .views import audit


SUPPORTED_TYPES = {
    "customer",
    "supplier",
}


PERMISSION_CONTRACTS = {
    "customer": (
        "webroaster.view_client",
        "webroaster.view_contract",
        "webroaster.view_invoice",
        "webroaster.view_payment",
    ),
    "supplier": (
        "webroaster.view_supplier",
        "webroaster.view_supplierinvoice",
        "webroaster.view_supplierpayment",
        "webroaster.view_purchaseorder",
        "webroaster.view_goodsreceivednote",
    ),
}


def require_erp_permissions(
    user,
    organization_id,
    kind,
):

    if kind not in SUPPORTED_TYPES:

        raise PermissionDenied(
            "Unsupported payment type."
        )

    for permission in PERMISSION_CONTRACTS[kind]:

        require_scoped_permission(
            user=user,
            permission=permission,
            organization_id=organization_id,
        )


def lock_record(model_class, pk):

    record = (
        model_class.objects
        .select_for_update()
        .filter(pk=pk)
        .first()
    )

    if record is None:

        raise PermissionDenied(
            "Financial record unavailable."
        )

    return record


def lock_customer_chain(
    payment_id,
    organization_id,
):

    payment = lock_record(
        model("Payment"),
        payment_id,
    )

    invoice = lock_record(
        model("Invoice"),
        payment.invoice_id,
    )

    client = lock_record(
        model("Client"),
        invoice.client_id,
    )

    contract = lock_record(
        model("Contract"),
        invoice.contract_id,
    )

    if (
        client.organization_id != organization_id
        or contract.client_id != client.pk
    ):

        raise PermissionDenied(
            "Invalid customer ownership chain."
        )

    return payment


def lock_supplier_chain(
    payment_id,
    organization_id,
):

    payment = lock_record(
        model("SupplierPayment"),
        payment_id,
    )

    invoice = lock_record(
        model("SupplierInvoice"),
        payment.supplier_invoice_id,
    )

    supplier = lock_record(
        model("Supplier"),
        invoice.supplier_id,
    )

    order = lock_record(
        model("PurchaseOrder"),
        invoice.purchase_order_id,
    )

    receipt = lock_record(
        model("GoodsReceivedNote"),
        invoice.goods_received_note_id,
    )

    if (
        supplier.organization_id != organization_id
        or order.supplier_id != supplier.pk
        or receipt.purchase_order_id != order.pk
        or order.currency != "UGX"
    ):

        raise PermissionDenied(
            "Invalid supplier ownership chain."
        )

    if (
        payment.approval_status != "approved"
        or payment.payment_status != "paid"
        or not payment.paid_at
        or not payment.approved_by_id
        or not payment.paid_by_id
    ):

        raise ValidationError(
            "Supplier payment is not finalized."
        )

    return payment


def require_note(note):

    if not isinstance(note, str):

        raise ValidationError(
            "Reconciliation reason required."
        )

    note = note.strip()

    if not note or len(note) > 2000:

        raise ValidationError(
            "Invalid reconciliation reason."
        )

    return note


@transaction.atomic
def match_existing_payment(
    *,
    user,
    entry_id,
    payment_id,
    kind,
    note,
):

    if kind not in SUPPORTED_TYPES:

        raise PermissionDenied(
            "Unsupported financial operation."
        )

    note = require_note(note)

    entry_id = positive_identifier(entry_id)

    payment_id = positive_identifier(payment_id)

    initial = require_financial_context(
        user,
        entry_id,
    )

    organization_id = (
        initial.account.organization_id
    )

    require_erp_permissions(
        user,
        organization_id,
        kind,
    )

    # Reject foreign or ineligible payments before
    # acquiring locks on ERP financial records.

    validate_existing_payment(
        user=user,
        entry_id=entry_id,
        payment_id=payment_id,
        kind=kind,
    )

    actor, records = locked_entries(
        user,
        initial,
    )

    entry = records[entry_id]

    if (
        entry.account.organization_id
        != organization_id
    ):

        raise PermissionDenied(
            "Financial ownership changed."
        )

    require_erp_permissions(
        actor,
        organization_id,
        kind,
    )

    if entry.kind or entry.target:

        raise ValidationError(
            "Transaction already reconciled."
        )

    if entry.allocations.exists():

        raise ValidationError(
            "Transaction already allocated."
        )

    if kind == "customer":

        payment = lock_customer_chain(
            payment_id,
            organization_id,
        )

        if entry.amount <= 0:

            raise ValidationError(
                "Customer payment requires a credit."
            )

    else:

        payment = lock_supplier_chain(
            payment_id,
            organization_id,
        )

        if entry.amount >= 0:

            raise ValidationError(
                "Supplier payment requires a debit."
            )

    # Revalidate the complete payment contract
    # after acquiring the financial record locks.

    validated = validate_existing_payment(
        user=actor,
        entry_id=entry.pk,
        payment_id=payment.pk,
        kind=kind,
    )

    if validated["organization_id"] != organization_id:

        raise PermissionDenied(
            "Financial ownership validation failed."
        )

    if payment.amount != abs(entry.amount):

        raise ValidationError(
            "Payment amount mismatch."
        )

    if payment.payment_date != entry.date:

        raise ValidationError(
            "Payment date mismatch."
        )

    if (
        not payment.transaction_ref
        or payment.transaction_ref.casefold()
        != entry.reference.casefold()
    ):

        raise ValidationError(
            "Payment reference mismatch."
        )

    # Namespaced targets prevent collisions between
    # customer and supplier primary keys.

    prefix = (
        CUSTOMER_PREFIX if kind == "customer"
        else SUPPLIER_PREFIX
    )

    target = f"{prefix}:{payment.pk}"

    # Reject known legacy and new target aliases.

    aliases = (
        [
            f"receipt:{payment.pk}",
            f"payment:{payment.pk}",
            f"customer:{payment.pk}",
        ]
        if kind == "customer"
        else [
            f"supplier:{payment.pk}",
            f"supplier_payment:{payment.pk}",
        ]
    )

    if Entry.objects.filter(
        target__in=aliases
    ).exists():

        raise ValidationError(
            "ERP payment already reconciled."
        )

    require_reconciler(actor)

    require_permissions(
        actor,
        entry.account,
    )

    require_erp_permissions(
        actor,
        organization_id,
        kind,
    )

    if payment_already_used(kind, payment.pk):
        raise ValidationError(
            "Payment already reconciled or allocated."
        )
    save_resolution(
        entry,
        prefix,
        target,
        note,
    )

    audit(
        entry.statement,
        actor,
        "match",
        (
            f"ERP {kind} payment {payment.pk}; "
            f"bank entry {entry.pk}; "
            f"organization {organization_id}; "
            f"amount {payment.amount}; "
            f"{note}"
        ),
    )

    require_erp_permissions(
        actor,
        organization_id,
        kind,
    )

    require_permissions(
        actor,
        entry.account,
    )

    entry.refresh_from_db()

    if (
        entry.target != target
        or entry.kind != prefix
    ):

        raise ValidationError(
            "Financial reconciliation verification failed."
        )

    return {
        "entry_id": entry.pk,
        "payment_id": payment.pk,
        "organization_id": organization_id,
        "kind": kind,
        "target": target,
        "amount": str(payment.amount),
    }


from .erp_financial_security import (
    CUSTOMER_PREFIX,
    SUPPLIER_PREFIX,
    payment_already_used,
)
