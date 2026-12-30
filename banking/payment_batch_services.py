
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.exceptions import (
    PermissionDenied,
    ValidationError,
)
from django.db import transaction

from enterprise.authorization import authorize

from enterprise.models import (
    EnterpriseRole,
    UserScopeGrant,
    Organization,
)

from banking.models import (
    Account,
    PayrollWorkflow,
    PayrollPayment,
    PayrollPaymentBatch,
    PayrollPaymentBatchLine,
    PayrollBatchEvent,
)

from webroaster.models import PayrollRun


def require(condition, message):
    if not condition:
        raise ValidationError(message)


def require_permission(actor, permission, organization_id):

    decision = authorize(
        user=actor,
        permission=permission,
        organization_id=organization_id,
    )

    if not decision.allowed:
        raise PermissionDenied(
            "Scoped payment permission denied."
        )


def lock_actor(user, organization_id, role):

    if not user.is_authenticated:
        raise PermissionDenied("Authentication required.")

    actor = get_user_model().objects.select_for_update().get(
        pk=user.pk
    )

    if (
        not actor.is_active
        or not actor.is_staff
        or not actor.groups.filter(name=role).exists()
    ):
        raise PermissionDenied(
            "Required financial role missing."
        )

    grants = UserScopeGrant.objects.filter(
        user_id=actor.pk
    )

    group_ids = list(
        grants.values_list("role_id", flat=True)
    )

    list(
        EnterpriseRole.objects.select_for_update()
        .filter(group_id__in=group_ids)
        .order_by("pk")
    )

    list(
        grants.select_for_update().order_by("pk")
    )

    Organization.objects.select_for_update().get(
        pk=organization_id
    )

    return actor


def batch_event(batch, actor, action, note=""):

    return PayrollBatchEvent.objects.create(
        batch=batch,
        actor=actor,
        actor_name=actor.get_username(),
        action=action,
        note=note,
    )


def payment_destination(employee):

    method = str(
        employee.payout_method or ""
    ).strip().lower()

    if method in ("bank", "bank_transfer"):

        provider = str(
            employee.bank_name or ""
        ).strip()

        name = str(
            employee.bank_account_name or ""
        ).strip()

        number = str(
            employee.bank_account_number or ""
        ).strip()

        require(
            provider and name and number,
            "Incomplete employee bank details."
        )

        require(
            number.isdigit(),
            "Invalid bank account number."
        )

        return (
            "bank_transfer",
            provider,
            name,
            number,
        )

    # Mobile money is deliberately fail-closed
    # until its exact provider and verification
    # fields have been integrated.

    raise ValidationError(
        "Unsupported or unverified payment method."
    )


@transaction.atomic
def generate_payment_batch(
    *,
    user,
    organization_id,
    workflow_id,
    account_id,
):

    actor = lock_actor(
        user,
        organization_id,
        "Finance Officer",
    )

    permissions = (
        "webroaster.view_payrollrun",
        "banking.view_account",
        "banking.add_payrollpaymentbatch",
        "banking.add_payrollpaymentbatchline",
    )

    for permission in permissions:

        require_permission(
            actor,
            permission,
            organization_id,
        )

    account = Account.objects.select_for_update().filter(
        pk=account_id,
        organization_id=organization_id,
        currency="UGX",
    ).first()

    if account is None:
        raise PermissionDenied(
            "Invalid organization funding account."
        )

    workflow = (
        PayrollWorkflow.objects.select_for_update()
        .filter(
            pk=workflow_id,
            run__organization_id=organization_id,
        )
        .first()
    )

    if workflow is None:
        raise PermissionDenied(
            "Invalid organization payroll."
        )

    run = PayrollRun.objects.select_for_update().get(
        pk=workflow.run_id
    )

    require(
        run.organization_id == organization_id
        and run.period.organization_id == organization_id,
        "Payroll ownership mismatch."
    )

    require(
        workflow.stage == "approved"
        and run.status == "approved",
        "Only approved payroll can generate a payment batch."
    )

    require(
        not PayrollPayment.objects.filter(
            run=run
        ).exists(),
        "Payroll payment already recorded."
    )

    require(
        not PayrollPaymentBatch.objects.filter(
            workflow=workflow
        ).exists(),
        "Payroll payment batch already exists."
    )

    snapshots = list(
        workflow.lines.select_for_update()
        .select_related("salary__employee")
        .order_by("pk")
    )

    require(
        bool(snapshots),
        "Approved payroll contains no payment lines."
    )

    require(
        {
            item.salary_id
            for item in snapshots
        }
        == set(
            run.salaries.values_list("pk", flat=True)
        ),
        "Approved payroll membership mismatch."
    )

    total = sum(
        (item.net for item in snapshots),
        Decimal("0.00"),
    )

    require(
        total == run.total_net
        and total > 0,
        "Approved payroll net total mismatch."
    )

    instructions = []

    for snapshot in snapshots:

        employee = snapshot.salary.employee

        require(
            employee.organization_id == organization_id,
            "Cross-organization payment instruction."
        )

        require(
            snapshot.net > 0
            and snapshot.net
                == snapshot.gross - snapshot.deductions,
            "Invalid approved payroll snapshot."
        )

        method, provider, name, number = (
            payment_destination(employee)
        )

        instructions.append({
            "snapshot": snapshot,
            "employee": employee,
            "employee_number": employee.employee_number,
            "employee_name": (
                employee.first_name + " " +
                employee.last_name
            ).strip(),
            "amount": snapshot.net,
            "payment_method": method,
            "destination_provider": provider,
            "destination_name": name,
            "destination_number": number,
        })

    reference = (
        f"S360-PB-{organization_id}-{run.pk}"
    )

    batch = PayrollPaymentBatch.objects.create(
        workflow=workflow,
        organization_id=organization_id,
        account=account,
        reference=reference,
        currency="UGX",
        total_amount=total,
        employee_count=len(instructions),
        generated_by=actor,
        status="generated",
    )

    for instruction in instructions:

        line_reference = (
            f"{reference}-"
            f"{instruction['snapshot'].pk}"
        )

        PayrollPaymentBatchLine.objects.create(
            batch=batch,
            reference=line_reference,
            **instruction,
        )

    for permission in permissions:

        require_permission(
            actor,
            permission,
            organization_id,
        )

    batch_event(
        batch,
        actor,
        "generated",
        "Payment instructions generated from approved payroll.",
    )

    return batch
