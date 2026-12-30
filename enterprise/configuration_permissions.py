"""
SECURE360 configuration permission metadata.

Stage 1.4f.5f.2c.3g.2e.3b.2

This registry is deliberately inactive.
Metadata classification does not grant authority.
"""

from dataclasses import dataclass
from types import MappingProxyType


REGISTRY_VERSION = 1
REGISTRY_ACTIVE = False


@dataclass(frozen=True, slots=True)
class ConfigurationPermission:

    codename: str
    authority_type: str
    allowed_scopes: frozenset[str]
    delegable: bool
    reserved: bool

    @property
    def qualified_name(self):
        return "enterprise." + self.codename

    @property
    def enabled(self):
        return False

    @property
    def generic_role_assignment_allowed(self):
        return False

    @property
    def generic_grant_assignment_allowed(self):
        return False


PERMISSION_REGISTRY = MappingProxyType({
    'manage_platform_configuration': ConfigurationPermission(
        codename='manage_platform_configuration',
        authority_type='platform',
        allowed_scopes=frozenset(('platform',)),
        delegable=False,
        reserved=False,
    ),
    'manage_platform_authority': ConfigurationPermission(
        codename='manage_platform_authority',
        authority_type='platform',
        allowed_scopes=frozenset(('platform',)),
        delegable=False,
        reserved=False,
    ),
    'approve_platform_authority': ConfigurationPermission(
        codename='approve_platform_authority',
        authority_type='platform',
        allowed_scopes=frozenset(('platform',)),
        delegable=False,
        reserved=False,
    ),
    'view_configuration': ConfigurationPermission(
        codename='view_configuration',
        authority_type='tenant',
        allowed_scopes=frozenset(('branch', 'organization')),
        delegable=True,
        reserved=False,
    ),
    'manage_organization_configuration': ConfigurationPermission(
        codename='manage_organization_configuration',
        authority_type='tenant',
        allowed_scopes=frozenset(('organization',)),
        delegable=True,
        reserved=False,
    ),
    'manage_branch_configuration': ConfigurationPermission(
        codename='manage_branch_configuration',
        authority_type='tenant',
        allowed_scopes=frozenset(('branch', 'organization')),
        delegable=True,
        reserved=False,
    ),
    'view_configuration_audit': ConfigurationPermission(
        codename='view_configuration_audit',
        authority_type='tenant',
        allowed_scopes=frozenset(('branch', 'organization')),
        delegable=True,
        reserved=False,
    ),
    'delegate_configuration_permissions': ConfigurationPermission(
        codename='delegate_configuration_permissions',
        authority_type='tenant',
        allowed_scopes=frozenset(('branch', 'organization')),
        delegable=False,
        reserved=False,
    ),
    'approve_configuration_change': ConfigurationPermission(
        codename='approve_configuration_change',
        authority_type='tenant',
        allowed_scopes=frozenset(('branch', 'organization')),
        delegable=False,
        reserved=True,
    ),
    'reset_configuration_override': ConfigurationPermission(
        codename='reset_configuration_override',
        authority_type='tenant',
        allowed_scopes=frozenset(('branch', 'organization')),
        delegable=True,
        reserved=False,
    ),
})


def get_permission(permission):

    if not isinstance(permission, str):
        return None

    if permission.startswith("enterprise."):
        permission = permission[len("enterprise."):]

    return PERMISSION_REGISTRY.get(permission)


def is_configuration_permission(permission):

    return get_permission(permission) is not None


def is_scope_classified(permission, scope):

    spec = get_permission(permission)

    return (
        spec is not None
        and isinstance(scope, str)
        and scope in spec.allowed_scopes
    )


def is_delegable_metadata(permission):

    spec = get_permission(permission)

    return (
        spec is not None
        and spec.delegable
        and not spec.reserved
    )


def is_permission_enabled(permission):

    return False


def allows_generic_role_assignment(permission):

    return False


def allows_generic_grant_assignment(permission):

    return False


def authorize_configuration_permission(*args, **kwargs):

    # Activation requires a later reviewed implementation.
    # Never infer authority from metadata or superuser status.

    return False


def authorize_configuration_delegation(*args, **kwargs):

    # Delegation enforcement is not yet implemented.

    return False
