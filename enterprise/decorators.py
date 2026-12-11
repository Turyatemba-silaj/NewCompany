from functools import wraps

from django.core.exceptions import PermissionDenied

from enterprise.authorization import (
    active_user,
    require_scoped_permission,
)

from enterprise.scope_resolvers import (
    OrganizationalScope,
    resolve_organization_scope,
    resolve_branch_scope,
    resolve_department_scope,
    resolve_employee_scope,
)


def scoped_permission_required(
    permission,
    scope_resolver
):

    if not callable(scope_resolver):
        raise TypeError(
            "A trusted scope resolver is required."
        )

    def decorator(view_function):

        @wraps(view_function)
        def wrapped(request, *args, **kwargs):

            actor = active_user(
                getattr(request, "user", None)
            )

            if actor is None:
                raise PermissionDenied(
                    "Access denied."
                )

            scope = scope_resolver(
                request,
                *args,
                **kwargs
            )

            if not isinstance(
                scope,
                OrganizationalScope
            ):
                raise PermissionDenied(
                    "Organizational scope unavailable."
                )

            decision = require_scoped_permission(
                user=actor,
                permission=permission,
                **scope.as_kwargs()
            )

            request.enterprise_scope = scope
            request.enterprise_authorization = decision

            return view_function(
                request,
                *args,
                **kwargs
            )

        return wrapped

    return decorator


def scope_from_url(resolver, parameter):

    def resolve(request, *args, **kwargs):

        identifier = kwargs.get(parameter)

        if type(identifier) is not int:
            raise PermissionDenied(
                "Invalid resource identifier."
            )

        return resolver(identifier)

    return resolve


def organization_permission_required(
    permission,
    parameter="organization_id"
):

    return scoped_permission_required(
        permission,
        scope_from_url(
            resolve_organization_scope,
            parameter
        )
    )


def branch_permission_required(
    permission,
    parameter="branch_id"
):

    return scoped_permission_required(
        permission,
        scope_from_url(
            resolve_branch_scope,
            parameter
        )
    )


def department_permission_required(
    permission,
    parameter="department_id"
):

    return scoped_permission_required(
        permission,
        scope_from_url(
            resolve_department_scope,
            parameter
        )
    )


def employee_permission_required(
    permission,
    parameter="employee_id"
):

    return scoped_permission_required(
        permission,
        scope_from_url(
            resolve_employee_scope,
            parameter
        )
    )
