"""Scoped subscription payment workspace, trusted verification and print receipts."""
import hmac
import json
from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied,ValidationError,RequestDataTooBig
from django.db import IntegrityError
from django.http import HttpResponse,HttpResponseRedirect,Http404
from django.shortcuts import render,redirect,get_object_or_404
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect,csrf_exempt
from django.views.decorators.http import require_http_methods,require_POST,require_safe
from enterprise import platform_services as mt1,saas_automation as a,saas_services as s,saas_provider as provider
from enterprise.platform_views import selected
from enterprise.saas_models import SaasAccount,SaasPlan,SaasReceipt,SaasInvoice
from enterprise.saas_automation_models import SaasPaymentAttempt,SaasBillingNotice
from enterprise.saas_views import action,error
from webroaster.executive_management_report import private

class PlanChoice(forms.ModelChoiceField):
    def label_from_instance(self,p):
        return f"{p.code} · {p.name} · {p.currency_id} {p.price} / {p.get_cycle_display()}"

class PolicyForm(forms.Form):
    checkout_enabled=forms.BooleanField(required=False,label="Allow the tenant to initiate hosted checkout")
    renew_enabled=forms.BooleanField(required=False,label="Automatically issue renewal invoices under approved terms")
    renew_plan=PlanChoice(queryset=SaasPlan.objects.select_related("currency"),required=False,label="Approved renewal plan version")
    notice_days=forms.IntegerField(min_value=1,max_value=30,initial=7,label="Renewal lead time (days)")
    confirm=forms.BooleanField(label="I confirm genuine tenant authorization for these settings; no automatic debit")
    reason=forms.CharField(min_length=20,max_length=300,label="Actual approval or contract reference (no secrets)",widget=forms.Textarea(attrs={"rows":2}))

class CloseForm(forms.Form):
    attempt_id=forms.ChoiceField(label="Unresolved checkout")
    confirm=forms.BooleanField(label="I verified the provider-side link is disabled and there is no allocated successful payment")
    reason=forms.CharField(min_length=20,max_length=300,label="Actual provider closure evidence (no secrets)",widget=forms.Textarea(attrs={"rows":2}))
    def __init__(self,*args,attempts,**kwargs):
        super().__init__(*args,**kwargs)
        self.fields["attempt_id"].choices=[(str(x.pk),f"{x.invoice.number} / {x.reference} / {x.get_state_display()}") for x in attempts]

def strict_post(request,keys):
    if request.FILES or set(request.POST)-({"csrfmiddlewaretoken"}|set(keys)) or any(len(request.POST.getlist(k))!=1 for k in request.POST):
        raise PermissionDenied("Invalid or repeated payment fields.")

@never_cache
@login_required
@csrf_protect
@require_http_methods(["GET","HEAD","POST"])
def workspace(request,org):
    o,ctx=selected(request.user,org)
    if not o.is_active or request.GET:raise PermissionDenied("Active tenant and unfiltered billing workspace required.")
    acc=SaasAccount.objects.filter(organization=o).first()
    policy=a.policy_for(acc) if acc else None
    cfg=provider.config()
    mode=cfg.mode if cfg else "disabled"
    qs=SaasPaymentAttempt.objects.filter(invoice__term__account=acc).select_related("invoice","currency") if acc else SaasPaymentAttempt.objects.none()
    attempts=list(qs[:100])
    closable=list(qs.filter(state__in=a.OPEN)[:100]) if ctx["platform"] else []
    pf=PolicyForm(initial={"checkout_enabled":policy.checkout_enabled,"renew_enabled":policy.renew_enabled,
        "renew_plan":policy.renew_plan_id,"notice_days":policy.notice_days} if policy else {})
    cf=CloseForm(attempts=closable)
    if request.method=="POST":
        mt1.require_platform(request.user)
        if not acc:raise PermissionDenied("Enroll subscription first.")
        cmd=action(request)
        if cmd=="policy":
            strict_post(request,{"action","checkout_enabled","renew_enabled","renew_plan","notice_days","confirm","reason"})
            form=pf=PolicyForm(request.POST)
            if form.is_valid():
                d=form.cleaned_data
                try:a.configure(request.user,org,d["checkout_enabled"],d["renew_enabled"],d["renew_plan"].pk if d["renew_plan"] else None,d["notice_days"],d["reason"])
                except (ValidationError,IntegrityError) as exc:error(form,exc)
                else:messages.success(request,"Subscription automation policy recorded.");return redirect("mt6_workspace",org=org)
        elif cmd=="close":
            strict_post(request,{"action","attempt_id","confirm","reason"})
            form=cf=CloseForm(request.POST,attempts=closable)
            if form.is_valid():
                try:a.close_checkout(request.user,org,form.cleaned_data["attempt_id"],form.cleaned_data["reason"])
                except (ValidationError,IntegrityError) as exc:error(form,exc)
                else:messages.success(request,"Checkout closure recorded; late payments remain subject to reconciliation.");return redirect("mt6_workspace",org=org)
        else:raise PermissionDenied("Unknown subscription automation action.")
    rows=[]
    if acc:
        for inv in SaasInvoice.objects.filter(term__account=acc).select_related("term__account","currency")[:100]:
            row=s.invoice_state(inv)
            if row["balance"]>0:
                row["can_pay"]=not ctx["platform"] and a.checkout_allowed(request.user,o,inv,cfg)
                rows.append(row)
    notices=SaasBillingNotice.objects.filter(term__account=acc).select_related("term","term__plan")[:50] if acc else SaasBillingNotice.objects.none()
    if ctx["platform"]:mt1.audit(request.user,"mt6_billing_support",o,resource="subscription_automation")
    return private(render(request,"enterprise/platform/saas_automation.html",dict(ctx,org=o,account=acc,policy=policy,mode=mode,policy_form=pf,
        close_form=cf,closable=closable,rows=rows,attempts=attempts,notices=notices)))

@never_cache
@login_required
@csrf_protect
@require_POST
def start(request,org,invoice_id):
    strict_post(request,{"confirm"})
    mt1.require_tenant(request.user,org)
    if request.POST.get("confirm")!="yes":raise PermissionDenied("Explicit checkout confirmation required.")
    cfg=provider.config()
    if cfg and cfg.mode=="live" and not request.is_secure():raise PermissionDenied("HTTPS required for live checkout.")
    try:p=a.start(request.user,org,invoice_id,cfg)
    except ValidationError as exc:messages.error(request," ".join(exc.messages));return redirect("mt6_workspace",org=org)
    if p.state=="pending" and provider.safe_checkout(p.checkout_url):
        return HttpResponseRedirect(p.checkout_url)
    messages.info(request,"Checkout state changed. Review payment status.")
    return redirect("mt6_workspace",org=org)

@never_cache
@login_required
@csrf_protect
@require_POST
def check(request,org,attempt_id):
    strict_post(request,set())
    p=a.attempt_scope(request.user,org,attempt_id)
    if not p:raise Http404()
    result=a.reconcile(p.pk)
    messages.info(request,{"verified":"Verified payment recorded.","sandbox_verified":"Test payment verified; no receipt recorded.",
        "review":"Payment requires reconciliation.","unavailable":"Provider has not confirmed the payment. Try again later.",
        "disabled":"Provider integration is disabled.","not_checked":"Already processed, temporarily throttled, or provider mode does not match."}.get(result,"Awaiting provider confirmation."))
    return redirect("mt6_workspace",org=org)

@never_cache
@require_safe
def return_page(request):
    # Browser redirect values are untrusted. No GET writes, no payment result
    # disclosed to anonymous/cross-tenant visitors.
    user=getattr(request,"user",None)
    t=mt1.tenant(user)
    if t:return redirect("mt6_workspace",org=t.organization_id)
    return HttpResponse("Return to SECURE360 and sign in to check your own subscription payment status.",content_type="text/plain")

@csrf_exempt
@never_cache
@require_POST
def webhook(request):
    cfg=provider.config()
    if not cfg:return HttpResponse(status=503)
    if not request.is_secure():return HttpResponse(status=403)
    supplied=request.headers.get("verif-hash","")
    if not supplied or not hmac.compare_digest(supplied.encode("utf-8"),cfg.webhook_hash.encode("utf-8")):
        return HttpResponse(status=401)
    try:
        body=request.body
        if len(body)>32768:return HttpResponse(status=413)
        data=json.loads(body)
        obj=data.get("data") if isinstance(data,dict) else None
        ref=obj.get("tx_ref","") if isinstance(obj,dict) else ""
    except (ValueError,UnicodeError,RequestDataTooBig):return HttpResponse(status=400)
    if not isinstance(ref,str) or not provider.REF.fullmatch(ref):return HttpResponse(status=200)
    p=SaasPaymentAttempt.objects.filter(reference=ref,mode=cfg.mode,merchant_id=cfg.merchant_id).first()
    if not p:return HttpResponse(status=200)
    outcome=a.reconcile(p.pk,cfg)
    # A webhook is only a trigger. The independent API verification determines
    # the outcome. The scheduled reconciler handles throttled/missed events.
    return HttpResponse(status=503 if outcome=="unavailable" else 200)

@never_cache
@login_required
@require_safe
def receipt(request,org,receipt_id):
    o,ctx=selected(request.user,org)
    if not o.is_active or request.GET:raise PermissionDenied("Active tenant required.")
    r=get_object_or_404(SaasReceipt.objects.select_related("invoice","invoice__currency","reverses"),pk=receipt_id,invoice__term__account__organization=o)
    verified=SaasPaymentAttempt.objects.filter(receipt=r,state="verified",mode="live").exists()
    if ctx["platform"]:mt1.audit(request.user,"mt6_support_receipt",o,receipt_id=r.pk)
    return private(render(request,"enterprise/platform/saas_receipt.html",dict(ctx,org=o,r=r,verified=verified)))
