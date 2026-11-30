from datetime import timedelta

from django.core.exceptions import ValidationError
from django.db.models import Q, Sum

from webroaster import models as erp

from .models import Entry, PayrollPayment, PayrollPaymentLine, ReceiptAllocation


def sources(entry):
    amount = abs(entry.amount)
    if entry.account.currency != "UGX":
        return {}
    if entry.amount > 0:
        return {"client_payment": (
            erp.Payment.objects.filter(amount=amount, payment_method="bank_transfer"),
            "payment_date", "transaction_ref",
        )}
    return {
        "advance": (erp.Advance.objects.filter(
            amount_requested=amount, status__in=["disbursed", "recovered"],
            disbursement_date__isnull=False,
        ), "disbursement_date", "payment_reference"),
        "supplier": (erp.SupplierPayment.objects.filter(
            amount=amount, payment_status="paid", payment_method="bank_transfer",
        ), "payment_date", "transaction_ref"),
        "expense": (erp.Expense.objects.filter(
            amount=amount, status="approved", payment_method="bank_transfer",
        ), "expense_date", "receipt_reference"),
        "payroll_batch": (PayrollPayment.objects.filter(
            account=entry.account, amount=amount, mode="batch",
        ), "date", "reference"),
        "payroll_line": (PayrollPaymentLine.objects.filter(
            payment__account=entry.account, amount=amount, payment__mode="lines",
        ).select_related("payment", "salary__employee"), "payment__date", "payment__reference"),
    }


def candidate_row(entry, kind, obj, date_field, ref_field):
    parent = obj.payment if kind == "payroll_line" else obj
    day = getattr(parent, date_field.split("__")[-1])
    reference = getattr(parent, ref_field.split("__")[-1]) or ""
    target = f"{kind}:{obj.pk}"
    label = str(obj)
    if kind == "payroll_batch":
        label = f"Payroll run {obj.run_id}"
    elif kind == "payroll_line":
        label = f"Payroll run {parent.run_id} · {obj.salary.employee}"
    return {
        "target": target, "kind": kind, "label": label, "date": day, "reference": reference,
        "score": (reference.casefold() == entry.reference.casefold(), -abs((day - entry.date).days)),
    }


def find_matches(entry, record_id=None):
    rows = []
    for kind, (query, date_field, ref_field) in sources(entry).items():
        prefix = f"{kind}:"
        used = Entry.objects.filter(target__startswith=prefix).values_list("target", flat=True)
        if record_id:
            query = query.filter(pk=record_id)
        else:
            week = timedelta(days=7)
            query = query.filter(
                Q(**{f"{date_field}__range": (entry.date - week, entry.date + week)})
                | Q(**{f"{ref_field}__iexact": entry.reference})
            )
        exact = query.filter(**{f"{ref_field}__iexact": entry.reference}).order_by(date_field, "pk")[:50]
        nearby = query.exclude(**{f"{ref_field}__iexact": entry.reference}).order_by(date_field, "pk")[:50]
        for obj in [*exact, *nearby]:
            row = candidate_row(entry, kind, obj, date_field, ref_field)
            if row["target"] in used:
                continue
            if kind == "client_payment" and ReceiptAllocation.objects.filter(payment=obj).exists():
                continue
            rows.append(row)
    return sorted(rows, key=lambda row: row["score"], reverse=True)


def resolve_target(entry, target):
    kind, separator, raw_id = target.partition(":")
    spec = sources(entry).get(kind)
    if not spec or not separator or not raw_id.isascii() or not raw_id.isdecimal() or len(raw_id) > 18:
        raise ValidationError("Choose a valid ERP record.")
    query, date_field, ref_field = spec
    obj = query.filter(pk=int(raw_id)).first()
    if obj is None or (kind == "client_payment" and ReceiptAllocation.objects.filter(payment=obj).exists()):
        raise ValidationError("The ERP record is unavailable or no longer matches the amount and direction.")
    return candidate_row(entry, kind, obj, date_field, ref_field)


def allocate_receipt(entry, invoice_ids, amounts, actor):
    if entry.amount <= 0 or entry.account.currency != "UGX":
        raise ValidationError("Only UGX deposits can be allocated to invoices.")
    if erp.Payment.objects.filter(transaction_ref__iexact=entry.reference).exists():
        raise ValidationError("An ERP payment with this bank reference already exists. Review it before creating a receipt.")
    invoices = {
        invoice.invoice_number: invoice
        for invoice in erp.Invoice.objects.select_for_update().filter(invoice_number__in=invoice_ids).order_by("pk")
    }
    if set(invoices) != set(invoice_ids) or len({invoice.client_id for invoice in invoices.values()}) != 1:
        raise ValidationError("Enter existing invoice numbers for a single client.")
    if sum(amounts) != entry.amount:
        raise ValidationError("The invoice allocations must equal the bank deposit.")
    for number, amount in zip(invoice_ids, amounts):
        invoice = invoices[number]
        applied = invoice.payments.aggregate(total=Sum("amount", default=0))["total"]
        if invoice.status not in {"sent", "overdue"} or amount > invoice.total_amount - applied:
            raise ValidationError(f"Check the outstanding balance on invoice {number}.")
        payment = erp.Payment(
            invoice=invoice, payment_date=entry.date, amount=amount, payment_method="bank_transfer",
            transaction_ref=entry.reference, remarks=f"Bank reconciliation entry {entry.pk}, {actor.get_username()}",
        )
        payment.full_clean()
        payment.save()
        ReceiptAllocation.objects.create(entry=entry, payment=payment)
