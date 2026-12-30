
"""Organization-scoped banking statement imports."""

import csv

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.shortcuts import render, redirect
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_http_methods

from enterprise.tenant_application import (
    authorized_organizations,
    positive_identifier,
)

from enterprise.tenant_writes import (
    _lock_authorization,
)

from .models import Account, Statement, Entry

from .imports import (
    StatementForm,
    check_preview,
    parse_statement,
    sign_preview,
)

from .views import (
    audit,
    allowed,
    RECONCILE,
)

from .tenant_security import (
    require_active_staff,
    account_queryset,
    account_object,
    require_account_permission,
)


MAX_UPLOAD_BYTES = 10 * 1024 * 1024


def require_import_role(user):

    require_active_staff(user)

    if not allowed(
        user,
        *RECONCILE,
        "Cashier",
    ):

        raise PermissionDenied(
            "Financial import role required."
        )


def import_accounts(user):

    require_import_role(user)

    organizations = authorized_organizations(
        user=user,
        model=Account,
        action="change",
    )

    if not organizations.exists():

        raise PermissionDenied(
            "Banking modification scope required."
        )

    return account_queryset(
        user=user,
    ).filter(
        organization_id__in=organizations.values("pk"),
        currency="UGX",
    )


def lock_import_account(user, account):

    if not account.organization_id:

        raise PermissionDenied(
            "Account ownership required."
        )

    actor, organization = _lock_authorization(
        user=user,
        model=Account,
        action="change",
        organization_id=account.organization_id,
    )

    require_import_role(actor)

    locked = (
        Account.objects
        .select_for_update()
        .filter(
            pk=account.pk,
            organization_id=organization.pk,
            currency="UGX",
        )
        .first()
    )

    if locked is None:

        raise PermissionDenied(
            "Bank account unavailable."
        )

    require_account_permission(
        user=actor,
        account=locked,
        action="view",
    )

    require_account_permission(
        user=actor,
        account=locked,
        action="change",
    )

    return actor, locked


@never_cache
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
@csrf_protect
def upload(request):

    accounts = import_accounts(request.user)

    form = StatementForm(
        request.POST
        if request.method == "POST"
        else None,

        request.FILES
        if request.method == "POST"
        else None,
    )

    form.fields["account"].queryset = accounts

    context = {
        "form": form,
    }

    if request.method != "POST":

        return render(
            request,
            "banking/upload.html",
            context,
        )

    permitted = set(form.fields) | {
        "csrfmiddlewaretoken",
        "action",
        "token",
    }

    if (
        set(request.POST) - permitted
        or set(request.FILES) - {"file"}
        or any(
            len(values) != 1
            for _, values in request.POST.lists()
        )
        or any(
            len(values) != 1
            for _, values in request.FILES.lists()
        )
    ):

        raise PermissionDenied(
            "Unexpected or duplicated fields."
        )

    selected = positive_identifier(
        request.POST.get("account")
    )

    if not accounts.filter(
        pk=selected
    ).exists():

        raise PermissionDenied(
            "Statement account access denied."
        )

    action = request.POST.get(
        "action",
        "preview",
    )

    if action not in (
        "preview",
        "confirm",
    ):

        raise PermissionDenied(
            "Unsupported import operation."
        )

    uploaded = request.FILES.get("file")

    if (
        uploaded is not None
        and uploaded.size > MAX_UPLOAD_BYTES
    ):

        form.is_valid()

        form.add_error(
            "file",
            "Maximum statement file size is 10 MB.",
        )

        return render(
            request,
            "banking/upload.html",
            context,
        )

    if not form.is_valid():

        return render(
            request,
            "banking/upload.html",
            context,
        )

    try:

        with transaction.atomic():

            account = account_object(
                user=request.user,
                pk=selected,
                action="change",
            )

            require_account_permission(
                user=request.user,
                account=account,
                action="view",
            )

            actor = request.user

            if action == "confirm":

                actor, account = lock_import_account(
                    request.user,
                    account,
                )

            form.cleaned_data["account"] = account

            digest, rows, errors = parse_statement(
                form
            )

            context.update(
                rows=rows[:100],
                row_count=len(rows),
                errors=errors,
            )

            if not errors and action == "confirm":

                if not check_preview(
                    request.POST.get("token", ""),
                    form,
                    digest,
                    actor,
                ):

                    raise ValueError(
                        "Preview confirmation failed."
                    )

                # Recheck authority before financial writes.

                require_import_role(actor)

                require_account_permission(
                    user=actor,
                    account=account,
                    action="view",
                )

                require_account_permission(
                    user=actor,
                    account=account,
                    action="change",
                )

                values = form.cleaned_data

                statement = Statement.objects.create(
                    account=account,
                    period_start=values["period_start"],
                    period_end=values["period_end"],
                    opening_balance=values["opening_balance"],
                    closing_balance=values["closing_balance"],
                    digest=digest,
                    filename=values["file"].name,
                    uploaded_by=actor,
                )

                Entry.objects.bulk_create(
                    [
                        Entry(
                            account=account,
                            statement=statement,
                            **row,
                        )
                        for row in rows
                    ],
                    batch_size=500,
                )

                audit(
                    statement,
                    actor,
                    "import",
                    f"{len(rows)} transactions",
                )

                return redirect(
                    "banking:detail",
                    pk=statement.pk,
                )

            if not errors:

                context["token"] = sign_preview(
                    form,
                    digest,
                    actor,
                )

    except (
        UnicodeError,
        ValueError,
        csv.Error,
    ):

        form.add_error(
            "file",
            "Invalid statement or preview. "
            "Check the file and preview again.",
        )

    except IntegrityError:

        form.add_error(
            "file",
            "Statement import rejected. "
            "Check for duplicate transactions.",
        )

    return render(
        request,
        "banking/upload.html",
        context,
    )
