import csv
from datetime import date
from decimal import Decimal

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import CharField, Count, Value, OuterRef, Q, Subquery, Sum
from django.db.models.functions import Cast, Concat
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from webroaster import models as erp

from .forms import ELIGIBLE_PAYROLL_STATES, PayrollForm, ReviewForm
from .imports import StatementForm, check_preview, parse_statement, sign_preview
from .matching import allocate_receipt, find_matches, resolve_target
from .models import Account, Audit, Entry, PayrollPayment, PayrollPaymentLine, PayrollWorkflow, Statement

ROLES = {"Cashier", "Finance Officer", "Finance Manager", "Head of Finance", "Administrator"}
RECONCILE = ("Finance Officer", "Head of Finance")
EDITABLE = {"imported"}
CLASSIFICATIONS = {"bank_charge": "Bank charge", "interest": "Interest", "other": "Other adjustment"}


def allowed(user, *roles):
    return user.is_authenticated and user.is_active and (
        user.is_superuser or user.groups.filter(name__in=roles).exists()
    )


def check(user, *roles):
    if not allowed(user, *roles):
        raise PermissionDenied


def audit(statement, user, action, detail=""):
    Audit.objects.create(statement=statement, actor=user, actor_name=user.get_username(), action=action, detail=detail)


def lock_accounts():
    # All banking writes use the same lock order, including cross-account transfers.
    list(Account.objects.select_for_update().order_by("pk").values_list("pk", flat=True))


def ensure_editable(entry):
    if entry.statement.state not in EDITABLE:
        raise ValidationError("Reopen the statement before editing its transactions.")


def save_match(entry, kind, target=None, note=""):
    entry.kind, entry.target, entry.note = kind, target, note
    entry.save(update_fields=["kind", "target", "note"])


@login_required
def index(request):
    check(request.user, *ROLES)
    latest = Statement.objects.filter(account_id=OuterRef("pk"), period_end__isnull=False).order_by("-period_end", "-pk")
    accounts = Account.objects.annotate(
        latest_date=Subquery(latest.values("period_end")[:1]),
        latest_balance=Subquery(latest.values("closing_balance")[:1]),
        unmatched=Count("entry", filter=Q(entry__kind="")),
    ).order_by("name")
    entries = Entry.objects.select_related("account", "statement").order_by("-date", "-pk")
    statements = Statement.objects.select_related("account").order_by("-created")
    filters = request.GET
    account_id = filters.get("account", "")
    if account_id.isascii() and account_id.isdecimal() and len(account_id) <= 10:
        entries = entries.filter(account_id=account_id)
        statements = statements.filter(account_id=account_id)
    for param, lookup in (("start", "date__gte"), ("end", "date__lte")):
        try:
            day = date.fromisoformat(filters.get(param, ""))
        except ValueError:
            continue
        entries = entries.filter(**{lookup: day})
    if filters.get("status") == "unmatched":
        entries = entries.filter(kind="")
    elif filters.get("status") == "matched":
        entries = entries.exclude(kind="")
    query = filters.copy()
    query.pop("page", None)
    return render(request, "banking/index.html", {
        "accounts": accounts, "page": Paginator(entries, 50).get_page(filters.get("page")),
        "query": query.urlencode(), "filters": filters, "statements": statements[:30],
        "can_workflow": allowed(request.user, *RECONCILE, "Finance Manager", "Cashier"),
        "can_import": allowed(request.user, *RECONCILE, "Cashier"),
        "can_manage": allowed(request.user, "Head of Finance"),
        "can_reconcile": allowed(request.user, *RECONCILE),
    })


@login_required
@require_POST
def account(request):
    check(request.user, "Head of Finance")
    name, number = (request.POST.get(key, "").strip() for key in ("name", "number"))
    if not name or not number or len(name) > 120 or len(number) > 80:
        messages.error(request, "Enter a valid account name and number.")
    else:
        _, created = Account.objects.get_or_create(number=number, defaults={"name": name})
        if not created:
            messages.error(request, "That account number already exists.")
    return redirect("banking:index")


@login_required
def upload(request):
    check(request.user, *RECONCILE, "Cashier")
    form = StatementForm(request.POST or None, request.FILES or None)
    context = {"form": form}
    if request.method == "POST" and form.is_valid():
        try:
            with transaction.atomic():
                confirming = request.POST.get("action") == "confirm"
                if confirming:
                    lock_accounts()
                digest, rows, errors = parse_statement(form)
                context.update(rows=rows[:100], row_count=len(rows), errors=errors)
                if not errors and confirming:
                    if not check_preview(request.POST.get("token", ""), form, digest, request.user):
                        raise ValueError("Preview this exact file and statement details before confirming.")
                    values = form.cleaned_data
                    statement = Statement.objects.create(
                        **{key: values[key] for key in (
                            "account", "period_start", "period_end", "opening_balance", "closing_balance"
                        )},
                        digest=digest, filename=values["file"].name, uploaded_by=request.user,
                    )
                    Entry.objects.bulk_create([
                        Entry(account=statement.account, statement=statement, **row) for row in rows
                    ], batch_size=500)
                    audit(statement, request.user, "import", f"{len(rows)} transactions")
                    return redirect("banking:detail", pk=statement.pk)
                if not errors:
                    context["token"] = sign_preview(form, digest, request.user)
        except (UnicodeError, ValueError, csv.Error) as exc:
            form.add_error("file", str(exc))
        except IntegrityError:
            form.add_error("file", "A duplicate was detected during import. Preview the file again.")
    return render(request, "banking/upload.html", context)


@login_required
def detail(request, pk):
    check(request.user, *ROLES)
    statement = get_object_or_404(Statement.objects.select_related("account"), pk=pk)
    entries = statement.entries.order_by("date", "pk")
    difference = None
    if statement.closing_balance is not None and statement.book_balance is not None:
        difference = statement.closing_balance - statement.book_balance
    return render(request, "banking/detail.html", {
        "s": statement, "page": Paginator(entries, 50).get_page(request.GET.get("page")),
        "events": statement.events.order_by("-created")[:100],
        "unmatched": entries.filter(kind="").count(), "difference": difference,
        "review_form": ReviewForm(initial={key: getattr(statement, key) for key in ReviewForm.base_fields}),
        "reconcile": allowed(request.user, *RECONCILE),
        "manage": allowed(request.user, "Head of Finance"),
        "can_verify": allowed(request.user, "Finance Manager"),
    })


@login_required
def match(request, pk):
    check(request.user, *ROLES)
    entry = get_object_or_404(Entry.objects.select_related("statement", "account"), pk=pk)
    record_id = request.GET.get("record_id", "")
    valid_id = record_id.isascii() and record_id.isdecimal() and len(record_id) <= 18
    transfers = Entry.objects.filter(
        kind="", amount=-entry.amount, account__currency=entry.account.currency, statement__state__in=EDITABLE,
    ).exclude(account=entry.account).select_related("account").order_by("-date", "-pk")[:50]
    return render(request, "banking/match.html", {
        "entry": entry, "matches": find_matches(entry, int(record_id) if valid_id else None) if not entry.kind else [],
        "editable": allowed(request.user, *RECONCILE) and entry.statement.state in EDITABLE,
        "classifications": CLASSIFICATIONS, "transfers": transfers,
        "allocations": entry.allocations.select_related("payment__invoice"),
        "manage": allowed(request.user, "Head of Finance"),
    })


def edit_entry(request, statement, op):
    entry = get_object_or_404(statement.entries.select_related("statement", "account"), pk=request.POST.get("entry"))
    ensure_editable(entry)
    note = request.POST.get("note", "").strip()
    if len(note) > 2000:
        raise ValidationError("Limit notes to 2,000 characters.")
    if op == "unmatch":
        if not entry.kind or not note or entry.allocations.exists():
            raise ValidationError("Enter an undo reason. Use Void Allocated Receipt for a receipt created here.")
        previous = entry.target or entry.kind
        if entry.kind == "transfer":
            peer = get_object_or_404(Entry.objects.select_related("statement"), target=f"transfer:{entry.pk}")
            ensure_editable(peer)
            save_match(peer, "")
            audit(peer.statement, request.user, "unmatch", f"{peer.pk}: {note}")
        save_match(entry, "")
        audit(statement, request.user, op, f"{entry.pk} ({previous}): {note}")
        return entry
    if op == "void_receipt":
        if entry.kind != "receipt" or not note or request.POST.get("confirm_void") != "yes":
            raise ValidationError("Choose an allocated receipt and enter a reason.")
        allocations = list(entry.allocations.select_related("payment"))
        payments = [item.payment for item in allocations]
        if sum(payment.amount for payment in payments) != entry.amount or any(
            payment.transaction_ref != entry.reference or payment.payment_date != entry.date
            or payment.payment_method != "bank_transfer"
            for payment in payments
        ):
            raise ValidationError("The allocated payments changed. Review the ERP records before voiding.")
        list(erp.Invoice.objects.select_for_update().filter(
            pk__in=[payment.invoice_id for payment in payments],
        ).order_by("pk").values_list("pk", flat=True))
        payment_ids = ", ".join(str(payment.pk) for payment in payments)
        entry.allocations.all().delete()
        for payment in payments:
            payment.delete()
        save_match(entry, "")
        audit(statement, request.user, op, f"{entry.pk}: payment IDs {payment_ids} · {note}")
        return entry
    if entry.kind:
        raise ValidationError("This transaction is already resolved.")
    if op == "match":
        row = resolve_target(entry, request.POST.get("target", ""))
        save_match(entry, row["kind"], row["target"], note)
    elif op == "classify":
        kind = request.POST.get("kind")
        if kind not in CLASSIFICATIONS or not note or (kind == "bank_charge" and entry.amount >= 0) or (
            kind == "interest" and entry.amount <= 0
        ):
            raise ValidationError("Choose a classification that fits the direction and enter a note.")
        save_match(entry, kind, note=note)
    elif op == "transfer":
        peer = get_object_or_404(Entry.objects.select_related("statement", "account"), pk=request.POST.get("peer"))
        ensure_editable(peer)
        if peer.kind or peer.account_id == entry.account_id or peer.amount != -entry.amount or peer.account.currency != entry.account.currency:
            raise ValidationError("Choose an unresolved opposite transaction on another account in the same currency.")
        save_match(entry, "transfer", f"transfer:{peer.pk}", note)
        save_match(peer, "transfer", f"transfer:{entry.pk}", note)
        audit(peer.statement, request.user, op, f"{peer.pk} linked to {entry.pk}")
    elif op == "receipt":
        invoice_ids = [value.strip() for value in request.POST.get("invoices", "").split(",")]
        amount_field = forms.DecimalField(min_value=Decimal("0.01"), max_digits=12, decimal_places=2)
        amounts = [amount_field.clean(value.strip()) for value in request.POST.get("amounts", "").split(",")]
        if not all(invoice_ids) or len(invoice_ids) != len(set(invoice_ids)) or len(invoice_ids) != len(amounts) or len(invoice_ids) > 20:
            raise ValidationError("Enter up to 20 distinct invoice numbers and one amount for each.")
        allocate_receipt(entry, invoice_ids, amounts, request.user)
        save_match(entry, "receipt", note=", ".join(invoice_ids))
    audit(statement, request.user, op, f"{entry.pk}: {entry.target or entry.kind} {entry.note}")
    return entry


def review_statement(request, statement):
    form = ReviewForm(request.POST)
    if not form.is_valid():
        raise ValidationError("Enter valid statement dates and balances.")
    values = form.cleaned_data
    start, end = values["period_start"], values["period_end"]
    entries = statement.entries
    if start > end or entries.exclude(date__range=(start, end)).exists():
        raise ValidationError("The statement date range must contain all of its entries.")
    if statement.period_start and any(values[key] != getattr(statement, key) for key in (
        "period_start", "period_end", "opening_balance", "closing_balance"
    )):
        raise ValidationError("The imported statement dates and balances are fixed.")
    if Statement.objects.filter(account=statement.account, period_start__lte=end, period_end__gte=start).exclude(pk=statement.pk).exists():
        raise ValidationError("This statement overlaps another statement on the same account.")
    if values["opening_balance"] + entries.aggregate(total=Sum("amount", default=0))["total"] != values["closing_balance"]:
        raise ValidationError("Opening balance plus transactions must equal the statement closing balance.")
    for key, value in values.items():
        setattr(statement, key, value)
    statement.save(update_fields=list(values))


def verify_resolutions(statement):
    for entry in statement.entries.select_related("account"):
        if not entry.kind:
            raise ValidationError("Resolve every unmatched transaction before closing.")
        if entry.kind == "transfer":
            if not Entry.objects.filter(
                pk=entry.target.split(":")[-1] if entry.target else None,
                target=f"transfer:{entry.pk}", kind="transfer", amount=-entry.amount,
            ).exists():
                raise ValidationError(f"Transfer on transaction {entry.pk} needs review.")
        elif entry.kind == "receipt":
            allocations = list(entry.allocations.select_related("payment"))
            if sum(item.payment.amount for item in allocations) != entry.amount or any(
                item.payment.transaction_ref != entry.reference or item.payment.payment_method != "bank_transfer"
                for item in allocations
            ):
                raise ValidationError(f"Invoice allocations on transaction {entry.pk} changed.")
        elif entry.target:
            if resolve_target(entry, entry.target)["kind"] != entry.kind:
                raise ValidationError(f"Match type on transaction {entry.pk} needs review.")
        elif entry.kind not in CLASSIFICATIONS:
            raise ValidationError(f"Update the legacy classification on transaction {entry.pk} before closing.")


@login_required
@require_POST
def action(request, pk):
    op = request.POST.get("action")
    if op in {"close", "approve", "reopen", "void_receipt"}:
        check(request.user, "Head of Finance")
    elif op == "verify":
        check(request.user, "Finance Manager")
    else:
        check(request.user, *RECONCILE)
    try:
        with transaction.atomic():
            lock_accounts()
            statement = get_object_or_404(Statement, pk=pk)
            if op in {"match", "classify", "transfer", "receipt", "void_receipt", "unmatch"}:
                entry = edit_entry(request, statement, op)
                return redirect("banking:match", pk=entry.pk)
            if op == "review" and statement.state in EDITABLE:
                review_statement(request, statement)
                statement.state = "reviewed"
            elif op == "verify" and statement.state == "reviewed":
                statement.state = "verified"
            elif op in {"close", "approve"} and statement.state in {"reviewed", "verified"}:
                if statement.opening_balance is None or statement.closing_balance is None or statement.book_balance != statement.closing_balance:
                    raise ValidationError("Record the balances and resolve the difference before closing.")
                verify_resolutions(statement)
                statement.state = "closed"
            elif op == "reopen" and statement.state in {"reviewed", "verified", "closed"}:
                reason = request.POST.get("note", "").strip()
                if not reason or len(reason) > 2000:
                    raise ValidationError("Enter a reopen reason of up to 2,000 characters.")
                statement.state = "imported"
            else:
                raise ValidationError("This action is unavailable at the current stage.")
            statement.save(update_fields=["state"])
            audit(statement, request.user, op, request.POST.get("note", "")[:2000])
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
    except IntegrityError:
        messages.error(request, "This record is already matched or was changed by another user.")
    return redirect("banking:detail", pk=pk)


@login_required
def payroll(request):
    if not allowed(request.user, *RECONCILE):
        check(request.user, "Finance Manager", "Cashier")
        return redirect("banking:workflow")
    form = PayrollForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            with transaction.atomic():
                lock_accounts()
                values = form.cleaned_data
                run = erp.PayrollRun.objects.select_for_update().get(pk=values["run"].pk, status__in=ELIGIBLE_PAYROLL_STATES)
                if PayrollWorkflow.objects.filter(run=run).exists():
                    raise ValidationError("Record this payment through Payroll Run Workflow.")
                if run.total_net <= 0:
                    raise ValidationError("The payroll run must have a positive approved net total.")
                if PayrollPayment.objects.filter(run=run).exists():
                    raise ValidationError("This payroll run is already registered.")
                payment = PayrollPayment.objects.create(
                    run=run, account=values["account"], date=values["date"], reference=values["reference"],
                    amount=run.total_net, mode=values["mode"],
                )
                if payment.mode == "lines":
                    lines = [
                        PayrollPaymentLine(payment=payment, salary=salary, amount=salary.total_salary)
                        for salary in run.salaries.all()
                    ]
                    if not lines or any(line.amount < 0 for line in lines) or sum(line.amount for line in lines) != payment.amount:
                        raise ValidationError("The current payroll line totals differ from the approved run total. Use batch matching or verify the approved detail.")
                    PayrollPaymentLine.objects.bulk_create([line for line in lines if line.amount])
                messages.success(request, f"Registered payroll run {run.pk} for reconciliation.")
                return redirect("banking:payroll")
        except erp.PayrollRun.DoesNotExist:
            form.add_error("run", "Select an approved, paid or locked payroll run.")
        except ValidationError as exc:
            form.add_error(None, exc)
        except IntegrityError:
            form.add_error("run", "This payroll run is already registered.")
    matched_targets = Entry.objects.exclude(target=None).values("target")
    payments = PayrollPayment.objects.select_related("account", "run__period").annotate(
        batch_target=Concat(Value("payroll_batch:"), Cast("pk", CharField())),
        line_count=Count("lines"),
        matched_lines=Count("lines", filter=Q(lines__in=PayrollPaymentLine.objects.annotate(
            match_target=Concat(Value("payroll_line:"), Cast("pk", CharField())),
        ).filter(match_target__in=matched_targets))),
    ).annotate(
        batch_matched=Q(batch_target__in=matched_targets),
    ).order_by("-date", "-pk")
    query = request.GET.copy()
    query.pop("page", None)
    return render(request, "banking/payroll.html", {
        "form": form, "eligible": form.fields["run"].queryset.exists(),
        "page": Paginator(payments, 25).get_page(request.GET.get("page")),
        "query": query.urlencode(),
    })


@login_required
def payroll_export(request, pk):
    check(request.user, *RECONCILE)
    payment = get_object_or_404(PayrollPayment, pk=pk)

    def csv_text(value):
        return "'" + value if value.lstrip().startswith(("=", "+", "-", "@", "\t", "\r")) else value

    response = HttpResponse(content_type="text/csv")
    response["Content-Disposition"] = f'attachment; filename="payroll-reconciliation-{payment.run_id}.csv"'
    writer = csv.writer(response)
    writer.writerow(["payroll_run_id", "payment_date", "payment_reference", "employee_number", "amount_ugx"])
    common = [payment.run_id, payment.date.isoformat(), csv_text(payment.reference)]
    if payment.mode == "batch":
        writer.writerow([*common, "", payment.amount])
    else:
        for line in payment.lines.select_related("salary__employee").order_by("salary__employee__employee_number"):
            writer.writerow([*common, csv_text(line.salary.employee.employee_number), line.amount])
    return response
