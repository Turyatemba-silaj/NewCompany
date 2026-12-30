from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType

from django.core.exceptions import PermissionDenied


class FinancialStateDenied(PermissionDenied):
    pass


class FinancialState(str, Enum):
    SUBMITTED = "submitted"
    VERIFIED = "verified"
    APPROVED = "approved"
    AUTHORIZED = "authorized"
    DISBURSED = "disbursed"
    RECOVERED = "recovered"
    REJECTED = "rejected"


@dataclass(frozen=True)
class FinancialTransition:
    previous_state: FinancialState
    action: str
    resulting_state: FinancialState


TRANSITIONS = MappingProxyType({
    (FinancialState.SUBMITTED, "verify"):
        FinancialState.VERIFIED,

    (FinancialState.VERIFIED, "approve"):
        FinancialState.APPROVED,

    (FinancialState.VERIFIED, "reject"):
        FinancialState.REJECTED,

    (FinancialState.APPROVED, "authorize"):
        FinancialState.AUTHORIZED,

    (FinancialState.AUTHORIZED, "disburse"):
        FinancialState.DISBURSED,

    (FinancialState.DISBURSED, "complete_recovery"):
        FinancialState.RECOVERED,
})


def validate_financial_transition(
    *,
    current_state,
    action,
    comments="",
):
    if type(current_state) is not FinancialState:
        raise FinancialStateDenied(
            "Invalid financial state."
        )

    if type(action) is not str:
        raise FinancialStateDenied(
            "Invalid financial action."
        )

    if type(comments) is not str or len(comments) > 1000:
        raise FinancialStateDenied(
            "Invalid financial decision comments."
        )

    resulting_state = TRANSITIONS.get(
        (current_state, action)
    )

    if resulting_state is None:
        raise FinancialStateDenied(
            "Financial transition is not permitted."
        )

    if action == "reject" and not comments.strip():
        raise FinancialStateDenied(
            "Rejection reason is required."
        )

    return FinancialTransition(
        previous_state=current_state,
        action=action,
        resulting_state=resulting_state,
    )


def is_recovery_state(current_state):
    if type(current_state) is not FinancialState:
        raise FinancialStateDenied(
            "Invalid financial state."
        )

    return current_state is FinancialState.DISBURSED
