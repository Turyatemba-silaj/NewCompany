"""
SECURE360 delegation containment foundation.

This module evaluates synthetic authority snapshots.

It does not authenticate actors, load database grants,
verify actual approvals or authorize live operations.

A successful containment evaluation is not authorization.
"""

from dataclasses import dataclass
from datetime import datetime

from enterprise.configuration_permissions import (
    get_permission,
    is_scope_classified,
)

from enterprise.delegation_provenance import (
    DelegationProvenance,
    DelegationProvenanceError,
    validate_provenance_at,
    valid_identifier,
    normalize_utc,
)

CONTAINMENT_POLICY_VERSION = 1
CONTAINMENT_ACTIVE = False

DELEGATE_PERMISSION = (
    "enterprise.delegate_configuration_permissions"
)

RESET_PERMISSION = (
    "enterprise.reset_configuration_override"
)

ORG_MANAGEMENT = (
    "enterprise.manage_organization_configuration"
)

BRANCH_MANAGEMENT = (
    "enterprise.manage_branch_configuration"
)


class DelegationContainmentError(ValueError):
    pass


def require(condition, reason):

    if not condition:
        raise DelegationContainmentError(reason)


@dataclass(frozen=True, slots=True)
class SupportingAuthoritySnapshot:

    grant_id: int
    holder_id: int
    organization_id: int
    branch_id: int | None
    department_id: int | None
    role_revision: int
    permissions: tuple[str, ...]
    active: bool
    revoked: bool
    delegation_depth: int
    valid_from: datetime
    valid_until: datetime

    def __post_init__(self):

        for value in (
            self.grant_id,
            self.holder_id,
            self.organization_id,
            self.role_revision,
        ):

            require(
                valid_identifier(value),
                "INVALID_SUPPORTING_IDENTIFIER"
            )

        for value in (
            self.branch_id,
            self.department_id,
        ):

            require(
                value is None or valid_identifier(value),
                "INVALID_SUPPORTING_SCOPE_IDENTIFIER"
            )

        require(
            type(self.active) is bool
            and type(self.revoked) is bool,
            "INVALID_SUPPORTING_STATUS"
        )

        require(
            type(self.delegation_depth) is int
            and self.delegation_depth in (0, 1),
            "INVALID_SUPPORTING_DEPTH"
        )

        require(
            isinstance(self.permissions, (tuple, list)),
            "INVALID_SUPPORTING_PERMISSION_SNAPSHOT"
        )

        require(
            0 < len(self.permissions) <= 10,
            "INVALID_SUPPORTING_PERMISSION_COUNT"
        )

        scope = (
            "organization"
            if self.branch_id is None
            else "branch"
        )

        normalized = []

        for permission in self.permissions:

            spec = get_permission(permission)

            require(
                spec is not None,
                "UNKNOWN_SUPPORTING_PERMISSION"
            )

            require(
                spec.authority_type == "tenant",
                "PLATFORM_AUTHORITY_NOT_SUPPORTED"
            )

            require(
                not spec.reserved,
                "RESERVED_SUPPORTING_PERMISSION"
            )

            require(
                is_scope_classified(permission, scope),
                "INVALID_SUPPORTING_PERMISSION_SCOPE"
            )

            normalized.append(spec.qualified_name)

        require(
            len(normalized) == len(set(normalized)),
            "DUPLICATE_SUPPORTING_PERMISSION"
        )

        try:

            start = normalize_utc(self.valid_from)
            end = normalize_utc(self.valid_until)

        except DelegationProvenanceError as exc:

            raise DelegationContainmentError(
                "INVALID_SUPPORTING_VALIDITY"
            ) from exc

        require(
            start < end,
            "INVALID_SUPPORTING_VALIDITY_WINDOW"
        )

        object.__setattr__(
            self,
            "permissions",
            tuple(sorted(normalized))
        )

        object.__setattr__(self, "valid_from", start)
        object.__setattr__(self, "valid_until", end)


@dataclass(frozen=True, slots=True)
class ContainmentDecision:

    policy_satisfied: bool
    reason: str

    @property
    def authorized(self):

        # Structural policy success cannot grant authority.
        return False


def evaluate_containment(
    *,
    provenance,
    supporting,
    now,
    target_branch_organization_id=None,
):

    try:

        require(
            type(provenance) is DelegationProvenance,
            "INVALID_PROVENANCE"
        )

        require(
            type(supporting) is SupportingAuthoritySnapshot,
            "INVALID_SUPPORTING_AUTHORITY"
        )

        now = normalize_utc(now)

        validate_provenance_at(
            provenance,
            now=now
        )

        require(
            supporting.grant_id ==
                provenance.supporting_grant_id,
            "SUPPORTING_GRANT_MISMATCH"
        )

        require(
            supporting.holder_id ==
                provenance.delegator_id,
            "SUPPORTING_HOLDER_MISMATCH"
        )

        require(
            supporting.active and not supporting.revoked,
            "SUPPORTING_AUTHORITY_INACTIVE"
        )

        require(
            supporting.valid_from <= now
            and now < supporting.valid_until,
            "SUPPORTING_AUTHORITY_OUTSIDE_VALIDITY"
        )

        require(
            supporting.valid_from <= provenance.approved_at
            and provenance.approved_at < supporting.valid_until,
            "APPROVAL_OUTSIDE_SUPPORTING_VALIDITY"
        )

        require(
            supporting.delegation_depth == 0,
            "ONWARD_DELEGATION_FORBIDDEN"
        )

        require(
            provenance.delegation_depth == 1,
            "INVALID_RECIPIENT_DELEGATION_DEPTH"
        )

        require(
            supporting.department_id is None,
            "DEPARTMENT_AUTHORITY_FORBIDDEN"
        )

        require(
            supporting.organization_id ==
                provenance.organization_id,
            "CROSS_ORGANIZATION_DELEGATION"
        )

        if provenance.branch_id is not None:

            require(
                valid_identifier(
                    target_branch_organization_id
                ),
                "TARGET_BRANCH_MEMBERSHIP_UNVERIFIED"
            )

            require(
                target_branch_organization_id ==
                    provenance.organization_id,
                "TARGET_BRANCH_ORGANIZATION_MISMATCH"
            )

        else:

            require(
                target_branch_organization_id is None,
                "UNEXPECTED_BRANCH_CONTEXT"
            )

        if supporting.branch_id is not None:

            require(
                provenance.branch_id is not None,
                "BRANCH_TO_ORGANIZATION_ESCALATION"
            )

            require(
                supporting.branch_id ==
                    provenance.branch_id,
                "CROSS_BRANCH_DELEGATION"
            )

        require(
            supporting.role_revision ==
                provenance.role_revision,
            "SUPPORTING_ROLE_REVISION_MISMATCH"
        )

        available = frozenset(
            supporting.permissions
        )

        requested = frozenset(
            provenance.delegated_permission_snapshot
        )

        require(
            DELEGATE_PERMISSION in available,
            "DELEGATION_PERMISSION_MISSING"
        )

        require(
            requested.issubset(available),
            "DELEGATED_PERMISSION_SUBSET_VIOLATION"
        )

        if RESET_PERMISSION in requested:

            required_management = (
                ORG_MANAGEMENT
                if provenance.branch_id is None
                else BRANCH_MANAGEMENT
            )

            require(
                required_management in requested
                and required_management in available,
                "RESET_MANAGEMENT_PERMISSION_MISSING"
            )

        return ContainmentDecision(
            policy_satisfied=True,
            reason="STRUCTURAL_CONTAINMENT_SATISFIED"
        )

    except (
        DelegationContainmentError,
        DelegationProvenanceError,
    ) as exc:

        return ContainmentDecision(
            policy_satisfied=False,
            reason=str(exc)
        )


def authorize_delegation(*args, **kwargs):

    # Trusted identity and grant verification are pending.
    return False


def authorize_delegated_configuration(*args, **kwargs):

    return False
