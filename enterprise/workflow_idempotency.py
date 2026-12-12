import hashlib
import hmac
import json
import uuid

from dataclasses import dataclass

from django.core.exceptions import PermissionDenied

from enterprise.authorization import (
    active_user,
    valid_identifier,
)

from enterprise.models import WorkflowExecutionRecord

from enterprise.workflow_execution import (
    validate_execution_request,
)


class IdempotencyError(Exception):
    pass


class IdempotencyConflict(IdempotencyError):
    pass


@dataclass(frozen=True)
class IdempotencyDecision:

    is_new: bool
    reason: str


def normalize_idempotency_key(value):

    if isinstance(value, uuid.UUID):
        key = value

    elif isinstance(value, str):

        if len(value) != 36:
            raise IdempotencyError(
                "INVALID_IDEMPOTENCY_KEY"
            )

        try:
            key = uuid.UUID(value)

        except ValueError:
            raise IdempotencyError(
                "INVALID_IDEMPOTENCY_KEY"
            ) from None

        if str(key) != value.lower():
            raise IdempotencyError(
                "INVALID_IDEMPOTENCY_KEY"
            )

    else:
        raise IdempotencyError(
            "INVALID_IDEMPOTENCY_KEY"
        )

    if key.version != 4:
        raise IdempotencyError(
            "INVALID_IDEMPOTENCY_KEY_VERSION"
        )

    return key



MAX_BUSINESS_BYTES = 65536
MAX_BUSINESS_NODES = 4096


def consume_budget(budget, size=0, nodes=0):

    budget["bytes"] -= size
    budget["nodes"] -= nodes

    if budget["bytes"] < 0:
        raise IdempotencyError(
            "REQUEST_PAYLOAD_TOO_LARGE"
        )

    if budget["nodes"] < 0:
        raise IdempotencyError(
            "BUSINESS_DATA_TOO_COMPLEX"
        )


def consume_string(value, budget):

    try:
        size = len(value.encode("utf-8"))

    except UnicodeError:
        raise IdempotencyError(
            "INVALID_REQUEST_ENCODING"
        ) from None

    consume_budget(budget, size=size)


def canonical_business_data(value, depth=0, budget=None):

    if budget is None:
        budget = {
            "bytes": MAX_BUSINESS_BYTES,
            "nodes": MAX_BUSINESS_NODES,
        }

    if depth > 8:
        raise IdempotencyError(
            "BUSINESS_DATA_TOO_DEEP"
        )

    consume_budget(budget, size=1, nodes=1)

    if value is None or type(value) is bool:
        return value

    if type(value) is int:

        if not -(2**63) <= value < 2**63:
            raise IdempotencyError(
                "INVALID_BUSINESS_INTEGER"
            )

        consume_budget(budget, size=len(str(value)))

        return value

    if type(value) is str:

        if len(value) > 10000:
            raise IdempotencyError(
                "BUSINESS_VALUE_TOO_LONG"
            )

        consume_string(value, budget)

        return value

    if type(value) is list:

        if len(value) > 100:
            raise IdempotencyError(
                "BUSINESS_LIST_TOO_LONG"
            )

        return [
            canonical_business_data(
                item, depth + 1, budget
            )
            for item in value
        ]

    if type(value) is dict:

        if len(value) > 100:
            raise IdempotencyError(
                "BUSINESS_MAPPING_TOO_LARGE"
            )

        result = {}

        for key, item in value.items():

            if (
                type(key) is not str
                or not key
                or len(key) > 100
            ):
                raise IdempotencyError(
                    "INVALID_BUSINESS_DATA_KEY"
                )

            consume_string(key, budget)

            result[key] = canonical_business_data(
                item, depth + 1, budget
            )

        return result

    raise IdempotencyError(
        "UNSUPPORTED_BUSINESS_DATA_TYPE"
    )


def build_request_fingerprint(
    *,
    actor_id,
    instance_id,
    action,
    expected_revision,
    comments="",
    business_data=None,
):

    if not valid_identifier(actor_id):
        raise IdempotencyError(
            "INVALID_ACTOR"
        )

    validate_execution_request(
        instance_id=instance_id,
        action=action,
        expected_revision=expected_revision,
        comments=comments,
    )

    if business_data is None:
        business_data = {}

    if type(business_data) is not dict:
        raise IdempotencyError(
            "INVALID_BUSINESS_DATA"
        )

    payload = {
        "fingerprint_version": 1,
        "actor_id": actor_id,
        "instance_id": instance_id,
        "action": action,
        "expected_revision": expected_revision,
        "comments": comments,
        "business_data": canonical_business_data(
            business_data
        ),
    }

    try:

        encoded = json.dumps(
            payload,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")

    except (ValueError, UnicodeError):

        raise IdempotencyError(
            "INVALID_REQUEST_ENCODING"
        ) from None

    if len(encoded) > 65536:
        raise IdempotencyError(
            "REQUEST_PAYLOAD_TOO_LARGE"
        )

    return hashlib.sha256(encoded).hexdigest()


def inspect_idempotency(
    *,
    user,
    idempotency_key,
    instance_id,
    action,
    expected_revision,
    comments="",
    business_data=None,
):

    actor = active_user(user)

    if actor is None:
        raise PermissionDenied(
            "Workflow request denied."
        )

    key = normalize_idempotency_key(
        idempotency_key
    )

    fingerprint = build_request_fingerprint(
        actor_id=actor.pk,
        instance_id=instance_id,
        action=action,
        expected_revision=expected_revision,
        comments=comments,
        business_data=business_data,
    )

    existing = (
        WorkflowExecutionRecord.objects
        .filter(idempotency_key=key)
        .first()
    )

    if existing is not None:

        if existing.actor_id != actor.pk:
            raise PermissionDenied(
                "Workflow request denied."
            )

        if (
            existing.workflow_id != instance_id
            or existing.action != action
            or existing.expected_revision != expected_revision
            or not hmac.compare_digest(
                existing.request_fingerprint,
                fingerprint,
            )
        ):
            raise IdempotencyConflict(
                "IDEMPOTENCY_REQUEST_CONFLICT"
            )

        # Do not disclose historical results until
        # replay-specific authorization is installed.

        raise PermissionDenied(
            "Workflow replay unavailable."
        )

    if WorkflowExecutionRecord.objects.filter(
        workflow_id=instance_id,
        expected_revision=expected_revision,
    ).exists():

        raise IdempotencyConflict(
            "WORKFLOW_REVISION_ALREADY_EXECUTED"
        )

    # This is a preliminary inspection only.
    # It does not authorize or reserve execution.

    return IdempotencyDecision(
        is_new=True,
        reason="NEW_REQUEST",
    )
