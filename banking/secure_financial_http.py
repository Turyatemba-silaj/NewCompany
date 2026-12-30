
"""Authenticated financial workflow HTTP integration."""

from django.core.exceptions import (
    PermissionDenied,
    ValidationError,
)
from django.db import (
    IntegrityError,
    transaction,
)
from django.http import HttpResponseBadRequest
from django.shortcuts import redirect

from enterprise.tenant_application import positive_identifier

from .tenant_security import (
    require_active_staff,
    statement_object,
    entry_object,
)
from .models import ReceiptAllocation, ReceiptReversal
from . import secure_receipts as receipts
from . import secure_statement_approval as approval


OPERATIONS = {
    "secure_receipt",
    "secure_reversal",
    "secure_review",
    "secure_verify",
    "secure_approve",
    "secure_reopen",
}

DECISIONS = {
    "secure_review": "review",
    "secure_verify": "verify",
    "secure_approve": "approve",
    "secure_reopen": "reopen",
}


def strict_fields(request, required):
    permitted = required | {"csrfmiddlewaretoken"}

    if (
        set(request.POST) - permitted
        or required - set(request.POST)
        or request.FILES
        or any(
            len(values) != 1
            for _, values in request.POST.lists()
        )
    ):
        raise PermissionDenied(
            "Unexpected or duplicated financial fields."
        )


def financial_context(user, entry):
    context = {
        "secure_receipt_available": False,
        "secure_reversal_payment": None,
        "secure_decisions": [],
    }

    organization_id = entry.account.organization_id

    if not organization_id:
        return context

    if entry.statement.state == "imported":
        try:
            receipts.require_receipt_authority(
                user, organization_id
            )

            if (
                entry.amount > 0
                and entry.account.currency == "UGX"
                and not entry.kind
                and not entry.target
                and not entry.allocations.exists()
            ):
                context["secure_receipt_available"] = True

        except (PermissionDenied, ValidationError):
            pass

        try:
            receipts.require_reversal_authority(
                user, organization_id
            )

            allocation = ReceiptAllocation.objects.filter(
                entry_id=entry.pk
            ).first()

            if (
                allocation is not None
                and not ReceiptReversal.objects.filter(
                    allocation_id=allocation.pk
                ).exists()
            ):
                context["secure_reversal_payment"] = (
                    allocation.payment_id
                )

        except (PermissionDenied, ValidationError):
            pass

    transitions = {
        "imported": ("review",),
        "reviewed": ("verify", "reopen"),
        "verified": ("approve", "reopen"),
        "closed": ("reopen",),
    }

    for decision in transitions.get(
        entry.statement.state, ()
    ):
        try:
            approval.require_role(user, decision)
            approval.require_permissions(
                user, entry.account
            )

            context["secure_decisions"].append(decision)

        except (PermissionDenied, ValidationError):
            pass

    return context


@transaction.atomic
def execute(request, statement_id):
    user = request.user

    require_active_staff(user)

    operation = request.POST.get("op")

    required = {"op", "entry", "note"}

    if operation == "secure_receipt":
        required.add("invoice")

    elif operation == "secure_reversal":
        required.add("payment")

    elif operation not in DECISIONS:
        raise PermissionDenied(
            "Unsupported financial operation."
        )

    strict_fields(request, required)

    statement = statement_object(
        user=user,
        pk=positive_identifier(statement_id),
    )

    entry = entry_object(
        user=user,
        pk=positive_identifier(
            request.POST.get("entry")
        ),
    )

    if (
        entry.statement_id != statement.pk
        or entry.account_id != statement.account_id
    ):
        raise PermissionDenied(
            "Invalid statement association."
        )

    reason = request.POST.get("note", "")

    if operation == "secure_receipt":
        receipts.allocate_customer_receipt(
            user=user,
            entry_id=entry.pk,
            invoice_id=positive_identifier(
                request.POST.get("invoice")
            ),
            note=reason,
        )

    elif operation == "secure_reversal":
        payment_id = positive_identifier(
            request.POST.get("payment")
        )

        if not ReceiptAllocation.objects.filter(
            entry_id=entry.pk,
            payment_id=payment_id,
        ).exists():
            raise PermissionDenied(
                "Invalid receipt association."
            )

        receipts.reverse_customer_receipt(
            user=user,
            payment_id=payment_id,
            reason=reason,
        )

    else:
        approval.execute_statement_decision(
            user=user,
            statement_id=statement.pk,
            action=DECISIONS[operation],
            reason=reason,
        )

    return entry.pk


def dispatch(request, statement_id):
    try:
        entry_id = execute(
            request,
            statement_id,
        )

    except (ValidationError, IntegrityError):
        return HttpResponseBadRequest(
            "Financial operation rejected. "
            "Review permissions, balances and current state."
        )

    return redirect(
        "banking:match",
        pk=entry_id,
    )
