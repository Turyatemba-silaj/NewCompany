"""
SECURE360 delegation lifecycle foundation.

Evaluates synthetic lifecycle snapshots only.

No database access, authentication, persistence,
revocation writes or live authorization is performed.
"""

from dataclasses import dataclass
from datetime import datetime

from enterprise.delegation_provenance import (
    DelegationProvenance,
    DelegationProvenanceError,
    normalize_utc,
    valid_identifier,
)

from enterprise.delegation_containment import (
    SupportingAuthoritySnapshot,
    evaluate_containment,
)

LIFECYCLE_POLICY_VERSION = 1
LIFECYCLE_ACTIVE = False


class DelegationLifecycleError(ValueError):
    pass


def require(condition, reason):

    if not condition:
        raise DelegationLifecycleError(reason)


def utc_timestamp(value):

    require(
        isinstance(value, datetime),
        "INVALID_LIFECYCLE_TIMESTAMP"
    )

    try:

        return normalize_utc(value)

    except DelegationProvenanceError as exc:

        raise DelegationLifecycleError(
            "INVALID_LIFECYCLE_TIMESTAMP"
        ) from exc


@dataclass(frozen=True, slots=True)
class DelegatedGrantSnapshot:

    grant_id: int
    provenance: DelegationProvenance

    valid_from: datetime
    valid_until: datetime

    active: bool
    revoked: bool

    revoked_at: datetime | None = None

    def __post_init__(self):

        require(
            valid_identifier(self.grant_id),
            "INVALID_DELEGATED_GRANT_IDENTIFIER"
        )

        require(
            type(self.provenance) is DelegationProvenance,
            "INVALID_DELEGATION_PROVENANCE"
        )

        require(
            self.grant_id !=
                self.provenance.supporting_grant_id,
            "SELF_SUPPORTING_GRANT_FORBIDDEN"
        )

        require(
            type(self.active) is bool
            and type(self.revoked) is bool,
            "INVALID_DELEGATED_STATUS"
        )

        start = utc_timestamp(self.valid_from)
        end = utc_timestamp(self.valid_until)

        require(
            start < end,
            "INVALID_DELEGATED_VALIDITY_WINDOW"
        )

        require(
            self.provenance.approved_at <= start,
            "DELEGATION_START_PRECEDES_APPROVAL"
        )

        require(
            self.revoked ==
                (self.revoked_at is not None),
            "INCONSISTENT_REVOCATION_METADATA"
        )

        require(
            not (self.active and self.revoked),
            "REVOKED_GRANT_CANNOT_BE_ACTIVE"
        )

        if self.revoked_at is not None:

            revoked_at = utc_timestamp(
                self.revoked_at
            )

            require(
                revoked_at >=
                    self.provenance.approved_at,
                "REVOCATION_PRECEDES_APPROVAL"
            )

            object.__setattr__(
                self,
                "revoked_at",
                revoked_at
            )

        object.__setattr__(
            self,
            "valid_from",
            start
        )

        object.__setattr__(
            self,
            "valid_until",
            end
        )


@dataclass(frozen=True, slots=True)
class LifecycleContext:

    delegator_id: int
    recipient_id: int

    organization_id: int
    branch_id: int | None

    delegator_active: bool
    recipient_active: bool

    organization_active: bool
    branch_active: bool | None

    supporting_role_active: bool

    branch_organization_id: int | None = None

    def __post_init__(self):

        for value in (
            self.delegator_id,
            self.recipient_id,
            self.organization_id,
        ):

            require(
                valid_identifier(value),
                "INVALID_LIFECYCLE_CONTEXT_IDENTIFIER"
            )

        for value in (
            self.delegator_active,
            self.recipient_active,
            self.organization_active,
            self.supporting_role_active,
        ):

            require(
                type(value) is bool,
                "INVALID_LIFECYCLE_CONTEXT_STATUS"
            )

        if self.branch_id is None:

            require(
                self.branch_active is None
                and self.branch_organization_id is None,
                "UNEXPECTED_BRANCH_LIFECYCLE_CONTEXT"
            )

        else:

            require(
                valid_identifier(self.branch_id),
                "INVALID_BRANCH_IDENTIFIER"
            )

            require(
                type(self.branch_active) is bool,
                "INVALID_BRANCH_STATUS"
            )

            require(
                valid_identifier(
                    self.branch_organization_id
                ),
                "INVALID_BRANCH_ORGANIZATION"
            )


@dataclass(frozen=True, slots=True)
class LifecycleDecision:

    policy_satisfied: bool
    reason: str

    @property
    def authorized(self):

        # Structural eligibility never grants live access.
        return False


def evaluate_lifecycle(
    *,
    delegated,
    supporting,
    context,
    now,
):

    try:

        require(
            type(delegated) is DelegatedGrantSnapshot,
            "INVALID_DELEGATED_GRANT"
        )

        require(
            type(supporting) is SupportingAuthoritySnapshot,
            "INVALID_SUPPORTING_AUTHORITY"
        )

        require(
            type(context) is LifecycleContext,
            "INVALID_LIFECYCLE_CONTEXT"
        )

        now = utc_timestamp(now)
        provenance = delegated.provenance

        require(
            context.delegator_id ==
                provenance.delegator_id,
            "DELEGATOR_CONTEXT_MISMATCH"
        )

        require(
            context.recipient_id ==
                provenance.recipient_id,
            "RECIPIENT_CONTEXT_MISMATCH"
        )

        require(
            context.organization_id ==
                provenance.organization_id,
            "ORGANIZATION_CONTEXT_MISMATCH"
        )

        require(
            context.branch_id ==
                provenance.branch_id,
            "BRANCH_CONTEXT_MISMATCH"
        )

        require(
            context.delegator_active,
            "DELEGATOR_INACTIVE"
        )

        require(
            context.recipient_active,
            "RECIPIENT_INACTIVE"
        )

        require(
            context.organization_active,
            "ORGANIZATION_INACTIVE"
        )

        require(
            context.supporting_role_active,
            "SUPPORTING_ROLE_INACTIVE"
        )

        if provenance.branch_id is not None:

            require(
                context.branch_active,
                "BRANCH_INACTIVE"
            )

        require(
            not delegated.revoked,
            "DELEGATED_GRANT_REVOKED"
        )

        require(
            delegated.active,
            "DELEGATED_GRANT_INACTIVE"
        )

        require(
            not supporting.revoked,
            "SUPPORTING_GRANT_REVOKED"
        )

        require(
            supporting.active,
            "SUPPORTING_GRANT_INACTIVE"
        )

        require(
            now >= supporting.valid_from,
            "SUPPORTING_GRANT_NOT_YET_VALID"
        )

        require(
            now < supporting.valid_until,
            "SUPPORTING_GRANT_EXPIRED"
        )

        require(
            now >= delegated.valid_from,
            "DELEGATED_GRANT_NOT_YET_VALID"
        )

        require(
            now < delegated.valid_until,
            "DELEGATED_GRANT_EXPIRED"
        )

        require(
            delegated.valid_from >=
                supporting.valid_from,
            "DELEGATED_START_OUTSIDE_SUPPORT"
        )

        require(
            delegated.valid_until <=
                supporting.valid_until,
            "DELEGATED_EXPIRY_EXCEEDS_SUPPORT"
        )

        containment = evaluate_containment(
            provenance=provenance,
            supporting=supporting,
            now=now,
            target_branch_organization_id=(
                context.branch_organization_id
            ),
        )

        require(
            containment.policy_satisfied,
            containment.reason
        )

        return LifecycleDecision(
            policy_satisfied=True,
            reason="STRUCTURAL_LIFECYCLE_SATISFIED"
        )

    except (
        DelegationLifecycleError,
        DelegationProvenanceError,
    ) as exc:

        return LifecycleDecision(
            policy_satisfied=False,
            reason=str(exc)
        )


def authorize_delegated_configuration(*args, **kwargs):

    # Trusted database integration is pending.
    return False


def authorize_delegation_renewal(*args, **kwargs):

    # Renewal requires a separately approved lifecycle.
    return False


def authorize_delegation_reactivation(*args, **kwargs):

    # Revoked grants must not be reactivated.
    return False
