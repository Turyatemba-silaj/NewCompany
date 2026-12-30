
"""Conservative ERP financial ownership validation."""

from django.apps import apps
from django.core.exceptions import PermissionDenied
from django.db.models import F

from enterprise.tenant_application import (
    positive_identifier,
)

from .tenant_security import (
    require_active_staff,
    require_account_permission,
    entry_object,
)

from .tenant_reconciliation import (
    require_reconciler,
)


def model(name):

    return apps.get_model("webroaster", name)


def require_financial_context(user, entry_id):

    require_active_staff(user)

    require_reconciler(user)

    entry = entry_object(
        user=user,
        pk=positive_identifier(entry_id),
    )

    account = entry.account

    if (
        not account.organization_id
        or account.currency != "UGX"
        or entry.statement.account_id != account.pk
        or entry.amount == 0
    ):

        raise PermissionDenied(
            "Invalid financial ownership context."
        )

    require_account_permission(
        user=user,
        account=account,
        action="view",
    )

    require_account_permission(
        user=user,
        account=account,
        action="change",
    )

    return entry



def require_model_permission(
    user, model_class, organization_id
):
    from enterprise.authorization import (
        require_scoped_permission,
    )

    permission = (
        f"{model_class._meta.app_label}."
        f"view_{model_class._meta.model_name}"
    )

    require_scoped_permission(
        user=user,
        permission=permission,
        organization_id=organization_id,
    )


def customer_payment_queryset(user, entry):

    payment = model("Payment")

    invoice = model("Invoice")

    client = model("Client")

    for item in (payment, invoice, client):

        require_model_permission(user, item, entry.account.organization_id)

    if entry.amount <= 0:

        return payment.objects.none()

    organization_id = entry.account.organization_id

    if not organization_id:

        raise PermissionDenied(
            "Organization ownership required."
        )

    return payment.objects.filter(
        invoice__client__organization_id=organization_id,
        invoice__contract__client_id=F(
            "invoice__client_id"
        ),
        amount=entry.amount,
        payment_method="bank_transfer",
        payment_date=entry.date,
        transaction_ref__iexact=entry.reference,
    )


def supplier_payment_queryset(user, entry):

    payment = model("SupplierPayment")

    invoice = model("SupplierInvoice")

    supplier = model("Supplier")

    for item in (payment, invoice, supplier):

        require_model_permission(user, item, entry.account.organization_id)

    if entry.amount >= 0:

        return payment.objects.none()

    organization_id = entry.account.organization_id

    if not organization_id:

        raise PermissionDenied(
            "Organization ownership required."
        )

    return payment.objects.filter(
        supplier_invoice__supplier__organization_id=(
            organization_id
        ),
        supplier_invoice__purchase_order__supplier_id=F(
            "supplier_invoice__supplier_id"
        ),
        supplier_invoice__goods_received_note__purchase_order_id=F(
            "supplier_invoice__purchase_order_id"
        ),
        supplier_invoice__purchase_order__currency="UGX",
        amount=abs(entry.amount),
        payment_date=entry.date,
        payment_method="bank_transfer",
        transaction_ref__iexact=entry.reference,
        approval_status="approved",
        payment_status="paid",
        paid_at__isnull=False,
        approved_by__isnull=False,
        paid_by__isnull=False,
    )


def validate_existing_payment(
    *,
    user,
    entry_id,
    payment_id,
    kind,
):

    entry = require_financial_context(
        user,
        entry_id,
    )

    if entry.kind or entry.target:

        raise PermissionDenied(
            "Transaction already reconciled."
        )

    if entry.allocations.exists():

        raise PermissionDenied(
            "Transaction already allocated."
        )

    if not entry.reference.strip():

        raise PermissionDenied(
            "Transaction reference required."
        )

    if kind == "customer":

        candidates = customer_payment_queryset(
            user,
            entry,
        )

    elif kind == "supplier":

        candidates = supplier_payment_queryset(
            user,
            entry,
        )

    else:

        raise PermissionDenied(
            "Unsupported ERP payment type."
        )

    record = candidates.filter(
        pk=positive_identifier(payment_id)
    ).first()

    if record is None:

        raise PermissionDenied(
            "Eligible financial payment unavailable."
        )

    return {
        "entry_id": entry.pk,
        "payment_id": record.pk,
        "organization_id": entry.account.organization_id,
        "kind": kind,
        "amount": record.amount,
        "reference": record.transaction_ref,
    }


def reject_unverified_payment_mutation():

    raise PermissionDenied(
        "ERP payment mutation requires transactional "
        "ownership enforcement and runtime acceptance."
    )


def payment_aliases(kind, payment_id):
    if kind == "customer":
        prefixes = {
            CUSTOMER_PREFIX,
            "receipt",
            "payment",
            "customer",
            "client",
        }
    elif kind == "supplier":
        prefixes = {
            SUPPLIER_PREFIX,
            "supplier",
            "supplier_payment",
        }
    else:
        raise PermissionDenied(
            "Unsupported financial payment type."
        )

    return [
        f"{prefix}:{payment_id}"
        for prefix in sorted(prefixes)
    ]


def payment_already_used(kind, payment_id):
    from .models import Entry, ReceiptAllocation

    if Entry.objects.filter(
        target__in=payment_aliases(
            kind, payment_id
        )
    ).exists():
        return True

    if kind == "customer":
        return ReceiptAllocation.objects.filter(
            payment_id=payment_id
        ).exists()

    return False

CUSTOMER_PREFIX = 'client_payment'
SUPPLIER_PREFIX = 'supplier'
