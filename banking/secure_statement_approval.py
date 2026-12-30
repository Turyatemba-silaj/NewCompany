"""Organization-scoped transactional statement approval."""

import hashlib
import json

from decimal import Decimal

from django.core.exceptions import (
    PermissionDenied,
    ValidationError,
)
from django.db import transaction

from enterprise.tenant_application import positive_identifier
from enterprise.tenant_writes import _lock_authorization

from .models import (
    Account,
    Statement,
    Entry,
    StatementDecision,
)

from .tenant_security import (
    require_active_staff,
    require_account_permission,
    statement_object,
)

from .views import audit


TRANSITIONS = {
    "review": ("imported", "reviewed"),
    "verify": ("reviewed", "verified"),
    "approve": ("verified", "closed"),
}

ROLE_CONTRACT = {
    "review": "Finance Officer",
    "verify": "Finance Manager",
    "approve": "Head of Finance",
    "reopen": "Head of Finance",
}


def require_role(user, action):
    require_active_staff(user)

    role = ROLE_CONTRACT.get(action)

    if role is None:
        raise PermissionDenied("Unsupported approval action.")

    if not user.groups.filter(name=role).exists():
        raise PermissionDenied("Approval role required.")


def require_permissions(user, account):
    if not account.organization_id:
        raise PermissionDenied("Organization ownership required.")

    for action in ("view", "change"):
        require_account_permission(
            user=user,
            account=account,
            action=action,
        )


def validate_reason(reason):
    if not isinstance(reason, str):
        raise ValidationError("A reason is required.")

    reason = reason.strip()

    if not reason or len(reason) > 2000:
        raise ValidationError("Invalid approval reason.")

    return reason


def snapshot(statement, entries):
    payload = {
        "statement": statement.pk,
        "account": statement.account_id,
        "organization": statement.account.organization_id,
        "currency": statement.account.currency,
        "period_start": str(statement.period_start),
        "period_end": str(statement.period_end),
        "opening_balance": str(statement.opening_balance),
        "closing_balance": str(statement.closing_balance),
        "book_balance": str(statement.book_balance),
        "entries": [
            {
                "id": entry.pk,
                "account": entry.account_id,
                "date": str(entry.date),
                "reference": entry.reference,
                "description": entry.description,
                "amount": str(entry.amount),
                "kind": entry.kind,
                "target": entry.target,
                "note": entry.note,
            }
            for entry in entries
        ],
    }

    return hashlib.sha256(
        json.dumps(
            payload,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()


def validate_completeness(statement, entries):
    if not entries:
        raise ValidationError("Empty statement.")

    if statement.account.currency != "UGX":
        raise ValidationError("Unsupported currency.")

    if (
        statement.period_start is None
        or statement.period_end is None
        or statement.period_start > statement.period_end
    ):
        raise ValidationError("Invalid statement period.")

    if (
        statement.opening_balance is None
        or statement.closing_balance is None
        or statement.book_balance is None
    ):
        raise ValidationError("Missing financial balances.")

    total = Decimal("0.00")

    for entry in entries:
        if entry.account_id != statement.account_id:
            raise PermissionDenied("Inconsistent account.")

        if not (
            statement.period_start
            <= entry.date
            <= statement.period_end
        ):
            raise ValidationError("Entry outside statement period.")

        if not entry.kind:
            raise ValidationError("Unreconciled statement entry.")

        # Financial resolutions need their own independently
        # verified accounting completeness contract.
        # Until that contract is installed, fail closed.
        if entry.kind not in {
            "bank_charge",
            "interest",
            "other",
        }:
            raise ValidationError(
                "Financial resolution requires additional validation."
            )

        if entry.target or entry.allocations.exists():
            raise ValidationError("Unexpected financial linkage.")

        if entry.amount == 0:
            raise ValidationError("Zero-value statement entry.")

        if entry.kind == "bank_charge" and entry.amount >= 0:
            raise ValidationError("Invalid bank charge.")

        if entry.kind == "interest" and entry.amount <= 0:
            raise ValidationError("Invalid interest entry.")

        total += entry.amount

    if statement.opening_balance + total != statement.closing_balance:
        raise ValidationError("Statement balance mismatch.")

    if statement.book_balance != statement.closing_balance:
        raise ValidationError("Book balance mismatch.")

    if Statement.objects.filter(
        account_id=statement.account_id,
        period_start__lte=statement.period_end,
        period_end__gte=statement.period_start,
    ).exclude(pk=statement.pk).exists():
        raise ValidationError("Overlapping statement periods.")


@transaction.atomic
def execute_statement_decision(
    *,
    user,
    statement_id,
    action,
    reason,
):
    require_role(user, action)

    reason = validate_reason(reason)
    statement_id = positive_identifier(statement_id)

    initial = statement_object(
        user=user,
        pk=statement_id,
    )

    organization_id = initial.account.organization_id

    if not organization_id:
        raise PermissionDenied("Unowned bank account.")

    actor, organization = _lock_authorization(
        user=user,
        model=Account,
        action="change",
        organization_id=organization_id,
    )

    require_role(actor, action)

    account = Account.objects.select_for_update().filter(
        pk=initial.account_id,
        organization_id=organization.pk,
    ).first()

    if account is None:
        raise PermissionDenied("Account unavailable.")

    require_permissions(actor, account)

    statement = Statement.objects.select_for_update().filter(
        pk=statement_id,
        account_id=account.pk,
    ).first()

    if statement is None:
        raise PermissionDenied("Statement unavailable.")

    entries = list(
        Entry.objects.select_for_update()
        .filter(statement_id=statement.pk)
        .order_by("pk")
    )

    if any(entry.account_id != account.pk for entry in entries):
        raise PermissionDenied("Inconsistent statement ownership.")

    history = list(
        StatementDecision.objects.select_for_update()
        .filter(statement_id=statement.pk)
        .order_by("cycle", "pk")
    )

    cycle = history[-1].cycle if history else 1

    if history and history[-1].action == "reopen":
        cycle += 1

    current = [
        decision for decision in history
        if decision.cycle == cycle
    ]

    previous_state = statement.state

    expected_actions = {
        "imported": [],
        "reviewed": ["review"],
        "verified": ["review", "verify"],
        "closed": ["review", "verify", "approve"],
    }

    if previous_state not in expected_actions:
        raise ValidationError("Unsupported statement state.")

    if [item.action for item in current] != expected_actions[previous_state]:
        raise ValidationError("Statement decision history mismatch.")

    if action == "reopen":
        if previous_state not in {
            "reviewed", "verified", "closed"
        }:
            raise ValidationError("Statement cannot be reopened.")

        resulting_state = "imported"

    else:
        required_state, resulting_state = TRANSITIONS[action]

        if previous_state != required_state:
            raise ValidationError("Invalid approval sequence.")

        if any(item.actor_id == actor.pk for item in current):
            raise PermissionDenied(
                "Independent approval actor required."
            )

        validate_completeness(statement, entries)

    checksum = snapshot(statement, entries)

    if action in {"verify", "approve"}:
        if any(
            item.snapshot_digest != checksum
            for item in current
        ):
            raise ValidationError(
                "Statement changed after previous approval."
            )

    require_role(actor, action)
    require_permissions(actor, account)

    decision = StatementDecision.objects.create(
        statement=statement,
        actor=actor,
        cycle=cycle,
        action=action,
        previous_state=previous_state,
        resulting_state=resulting_state,
        snapshot_digest=checksum,
        reason=reason,
    )

    statement.state = resulting_state

    statement.save(update_fields=["state"])

    audit(
        statement,
        actor,
        f"secure_{action}",
        (
            f"Decision {decision.pk}; cycle {cycle}; "
            f"{previous_state} -> {resulting_state}; "
            f"snapshot {checksum}; {reason}"
        ),
    )

    require_role(actor, action)
    require_permissions(actor, account)

    return {
        "statement_id": statement.pk,
        "decision_id": decision.pk,
        "cycle": cycle,
        "state": resulting_state,
        "snapshot_digest": checksum,
    }
