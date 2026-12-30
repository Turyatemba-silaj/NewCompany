
"""Tenant-scoped bank-native reconciliation."""

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models import F
from django.shortcuts import render, redirect
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_http_methods

from enterprise.tenant_application import positive_identifier
from enterprise.tenant_writes import _lock_authorization

from .models import Account, Statement, Entry

from .tenant_security import (
    require_active_staff,
    require_account_permission,
    entry_queryset,
    entry_object,
    statement_object,
)

from .views import (
    allowed,
    audit,
    RECONCILE,
    EDITABLE,
    CLASSIFICATIONS,
)


SUPPORTED_OPERATIONS = {
    "classify",
    "transfer",
    "unmatch",
}


def require_reconciler(user):

    require_active_staff(user)

    if not allowed(user, *RECONCILE):

        raise PermissionDenied(
            "Financial reconciliation authority required."
        )


def require_permissions(user, account):

    if not account.organization_id:

        raise PermissionDenied(
            "Account ownership required."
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


def editable(entry):

    if entry.statement.state not in EDITABLE:

        raise ValidationError(
            "Statement is not editable."
        )

    if entry.statement.account_id != entry.account_id:

        raise PermissionDenied(
            "Inconsistent transaction ownership."
        )

    if entry.account.currency != "UGX":

        raise ValidationError(
            "Unsupported reconciliation currency."
        )


def save_resolution(entry, kind, target=None, note=""):

    entry.kind = kind
    entry.target = target
    entry.note = note

    entry.full_clean()

    entry.save(
        update_fields=[
            "kind",
            "target",
            "note",
        ]
    )


def transfer_candidates(user, entry):

    return (
        entry_queryset(user=user)
        .filter(
            account__organization_id=(
                entry.account.organization_id
            ),
            account__currency=entry.account.currency,
            amount=-entry.amount,
            kind="",
            target__isnull=True,
            statement__state__in=EDITABLE,
        )
        .exclude(account_id=entry.account_id)
        .order_by("-date", "-pk")
    )


def locked_entries(user, initial, peer_id=None):

    organization_id = initial.account.organization_id

    if not organization_id:

        raise PermissionDenied(
            "Organization ownership required."
        )

    actor, organization = _lock_authorization(
        user=user,
        model=Account,
        action="change",
        organization_id=organization_id,
    )

    require_reconciler(actor)

    ids = {initial.pk}

    if peer_id is not None:

        ids.add(peer_id)

    # Resolve only within the authorized organization.

    scoped = list(
        Entry.objects.filter(
            pk__in=ids,
            account__organization_id=organization.pk,
            statement__account_id=F("account_id"),
        ).values(
            "pk",
            "account_id",
            "statement_id",
        )
    )

    if len(scoped) != len(ids):

        raise PermissionDenied(
            "Transaction unavailable."
        )

    account_ids = {
        item["account_id"]
        for item in scoped
    }

    statement_ids = {
        item["statement_id"]
        for item in scoped
    }

    # Deterministic lock ordering:
    # authorization -> accounts -> statements -> entries.

    accounts = list(
        Account.objects.select_for_update()
        .filter(
            pk__in=account_ids,
            organization_id=organization.pk,
        )
        .order_by("pk")
    )

    if len(accounts) != len(account_ids):

        raise PermissionDenied(
            "Account ownership changed."
        )

    for account in accounts:

        require_permissions(actor, account)

    statements = list(
        Statement.objects.select_for_update()
        .filter(
            pk__in=statement_ids,
            account_id__in=account_ids,
        )
        .order_by("pk")
    )

    if len(statements) != len(statement_ids):

        raise PermissionDenied(
            "Statement ownership changed."
        )

    records = list(
        Entry.objects.select_for_update(of=("self",))
        .select_related("account", "statement")
        .filter(
            pk__in=ids,
            account_id__in=account_ids,
            statement_id__in=statement_ids,
            statement__account_id=F("account_id"),
        )
        .order_by("pk")
    )

    if len(records) != len(ids):

        raise PermissionDenied(
            "Transaction ownership changed."
        )

    for record in records:

        editable(record)

        require_permissions(
            actor,
            record.account,
        )

        if record.allocations.exists():

            raise ValidationError(
                "Allocated receipts require a separate "
                "controlled financial workflow."
            )

    return actor, {
        record.pk: record
        for record in records
    }


@transaction.atomic
def reconcile(
    *,
    user,
    statement_id,
    entry_id,
    operation,
    note,
    kind=None,
    peer_id=None,
):

    require_reconciler(user)

    if operation not in SUPPORTED_OPERATIONS:

        raise PermissionDenied(
            "Financial operation not enabled."
        )

    if not note or len(note) > 2000:

        raise ValidationError(
            "Enter a reconciliation reason of "
            "1 to 2,000 characters."
        )

    statement = statement_object(
        user=user,
        pk=statement_id,
    )

    initial = entry_object(
        user=user,
        pk=entry_id,
    )

    if initial.statement_id != statement.pk:

        raise PermissionDenied(
            "Transaction does not belong to statement."
        )

    require_permissions(
        user,
        initial.account,
    )

    if operation == "transfer":

        peer_id = positive_identifier(peer_id)

        if peer_id == initial.pk:

            raise ValidationError(
                "Cannot match a transaction to itself."
            )

    elif operation == "unmatch":

        if initial.kind == "transfer":

            target = initial.target or ""

            prefix, separator, identifier = target.partition(":")

            if prefix != "transfer" or not separator:

                raise ValidationError(
                    "Transfer reference is inconsistent."
                )

            peer_id = positive_identifier(identifier)

        else:

            peer_id = None

    else:

        peer_id = None

    actor, records = locked_entries(
        user,
        initial,
        peer_id,
    )

    entry = records[initial.pk]

    if entry.statement_id != statement.pk:

        raise PermissionDenied(
            "Statement association changed."
        )

    if operation == "classify":

        if entry.kind or entry.target:

            raise ValidationError(
                "Transaction already resolved."
            )

        if kind not in CLASSIFICATIONS:

            raise ValidationError(
                "Unsupported classification."
            )

        if kind == "bank_charge" and entry.amount >= 0:

            raise ValidationError(
                "Bank charges require a debit."
            )

        if kind == "interest" and entry.amount <= 0:

            raise ValidationError(
                "Interest requires a credit."
            )

        save_resolution(
            entry,
            kind,
            note=note,
        )

        audit(
            entry.statement,
            actor,
            "classify",
            f"{entry.pk}: {kind}; {note}",
        )

    elif operation == "transfer":

        peer = records[peer_id]

        if (
            entry.kind
            or peer.kind
            or entry.target
            or peer.target
            or entry.amount == 0
            or peer.amount != -entry.amount
            or peer.account_id == entry.account_id
            or peer.account.organization_id
                != entry.account.organization_id
            or peer.account.currency
                != entry.account.currency
        ):

            raise ValidationError(
                "Choose an unresolved opposite transaction "
                "on another account in the same organization."
            )

        save_resolution(
            entry,
            "transfer",
            f"transfer:{peer.pk}",
            note,
        )

        save_resolution(
            peer,
            "transfer",
            f"transfer:{entry.pk}",
            note,
        )

        audit(
            entry.statement,
            actor,
            "transfer",
            f"{entry.pk} -> {peer.pk}: {note}",
        )

        audit(
            peer.statement,
            actor,
            "transfer",
            f"{peer.pk} -> {entry.pk}: {note}",
        )

    elif operation == "unmatch":

        previous = entry.kind

        if previous == "transfer":

            if peer_id is None:

                raise ValidationError(
                    "Transfer changed. Reload transaction."
                )

            peer = records[peer_id]

            if (
                peer.pk == entry.pk
                or peer.kind != "transfer"
                or peer.target != f"transfer:{entry.pk}"
                or entry.target != f"transfer:{peer.pk}"
                or peer.account_id == entry.account_id
                or peer.amount != -entry.amount
                or peer.account.currency
                    != entry.account.currency
            ):

                raise ValidationError(
                    "Transfer pair is inconsistent."
                )

            save_resolution(peer, "")

            audit(
                peer.statement,
                actor,
                "unmatch",
                f"{peer.pk}: {note}",
            )

        elif previous not in CLASSIFICATIONS:

            raise PermissionDenied(
                "This resolution requires a separate "
                "controlled reversal workflow."
            )

        elif entry.target:

            raise ValidationError(
                "Classification reference is inconsistent."
            )

        save_resolution(entry, "")

        audit(
            entry.statement,
            actor,
            "unmatch",
            f"{entry.pk}: {previous}; {note}",
        )

    require_reconciler(actor)

    for record in records.values():

        require_permissions(
            actor,
            record.account,
        )

    return entry.pk


def workspace(request, entry, error=None):
    from .secure_financial_http import financial_context


    user = request.user

    can_edit = False

    try:

        require_reconciler(user)

        require_permissions(
            user,
            entry.account,
        )

        editable(entry)

        can_edit = not entry.allocations.exists()

    except (PermissionDenied, ValidationError):

        pass

    transfers = []

    if (
        can_edit
        and not entry.kind
        and not entry.target
        and entry.amount != 0
    ):

        transfers = list(
            transfer_candidates(
                user,
                entry,
            )[:50]
        )

    return render(
        request,
        "banking/tenant_reconciliation.html",
        {
            "entry": entry,
            "can_edit": can_edit,
            "transfers": transfers,
            **financial_context(user, entry),
            "erp_candidates": (
                erp_candidates(user, entry)
                if can_edit else []
            ),
            "classifications": CLASSIFICATIONS,
            "error": error,
            "can_unmatch": (
                can_edit
                and entry.kind in (
                    set(CLASSIFICATIONS) | {"transfer"}
                )
            ),
        },
        status=400 if error else 200,
    )


@never_cache
@login_required
@require_http_methods(["GET", "HEAD"])
def match(request, pk):

    require_active_staff(request.user)

    entry = entry_object(
        user=request.user,
        pk=pk,
    )

    return workspace(request, entry)


@never_cache
@login_required
@require_http_methods(["POST"])
@csrf_protect
def action(request, pk):
    from .secure_financial_http import OPERATIONS, dispatch
    if request.POST.get('op') in OPERATIONS:
        return dispatch(request, pk)

    if request.POST.get("op") == "erp_match":
        require_reconciler(request.user)
        entry_id = positive_identifier(
            request.POST.get("entry")
        )
        try:
            result = execute_erp_http_match(
                request,
                positive_identifier(pk),
                entry_id,
            )
        except (ValidationError, IntegrityError):
            entry = entry_object(
                user=request.user, pk=entry_id
            )
            return workspace(
                request, entry,
                error="ERP payment matching rejected.",
            )
        return redirect("banking:match", pk=result)


    require_reconciler(request.user)

    permitted = {
        "csrfmiddlewaretoken",
        "op",
        "entry",
        "note",
        "kind",
        "peer",
    }

    if (
        set(request.POST) - permitted
        or request.FILES
        or any(
            len(values) != 1
            for _, values in request.POST.lists()
        )
    ):

        raise PermissionDenied(
            "Unexpected or duplicated financial fields."
        )

    operation = request.POST.get("op")

    if operation not in SUPPORTED_OPERATIONS:

        raise PermissionDenied(
            "Financial operation remains restricted."
        )

    entry_id = positive_identifier(
        request.POST.get("entry")
    )

    statement_id = positive_identifier(pk)

    statement = statement_object(
        user=request.user,
        pk=statement_id,
    )

    entry = entry_object(
        user=request.user,
        pk=entry_id,
    )

    if entry.statement_id != statement.pk:

        raise PermissionDenied(
            "Transaction does not belong to statement."
        )

    try:

        result = reconcile(
            user=request.user,
            statement_id=statement_id,
            entry_id=entry_id,
            operation=operation,
            note=request.POST.get("note", "").strip(),
            kind=request.POST.get("kind"),
            peer_id=request.POST.get("peer"),
        )

    except (ValidationError, IntegrityError):

        entry = entry_object(user=request.user, pk=entry.pk)

        return workspace(
            request,
            entry,
            error=(
                "Reconciliation rejected. "
                "Review the transaction and its current state."
            ),
        )

    return redirect(
        "banking:match",
        pk=result,
    )


def erp_candidates(user, entry):
    from .erp_financial_security import (
        customer_payment_queryset,
        supplier_payment_queryset,
        require_financial_context,
        payment_already_used,
    )

    from .erp_transactional_matching import (
        require_erp_permissions,
    )

    if (
        entry.kind
        or entry.target
        or not entry.reference.strip()
        or entry.allocations.exists()
    ):
        return []

    try:
        entry = require_financial_context(
            user, entry.pk
        )

        editable(entry)

        kind = (
            "customer"
            if entry.amount > 0
            else "supplier"
        )

        require_erp_permissions(
            user,
            entry.account.organization_id,
            kind,
        )

        candidates = (
            customer_payment_queryset(user, entry)
            if kind == "customer"
            else supplier_payment_queryset(user, entry)
        )

        return [
            {
                "id": payment.pk,
                "kind": kind,
                "amount": payment.amount,
                "reference": payment.transaction_ref,
                "date": payment.payment_date,
            }
            for payment in candidates.order_by("pk")[:50]
            if not payment_already_used(
                kind, payment.pk
            )
        ]

    except (PermissionDenied, ValidationError):
        return []


@transaction.atomic
def execute_erp_http_match(
    request, statement_id, entry_id
):
    from .erp_transactional_matching import (
        match_existing_payment,
    )

    permitted = {
        "csrfmiddlewaretoken",
        "op",
        "entry",
        "payment",
        "kind",
        "note",
    }

    required = {
        "op",
        "entry",
        "payment",
        "kind",
        "note",
    }

    if (
        set(request.POST) - permitted
        or not required.issubset(request.POST)
        or request.FILES
        or any(
            len(values) != 1
            for _, values in request.POST.lists()
        )
    ):
        raise PermissionDenied(
            "Invalid financial matching fields."
        )

    statement = statement_object(
        user=request.user,
        pk=statement_id,
    )

    entry = entry_object(
        user=request.user,
        pk=entry_id,
    )

    if entry.statement_id != statement.pk:
        raise PermissionDenied(
            "Invalid statement association."
        )

    actor, records = locked_entries(
        request.user,
        entry,
    )

    locked = records[entry.pk]

    if locked.statement_id != statement.pk:
        raise PermissionDenied(
            "Statement association changed."
        )

    result = match_existing_payment(
        user=actor,
        entry_id=locked.pk,
        payment_id=positive_identifier(
            request.POST.get("payment")
        ),
        kind=request.POST.get("kind"),
        note=request.POST.get("note", ""),
    )

    return result["entry_id"]
