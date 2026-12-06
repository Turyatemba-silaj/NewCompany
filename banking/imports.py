import csv
import hashlib
import io
from datetime import date
from decimal import Decimal, InvalidOperation

from django import forms
from django.core import signing

from .models import Account, Entry, Statement


class StatementForm(forms.Form):
    account = forms.ModelChoiceField(queryset=Account.objects.filter(currency="UGX"))
    period_start = forms.DateField(widget=forms.DateInput(attrs={"type": "date"}))
    period_end = forms.DateField(widget=forms.DateInput(attrs={"type": "date"}))
    opening_balance = forms.DecimalField(max_digits=16, decimal_places=2)
    closing_balance = forms.DecimalField(max_digits=16, decimal_places=2)
    file = forms.FileField()

    def clean(self):
        values = super().clean()
        start, end = values.get("period_start"), values.get("period_end")
        if start and end and end < start:
            self.add_error("period_end", "Choose a date on or after the start date.")
        return values

    def clean_file(self):
        file = self.cleaned_data["file"]
        if file.size > 1024 * 1024 or not file.name.lower().endswith(".csv"):
            raise forms.ValidationError("Upload a CSV file up to 1 MB.")
        return file


def parse_statement(form):
    data = form.cleaned_data
    raw = data["file"].read()
    digest = hashlib.sha256(raw).hexdigest()
    reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig")), strict=True)
    required = {"date", "reference", "description", "amount"}
    if not required.issubset(reader.fieldnames or []) or len(set(reader.fieldnames)) != len(reader.fieldnames):
        raise ValueError("Required distinct columns are date, reference, description and amount.")
    rows, errors = [], []
    references = set()
    for row in reader:
        if len(rows) + len(errors) >= 5000:
            raise ValueError("Limit each import to 5,000 rows.")
        try:
            if None in row or any(row[key] is None for key in required):
                raise ValueError
            reference = row["reference"].strip()
            description = row["description"].strip()
            amount = Decimal(row["amount"])
            day = date.fromisoformat(row["date"])
            if (
                not reference or len(reference) > 100 or len(description) > 500
                or not amount.is_finite() or not amount or abs(amount) >= 10**12
                or amount != amount.quantize(Decimal(".01"))
                or not data["period_start"] <= day <= data["period_end"]
            ):
                raise ValueError
            if reference.casefold() in references:
                errors.append(f"Row {reader.line_num} repeats reference {reference}.")
                continue
            references.add(reference.casefold())
        except (ValueError, InvalidOperation):
            errors.append(f"Row {reader.line_num} has an invalid date, reference, description or amount.")
            continue
        rows.append({"date": day, "reference": reference, "description": description, "amount": amount})

    account = data["account"]
    prior = Statement.objects.filter(account=account)
    if prior.filter(digest=digest).exists():
        errors.append("This file was already imported for this account.")
    if prior.filter(period_start__lte=data["period_end"], period_end__gte=data["period_start"]).exists():
        errors.append("The date range overlaps an imported statement for this account.")
    existing = Entry.objects.filter(account=account, reference__in=[row["reference"] for row in rows])
    for reference in existing.values_list("reference", flat=True):
        errors.append(f"Reference {reference} already exists on this account.")
    if not rows:
        errors.append("The statement contains no valid transactions.")
    if data["opening_balance"] + sum(row["amount"] for row in rows) != data["closing_balance"]:
        errors.append("Opening balance plus the CSV transactions must equal the statement closing balance.")
    return digest, rows, errors


def preview_signature(form, digest, user):
    values = form.cleaned_data
    return [user.pk, values["account"].pk, digest, *[
        str(values[key]) for key in ("period_start", "period_end", "opening_balance", "closing_balance")
    ]]


def sign_preview(form, digest, user):
    return signing.dumps(preview_signature(form, digest, user), salt="banking.statement")


def check_preview(token, form, digest, user):
    try:
        return signing.loads(token, salt="banking.statement", max_age=1800) == preview_signature(form, digest, user)
    except signing.BadSignature:
        return False
