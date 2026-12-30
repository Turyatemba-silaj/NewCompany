"""Fail-closed organization selection for protected modules.

This service does not grant permissions or replace scoped
querysets, object authorization, or transactional write guards.
"""

import re

from django.core.exceptions import PermissionDenied
from django.contrib.auth.views import redirect_to_login
from django.http import HttpResponse, HttpResponseRedirect
from django.utils.html import format_html, format_html_join

from enterprise.authorization import authorize
from enterprise.models import Organization
from enterprise.scoped_queries import eligible_grants


def positive_organization_id(value):

    if isinstance(value, bool):
        raise PermissionDenied("Invalid organization.")

    if isinstance(value, int):
        identifier = value

    elif isinstance(value, str) and re.fullmatch(
        r"[1-9][0-9]{0,18}", value
    ):
        identifier = int(value)

    else:
        raise PermissionDenied("Invalid organization.")

    if not 0 < identifier <= 9223372036854775807:
        raise PermissionDenied("Invalid organization.")

    return identifier


def validate_permissions(permissions):

    if isinstance(permissions, str):
        permissions = (permissions,)

    permissions = tuple(permissions)

    if not permissions:
        raise PermissionDenied("Permission contract required.")

    for permission in permissions:

        if not isinstance(permission, str):
            raise PermissionDenied("Invalid permission.")

        if not re.fullmatch(
            r"[a-z_][a-z0-9_]*\.[a-z_][a-z0-9_]*",
            permission,
        ):
            raise PermissionDenied("Invalid permission.")

    return tuple(dict.fromkeys(permissions))


def require_active_actor(user):

    if not getattr(user, "is_authenticated", False):
        raise PermissionDenied("Authentication required.")

    if not getattr(user, "is_active", False):
        raise PermissionDenied("Inactive account.")


def authorized_module_organizations(*, user, permissions):

    require_active_actor(user)

    permissions = validate_permissions(permissions)

    organizations = Organization.objects.using(
        "default"
    ).filter(is_active=True)

    for permission in permissions:

        grants = eligible_grants(
            user,
            permission,
        ).filter(
            branch__isnull=True,
            department__isnull=True,
        )

        organizations = organizations.filter(
            pk__in=grants.values("organization_id")
        )

    return organizations.order_by("pk")


def require_module_access(
    *, user, organization_id, permissions
):

    require_active_actor(user)

    identifier = positive_organization_id(
        organization_id
    )

    permissions = validate_permissions(permissions)

    allowed = authorized_module_organizations(
        user=user,
        permissions=permissions,
    ).filter(pk=identifier).exists()

    if not allowed:
        raise PermissionDenied(
            "Organization access is not authorized."
        )

    for permission in permissions:

        decision = authorize(
            user=user,
            organization_id=identifier,
            permission=permission,
        )

        if not decision.allowed:
            raise PermissionDenied(
                "Module access is not authorized."
            )

    return identifier


def requested_module_organization(request):

    query_values = request.GET.getlist(
        "organization_id"
    )

    post_values = request.POST.getlist(
        "organization_id"
    )

    if len(query_values) > 1 or len(post_values) > 1:
        raise PermissionDenied(
            "Ambiguous organization selection."
        )

    query_id = (
        positive_organization_id(query_values[0])
        if query_values else None
    )

    post_id = (
        positive_organization_id(post_values[0])
        if post_values else None
    )

    if (
        query_id is not None
        and post_id is not None
        and query_id != post_id
    ):
        raise PermissionDenied(
            "Conflicting organization selection."
        )

    return (
        query_id
        if query_id is not None
        else post_id
    )


def private_response(response):

    response["Cache-Control"] = (
        "private, no-store, max-age=0"
    )

    response["Pragma"] = "no-cache"

    return response


def selection_url(request, organization_id):

    path = request.path

    if (
        not path.startswith("/")
        or path.startswith("//")
        or "\\" in path
    ):
        raise PermissionDenied("Invalid request path.")

    query = request.GET.copy()

    query["organization_id"] = str(
        positive_organization_id(organization_id)
    )

    return path + "?" + query.urlencode()


def module_read_scope(
    *, request, permissions, module_title
):
    """Return (organization_id, response).

    A response must be returned immediately by the caller.
    An organization ID must still be used with the existing
    scoped data service. This helper never retrieves records.
    """

    if request.method not in ("GET", "HEAD"):
        raise PermissionDenied(
            "Read-only organization selection."
        )

    if not request.user.is_authenticated:

        return None, private_response(
            redirect_to_login(
                request.get_full_path()
            )
        )

    require_active_actor(request.user)

    permissions = validate_permissions(permissions)

    explicit_id = requested_module_organization(
        request
    )

    if explicit_id is not None:

        return require_module_access(
            user=request.user,
            organization_id=explicit_id,
            permissions=permissions,
        ), None

    organizations = [
        organization
        for organization in authorized_module_organizations(
            user=request.user,
            permissions=permissions,
        )
        if all(
            authorize(
                user=request.user,
                organization_id=organization.pk,
                permission=permission,
            ).allowed
            for permission in permissions
        )
    ]

    if not organizations:
        raise PermissionDenied(
            "No authorized organization is available."
        )

    if len(organizations) == 1:

        return None, private_response(
            HttpResponseRedirect(
                selection_url(
                    request,
                    organizations[0].pk,
                )
            )
        )

    links = format_html_join(
        "",
        '<li><a href="{}">{}</a></li>',
        (
            (
                selection_url(request, organization.pk),
                organization.name,
            )
            for organization in organizations
        ),
    )

    content = format_html(
        '<!doctype html><html lang="en">'
        '<head><meta charset="utf-8">'
        '<title>{}</title></head>'
        '<body><main><h1>{}</h1>'
        '<p>Select an authorized organization.</p>'
        '<ul>{}</ul></main></body></html>',
        module_title,
        module_title,
        links,
    )

    return None, private_response(
        HttpResponse(content)
    )


def module_write_scope(*, request, permissions):
    """Require explicit scope; never infer write ownership."""

    if request.method != "POST":
        raise PermissionDenied(
            "Explicit POST operation required."
        )

    identifier = requested_module_organization(
        request
    )

    if identifier is None:
        raise PermissionDenied(
            "Explicit organization required."
        )

    return require_module_access(
        user=request.user,
        organization_id=identifier,
        permissions=permissions,
    )
