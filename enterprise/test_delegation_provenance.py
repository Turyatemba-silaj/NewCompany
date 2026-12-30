import unittest

from dataclasses import FrozenInstanceError
from datetime import datetime, timezone, timedelta

from enterprise.delegation_provenance import (
    DelegationProvenance,
    DelegationProvenanceError,
    DELEGATION_ACTIVE,
    canonical_permission_snapshot,
    validate_provenance_at,
    authorize_delegation,
    authorize_delegated_configuration,
)


NOW = datetime(
    2026, 12, 16, 8, 0,
    tzinfo=timezone.utc
)


class DelegationProvenanceTests(unittest.TestCase):

    def record(self, **overrides):

        values = {
            "supporting_grant_id": 10,
            "delegated_permission_snapshot": (
                "view_configuration",
                "view_configuration_audit",
            ),
            "role_revision": 1,
            "delegation_depth": 1,
            "delegation_policy_version": 1,
            "approved_by_id": 3,
            "approved_at": NOW,
            "approval_reason":
                "Approved configuration access.",
            "delegator_id": 1,
            "recipient_id": 2,
            "organization_id": 1,
            "branch_id": None,
        }

        values.update(overrides)

        return DelegationProvenance(**values)

    def test_valid_organization_record(self):

        self.assertEqual(
            self.record().scope,
            "organization"
        )

    def test_valid_branch_record(self):

        self.assertEqual(
            self.record(branch_id=2).scope,
            "branch"
        )

    def test_record_immutable(self):

        record = self.record()

        with self.assertRaises(FrozenInstanceError):
            record.role_revision = 2

    def test_snapshot_immutable(self):

        self.assertIsInstance(
            self.record().delegated_permission_snapshot,
            tuple
        )

    def test_snapshot_detached_from_input(self):

        permissions = ["view_configuration"]

        record = self.record(
            delegated_permission_snapshot=permissions
        )

        permissions.append(
            "manage_branch_configuration"
        )

        self.assertEqual(
            len(record.delegated_permission_snapshot),
            1
        )

    def test_snapshot_canonical_order(self):

        first = self.record()

        second = self.record(
            delegated_permission_snapshot=(
                "enterprise.view_configuration_audit",
                "enterprise.view_configuration",
            )
        )

        self.assertEqual(
            first.fingerprint(),
            second.fingerprint()
        )

    def test_duplicate_permissions_denied(self):

        with self.assertRaises(DelegationProvenanceError):

            self.record(
                delegated_permission_snapshot=(
                    "view_configuration",
                    "enterprise.view_configuration",
                )
            )

    def test_empty_snapshot_denied(self):

        with self.assertRaises(DelegationProvenanceError):

            self.record(
                delegated_permission_snapshot=()
            )

    def test_invalid_snapshot_type_denied(self):

        for value in (
            None, 123, "view_configuration", {}
        ):

            with self.subTest(value=value):

                with self.assertRaises(
                    DelegationProvenanceError
                ):

                    self.record(
                        delegated_permission_snapshot=value
                    )

    def test_unknown_permission_denied(self):

        with self.assertRaises(DelegationProvenanceError):

            self.record(
                delegated_permission_snapshot=(
                    "enterprise.unknown",
                )
            )

    def test_platform_permissions_denied(self):

        for permission in (
            "manage_platform_configuration",
            "manage_platform_authority",
            "approve_platform_authority",
        ):

            with self.subTest(permission=permission):

                with self.assertRaises(
                    DelegationProvenanceError
                ):

                    self.record(
                        delegated_permission_snapshot=(
                            permission,
                        )
                    )

    def test_nondelegable_permission_denied(self):

        with self.assertRaises(DelegationProvenanceError):

            self.record(
                delegated_permission_snapshot=(
                    "delegate_configuration_permissions",
                )
            )

    def test_reserved_permission_denied(self):

        with self.assertRaises(DelegationProvenanceError):

            self.record(
                delegated_permission_snapshot=(
                    "approve_configuration_change",
                )
            )

    def test_organization_management_at_branch_denied(self):

        with self.assertRaises(DelegationProvenanceError):

            self.record(
                branch_id=1,
                delegated_permission_snapshot=(
                    "manage_organization_configuration",
                )
            )

    def test_department_scope_denied(self):

        with self.assertRaises(DelegationProvenanceError):

            canonical_permission_snapshot(
                ["view_configuration"],
                "department"
            )

    def test_invalid_identifiers_denied(self):

        fields = (
            "supporting_grant_id",
            "role_revision",
            "approved_by_id",
            "delegator_id",
            "recipient_id",
            "organization_id",
        )

        for field in fields:

            for value in (
                None, 0, -1, True, "1", 1.5
            ):

                with self.subTest(
                    field=field,
                    value=value
                ):

                    with self.assertRaises(
                        DelegationProvenanceError
                    ):

                        self.record(**{field: value})

    def test_invalid_branch_denied(self):

        for value in (0, -1, True, "1"):

            with self.assertRaises(
                DelegationProvenanceError
            ):

                self.record(branch_id=value)

    def test_self_delegation_denied(self):

        with self.assertRaises(DelegationProvenanceError):

            self.record(recipient_id=1)

    def test_delegator_self_approval_denied(self):

        with self.assertRaises(DelegationProvenanceError):

            self.record(approved_by_id=1)

    def test_recipient_self_approval_denied(self):

        with self.assertRaises(DelegationProvenanceError):

            self.record(approved_by_id=2)

    def test_excessive_delegation_depth_denied(self):

        for value in (0, 2, -1, True, "1"):

            with self.assertRaises(
                DelegationProvenanceError
            ):

                self.record(delegation_depth=value)

    def test_unsupported_policy_denied(self):

        for value in (0, 2, True, "1"):

            with self.assertRaises(
                DelegationProvenanceError
            ):

                self.record(
                    delegation_policy_version=value
                )

    def test_naive_timestamp_denied(self):

        with self.assertRaises(DelegationProvenanceError):

            self.record(
                approved_at=NOW.replace(tzinfo=None)
            )

    def test_timezone_normalization(self):

        local_time = NOW.astimezone(
            timezone(timedelta(hours=3))
        )

        self.assertEqual(
            self.record(
                approved_at=local_time
            ).fingerprint(),
            self.record().fingerprint()
        )

    def test_future_approval_denied(self):

        record = self.record(
            approved_at=NOW + timedelta(seconds=1)
        )

        with self.assertRaises(DelegationProvenanceError):

            validate_provenance_at(
                record,
                now=NOW
            )

    def test_current_approval_accepted(self):

        record = self.record()

        self.assertIs(
            validate_provenance_at(
                record,
                now=NOW
            ),
            record
        )

    def test_empty_approval_reason_denied(self):

        for value in ("", "   ", None, 123):

            with self.assertRaises(
                DelegationProvenanceError
            ):

                self.record(approval_reason=value)

    def test_excessive_reason_length_denied(self):

        with self.assertRaises(DelegationProvenanceError):

            self.record(
                approval_reason="A" * 1001
            )

    def test_control_character_denied(self):

        with self.assertRaises(DelegationProvenanceError):

            self.record(
                approval_reason="Approved\x00access"
            )

    def test_unicode_normalization(self):

        first = self.record(
            approval_reason="Caf\u00e9"
        )

        second = self.record(
            approval_reason="Cafe\u0301"
        )

        self.assertEqual(
            first.fingerprint(),
            second.fingerprint()
        )

    def test_fingerprint_changes_with_scope(self):

        self.assertNotEqual(
            self.record().fingerprint(),
            self.record(branch_id=1).fingerprint()
        )

    def test_fingerprint_changes_with_role_revision(self):

        self.assertNotEqual(
            self.record().fingerprint(),
            self.record(role_revision=2).fingerprint()
        )

    def test_fingerprint_changes_with_approval(self):

        self.assertNotEqual(
            self.record().fingerprint(),
            self.record(approved_by_id=4).fingerprint()
        )

    def test_sha256_length(self):

        self.assertEqual(
            len(self.record().fingerprint()),
            64
        )

    def test_delegation_inactive(self):

        self.assertFalse(DELEGATION_ACTIVE)

    def test_valid_provenance_does_not_grant_authority(self):

        self.assertFalse(
            authorize_delegation(
                provenance=self.record()
            )
        )

    def test_delegated_configuration_denied(self):

        self.assertFalse(
            authorize_delegated_configuration(
                provenance=self.record(),
                is_superuser=True
            )
        )


if __name__ == "__main__":
    unittest.main()
