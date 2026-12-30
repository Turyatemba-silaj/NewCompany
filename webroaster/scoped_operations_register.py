
"""Organization-scoped operational registers.

Read-only access. No legacy operational writes are enabled.
"""

from django.apps import apps
from django.core.exceptions import PermissionDenied
from django.db.models import F, Q
from django.http import HttpResponse
from django.utils.html import format_html, format_html_join
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from enterprise.module_authorization import (
    module_read_scope,
    require_module_access,
    private_response,
    positive_organization_id,
)


CONTRACTS = {
    "sites": (
        "webroaster.view_site",
        "webroaster.view_client",
    ),
    "deployments": (
        "webroaster.view_deployment",
        "webroaster.view_site",
        "webroaster.view_client",
    ),
    "guards": (
        "webroaster.view_employee",
    ),
    "supervisors": (
        "webroaster.view_employee",
    ),
}


def resource_permissions(resource):

    if resource not in CONTRACTS:
        raise PermissionDenied("Unsupported operations resource.")

    return CONTRACTS[resource]


def site_queryset(organization_id):

    Site = apps.get_model("webroaster", "Site")

    # Deliberately require an authoritative direct client.
    # Contract-only sites remain excluded until reconciled.
    queryset = Site._base_manager.using("default").filter(
        client__organization_id=organization_id,
        client__organization__is_active=True,
    )

    fields = {
        field.name for field in Site._meta.get_fields()
    }

    if "contract" in fields:

        queryset = queryset.filter(
            Q(contract__isnull=True)
            | Q(contract__client_id=F("client_id"))
        )

    if "organization" in fields:

        queryset = queryset.filter(
            organization_id=organization_id
        )

    return queryset


def scoped_rows(*, user, organization_id, resource):

    organization_id = require_module_access(
        user=user,
        organization_id=organization_id,
        permissions=resource_permissions(resource),
    )

    if resource == "sites":

        queryset = site_queryset(organization_id)

        return queryset.order_by("pk").values(
            "pk",
            "site_name",
        )

    if resource == "deployments":

        Deployment = apps.get_model(
            "webroaster", "Deployment"
        )

        queryset = (
            Deployment._base_manager.using("default")
            .filter(
                client__organization_id=organization_id,
                client__organization__is_active=True,
                site_id__in=site_queryset(
                    organization_id
                ).values("pk"),
                client_id=F("site__client_id"),
            )
        )

        fields = {
            field.name
            for field in Deployment._meta.get_fields()
        }

        if "organization" in fields:

            queryset = queryset.filter(
                organization_id=organization_id
            )

        return queryset.order_by("pk").values(
            "pk",
            "site_id",
            "start_date",
            "end_date",
            "status",
        )

    Employee = apps.get_model("webroaster", "Employee")

    role = (
        "guard"
        if resource == "guards"
        else "supervisor"
    )

    return (
        Employee._base_manager.using("default")
        .filter(
            organization_id=organization_id,
            organization__is_active=True,
            role=role,
        )
        .order_by("pk")
        .values(
            "pk",
            "employee_number",
            "first_name",
            "last_name",
            "status",
        )
    )


@never_cache
@require_safe
def operations_register(request, resource):

    permissions = resource_permissions(resource)

    organization_id, response = module_read_scope(
        request=request,
        permissions=permissions,
        module_title="Operations - " + resource.title(),
    )

    if response is not None:
        return response

    queryset = scoped_rows(
        user=request.user,
        organization_id=organization_id,
        resource=resource,
    )

    pages = request.GET.getlist("page")

    if len(pages) > 1:
        raise PermissionDenied("Ambiguous page selection.")

    page = positive_organization_id(
        pages[0] if pages else 1
    )

    if page > 100000:
        raise PermissionDenied("Invalid page.")

    offset = (page - 1) * 100

    rows = list(queryset[offset:offset + 101])

    has_next = len(rows) > 100
    rows = rows[:100]

    columns = {
        "sites": ("pk", "site_name"),
        "deployments": (
            "pk", "site_id", "start_date",
            "end_date", "status",
        ),
        "guards": (
            "pk", "employee_number", "first_name",
            "last_name", "status",
        ),
        "supervisors": (
            "pk", "employee_number", "first_name",
            "last_name", "status",
        ),
    }[resource]

    headings = format_html_join(
        "",
        "<th>{}</th>",
        (
            (column.replace("_", " ").title(),)
            for column in columns
        ),
    )

    table_rows = format_html_join(
        "",
        "<tr>{}</tr>",
        (
            (
                format_html_join(
                    "",
                    "<td>{}</td>",
                    (
                        (
                            row[column]
                            if row[column] is not None
                            else "-",
                        )
                        for column in columns
                    ),
                ),
            )
            for row in rows
        ),
    )

    navigation = format_html_join(
        " | ",
        '<a href="?organization_id={}&amp;page={}">{}</a>',
        (
            (organization_id, number, label)
            for number, label in (
                [(page - 1, "Previous")] if page > 1 else []
            ) + (
                [(page + 1, "Next")] if has_next else []
            )
        ),
    )

    body = format_html(
        '<!doctype html><html lang="en">'
        '<head><meta charset="utf-8">'
        '<meta name="viewport" '
        'content="width=device-width,initial-scale=1">'
        '<title>SECURE360 Operations</title></head>'
        '<body><main>'
        '<h1>SECURE360 Operations - {}</h1>'
        '<p>Organization: {} | Read-only register</p>'
        '<p>Page: {} | Records displayed: {}</p>'
        '<table border="1" cellpadding="8">'
        '<thead><tr>{}</tr></thead>'
        '<tbody>{}</tbody></table>'
        '<p>{}</p>'
        '<p><a href="/dashboard/">Dashboard</a></p>'
        '</main></body></html>',
        resource.title(),
        organization_id,
        page,
        len(rows),
        headings,
        table_rows,
        navigation,
    )

    return private_response(HttpResponse(body))
