from django import forms

from webroaster.models import PayrollRun

from .models import Account, PayrollPayment


class ReviewForm(forms.Form):
    period_start = forms.DateField(widget=forms.DateInput(attrs={"type": "date"}))
    period_end = forms.DateField(widget=forms.DateInput(attrs={"type": "date"}))
    opening_balance = forms.DecimalField(max_digits=16, decimal_places=2)
    closing_balance = forms.DecimalField(max_digits=16, decimal_places=2)
    book_balance = forms.DecimalField(max_digits=16, decimal_places=2)


ELIGIBLE_PAYROLL_STATES = ("approved", "paid", "locked")


class PayrollRunChoice(forms.ModelChoiceField):
    def label_from_instance(self, run):
        return (
            f"{run.period.name} ({run.period.start_date:%d %b %Y} to "
            f"{run.period.end_date:%d %b %Y}) · Run #{run.pk} · "
            f"{run.get_status_display()} · UGX {run.total_net:,.2f}"
        )


class PayrollForm(forms.Form):
    account = forms.ModelChoiceField(queryset=Account.objects.filter(currency="UGX"))
    run = PayrollRunChoice(
        queryset=PayrollRun.objects.filter(
            status__in=ELIGIBLE_PAYROLL_STATES, total_net__gt=0,
        ).exclude(
            pk__in=PayrollPayment.objects.values("run_id"),
        ).filter(
            payment_workflow__isnull=True,
        ).select_related("period").order_by("-period__end_date", "-pk"),
        label="ERP payroll run",
        empty_label="Select a payroll period and run",
    )
    date = forms.DateField(widget=forms.DateInput(attrs={"type": "date"}), label="Bank payment date")
    reference = forms.CharField(max_length=100, label="Bank payment reference")
    mode = forms.ChoiceField(choices=[("batch", "One bank debit"), ("lines", "One debit per employee")])
