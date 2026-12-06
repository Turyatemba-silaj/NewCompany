from django import forms
from django.db.models import Q
from django.forms import inlineformset_factory

from .forms_base import DATE_WIDGET, DateRangeValidationMixin, StyledModelForm
from .models import (
    Advance,
    Budget,
    Contract,
    Employee,
    Expense,
    GoodsReceivedNote,
    Invoice,
    InvoiceBillableItem,
    InvoiceBillableItemPrice,
    Paymee,
    PayrollDeduction,
    PayrollPeriod,
    PayrollRun,
    Payment,
    ProcurementApproval,
    ProcurementRequisition,
    PurchaseOrder,
    Salary,
    Site,
    Supplier,
    SupplierInvoice,
    SupplierPayment,
    SupplierProformaInvoice,
    SupplierProformaInvoiceItem,
    SupplierProformaItemPrice,
)


class SalaryForm(StyledModelForm):
    class Meta:
        model = Salary
        fields = "__all__"
        widgets = {"pay_period": DATE_WIDGET}


class PayrollDeductionForm(StyledModelForm):
    class Meta:
        model = PayrollDeduction
        fields = "__all__"
        widgets = {"start_date": DATE_WIDGET, "end_date": DATE_WIDGET}


class PayrollPeriodForm(DateRangeValidationMixin, StyledModelForm):
    start_date_field = "start_date"
    end_date_field = "end_date"

    class Meta:
        model = PayrollPeriod
        fields = "__all__"
        widgets = {"start_date": DATE_WIDGET, "end_date": DATE_WIDGET}


class PayrollRunForm(StyledModelForm):
    class Meta:
        model = PayrollRun
        fields = "__all__"


class AdvanceForm(StyledModelForm):
    class Meta:
        model = Advance
        exclude = (
            "installment_amount",
            "approval_status",
            "approved_by",
            "verification_status",
            "verified_by",
            "verified_at",
            "status",
        )
        widgets = {"disbursement_date": DATE_WIDGET}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if "disbursement_date" in self.fields:
            self.fields["disbursement_date"].disabled = True
        if self.instance.pk:
            self.fields["employee"].disabled = True
            if self.instance.verification_status != "pending" or self.instance.status != "pending":
                self.fields["amount_requested"].disabled = True


class ExpenseForm(StyledModelForm):
    class Meta:
        model = Expense
        fields = "__all__"
        widgets = {"expense_date": DATE_WIDGET, "description": forms.Textarea(attrs={"rows": 3})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if "budget" in self.fields:
            budget_filter = Q(approval_status="approved")
            if self.instance and self.instance.budget_id:
                budget_filter |= Q(pk=self.instance.budget_id)
            self.fields["budget"].required = True
            self.fields["budget"].empty_label = "Select budget"
            self.fields["budget"].queryset = Budget.objects.filter(budget_filter).order_by("-fiscal_year", "department", "budget_title")
            self.fields["budget"].label_from_instance = self.format_budget_option
        for field_name in ("requested_by", "verified_by", "approved_by", "spent_by"):
            if field_name in self.fields:
                self.fields[field_name].queryset = Employee.objects.filter(status="active").order_by("employee_number", "first_name", "last_name")
        if "recorded_at" in self.fields:
            self.fields["recorded_at"].required = False

    @staticmethod
    def format_budget_option(budget):
        budget_code = budget.budget_code or f"BUD-{budget.fiscal_year}-{budget.pk or 'new'}"
        return (
            f"{budget_code} | {budget.budget_title} | {budget.get_department_display()} | "
            f"Allocated: {budget.allocated_amount:,.2f} | "
            f"Spent: {budget.spent_amount:,.2f} | "
            f"Remaining: {budget.remaining_amount:,.2f}"
        )


class BudgetForm(StyledModelForm):
    class Meta:
        model = Budget
        fields = "__all__"
        widgets = {"period_start": DATE_WIDGET, "period_end": DATE_WIDGET, "description": forms.Textarea(attrs={"rows": 3})}


class SupplierForm(StyledModelForm):
    class Meta:
        model = Supplier
        fields = "__all__"
        widgets = {"address": forms.Textarea(attrs={"rows": 2}), "due_diligence_notes": forms.Textarea(attrs={"rows": 3})}


class ProcurementRequisitionForm(StyledModelForm):
    class Meta:
        model = ProcurementRequisition
        fields = "__all__"
        widgets = {"required_date": DATE_WIDGET, "description": forms.Textarea(attrs={"rows": 3}), "justification": forms.Textarea(attrs={"rows": 3})}


class ProcurementApprovalForm(StyledModelForm):
    class Meta:
        model = ProcurementApproval
        fields = "__all__"
        widgets = {"decision_date": DATE_WIDGET, "comments": forms.Textarea(attrs={"rows": 3})}


class SupplierProformaItemPriceForm(StyledModelForm):
    class Meta:
        model = SupplierProformaItemPrice
        fields = "__all__"


class SupplierProformaInvoiceForm(StyledModelForm):
    class Meta:
        model = SupplierProformaInvoice
        fields = ["requisition", "supplier", "proforma_date", "valid_until", "supplier_reference", "status"]
        widgets = {"proforma_date": DATE_WIDGET, "valid_until": DATE_WIDGET}


class SupplierProformaInvoiceItemForm(StyledModelForm):
    class Meta:
        model = SupplierProformaInvoiceItem
        fields = ("catalog_item", "quantity", "unit_price", "discount_amount", "tax_rate")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["catalog_item"].queryset = SupplierProformaItemPrice.objects.filter(active=True).order_by("item_name")
        for field_name in ("unit_price", "discount_amount", "tax_rate"):
            if field_name in self.fields:
                self.fields[field_name].required = False


SupplierProformaInvoiceItemFormSet = inlineformset_factory(
    SupplierProformaInvoice,
    SupplierProformaInvoiceItem,
    form=SupplierProformaInvoiceItemForm,
    extra=1,
    can_delete=True,
)


class InvoiceBillableItemForm(StyledModelForm):
    class Meta:
        model = InvoiceBillableItem
        fields = ("item_name", "quantity", "unit_price", "taxable")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["unit_price"].required = False
        self.fields["unit_price"].widget.attrs["readonly"] = True
        self.fields["taxable"].required = False

    def clean(self):
        cleaned_data = super().clean()
        item_name = cleaned_data.get("item_name")
        if item_name:
            price_config = InvoiceBillableItemPrice.active_price_for(item_name)
            if not price_config:
                self.add_error("item_name", "Set an active unit price for this provisional billable item before invoicing it.")
            else:
                cleaned_data["unit_price"] = price_config.unit_price
                cleaned_data["taxable"] = price_config.taxable
        return cleaned_data


InvoiceBillableItemFormSet = inlineformset_factory(
    Invoice,
    InvoiceBillableItem,
    form=InvoiceBillableItemForm,
    extra=1,
    can_delete=True,
)


class ContractSiteSelect(forms.SelectMultiple):
    def create_option(self, name, value, label, selected, index, subindex=None, attrs=None):
        option = super().create_option(name, value, label, selected, index, subindex, attrs)
        site = getattr(value, "instance", None)
        if site and site.contract_id:
            option.setdefault("attrs", {})["data-contract-id"] = str(site.contract_id)
        return option


class InvoiceBillableItemPriceForm(StyledModelForm):
    class Meta:
        model = InvoiceBillableItemPrice
        fields = "__all__"


class InvoiceForm(DateRangeValidationMixin, StyledModelForm):
    INVOICE_MODE_CHOICES = (("consolidated", "One invoice"), ("split_sites", "Separate invoice per site"))
    invoice_mode = forms.ChoiceField(choices=INVOICE_MODE_CHOICES, initial="consolidated", required=False, label="Invoice Option")

    class Meta:
        model = Invoice
        fields = ["contract", "sites", "billable_products", "invoice_date", "due_date", "billing_start_date", "billing_end_date", "amendment_amount", "amendment_reason", "tax_rate", "status"]
        widgets = {"invoice_date": DATE_WIDGET, "due_date": DATE_WIDGET, "billing_start_date": DATE_WIDGET, "billing_end_date": DATE_WIDGET, "sites": ContractSiteSelect(attrs={"size": 8}), "billable_products": forms.SelectMultiple(attrs={"size": 8})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if "tax_rate" in self.fields:
            self.fields["tax_rate"].required = False
        contract = self.contract_from_data_or_instance()
        if "sites" in self.fields:
            self.fields["sites"].help_text = "Choose a contract to display only its sites."
            self.fields["sites"].queryset = (
                contract.sites.all().order_by("site_name")
                if contract
                else Site.objects.select_related("contract").order_by("site_name")
            )
        if contract:
            if "billable_products" in self.fields:
                self.fields["billable_products"].queryset = contract.deliverables.all().order_by("item_name")

    def contract_from_data_or_instance(self):
        contract_id = self.data.get(self.add_prefix("contract")) if self.is_bound else None
        if contract_id:
            return Contract.objects.filter(pk=contract_id).first()
        if self.instance and self.instance.contract_id:
            return self.instance.contract
        return None

    def clean(self):
        cleaned_data = super().clean()
        if cleaned_data.get("tax_rate") is None:
            cleaned_data["tax_rate"] = 18
        contract = cleaned_data.get("contract")
        sites = cleaned_data.get("sites")
        products = cleaned_data.get("billable_products")
        if contract and sites is not None:
            outside_sites = sites.exclude(contract=contract)
            if outside_sites.exists():
                self.add_error("sites", "Select only sites under the selected contract.")
        if contract and products is not None:
            outside_products = products.exclude(contract=contract)
            if outside_products.exists():
                self.add_error("billable_products", "Select only billable products under the selected contract.")
        return cleaned_data


class PaymeeForm(StyledModelForm):
    class Meta:
        model = Paymee
        fields = "__all__"


class PaymentForm(StyledModelForm):
    class Meta:
        model = Payment
        fields = "__all__"
        widgets = {
            "payment_date": DATE_WIDGET,
            "remarks": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["transaction_ref"].help_text = "Leave blank to generate a reference from the invoice."


class PurchaseOrderForm(StyledModelForm):
    class Meta:
        model = PurchaseOrder
        fields = "__all__"
        widgets = {"order_date": DATE_WIDGET, "expected_delivery_date": DATE_WIDGET, "notes": forms.Textarea(attrs={"rows": 3})}


class GoodsReceivedNoteForm(StyledModelForm):
    class Meta:
        model = GoodsReceivedNote
        fields = "__all__"
        widgets = {"received_date": DATE_WIDGET, "condition_notes": forms.Textarea(attrs={"rows": 3})}


class SupplierInvoiceForm(StyledModelForm):
    class Meta:
        model = SupplierInvoice
        fields = "__all__"
        widgets = {"invoice_date": DATE_WIDGET, "due_date": DATE_WIDGET, "notes": forms.Textarea(attrs={"rows": 3})}


class SupplierPaymentForm(StyledModelForm):
    class Meta:
        model = SupplierPayment
        fields = "__all__"
        widgets = {"payment_date": DATE_WIDGET, "remarks": forms.Textarea(attrs={"rows": 3})}

