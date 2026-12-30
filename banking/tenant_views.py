
"""Tenant-aware banking application routes."""

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import IntegrityError
from django.shortcuts import render, redirect
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_http_methods
from django.views.decorators.cache import never_cache

from enterprise.tenant_application import (
    authorized_organizations,
    business_form,
    submit_business_form,
)

from .models import Account

from .tenant_security import (
    require_active_staff,
    account_queryset,
    account_object,
    statement_queryset,
    statement_object,
    entry_queryset,
    entry_object,
)


def require_scope(user, action):

    require_active_staff(user)

    organizations = authorized_organizations(
        user=user,
        model=Account,
        action=action,
    )

    if not organizations.exists():

        raise PermissionDenied(
            "Banking scope authorization required."
        )

    return organizations


@never_cache
@login_required
@require_http_methods(["GET", "HEAD"])
def index(request):

    require_scope(request.user, "view")

    accounts = account_queryset(
        user=request.user,
    ).order_by("name", "pk")

    statements = statement_queryset(
        user=request.user,
    ).order_by("-created", "-pk")

    entries = entry_queryset(
        user=request.user,
    ).order_by("-date", "-pk")

    account_id = request.GET.get("account")

    if account_id is not None:

        selected = account_object(
            user=request.user,
            pk=account_id,
        )

        statements = statements.filter(
            account_id=selected.pk
        )

        entries = entries.filter(
            account_id=selected.pk
        )

    return render(
        request,
        "banking/tenant_workspace.html",
        {
            "mode": "dashboard",
            "title": "Banking and Reconciliation",
            "accounts": accounts,
            "statements": statements[:50],
            "page": Paginator(
                entries, 50
            ).get_page(
                request.GET.get("page")
            ),
            "selected_account": account_id or "",
            "can_create": authorized_organizations(
                user=request.user,
                model=Account,
                action="add",
            ).exists(),
        },
    )


@never_cache
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
@csrf_protect
def account(request, pk=None):

    action = "add" if pk is None else "change"

    require_scope(request.user, action)

    instance = None

    if pk is not None:

        instance = account_object(
            user=request.user,
            pk=pk,
            action="view",
        )

        account_object(
            user=request.user,
            pk=pk,
            action="change",
        )

    form = business_form(
        user=request.user,
        model=Account,
        action=action,
        instance=instance,
        data=(
            request.POST
            if request.method == "POST"
            else None
        ),
    )

    if request.method == "POST":

        allowed_fields = set(form.fields)

        allowed_fields.add(
            "csrfmiddlewaretoken"
        )

        if (
            set(request.POST) - allowed_fields
            or request.FILES
            or any(
                len(values) != 1
                for _, values in request.POST.lists()
            )
        ):

            raise PermissionDenied(
                "Unexpected or duplicated account fields."
            )

        if form.is_valid():

            try:

                submit_business_form(
                    user=request.user,
                    model=Account,
                    action=action,
                    form=form,
                    pk=pk,
                )

            except (
                ValidationError,
                IntegrityError,
            ):

                form.add_error(
                    None,
                    "Account could not be saved. "
                    "Check the supplied details."
                )

            else:

                return redirect(
                    "banking:index"
                )

    return render(
        request,
        "banking/tenant_workspace.html",
        {
            "mode": "form",
            "title": (
                "Register bank account"
                if pk is None
                else "Edit bank account"
            ),
            "form": form,
        },
    )


@never_cache
@login_required
@require_http_methods(["GET", "HEAD"])
def account_detail(request, pk):

    require_scope(request.user, "view")

    selected = account_object(
        user=request.user,
        pk=pk,
    )

    can_edit = authorized_organizations(
        user=request.user,
        model=Account,
        action="change",
    ).filter(
        pk=selected.organization_id
    ).exists()

    return render(
        request,
        "banking/tenant_workspace.html",
        {
            "mode": "account",
            "title": "Bank account details",
            "account": selected,
            "can_edit": can_edit,
        },
    )


@never_cache
@login_required
@require_http_methods(["GET", "HEAD"])
def detail(request, pk):

    require_scope(request.user, "view")

    statement = statement_object(
        user=request.user,
        pk=pk,
    )

    entries = entry_queryset(
        user=request.user,
    ).filter(
        statement_id=statement.pk,
        account_id=statement.account_id,
    ).order_by("date", "pk")

    return render(
        request,
        "banking/tenant_workspace.html",
        {
            "mode": "statement",
            "title": "Bank statement",
            "statement": statement,
            "page": Paginator(
                entries, 50
            ).get_page(
                request.GET.get("page")
            ),
        },
    )


@never_cache
@login_required
@require_http_methods(["GET", "HEAD"])
def match(request, pk):

    require_scope(request.user, "view")

    entry = entry_object(
        user=request.user,
        pk=pk,
    )

    # No unverified ERP matching candidates,
    # payment allocations or transfer targets.
    return render(
        request,
        "banking/tenant_workspace.html",
        {
            "mode": "entry",
            "title": "Bank transaction",
            "entry": entry,
        },
    )


@never_cache
@login_required
@csrf_protect
def restricted_workflow(request, *args, **kwargs):

    require_active_staff(request.user)

    raise PermissionDenied(
        "This financial workflow is awaiting "
        "tenant ownership and approval integration."
    )
