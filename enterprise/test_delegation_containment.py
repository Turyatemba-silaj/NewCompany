import unittest

from dataclasses import replace
from datetime import datetime, timezone, timedelta

from enterprise.delegation_provenance import (
    DelegationProvenance,
)

from enterprise.delegation_containment import (
    SupportingAuthoritySnapshot,
    DelegationContainmentError,
    evaluate_containment,
    authorize_delegation,
    authorize_delegated_configuration,
    CONTAINMENT_ACTIVE,
)

NOW = datetime(
    2026, 12, 16, 8, 0,
    tzinfo=timezone.utc
)


class DelegationContainmentTests(unittest.TestCase):

    def provenance(self, **changes):

        values = {
            "supporting_grant_id": 10,
            "delegated_permission_snapshot": (
                "view_configuration",
            ),
            "role_revision": 1,
            "delegation_depth": 1,
            "delegation_policy_version": 1,
            "approved_by_id": 3,
            "approved_at": NOW,
            "approval_reason": "Approved access.",
            "delegator_id": 1,
            "recipient_id": 2,
            "organization_id": 1,
            "branch_id": None,
        }

        values.update(changes)

        return DelegationProvenance(**values)

    def supporting(self, **changes):

        values = {
            "grant_id": 10,
            "holder_id": 1,
            "organization_id": 1,
            "branch_id": None,
            "department_id": None,
            "role_revision": 1,
            "permissions": (
                "view_configuration",
                "delegate_configuration_permissions",
            ),
            "active": True,
            "revoked": False,
            "delegation_depth": 0,
            "valid_from": NOW - timedelta(days=1),
            "valid_until": NOW + timedelta(days=1),
        }

        values.update(changes)

        return SupportingAuthoritySnapshot(**values)

    def evaluate(self, provenance=None, supporting=None,
                 **changes):

        values = {
            "provenance": (
                self.provenance()
                if provenance is None
                else provenance
            ),
            "supporting": (
                self.supporting()
                if supporting is None
                else supporting
            ),
            "now": NOW,
            "target_branch_organization_id": None,
        }

        values.update(changes)

        return evaluate_containment(**values)

    def denied(self, decision, reason):

        self.assertFalse(decision.policy_satisfied)
        self.assertFalse(decision.authorized)
        self.assertEqual(decision.reason, reason)

    def test_organization_containment(self):

        result = self.evaluate()

        self.assertTrue(result.policy_satisfied)
        self.assertFalse(result.authorized)

    def test_organization_to_branch_containment(self):

        result = self.evaluate(
            provenance=self.provenance(branch_id=2),
            target_branch_organization_id=1
        )

        self.assertTrue(result.policy_satisfied)
        self.assertFalse(result.authorized)

    def test_same_branch_containment(self):

        result = self.evaluate(
            provenance=self.provenance(branch_id=2),
            supporting=self.supporting(branch_id=2),
            target_branch_organization_id=1
        )

        self.assertTrue(result.policy_satisfied)

    def test_cross_organization_denied(self):

        self.denied(
            self.evaluate(
                provenance=self.provenance(
                    organization_id=2
                )
            ),
            "CROSS_ORGANIZATION_DELEGATION"
        )

    def test_cross_branch_denied(self):

        self.denied(
            self.evaluate(
                provenance=self.provenance(branch_id=3),
                supporting=self.supporting(branch_id=2),
                target_branch_organization_id=1
            ),
            "CROSS_BRANCH_DELEGATION"
        )

    def test_branch_to_organization_denied(self):

        self.denied(
            self.evaluate(
                supporting=self.supporting(branch_id=2)
            ),
            "BRANCH_TO_ORGANIZATION_ESCALATION"
        )

    def test_department_authority_denied(self):

        self.denied(
            self.evaluate(
                supporting=self.supporting(
                    department_id=1
                )
            ),
            "DEPARTMENT_AUTHORITY_FORBIDDEN"
        )

    def test_combined_scope_denied(self):

        self.denied(
            self.evaluate(
                provenance=self.provenance(branch_id=2),
                supporting=self.supporting(
                    branch_id=2,
                    department_id=1
                ),
                target_branch_organization_id=1
            ),
            "DEPARTMENT_AUTHORITY_FORBIDDEN"
        )

    def test_unknown_branch_membership_denied(self):

        self.denied(
            self.evaluate(
                provenance=self.provenance(branch_id=2)
            ),
            "TARGET_BRANCH_MEMBERSHIP_UNVERIFIED"
        )

    def test_wrong_branch_membership_denied(self):

        self.denied(
            self.evaluate(
                provenance=self.provenance(branch_id=2),
                target_branch_organization_id=2
            ),
            "TARGET_BRANCH_ORGANIZATION_MISMATCH"
        )

    def test_boolean_branch_membership_denied(self):

        self.denied(
            self.evaluate(
                provenance=self.provenance(branch_id=2),
                target_branch_organization_id=True
            ),
            "TARGET_BRANCH_MEMBERSHIP_UNVERIFIED"
        )

    def test_unexpected_branch_context_denied(self):

        self.denied(
            self.evaluate(
                target_branch_organization_id=1
            ),
            "UNEXPECTED_BRANCH_CONTEXT"
        )

    def test_wrong_supporting_grant_denied(self):

        self.denied(
            self.evaluate(
                supporting=self.supporting(grant_id=11)
            ),
            "SUPPORTING_GRANT_MISMATCH"
        )

    def test_wrong_supporting_holder_denied(self):

        self.denied(
            self.evaluate(
                supporting=self.supporting(holder_id=4)
            ),
            "SUPPORTING_HOLDER_MISMATCH"
        )

    def test_inactive_authority_denied(self):

        self.denied(
            self.evaluate(
                supporting=self.supporting(active=False)
            ),
            "SUPPORTING_AUTHORITY_INACTIVE"
        )

    def test_revoked_authority_denied(self):

        self.denied(
            self.evaluate(
                supporting=self.supporting(revoked=True)
            ),
            "SUPPORTING_AUTHORITY_INACTIVE"
        )

    def test_expired_authority_denied(self):

        self.denied(
            self.evaluate(
                supporting=self.supporting(
                    valid_until=NOW
                )
            ),
            "SUPPORTING_AUTHORITY_OUTSIDE_VALIDITY"
        )

    def test_future_authority_denied(self):

        self.denied(
            self.evaluate(
                supporting=self.supporting(
                    valid_from=NOW + timedelta(seconds=1)
                )
            ),
            "SUPPORTING_AUTHORITY_OUTSIDE_VALIDITY"
        )

    def test_validity_start_inclusive(self):

        result = self.evaluate(
            supporting=self.supporting(valid_from=NOW)
        )

        self.assertTrue(result.policy_satisfied)

    def test_approval_before_support_denied(self):

        self.denied(
            self.evaluate(
                provenance=self.provenance(
                    approved_at=NOW - timedelta(days=2)
                )
            ),
            "APPROVAL_OUTSIDE_SUPPORTING_VALIDITY"
        )

    def test_future_approval_denied(self):

        self.denied(
            self.evaluate(
                provenance=self.provenance(
                    approved_at=NOW + timedelta(seconds=1)
                )
            ),
            "APPROVAL_TIMESTAMP_IN_FUTURE"
        )

    def test_onward_delegation_denied(self):

        self.denied(
            self.evaluate(
                supporting=self.supporting(
                    delegation_depth=1
                )
            ),
            "ONWARD_DELEGATION_FORBIDDEN"
        )

    def test_missing_delegation_permission_denied(self):

        self.denied(
            self.evaluate(
                supporting=self.supporting(
                    permissions=("view_configuration",)
                )
            ),
            "DELEGATION_PERMISSION_MISSING"
        )

    def test_permission_escalation_denied(self):

        self.denied(
            self.evaluate(
                provenance=self.provenance(
                    delegated_permission_snapshot=(
                        "view_configuration_audit",
                    )
                )
            ),
            "DELEGATED_PERMISSION_SUBSET_VIOLATION"
        )

    def test_multiple_supporting_grants_denied(self):

        self.denied(
            self.evaluate(
                supporting=(
                    self.supporting(),
                    self.supporting(grant_id=11),
                )
            ),
            "INVALID_SUPPORTING_AUTHORITY"
        )

    def test_role_revision_change_denied(self):

        self.denied(
            self.evaluate(
                supporting=self.supporting(
                    role_revision=2
                )
            ),
            "SUPPORTING_ROLE_REVISION_MISMATCH"
        )

    def test_reset_without_management_denied(self):

        self.denied(
            self.evaluate(
                provenance=self.provenance(
                    delegated_permission_snapshot=(
                        "reset_configuration_override",
                    )
                ),
                supporting=self.supporting(
                    permissions=(
                        "reset_configuration_override",
                        "delegate_configuration_permissions",
                        "manage_organization_configuration",
                    )
                )
            ),
            "RESET_MANAGEMENT_PERMISSION_MISSING"
        )

    def test_organization_reset_containment(self):

        permissions = (
            "reset_configuration_override",
            "manage_organization_configuration",
        )

        result = self.evaluate(
            provenance=self.provenance(
                delegated_permission_snapshot=permissions
            ),
            supporting=self.supporting(
                permissions=permissions + (
                    "delegate_configuration_permissions",
                )
            )
        )

        self.assertTrue(result.policy_satisfied)

    def test_branch_reset_containment(self):

        permissions = (
            "reset_configuration_override",
            "manage_branch_configuration",
        )

        result = self.evaluate(
            provenance=self.provenance(
                branch_id=2,
                delegated_permission_snapshot=permissions
            ),
            supporting=self.supporting(
                branch_id=2,
                permissions=permissions + (
                    "delegate_configuration_permissions",
                )
            ),
            target_branch_organization_id=1
        )

        self.assertTrue(result.policy_satisfied)

    def test_unknown_supporting_permission_denied(self):

        with self.assertRaises(
            DelegationContainmentError
        ):

            self.supporting(
                permissions=("enterprise.unknown",)
            )

    def test_platform_supporting_permission_denied(self):

        with self.assertRaises(
            DelegationContainmentError
        ):

            self.supporting(
                permissions=("manage_platform_authority",)
            )

    def test_reserved_supporting_permission_denied(self):

        with self.assertRaises(
            DelegationContainmentError
        ):

            self.supporting(
                permissions=("approve_configuration_change",)
            )

    def test_duplicate_supporting_permission_denied(self):

        with self.assertRaises(
            DelegationContainmentError
        ):

            self.supporting(
                permissions=(
                    "view_configuration",
                    "enterprise.view_configuration",
                )
            )

    def test_invalid_supporting_identifiers_denied(self):

        for value in (0, -1, True, "1", None):

            with self.subTest(value=value):

                with self.assertRaises(
                    DelegationContainmentError
                ):

                    self.supporting(grant_id=value)

    def test_invalid_validity_window_denied(self):

        with self.assertRaises(
            DelegationContainmentError
        ):

            self.supporting(
                valid_from=NOW,
                valid_until=NOW
            )

    def test_naive_validity_timestamp_denied(self):

        with self.assertRaises(
            DelegationContainmentError
        ):

            self.supporting(
                valid_from=NOW.replace(tzinfo=None)
            )

    def test_naive_evaluation_timestamp_denied(self):

        self.denied(
            self.evaluate(
                now=NOW.replace(tzinfo=None)
            ),
            "NAIVE_APPROVAL_TIMESTAMP"
        )

    def test_invalid_status_denied(self):

        with self.assertRaises(
            DelegationContainmentError
        ):

            self.supporting(active=1)

    def test_invalid_depth_denied(self):

        with self.assertRaises(
            DelegationContainmentError
        ):

            self.supporting(delegation_depth=True)

    def test_invalid_provenance_denied(self):

        self.denied(
            self.evaluate(provenance={}),
            "INVALID_PROVENANCE"
        )

    def test_snapshot_detached_from_input(self):

        permissions = ["view_configuration"]

        supporting = self.supporting(
            permissions=permissions
        )

        permissions.append(
            "delegate_configuration_permissions"
        )

        self.assertEqual(
            len(supporting.permissions),
            1
        )

    def test_containment_inactive(self):

        self.assertFalse(CONTAINMENT_ACTIVE)

    def test_structural_success_never_authorizes(self):

        result = self.evaluate()

        self.assertTrue(result.policy_satisfied)
        self.assertFalse(result.authorized)

        self.assertFalse(
            authorize_delegation(decision=result)
        )

    def test_superuser_cannot_activate_delegation(self):

        self.assertFalse(
            authorize_delegated_configuration(
                is_superuser=True,
                decision=self.evaluate()
            )
        )


if __name__ == "__main__":
    unittest.main()
