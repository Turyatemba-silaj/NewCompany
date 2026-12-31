"""Platform subscription dashboard and own-tenant read-only billing."""
from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied,ValidationError
from django.db import IntegrityError
from django.shortcuts import render,redirect,get_object_or_404
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_http_methods,require_safe
from django.utils import timezone
from django.core.paginator import Paginator
from enterprise import platform_services as mt1, saas_services as s
from enterprise.platform_views import selected
from enterprise.models import Organization
from enterprise.localization_models import LocalizationCurrency
from enterprise.saas_models import SaasPlan,SaasAccount,SaasInvoice,SaasReceipt
from webroaster.executive_management_report import private

class DateInput(forms.DateInput):input_type="date"
def evidence_field(label="Actual supporting reference or reason (no secrets)",n=300):
    return forms.CharField(label=label,min_length=12,max_length=n,widget=forms.Textarea(attrs={"rows":2}))
class PlanForm(forms.Form):
    code=forms.CharField(max_length=40,label="Unique version code")
    name=forms.CharField(max_length=120,label="Package name")
    currency=forms.ModelChoiceField(queryset=LocalizationCurrency.objects.all())
    price=forms.DecimalField(max_digits=20,decimal_places=4,min_value=0,label="Price per billing cycle")
    cycle=forms.ChoiceField(choices=[("monthly","Monthly"),("annual","Annual")])
    trial_days=forms.IntegerField(min_value=0,max_value=90,initial=0)
    modules=forms.MultipleChoiceField(choices=list(s.MODULES.items()),widget=forms.CheckboxSelectMultiple)
    reference=evidence_field()
class TermForm(forms.Form):
    plan_id=forms.ChoiceField(label="Published plan")
    kind=forms.ChoiceField(choices=[("trial","Trial"),("paid","Paid subscription")],label="Start service as")
    reference=evidence_field()
    def __init__(self,*args,plans,renew=False,**kwargs):
        super().__init__(*args,**kwargs);self.fields["plan_id"].choices=plans
        if renew:self.fields.pop("kind")
class ReceiptForm(forms.Form):
    invoice_id=forms.ChoiceField(label="Subscription invoice")
    currency=forms.ModelChoiceField(queryset=LocalizationCurrency.objects.all(),label="Actual receipt currency")
    amount=forms.DecimalField(max_digits=20,decimal_places=4,min_value=0)
    received_on=forms.DateField(widget=DateInput,label="Actual receipt date")
    reference=forms.CharField(max_length=160,label="Unique external payment reference")
    reason=evidence_field("Actual supporting evidence (no secrets)")
    def __init__(self,*args,invoices,**kwargs):
        super().__init__(*args,**kwargs);self.fields["invoice_id"].choices=invoices
class ReverseForm(forms.Form):
    receipt_id=forms.ChoiceField(label="Original recorded receipt")
    received_on=forms.DateField(widget=DateInput,label="Actual reversal date")
    reference=forms.CharField(max_length=160,label="Unique reversal evidence reference")
    reason=evidence_field("Actual reversal reason (no secrets)")
    def __init__(self,*args,receipts,**kwargs):
        super().__init__(*args,**kwargs);self.fields["receipt_id"].choices=receipts
class ControlForm(forms.Form):
    control=forms.ChoiceField(label="Subscription control action",choices=[
        ("enable","Enable scoped enforcement"),("suspend","Suspend enforced access"),
        ("reactivate","Reactivate eligible subscription"),("monitor","Return to monitoring only")])
    confirm=forms.BooleanField(label="I confirm the stated access consequences")
    reason=evidence_field("Actual approval reference and reason")

def action(request,*,multi=()):
    if request.FILES or len(request.POST.getlist("action"))!=1 or any(len(request.POST.getlist(k))!=1 for k in request.POST if k not in multi):
        raise PermissionDenied("Invalid or duplicate billing form fields.")
    return request.POST["action"]
def error(form,exc):
    form.add_error(None," ".join(exc.messages) if isinstance(exc,ValidationError) else "A duplicate or conflicting billing record was rejected.")
def clean(form):
    return {k:(v.pk if isinstance(v,LocalizationCurrency) else v) for k,v in form.cleaned_data.items()}

@never_cache
@login_required
@csrf_protect
@require_http_methods(["GET","HEAD","POST"])
def dashboard(request):
    mt1.require_platform(request.user)
    if set(request.GET)-{"page"} or any(len(request.GET.getlist(k))!=1 for k in request.GET):
        raise PermissionDenied("Unsupported billing dashboard filter.")
    form=PlanForm()
    if request.method=="POST":
        if action(request,multi=("modules",))!="plan":raise PermissionDenied("Unsupported billing action.")
        form=PlanForm(request.POST)
        if form.is_valid():
            try:s.publish_plan(request.user,**clean(form))
            except (ValidationError,IntegrityError) as exc:error(form,exc)
            else:messages.success(request,"Immutable plan version published.");return redirect("mt5_dashboard")
    org_page=Paginator(Organization.objects.order_by("name","pk"),30).get_page(request.GET.get("page",1))
    accounts={a.organization_id:a for a in SaasAccount.objects.filter(organization_id__in=[o.pk for o in org_page.object_list])}
    rows=[]
    for o in org_page.object_list:
        a=accounts.get(o.pk);state,term=s.status(a) if a else ("Legacy / not enrolled",None)
        rows.append({"org":o,"account":a,"state":state,"term":term})
    plans=SaasPlan.objects.select_related("currency").order_by("code")
    mt1.audit(request.user,"mt5_billing_overview",resource="platform_subscription_receivables")
    return private(render(request,"enterprise/platform/saas_dashboard.html",{"platform":True,"rows":rows,"page":org_page,
        "plans":plans,"plan_form":form,"totals":s.portfolio_totals(),"today":timezone.localdate()}))

@never_cache
@login_required
@csrf_protect
@require_http_methods(["GET","HEAD","POST"])
def billing(request,org):
    o,ctx=selected(request.user,org)
    if request.GET:raise PermissionDenied("Unexpected billing filters.")
    if not o.is_active:raise PermissionDenied("Active tenant required.")
    account=SaasAccount.objects.filter(organization=o).first()
    all_plans=list(SaasPlan.objects.select_related("currency").order_by("code")) if ctx["platform"] else []
    plans=[(str(p.pk),f"{p.code} · {p.name} · {p.currency_id} {p.price} / {p.get_cycle_display()}") for p in all_plans]
    rs=s.invoice_rows(account) if account else []
    # The selector includes all open invoices, not just the 100 most recent shown.
    available=[]
    if account and ctx["platform"]:
        for inv in SaasInvoice.objects.filter(term__account=account).select_related("currency","term"):
            st=s.invoice_state(inv)
            if st["balance"]>0:available.append((str(inv.pk),f"{inv.number} · {inv.currency_id} outstanding {st['balance']}"))
    receipts=SaasReceipt.objects.filter(invoice__term__account=account).select_related("invoice","invoice__currency","reverses") if account else SaasReceipt.objects.none()
    eligible_reversals=[(str(r.pk),f"{r.invoice.number} · {r.reference} · {r.invoice.currency_id} {r.amount}") for r in receipts.filter(amount__gt=0,reversal__isnull=True)] if ctx["platform"] else []
    term_form=TermForm(plans=plans,renew=bool(account))
    receipt_form=ReceiptForm(invoices=available,initial={"received_on":timezone.localdate()})
    reverse_form=ReverseForm(receipts=eligible_reversals,initial={"received_on":timezone.localdate()})
    control_form=ControlForm()
    if request.method=="POST":
        mt1.require_platform(request.user)
        a=action(request)
        if a=="enroll" and account is None:form=term_form=TermForm(request.POST,plans=plans);fn=s.enroll
        elif a=="renew" and account:form=term_form=TermForm(request.POST,plans=plans,renew=True);fn=s.renew
        elif a=="receipt" and account:form=receipt_form=ReceiptForm(request.POST,invoices=available);fn=s.receipt
        elif a=="reverse" and account:form=reverse_form=ReverseForm(request.POST,receipts=eligible_reversals);fn=s.reverse_receipt
        elif a=="control" and account:form=control_form=ControlForm(request.POST);fn=s.change_control
        else:raise PermissionDenied("Unsupported subscription billing change.")
        if form.is_valid():
            data=clean(form)
            try:
                if a=="control":fn(request.user,org,data["control"],data["reason"])
                else:fn(request.user,org,**data)
            except (ValidationError,IntegrityError) as exc:error(form,exc)
            else:messages.success(request,"Subscription billing change recorded. No funds moved or tenant ledger postings made.");return redirect("mt5_billing",org=org)
    state,term=s.status(account) if account else ("Legacy / not enrolled",None)
    allowed=[s.MODULES[m] for m in term.plan.modules if m in s.MODULES] if term else []
    if ctx["platform"]:mt1.audit(request.user,"mt5_support_billing",o,resource="subscription_billing")
    return private(render(request,"enterprise/platform/saas_billing.html",dict(ctx,org=o,account=account,state=state,term=term,allowed=allowed,
        terms=account.terms.select_related("plan","plan__currency")[:100] if account else [],invoices=rs,receipts=receipts[:100],plans=all_plans,
        term_form=term_form,receipt_form=receipt_form,reverse_form=reverse_form,control_form=control_form,available=available,eligible_reversals=eligible_reversals)))

@never_cache
@login_required
@require_safe
def invoice(request,org,invoice_id):
    if request.GET:raise PermissionDenied("Unexpected invoice filters.")
    o,ctx=selected(request.user,org)
    if not o.is_active:raise PermissionDenied("Active tenant required.")
    inv=get_object_or_404(SaasInvoice.objects.select_related("term__account__organization","term__plan","currency"),pk=invoice_id,term__account__organization=o)
    if ctx["platform"]:mt1.audit(request.user,"mt5_support_invoice",o,invoice_id=inv.pk)
    return private(render(request,"enterprise/platform/saas_invoice.html",dict(ctx,org=o,row=s.invoice_state(inv),inv=inv,
        receipts=inv.receipts.select_related("reverses").all())))
