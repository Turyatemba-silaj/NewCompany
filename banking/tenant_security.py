"""Organization-scoped banking authorization services."""

from django.core.exceptions import PermissionDenied
from django.db.models import F, Subquery

from enterprise.tenant_application import (
    application_queryset,
    application_object,
    authorized_organizations,
    positive_identifier,
)

from enterprise.tenant_queries import (
    require_business_permission,
)

from enterprise.tenant_writes import (
    create_business_record,
    update_business_record,
)

from .models import (
    Account,
    Statement,
    Entry,
    PayrollPayment,
)


def require_active_staff(user):

    if not (
        getattr(user, "is_authenticated", False)
        and user.is_active
        and user.is_staff
    ):
        raise PermissionDenied(
            "Active staff authentication required."
        )


def account_queryset(
    *,
    user,
    organization_id=None,
):

    require_active_staff(user)

    return application_queryset(
        user=user,
        model=Account,
        organization_id=organization_id,
    )


def account_object(
    *,
    user,
    pk,
    action="view",
):

    require_active_staff(user)

    return application_object(
        user=user,
        model=Account,
        pk=pk,
        action=action,
    )


def require_account_permission(
    *,
    user,
    account,
    action,
):

    require_active_staff(user)

    if not account.organization_id:
        raise PermissionDenied(
            "Bank account ownership is required."
        )

    return require_business_permission(
        user=user,
        model=Account,
        action=action,
        organization_id=account.organization_id,
    )


def create_account(
    *,
    user,
    organization_id,
    values,
):

    require_active_staff(user)

    organization_id = positive_identifier(
        organization_id
    )

    return create_business_record(
        user=user,
        model=Account,
        organization_id=organization_id,
        values=values,
    )


def update_account(
    *,
    user,
    pk,
    values,
):

    account = account_object(
        user=user,
        pk=pk,
        action="change",
    )

    return update_business_record(
        user=user,
        model=Account,
        organization_id=account.organization_id,
        pk=account.pk,
        values=values,
    )


def authorized_account_ids(
    *,
    user,
    organization_id=None,
):

    return account_queryset(
        user=user,
        organization_id=organization_id,
    ).values("pk")


def statement_queryset(
    *,
    user,
    organization_id=None,
):

    accounts = authorized_account_ids(
        user=user,
        organization_id=organization_id,
    )

    return Statement.objects.filter(
        account_id__in=Subquery(accounts),
    ).select_related(
        "account",
        "account__organization",
    )


def statement_object(
    *,
    user,
    pk,
):

    pk = positive_identifier(pk)

    statement = statement_queryset(
        user=user,
    ).filter(pk=pk).first()

    if statement is None:
        raise PermissionDenied(
            "Statement access denied."
        )

    return statement


def entry_queryset(
    *,
    user,
    organization_id=None,
):

    accounts = authorized_account_ids(
        user=user,
        organization_id=organization_id,
    )

    return Entry.objects.filter(
        account_id__in=Subquery(accounts),
        statement__account_id=F("account_id"),
    ).select_related(
        "account",
        "statement",
        "account__organization",
    )


def entry_object(
    *,
    user,
    pk,
):

    pk = positive_identifier(pk)

    entry = entry_queryset(
        user=user,
    ).filter(pk=pk).first()

    if entry is None:
        raise PermissionDenied(
            "Bank transaction access denied."
        )

    return entry


def payroll_account_choices(
    *,
    user,
    organization_id,
):

    return account_queryset(
        user=user,
        organization_id=organization_id,
    ).filter(currency="UGX")


def account_linked_payment_queryset(
    *,
    user,
    organization_id=None,
):

    """Account boundary only.

    Payroll ownership must be independently verified
    before exposing employee or salary information.
    """

    accounts = authorized_account_ids(
        user=user,
        organization_id=organization_id,
    )

    return PayrollPayment.objects.filter(
        account_id__in=Subquery(accounts),
    )


def require_same_organization(*accounts):

    if not accounts:
        raise PermissionDenied(
            "Bank accounts are required."
        )

    owners = {
        account.organization_id
        for account in accounts
    }

    if None in owners or len(owners) != 1:
        raise PermissionDenied(
            "Cross-organization account operation denied."
        )

    return next(iter(owners))


def reject_account_deletion():

    raise PermissionDenied(
        "Physical bank account deletion is prohibited."
    )


def reject_unverified_financial_workflow():

    raise PermissionDenied(
        "Financial workflow ownership is not verified."
    )
