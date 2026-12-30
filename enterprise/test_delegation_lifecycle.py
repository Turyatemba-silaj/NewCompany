import unittest

from dataclasses import replace
from datetime import datetime, timezone, timedelta

from enterprise.delegation_provenance import (
    DelegationProvenance,
)

from enterprise.delegation_containment import (
    SupportingAuthoritySnapshot,
)

from enterprise.delegation_lifecycle import (
    DelegatedGrantSnapshot,
    LifecycleContext,
    DelegationLifecycleError,
    evaluate_lifecycle,
    authorize_delegated_configuration,
    authorize_delegation_renewal,
    authorize_delegation_reactivation,
    LIFECYCLE_ACTIVE,
)

NOW = datetime(
    2026, 12, 16, 9, 0,
    tzinfo=timezone.utc
)

SECOND = timedelta(seconds=1)
HOUR = timedelta(hours=1)
DAY = timedelta(days=1)


class DelegationLifecycleTests(unittest.TestCase):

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
            "approved_at": NOW - HOUR,
            "approval_reason": "Approved access.",
            "delegator_id": 1,
            "recipient_id": 2,
            "organization_id": 1,
            "branch_id": None,
        }

        values.update(changes)

        return DelegationProvenance(**values)

    def delegated(self, **changes):

        values = {
            "grant_id": 20,
            "provenance": self.provenance(),
            "valid_from": NOW - HOUR,
            "valid_until": NOW + HOUR,
            "active": True,
            "revoked": False,
            "revoked_at": None,
        }

        values.update(changes)

        return DelegatedGrantSnapshot(**values)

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
            "valid_from": NOW - DAY,
            "valid_until": NOW + DAY,
        }

        values.update(changes)

        return SupportingAuthoritySnapshot(**values)

    def context(self, **changes):

        values = {
            "delegator_id": 1,
            "recipient_id": 2,
            "organization_id": 1,
            "branch_id": None,
            "delegator_active": True,
            "recipient_active": True,
            "organization_active": True,
            "branch_active": None,
            "supporting_role_active": True,
            "branch_organization_id": None,
        }

        values.update(changes)

        return LifecycleContext(**values)

    def evaluate(self, **changes):

        values = {
            "delegated": self.delegated(),
            "supporting": self.supporting(),
            "context": self.context(),
            "now": NOW,
        }

        values.update(changes)

        return evaluate_lifecycle(**values)

    def denied(self, decision, reason):

        self.assertFalse(decision.policy_satisfied)
        self.assertFalse(decision.authorized)
        self.assertEqual(decision.reason, reason)

    def test_valid_lifecycle(self):

        decision = self.evaluate()

        self.assertTrue(decision.policy_satisfied)
        self.assertFalse(decision.authorized)

    def test_delegated_revocation(self):

        self.denied(
            self.evaluate(
                delegated=self.delegated(
                    active=False,
                    revoked=True,
                    revoked_at=NOW
                )
            ),
            "DELEGATED_GRANT_REVOKED"
        )

    def test_supporting_revocation(self):

        self.denied(
            self.evaluate(
                supporting=self.supporting(
                    active=False,
                    revoked=True
                )
            ),
            "SUPPORTING_GRANT_REVOKED"
        )

    def test_delegated_inactive(self):

        self.denied(
            self.evaluate(
                delegated=self.delegated(active=False)
            ),
            "DELEGATED_GRANT_INACTIVE"
        )

    def test_supporting_inactive(self):

        self.denied(
            self.evaluate(
                supporting=self.supporting(active=False)
            ),
            "SUPPORTING_GRANT_INACTIVE"
        )

    def test_delegated_expiry_boundary(self):

        self.denied(
            self.evaluate(
                delegated=self.delegated(
                    valid_until=NOW
                )
            ),
            "DELEGATED_GRANT_EXPIRED"
        )

    def test_supporting_expiry_boundary(self):

        self.denied(
            self.evaluate(
                supporting=self.supporting(
                    valid_until=NOW
                )
            ),
            "SUPPORTING_GRANT_EXPIRED"
        )

    def test_before_delegated_expiry(self):

        result = self.evaluate(
            delegated=self.delegated(
                valid_until=NOW + SECOND
            )
        )

        self.assertTrue(result.policy_satisfied)

    def test_delegated_start_inclusive(self):

        result = self.evaluate(
            delegated=self.delegated(
                valid_from=NOW
            )
        )

        self.assertTrue(result.policy_satisfied)

    def test_future_delegated_start(self):

        self.denied(
            self.evaluate(
                delegated=self.delegated(
                    valid_from=NOW + SECOND
                )
            ),
            "DELEGATED_GRANT_NOT_YET_VALID"
        )

    def test_future_supporting_start(self):

        self.denied(
            self.evaluate(
                supporting=self.supporting(
                    valid_from=NOW + SECOND
                )
            ),
            "SUPPORTING_GRANT_NOT_YET_VALID"
        )

    def test_delegated_expiry_exceeds_support(self):

        self.denied(
            self.evaluate(
                delegated=self.delegated(
                    valid_until=NOW + DAY + SECOND
                )
            ),
            "DELEGATED_EXPIRY_EXCEEDS_SUPPORT"
        )

    def test_equal_expiry_accepted(self):

        result = self.evaluate(
            delegated=self.delegated(
                valid_until=NOW + DAY
            )
        )

        self.assertTrue(result.policy_satisfied)

    def test_delegated_start_outside_support(self):

        self.denied(
            self.evaluate(
                supporting=self.supporting(
                    valid_from=NOW - SECOND
                )
            ),
            "DELEGATED_START_OUTSIDE_SUPPORT"
        )

    def test_delegator_inactive(self):

        self.denied(
            self.evaluate(
                context=self.context(
                    delegator_active=False
                )
            ),
            "DELEGATOR_INACTIVE"
        )

    def test_recipient_inactive(self):

        self.denied(
            self.evaluate(
                context=self.context(
                    recipient_active=False
                )
            ),
            "RECIPIENT_INACTIVE"
        )

    def test_organization_inactive(self):

        self.denied(
            self.evaluate(
                context=self.context(
                    organization_active=False
                )
            ),
            "ORGANIZATION_INACTIVE"
        )

    def test_supporting_role_inactive(self):

        self.denied(
            self.evaluate(
                context=self.context(
                    supporting_role_active=False
                )
            ),
            "SUPPORTING_ROLE_INACTIVE"
        )

    def test_branch_inactive(self):

        self.denied(
            self.evaluate(
                delegated=self.delegated(
                    provenance=self.provenance(
                        branch_id=2
                    )
                ),
                context=self.context(
                    branch_id=2,
                    branch_active=False,
                    branch_organization_id=1
                )
            ),
            "BRANCH_INACTIVE"
        )

    def test_active_branch_eligible(self):

        result = self.evaluate(
            delegated=self.delegated(
                provenance=self.provenance(
                    branch_id=2
                )
            ),
            context=self.context(
                branch_id=2,
                branch_active=True,
                branch_organization_id=1
            )
        )

        self.assertTrue(result.policy_satisfied)

    def test_wrong_branch_organization(self):

        self.denied(
            self.evaluate(
                delegated=self.delegated(
                    provenance=self.provenance(
                        branch_id=2
                    )
                ),
                context=self.context(
                    branch_id=2,
                    branch_active=True,
                    branch_organization_id=2
                )
            ),
            "TARGET_BRANCH_ORGANIZATION_MISMATCH"
        )

    def test_role_revision_change(self):

        self.denied(
            self.evaluate(
                supporting=self.supporting(
                    role_revision=2
                )
            ),
            "SUPPORTING_ROLE_REVISION_MISMATCH"
        )

    def test_permission_withdrawal(self):

        self.denied(
            self.evaluate(
                supporting=self.supporting(
                    permissions=(
                        "delegate_configuration_permissions",
                    )
                )
            ),
            "DELEGATED_PERMISSION_SUBSET_VIOLATION"
        )

    def test_delegation_permission_withdrawal(self):

        self.denied(
            self.evaluate(
                supporting=self.supporting(
                    permissions=("view_configuration",)
                )
            ),
            "DELEGATION_PERMISSION_MISSING"
        )

    def test_supporting_grant_replacement(self):

        self.denied(
            self.evaluate(
                supporting=self.supporting(grant_id=11)
            ),
            "SUPPORTING_GRANT_MISMATCH"
        )

    def test_supporting_holder_replacement(self):

        self.denied(
            self.evaluate(
                supporting=self.supporting(holder_id=9)
            ),
            "SUPPORTING_HOLDER_MISMATCH"
        )

    def test_delegator_context_mismatch(self):

        self.denied(
            self.evaluate(
                context=self.context(delegator_id=9)
            ),
            "DELEGATOR_CONTEXT_MISMATCH"
        )

    def test_recipient_context_mismatch(self):

        self.denied(
            self.evaluate(
                context=self.context(recipient_id=9)
            ),
            "RECIPIENT_CONTEXT_MISMATCH"
        )

    def test_organization_context_mismatch(self):

        self.denied(
            self.evaluate(
                context=self.context(organization_id=9)
            ),
            "ORGANIZATION_CONTEXT_MISMATCH"
        )

    def test_branch_context_mismatch(self):

        self.denied(
            self.evaluate(
                context=self.context(
                    branch_id=2,
                    branch_active=True,
                    branch_organization_id=1
                )
            ),
            "BRANCH_CONTEXT_MISMATCH"
        )

    def test_revocation_without_timestamp(self):

        with self.assertRaises(
            DelegationLifecycleError
        ):

            self.delegated(
                active=False,
                revoked=True
            )

    def test_timestamp_without_revocation(self):

        with self.assertRaises(
            DelegationLifecycleError
        ):

            self.delegated(revoked_at=NOW)

    def test_active_revoked_grant_rejected(self):

        with self.assertRaises(
            DelegationLifecycleError
        ):

            self.delegated(
                active=True,
                revoked=True,
                revoked_at=NOW
            )

    def test_revocation_before_approval(self):

        with self.assertRaises(
            DelegationLifecycleError
        ):

            self.delegated(
                active=False,
                revoked=True,
                revoked_at=NOW - DAY
            )

    def test_start_before_approval(self):

        with self.assertRaises(
            DelegationLifecycleError
        ):

            self.delegated(
                valid_from=NOW - DAY
            )

    def test_empty_validity_window(self):

        with self.assertRaises(
            DelegationLifecycleError
        ):

            self.delegated(
                valid_from=NOW,
                valid_until=NOW
            )

    def test_naive_validity_timestamp(self):

        with self.assertRaises(
            DelegationLifecycleError
        ):

            self.delegated(
                valid_from=NOW.replace(tzinfo=None)
            )

    def test_naive_evaluation_timestamp(self):

        self.denied(
            self.evaluate(
                now=NOW.replace(tzinfo=None)
            ),
            "INVALID_LIFECYCLE_TIMESTAMP"
        )

    def test_invalid_evaluation_timestamp(self):

        self.denied(
            self.evaluate(now="invalid"),
            "INVALID_LIFECYCLE_TIMESTAMP"
        )

    def test_invalid_context(self):

        self.denied(
            self.evaluate(context={}),
            "INVALID_LIFECYCLE_CONTEXT"
        )

    def test_invalid_delegated_snapshot(self):

        self.denied(
            self.evaluate(delegated={}),
            "INVALID_DELEGATED_GRANT"
        )

    def test_invalid_supporting_snapshot(self):

        self.denied(
            self.evaluate(supporting={}),
            "INVALID_SUPPORTING_AUTHORITY"
        )

    def test_self_supporting_grant(self):

        with self.assertRaises(
            DelegationLifecycleError
        ):

            self.delegated(grant_id=10)

    def test_invalid_context_boolean(self):

        with self.assertRaises(
            DelegationLifecycleError
        ):

            self.context(recipient_active=1)

    def test_unexpected_branch_context(self):

        with self.assertRaises(
            DelegationLifecycleError
        ):

            self.context(branch_active=True)

    def test_missing_branch_status(self):

        with self.assertRaises(
            DelegationLifecycleError
        ):

            self.context(
                branch_id=2,
                branch_organization_id=1
            )

    def test_lifecycle_inactive(self):

        self.assertFalse(LIFECYCLE_ACTIVE)

    def test_live_authorization_denied(self):

        self.assertFalse(
            authorize_delegated_configuration(
                decision=self.evaluate()
            )
        )

    def test_renewal_denied(self):

        self.assertFalse(
            authorize_delegation_renewal(
                decision=self.evaluate()
            )
        )

    def test_reactivation_denied(self):

        self.assertFalse(
            authorize_delegation_reactivation(
                is_superuser=True
            )
        )

    def test_cascading_invalidation(self):

        first = self.delegated(grant_id=20)
        second = self.delegated(grant_id=21)

        revoked = self.supporting(
            active=False,
            revoked=True
        )

        for delegated in (first, second):

            with self.subTest(
                grant_id=delegated.grant_id
            ):

                self.denied(
                    self.evaluate(
                        delegated=delegated,
                        supporting=revoked
                    ),
                    "SUPPORTING_GRANT_REVOKED"
                )

    def test_revoked_snapshot_replay_denied(self):

        revoked = self.delegated(
            active=False,
            revoked=True,
            revoked_at=NOW
        )

        for current in (
            NOW,
            NOW + SECOND,
            NOW + HOUR,
        ):

            self.denied(
                self.evaluate(
                    delegated=revoked,
                    now=current
                ),
                "DELEGATED_GRANT_REVOKED"
            )


if __name__ == "__main__":
    unittest.main()
