import unittest

from dataclasses import FrozenInstanceError

from enterprise.configuration_permissions import (
    PERMISSION_REGISTRY,
    REGISTRY_ACTIVE,
    get_permission,
    is_configuration_permission,
    is_scope_classified,
    is_delegable_metadata,
    is_permission_enabled,
    allows_generic_role_assignment,
    allows_generic_grant_assignment,
    authorize_configuration_permission,
    authorize_configuration_delegation,
)


class ConfigurationPermissionRegistryTests(unittest.TestCase):

    def test_registry_inactive(self):
        self.assertFalse(REGISTRY_ACTIVE)

    def test_permission_count(self):
        self.assertEqual(len(PERMISSION_REGISTRY), 10)

    def test_platform_count(self):
        self.assertEqual(sum(
            p.authority_type == "platform"
            for p in PERMISSION_REGISTRY.values()
        ), 3)

    def test_tenant_count(self):
        self.assertEqual(sum(
            p.authority_type == "tenant"
            for p in PERMISSION_REGISTRY.values()
        ), 7)

    def test_delegable_count(self):
        self.assertEqual(sum(
            p.delegable
            for p in PERMISSION_REGISTRY.values()
        ), 5)

    def test_nondelegable_count(self):
        self.assertEqual(sum(
            not p.delegable
            for p in PERMISSION_REGISTRY.values()
        ), 5)

    def test_registry_immutable(self):
        with self.assertRaises(TypeError):
            PERMISSION_REGISTRY["unknown"] = None

    def test_metadata_immutable(self):
        permission = get_permission("view_configuration")
        with self.assertRaises(FrozenInstanceError):
            permission.delegable = False

    def test_qualified_lookup(self):
        self.assertIs(
            get_permission("enterprise.view_configuration"),
            get_permission("view_configuration")
        )

    def test_unknown_permissions(self):
        for value in (
            "", None, 123, [], {},
            "unknown",
            "auth.view_configuration",
            "enterprise.unknown",
            " VIEW_CONFIGURATION ",
        ):
            with self.subTest(value=value):
                self.assertIsNone(get_permission(value))
                self.assertFalse(
                    is_configuration_permission(value)
                )

    def test_all_permissions_recognized(self):
        for code in PERMISSION_REGISTRY:
            self.assertTrue(
                is_configuration_permission(code)
            )

    def test_platform_not_delegable(self):
        for code, permission in PERMISSION_REGISTRY.items():
            if permission.authority_type == "platform":
                self.assertFalse(
                    is_delegable_metadata(code)
                )

    def test_department_scope_excluded(self):
        for code in PERMISSION_REGISTRY:
            self.assertFalse(
                is_scope_classified(code, "department")
            )

    def test_invalid_scope_denied(self):
        for scope in (None, [], {}, "", 123):
            self.assertFalse(
                is_scope_classified(
                    "view_configuration", scope
                )
            )

    def test_organization_management_scope(self):
        self.assertTrue(
            is_scope_classified(
                "manage_organization_configuration",
                "organization"
            )
        )
        self.assertFalse(
            is_scope_classified(
                "manage_organization_configuration",
                "branch"
            )
        )

    def test_branch_management_scope(self):
        for scope in ("organization", "branch"):
            self.assertTrue(
                is_scope_classified(
                    "manage_branch_configuration",
                    scope
                )
            )

    def test_platform_scope(self):
        self.assertTrue(
            is_scope_classified(
                "manage_platform_configuration",
                "platform"
            )
        )
        self.assertFalse(
            is_scope_classified(
                "manage_platform_configuration",
                "organization"
            )
        )

    def test_reserved_approval_permission(self):
        permission = get_permission(
            "approve_configuration_change"
        )
        self.assertTrue(permission.reserved)
        self.assertFalse(permission.enabled)

    def test_reset_permission_separate(self):
        self.assertIsNot(
            get_permission("reset_configuration_override"),
            get_permission("manage_branch_configuration")
        )

    def test_all_permissions_disabled(self):
        for code in PERMISSION_REGISTRY:
            self.assertFalse(
                is_permission_enabled(code)
            )
            self.assertFalse(
                get_permission(code).enabled
            )

    def test_generic_role_assignment_denied(self):
        for code in PERMISSION_REGISTRY:
            self.assertFalse(
                allows_generic_role_assignment(code)
            )

    def test_generic_grant_assignment_denied(self):
        for code in PERMISSION_REGISTRY:
            self.assertFalse(
                allows_generic_grant_assignment(code)
            )

    def test_authorization_denied(self):
        for code in PERMISSION_REGISTRY:
            self.assertFalse(
                authorize_configuration_permission(
                    permission=code,
                    actor_id=1,
                    organization_id=1,
                    is_superuser=True
                )
            )

    def test_delegation_denied(self):
        for code in PERMISSION_REGISTRY:
            self.assertFalse(
                authorize_configuration_delegation(
                    permission=code,
                    actor_id=1,
                    recipient_id=2
                )
            )

    def test_unknown_authorization_denied(self):
        self.assertFalse(
            authorize_configuration_permission(
                permission="unknown"
            )
        )

    def test_unknown_delegation_denied(self):
        self.assertFalse(
            authorize_configuration_delegation(
                permission="unknown"
            )
        )


if __name__ == "__main__":
    unittest.main()
