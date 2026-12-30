from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from django.core.exceptions import PermissionDenied
from django.utils import timezone

from webroaster.models import Advance, AdvanceRecovery

from enterprise.financial_states import (
    FinancialState,
    validate_financial_transition,
)
from enterprise.workflow_locks import require_locking_transaction


ZERO = Decimal("0.00")
MAX_IDENTIFIER = 9223372036854775807


class PersistedFinancialStateDenied(PermissionDenied):
    pass


def deny():
    raise PersistedFinancialStateDenied(
        "Trusted financial state unavailable."
    )


@dataclass(frozen=True)
class ResolvedFinancialState:
    advance_id: int
    employee_id: int
    state: FinancialState
    routing_path: str
    principal: Decimal
    installment: Decimal
    recorded_recovery: Decimal
    outstanding_principal: Decimal
    verified_by_id: int | None
    approved_by_id: int | None
    authorized_by_id: int | None
    paid_by_id: int | None
    disbursement_date: date | None


def valid_identifier(value):
    return (
        type(value) is int
        and 0 < value <= MAX_IDENTIFIER
    )


def validate_money(value, *, positive=False):
    if type(value) is not Decimal:
        deny()

    if not value.is_finite():
        deny()

    if value < ZERO:
        deny()

    if positive and value == ZERO:
        deny()

    if value.as_tuple().exponent < -2:
        deny()

    return value


def validate_timestamp(value, *, now):
    if not isinstance(value, datetime):
        deny()

    if timezone.is_naive(value):
        deny()

    if value > now:
        deny()

    return value


def validate_actor_timestamp_pair(
    actor_id,
    timestamp,
    *,
    now,
):
    if actor_id is None and timestamp is None:
        return False

    if not valid_identifier(actor_id):
        deny()

    validate_timestamp(timestamp, now=now)

    return True


def validate_independent_actors(
    *,
    employee_id,
    actor_ids,
):
    actors = [
        actor_id
        for actor_id in actor_ids
        if actor_id is not None
    ]

    if any(
        not valid_identifier(actor_id)
        for actor_id in actors
    ):
        deny()

    if employee_id in actors:
        deny()

    if len(actors) != len(set(actors)):
        deny()


def validate_recovery_records(
    *,
    advance,
    recoveries,
):
    total = ZERO
    periods = set()

    for recovery in recoveries:
        if type(recovery) is not AdvanceRecovery:
            deny()

        if recovery.advance_id != advance.pk:
            deny()

        if recovery.employee_id != advance.employee_id:
            deny()

        if recovery.salary.employee_id != advance.employee_id:
            deny()

        amount = validate_money(
            recovery.amount,
            positive=True,
        )

        start = recovery.period_start_date
        end = recovery.period_end_date

        if type(start) is not date:
            deny()

        if type(end) is not date or end < start:
            deny()

        if (
            advance.disbursement_date is None
            or end < advance.disbursement_date
        ):
            deny()

        period = (start, end)

        if period in periods:
            deny()

        if any(
            start <= previous_end
            and end >= previous_start
            for previous_start, previous_end in periods
        ):
            deny()

        periods.add(period)

        total += amount

        if total > advance.amount_requested:
            deny()

    return total


def _classify_financial_record(
    *,
    advance,
    recoveries,
    now,
):
    if type(advance) is not Advance:
        deny()

    if not valid_identifier(advance.pk):
        deny()

    if not valid_identifier(advance.employee_id):
        deny()

    principal = validate_money(
        advance.amount_requested,
        positive=True,
    )

    installment = validate_money(
        advance.installment_amount,
    )

    created_at = validate_timestamp(
        advance.created_at,
        now=now,
    )

    if advance.routing_path not in (
        "",
        "staff",
        "head",
    ):
        deny()

    verified = validate_actor_timestamp_pair(
        advance.verified_by_id,
        advance.verified_at,
        now=now,
    )

    decided = validate_actor_timestamp_pair(
        advance.approved_by_id,
        advance.decision_at,
        now=now,
    )

    authorized = validate_actor_timestamp_pair(
        advance.payment_authorized_by_id,
        advance.payment_authorized_at,
        now=now,
    )

    paid = validate_actor_timestamp_pair(
        advance.paid_by_id,
        advance.paid_at,
        now=now,
    )

    validate_independent_actors(
        employee_id=advance.employee_id,
        actor_ids=(
            advance.verified_by_id,
            advance.approved_by_id,
            advance.payment_authorized_by_id,
            advance.paid_by_id,
        ),
    )

    timestamps = [
        timestamp
        for timestamp in (
            created_at,
            advance.verified_at,
            advance.decision_at,
            advance.payment_authorized_at,
            advance.paid_at,
        )
        if timestamp is not None
    ]

    if timestamps != sorted(timestamps):
        deny()

    if advance.verification_status not in (
        "pending",
        "verified",
    ):
        deny()

    if advance.approval_status not in (
        "pending",
        "approved",
        "rejected",
    ):
        deny()

    if advance.status not in (
        "pending",
        "disbursed",
        "recovered",
        "rejected",
    ):
        deny()

    if verified != (
        advance.verification_status == "verified"
    ):
        deny()

    if decided != (
        advance.approval_status in (
            "approved",
            "rejected",
        )
    ):
        deny()

    if decided and not verified:
        deny()

    if verified and advance.routing_path not in (
        "staff",
        "head",
    ):
        deny()

    if authorized and (
        not verified
        or advance.approval_status != "approved"
    ):
        deny()

    if paid and not authorized:
        deny()

    if paid != (
        advance.disbursement_date is not None
    ):
        deny()

    if advance.disbursement_date is not None:
        payment_date = advance.disbursement_date

        if type(payment_date) is not date:
            deny()

        if payment_date > timezone.localdate(
            now,
            timezone.get_default_timezone(),
        ):
            deny()

        if payment_date > timezone.localdate(
            advance.paid_at,
            timezone.get_default_timezone(),
        ):
            deny()

        if payment_date < timezone.localdate(
            created_at,
            timezone.get_default_timezone(),
        ):
            deny()

        if payment_date < timezone.localdate(
            advance.payment_authorized_at,
            timezone.get_default_timezone(),
        ):
            deny()

    recovered = validate_recovery_records(
        advance=advance,
        recoveries=recoveries,
    )

    outstanding = principal - recovered

    if advance.status == "rejected":
        if (
            not verified
            or not decided
            or advance.approval_status != "rejected"
            or authorized
            or paid
            or recovered != ZERO
        ):
            deny()

        state = FinancialState.REJECTED

    elif advance.status in (
        "disbursed",
        "recovered",
    ):
        if (
            not verified
            or not decided
            or not authorized
            or not paid
            or advance.approval_status != "approved"
        ):
            deny()

        if advance.status == "recovered":
            if outstanding != ZERO:
                deny()

            state = FinancialState.RECOVERED

        else:
            state = FinancialState.DISBURSED

    else:
        if paid or recovered != ZERO:
            deny()

        if advance.approval_status == "rejected":
            deny()

        if authorized:
            state = FinancialState.AUTHORIZED

        elif decided:
            state = FinancialState.APPROVED

        elif verified:
            state = FinancialState.VERIFIED

        else:
            state = FinancialState.SUBMITTED

    return ResolvedFinancialState(
        advance_id=advance.pk,
        employee_id=advance.employee_id,
        state=state,
        routing_path=advance.routing_path,
        principal=principal,
        installment=installment,
        recorded_recovery=recovered,
        outstanding_principal=outstanding,
        verified_by_id=advance.verified_by_id,
        approved_by_id=advance.approved_by_id,
        authorized_by_id=advance.payment_authorized_by_id,
        paid_by_id=advance.paid_by_id,
        disbursement_date=advance.disbursement_date,
    )


def _load_financial_state(
    *,
    advance_id,
    lock,
):
    if not valid_identifier(advance_id):
        deny()

    if lock:
        require_locking_transaction()

    queryset = Advance._base_manager.using(
        "default"
    )

    if lock:
        queryset = queryset.select_for_update()

    advance = queryset.filter(
        pk=advance_id
    ).first()

    if advance is None:
        deny()

    recoveries = AdvanceRecovery._base_manager.using(
        "default"
    ).filter(
        advance_id=advance.pk
    ).order_by("pk")

    if lock:
        recoveries = recoveries.select_for_update()

    recoveries = list(recoveries)

    return _classify_financial_record(
        advance=advance,
        recoveries=recoveries,
        now=timezone.now(),
    )


def resolve_persisted_financial_state(
    *,
    advance_id,
):
    return _load_financial_state(
        advance_id=advance_id,
        lock=False,
    )


def resolve_locked_financial_state(
    *,
    advance_id,
):
    return _load_financial_state(
        advance_id=advance_id,
        lock=True,
    )


def validate_locked_financial_transition(
    *,
    advance_id,
    action,
    comments="",
):
    resolved = resolve_locked_financial_state(
        advance_id=advance_id,
    )

    transition = validate_financial_transition(
        current_state=resolved.state,
        action=action,
        comments=comments,
    )

    if action == "complete_recovery":
        if resolved.outstanding_principal != ZERO:
            deny()

    return resolved, transition
