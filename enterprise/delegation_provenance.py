"""
SECURE360 delegation provenance foundation.

Stage 1.4f.5f.2c.3g.2e.3b.4

This module validates provenance structure only.

It does not authenticate actors, verify database grants,
persist approvals or authorize configuration operations.
"""

import hashlib
import json
import unicodedata

from dataclasses import dataclass
from datetime import datetime, timezone

from enterprise.configuration_permissions import (
    get_permission,
    is_scope_classified,
    is_delegable_metadata,
)


PROVENANCE_VERSION = 1
DELEGATION_POLICY_VERSION = 1
MAX_DELEGATION_DEPTH = 1
MAX_APPROVAL_REASON_LENGTH = 1000

DELEGATION_ACTIVE = False


class DelegationProvenanceError(ValueError):
    pass


def require(condition, reason):

    if not condition:
        raise DelegationProvenanceError(reason)


def valid_identifier(value):

    return type(value) is int and value > 0


def normalize_approval_reason(value):

    require(
        isinstance(value, str),
        "INVALID_APPROVAL_REASON"
    )

    value = unicodedata.normalize("NFC", value).strip()

    require(
        0 < len(value) <= MAX_APPROVAL_REASON_LENGTH,
        "INVALID_APPROVAL_REASON_LENGTH"
    )

    require(
        all(
            not unicodedata.category(character).startswith("C")
            for character in value
        ),
        "INVALID_APPROVAL_REASON_CHARACTER"
    )

    return value


def normalize_utc(value):

    require(
        isinstance(value, datetime),
        "INVALID_APPROVAL_TIMESTAMP"
    )

    require(
        value.tzinfo is not None
        and value.utcoffset() is not None,
        "NAIVE_APPROVAL_TIMESTAMP"
    )

    return value.astimezone(timezone.utc)


def canonical_permission_snapshot(permissions, scope):

    require(
        isinstance(
            permissions,
            (tuple, list, set, frozenset)
        ),
        "INVALID_PERMISSION_SNAPSHOT"
    )

    require(
        len(permissions) > 0,
        "EMPTY_PERMISSION_SNAPSHOT"
    )

    require(
        len(permissions) <= 10,
        "PERMISSION_SNAPSHOT_TOO_LARGE"
    )

    require(
        scope in ("organization", "branch"),
        "INVALID_CONFIGURATION_SCOPE"
    )

    normalized = []

    for permission in permissions:

        spec = get_permission(permission)

        require(
            spec is not None,
            "UNKNOWN_CONFIGURATION_PERMISSION"
        )

        require(
            spec.authority_type == "tenant",
            "PLATFORM_PERMISSION_NOT_DELEGABLE"
        )

        require(
            not spec.reserved,
            "RESERVED_PERMISSION_NOT_DELEGABLE"
        )

        require(
            is_delegable_metadata(permission),
            "PERMISSION_NOT_DELEGABLE"
        )

        require(
            is_scope_classified(permission, scope),
            "PERMISSION_SCOPE_NOT_ALLOWED"
        )

        normalized.append(spec.qualified_name)

    require(
        len(normalized) == len(set(normalized)),
        "DUPLICATE_DELEGATED_PERMISSION"
    )

    return tuple(sorted(normalized))


@dataclass(frozen=True, slots=True)
class DelegationProvenance:

    supporting_grant_id: int

    delegated_permission_snapshot: tuple[str, ...]

    role_revision: int

    delegation_depth: int

    delegation_policy_version: int

    approved_by_id: int

    approved_at: datetime

    approval_reason: str

    delegator_id: int

    recipient_id: int

    organization_id: int

    branch_id: int | None = None

    def __post_init__(self):

        for value in (
            self.supporting_grant_id,
            self.role_revision,
            self.approved_by_id,
            self.delegator_id,
            self.recipient_id,
            self.organization_id,
        ):

            require(
                valid_identifier(value),
                "INVALID_PROVENANCE_IDENTIFIER"
            )

        require(
            self.branch_id is None
            or valid_identifier(self.branch_id),
            "INVALID_BRANCH_IDENTIFIER"
        )

        require(
            len({
                self.delegator_id,
                self.recipient_id,
                self.approved_by_id,
            }) == 3,
            "DELEGATION_SEPARATION_OF_DUTIES_REQUIRED"
        )

        require(
            type(self.delegation_depth) is int
            and self.delegation_depth == MAX_DELEGATION_DEPTH,
            "INVALID_DELEGATION_DEPTH"
        )

        require(
            type(self.delegation_policy_version) is int
            and self.delegation_policy_version ==
                DELEGATION_POLICY_VERSION,
            "UNSUPPORTED_DELEGATION_POLICY"
        )

        snapshot = canonical_permission_snapshot(
            self.delegated_permission_snapshot,
            self.scope
        )

        object.__setattr__(
            self,
            "delegated_permission_snapshot",
            snapshot
        )

        object.__setattr__(
            self,
            "approved_at",
            normalize_utc(self.approved_at)
        )

        object.__setattr__(
            self,
            "approval_reason",
            normalize_approval_reason(
                self.approval_reason
            )
        )

    @property
    def scope(self):

        if self.branch_id is None:
            return "organization"

        return "branch"

    def canonical_payload(self):

        return {
            "provenance_version":
                PROVENANCE_VERSION,
            "supporting_grant_id":
                self.supporting_grant_id,
            "delegated_permission_snapshot":
                list(self.delegated_permission_snapshot),
            "role_revision":
                self.role_revision,
            "delegation_depth":
                self.delegation_depth,
            "delegation_policy_version":
                self.delegation_policy_version,
            "approved_by_id":
                self.approved_by_id,
            "approved_at":
                self.approved_at.isoformat(
                    timespec="microseconds"
                ),
            "approval_reason":
                self.approval_reason,
            "delegator_id":
                self.delegator_id,
            "recipient_id":
                self.recipient_id,
            "organization_id":
                self.organization_id,
            "branch_id":
                self.branch_id,
        }

    def canonical_bytes(self):

        return json.dumps(
            self.canonical_payload(),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")

    def fingerprint(self):

        return hashlib.sha256(
            self.canonical_bytes()
        ).hexdigest()


def validate_provenance_at(provenance, *, now):

    require(
        isinstance(
            provenance,
            DelegationProvenance
        ),
        "INVALID_PROVENANCE_RECORD"
    )

    now = normalize_utc(now)

    require(
        provenance.approved_at <= now,
        "APPROVAL_TIMESTAMP_IN_FUTURE"
    )

    return provenance


def authorize_delegation(*args, **kwargs):

    # Structural provenance is not verified authority.
    # Database-backed enforcement is not installed.

    return False


def authorize_delegated_configuration(*args, **kwargs):

    return False
