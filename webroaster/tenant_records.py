
"""Tenant-protected generic record handlers."""

import csv

from django import forms
from django.core.exceptions import (
    PermissionDenied,
    ValidationError,
)
from django.http import (
    HttpResponse,
    HttpResponseNotAllowed,
)
from django.shortcuts import render, redirect
from django.views.decorators.csrf import csrf_protect

from enterprise.tenant_application import (
    application_queryset,
    application_object,
    authorized_organizations,
    business_form,
    submit_business_form,
    reject_physical_deletion,
)
from enterprise.tenant_queries import (
    SUPPORTED_MODELS,
)
from enterprise.tenant_writes import (
    WRITABLE_FIELDS,
)


def safe_fields(model):

    allowed = WRITABLE_FIELDS[
        model._meta.label_lower
    ]

    return [
        field.name
        for field in model._meta.fields
        if field.name in allowed
    ]


def safe_csv_value(value):

    value = "" if value is None else str(value)

    if value.lstrip().startswith(
        ("=", "+", "-", "@", "\t", "\r", "\n")
    ):
        return "'" + value

    return value


@csrf_protect
def dispatch(
    request,
    model_name,
    model,
    operation,
    pk=None,
):

    if model._meta.label_lower not in SUPPORTED_MODELS:
        raise PermissionDenied(
            "Unsupported protected resource."
        )

    if (
        not request.user.is_authenticated
        or not request.user.is_active
    ):
        raise PermissionDenied(
            "Authentication required."
        )

    methods = (
        ["GET", "HEAD"]
        if operation in {"list", "detail", "export"}
        else ["GET", "POST", "HEAD"]
    )

    if request.method not in methods:
        return HttpResponseNotAllowed(methods)

    fields = safe_fields(model)

    context = {
        "model_name": model_name,
        "title": str(model._meta.verbose_name_plural),
        "operation": operation,
        "fields": fields,
    }

    if operation == "delete":
        reject_physical_deletion()

    if operation == "import":
        raise PermissionDenied(
            "Bulk import requires tenant-aware "
            "import implementation."
        )

    if operation in {"list", "export"}:

        queryset = application_queryset(
            user=request.user,
            model=model,
            organization_id=request.GET.get(
                "organization_id"
            ),
        ).order_by("pk")

        if operation == "export":

            response = HttpResponse(
                content_type="text/csv"
            )

            response["Content-Disposition"] = (
                f'attachment; filename="{model_name}.csv"'
            )

            writer = csv.writer(response)

            writer.writerow(
                ["id", "organization_id"] + fields
            )

            for obj in queryset.iterator():

                writer.writerow([
                    obj.pk,
                    obj.organization_id,
                    *[
                        safe_csv_value(
                            getattr(obj, field)
                        )
                        for field in fields
                    ],
                ])

            return response

        from django.core.paginator import Paginator

        page = Paginator(
            queryset, 50
        ).get_page(
            request.GET.get("page")
        )

        context["page_obj"] = page

        context["rows"] = [
            {
                "pk": obj.pk,
                "organization_id": obj.organization_id,
                "values": [
                    getattr(obj, field)
                    for field in fields
                ],
            }
            for obj in page.object_list
        ]

        context["can_create"] = (
            authorized_organizations(
                user=request.user,
                model=model,
                action="add",
            ).exists()
        )

    elif operation == "detail":

        obj = application_object(
            user=request.user,
            model=model,
            pk=pk,
        )

        context["object"] = obj

        context["details"] = [
            (field, getattr(obj, field))
            for field in fields
        ]

    elif operation in {"create", "update"}:

        action = (
            "add"
            if operation == "create"
            else "change"
        )

        instance = None

        if action == "change":

            instance = application_object(
                user=request.user,
                model=model,
                pk=pk,
            )

        elif not authorized_organizations(
            user=request.user,
            model=model,
            action="add",
        ).exists():

            raise PermissionDenied(
                "Creation is not authorized."
            )

        form = business_form(
            user=request.user,
            model=model,
            action=action,
            data=(
                request.POST
                if request.method == "POST"
                else None
            ),
            instance=instance,
        )

        if request.method == "POST":

            allowed = set(form.fields) | {
                "csrfmiddlewaretoken"
            }

            unexpected = (
                set(request.POST.keys()) - allowed
            )

            if unexpected or request.FILES:

                raise PermissionDenied(
                    "Unexpected business form fields."
                )

            if any(
                len(request.POST.getlist(name)) != 1
                for name in request.POST
            ):

                raise PermissionDenied(
                    "Duplicate form parameters."
                )

            if form.is_valid():

                try:

                    record_pk = submit_business_form(
                        user=request.user,
                        model=model,
                        action=action,
                        form=form,
                        pk=pk,
                    )

                except ValidationError:

                    form.add_error(
                        None,
                        "Record validation failed."
                    )

                else:

                    return redirect(
                        "webroaster:list",
                        model_name=model_name,
                    )

        context["form"] = form

    else:

        raise PermissionDenied(
            "Unsupported business operation."
        )

    response = render(
        request,
        "webroaster/tenant_record.html",
        context,
    )

    response["Cache-Control"] = "no-store"

    return response
