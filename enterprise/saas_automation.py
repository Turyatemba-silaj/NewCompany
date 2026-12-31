"""Authorized, idempotent platform-only subscription automation.

Automatic billing is opt-in for each tenant. Payment verification records
only exact successful live provider transactions, never a sandbox result.
"""
import datetime as dt
import uuid
from django.core.exceptions import PermissionDenied,ValidationError
from django.core.validators import validate_email
from django.db import transaction,IntegrityError
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.urls import reverse
from enterprise import platform_services as mt1,saas_services as s,saas_provider as provider
from enterprise.models import Organization
from enterprise.saas_models import SaasAccount,SaasInvoice,SaasReceipt
from enterprise.saas_automation_models import SaasAutomationPolicy,SaasPaymentAttempt,SaasBillingNotice

TERMINAL=("verified","sandbox_verified")
OPEN=("creating","pending","review")

def policy_for(account):
    return SaasAutomationPolicy.objects.filter(account=account).select_related("renew_plan","approved_by").first()

@transaction.atomic
def configure(actor,org_id,checkout_enabled,renew_enabled,renew_plan,notice_days,reason):
    o,a=s.account_lock(actor,org_id)
    reason=s.text(reason,300,20)
    s.need(type(checkout_enabled) is bool and type(renew_enabled) is bool,"Invalid automation controls.")
    s.need(type(notice_days) is int and 1<=notice_days<=30,"Notice window must be 1–30 days.")
    plan=s.plan_by_id(renew_plan) if renew_enabled else None
    p=SaasAutomationPolicy.objects.select_for_update().filter(account=a).first()
    old={"checkout":p.checkout_enabled,"renew":p.renew_enabled,"plan":p.renew_plan_id,"revision":p.revision} if p else None
    if not p:p=SaasAutomationPolicy(account=a)
    else:p.revision+=1
    p.checkout_enabled=checkout_enabled;p.renew_enabled=renew_enabled;p.renew_plan=plan;p.notice_days=notice_days;p.approved_by=actor;p.reason=reason
    p.save()
    mt1.audit(actor,"mt6_automation_policy",o,reason=reason,previous=old,checkout=checkout_enabled,renew=renew_enabled,plan_id=p.renew_plan_id,revision=p.revision,notice_days=notice_days)
    return p

def notice(term,kind):
    _,created=SaasBillingNotice.objects.get_or_create(term=term,kind=kind)
    return int(created)

@transaction.atomic
def run_account(account_id):
    lookup=SaasAccount.objects.filter(pk=account_id).values("organization_id").first()
    if not lookup:return {"issued":0,"notices":0,"blocked":1}
    o=Organization.objects.select_for_update().get(pk=lookup["organization_id"])
    a=SaasAccount.objects.select_for_update().get(pk=account_id)
    p=SaasAutomationPolicy.objects.select_for_update(of=("self",)).filter(account=a).select_related("approved_by","renew_plan").first()
    result={"issued":0,"notices":0,"blocked":0}
    if not p or not o.is_active:return result
    today=timezone.localdate()
    last=a.terms.order_by("-ends_before","-pk").first()
    if not last:return result
    current=s.current_term(a,today)
    # Persist in-app notices only; no unconfigured outbound messages.
    if current and 0<(current.ends_before-today).days<=p.notice_days:
        result["notices"]+=notice(current,"renewal_due")
    if not current and last.ends_before<=today:result["notices"]+=notice(last,"expired")
    for inv in SaasInvoice.objects.filter(term__account=a,due_on__lt=today).select_related("term"):
        if s.invoice_state(inv,today)["balance"]>0:result["notices"]+=notice(inv.term,"unpaid")
    days=(last.ends_before-today).days
    if not p.renew_enabled or a.state!="enabled" or last.starts_on>today or not 0<=days<=p.notice_days:return result
    if not mt1.platform(p.approved_by) or not p.renew_plan_id:
        result["blocked"]=1;return result
    # Do not auto-issue successive debt or backdated invoices. Trial conversion
    # is explicitly approved via the same renewal plan.
    if last.kind=="paid":
        try:paid=s.invoice_state(last.invoice,today)["balance"]==0
        except SaasInvoice.DoesNotExist:paid=False
        if not paid:result["blocked"]=1;return result
    if current and current.pk!=last.pk:result["blocked"]=1;return result
    if not current and days!=0:result["blocked"]=1;return result
    reference=f"MT6-AUTO-RENEW-{last.pk}-{last.ends_before.isoformat()}"
    next_term=s.new_term(p.approved_by,a,p.renew_plan,"paid",last.ends_before,reference)
    result["issued"]=1
    result["notices"]+=notice(next_term,"renewal_issued")
    mt1.audit(p.approved_by,"mt6_renewal_issued",o,reason="Scheduled renewal under stored platform authorization",policy_revision=p.revision,term_id=next_term.pk,source="automation")
    return result

def checkout_allowed(user,org,inv,cfg=None):
    if not cfg or inv.currency_id not in provider.OPTIONS or not mt1.tenant(user):return False
    if mt1.tenant(user).organization_id!=org.pk or inv.term.account.organization_id!=org.pk:return False
    p=policy_for(inv.term.account)
    return bool(org.is_active and p and p.checkout_enabled and mt1.platform(p.approved_by) and s.invoice_state(inv)["balance"]>0)

@transaction.atomic
def reserve(user,org_id,invoice_id,cfg):
    mt1.require_tenant(user,org_id)
    o=Organization.objects.select_for_update().get(pk=org_id,is_active=True)
    try:a=SaasAccount.objects.select_for_update().get(organization=o)
    except SaasAccount.DoesNotExist:raise ValidationError("Tenant has no subscription billing account.")
    p=SaasAutomationPolicy.objects.select_for_update(of=("self",)).filter(account=a).select_related("approved_by").first()
    s.need(bool(p and p.checkout_enabled and mt1.platform(p.approved_by)),"Hosted checkout is not authorized.")
    inv=s.invoice_lock(a,invoice_id)
    s.need(inv.currency_id in provider.OPTIONS,"Currency is not enabled for hosted checkout.")
    balance=s.invoice_state(inv)["balance"]
    s.need(balance>0,"No outstanding amount on this invoice.")
    # Reuse a known pending checkout. Never create a second live checkout
    # while a prior attempt has unknown outcome or requires review.
    existing=SaasPaymentAttempt.objects.select_for_update().filter(invoice=inv,mode=cfg.mode,state__in=OPEN).first()
    if existing:
        if existing.state=="pending" and existing.checkout_url and existing.merchant_id==cfg.merchant_id and existing.amount==balance:
            return existing,False
        raise ValidationError("An unresolved checkout needs reconciliation before another payment can start.")
    email=(getattr(user,"email","") or "").strip()
    validate_email(email)
    attempt=SaasPaymentAttempt.objects.create(invoice=inv,amount=s.money(balance,inv.currency),currency=inv.currency,
        mode=cfg.mode,merchant_id=cfg.merchant_id,reference="S360-"+uuid.uuid4().hex,started_by=user,authorized_by=p.approved_by,policy_revision=p.revision)
    mt1.audit(user,"mt6_checkout_requested",o,reason="Tenant initiated hosted checkout",attempt_id=attempt.pk,mode=cfg.mode,invoice_id=inv.pk,policy_revision=p.revision)
    return attempt,True

def start(user,org_id,invoice_id,cfg=None):
    cfg=cfg or provider.config()
    s.need(cfg is not None,"Hosted payment provider is disabled or not configured.")
    attempt,created=reserve(user,org_id,invoice_id,cfg)
    if not created:return attempt
    try:link=provider.checkout(cfg,attempt,user.email,attempt.invoice.term.account.organization.name,reverse("mt6_return"))
    except (provider.ProviderError,ValidationError):
        SaasPaymentAttempt.objects.filter(pk=attempt.pk,state="creating").update(state="review",detail="Checkout outcome unknown; reconcile before retry.",updated_at=timezone.now())
        raise ValidationError("Checkout could not be confirmed. Contact platform billing to reconcile before retrying.") from None
    SaasPaymentAttempt.objects.filter(pk=attempt.pk,state="creating").update(state="pending",checkout_url=link,updated_at=timezone.now())
    attempt.refresh_from_db()
    return attempt

def attempt_scope(user,org_id,attempt_id):
    if mt1.platform(user):pass
    else:mt1.require_tenant(user,org_id)
    return SaasPaymentAttempt.objects.filter(pk=attempt_id,invoice__term__account__organization_id=org_id).first()

@transaction.atomic
def claim_check(attempt_id,cfg):
    a=SaasPaymentAttempt.objects.select_for_update().get(pk=attempt_id)
    if a.mode!=cfg.mode or a.merchant_id!=cfg.merchant_id:return None
    if a.state in TERMINAL:return None
    now=timezone.now()
    if a.last_checked_at and a.last_checked_at>now-dt.timedelta(seconds=20):return None
    a.last_checked_at=now;a.save(update_fields=["last_checked_at","updated_at"])
    return a.reference

def mark_review(a,detail):
    a.state="review";a.detail=detail;a.checkout_url=""
    a.save(update_fields=["state","detail","checkout_url","updated_at"])
    return a.state

@transaction.atomic
def complete(attempt_id,cfg,data):
    # Serialize with MT.5 receipts and renewals: organization, account,
    # then invoice, then attempt. Never hold DB locks across provider calls.
    lookup=SaasPaymentAttempt.objects.values("invoice__term__account__organization_id","invoice__term__account_id","invoice_id").get(pk=attempt_id)
    o=Organization.objects.select_for_update().get(pk=lookup["invoice__term__account__organization_id"])
    acc=SaasAccount.objects.select_for_update().get(pk=lookup["invoice__term__account_id"])
    inv=s.invoice_lock(acc,lookup["invoice_id"])
    a=SaasPaymentAttempt.objects.select_for_update(of=("self",)).select_related("authorized_by","currency").get(pk=attempt_id)
    if a.state in TERMINAL:return a.state
    if a.mode!=cfg.mode or a.merchant_id!=cfg.merchant_id:return "configuration_mismatch"
    if data.get("status")!="successful":return "awaiting_confirmation"
    txid=str(data.get("id",""));merchant=str(data.get("account_id",""))
    if (data.get("tx_ref")!=a.reference or merchant!=a.merchant_id or data.get("currency")!=a.currency_id or
        not provider.NUMBER.fullmatch(txid)):
        return mark_review(a,"Provider identity, currency or reference mismatch.")
    try:amount=s.money(data.get("amount"),inv.currency)
    except ValidationError:return mark_review(a,"Provider amount is invalid.")
    if amount!=a.amount:return mark_review(a,"Provider amount differs from the authorized checkout.")
    if SaasPaymentAttempt.objects.filter(mode=a.mode,merchant_id=a.merchant_id,provider_id=txid).exclude(pk=a.pk).exists():
        return mark_review(a,"Provider transaction already allocated.")
    try:
        stamp=parse_datetime(data.get("created_at",""))
        if stamp is None or timezone.is_naive(stamp):raise ValueError()
        date=timezone.localtime(stamp).date()
    except (ValueError,TypeError,OverflowError):return mark_review(a,"Provider transaction date is invalid.")
    if not inv.issued_on<=date<=timezone.localdate():return mark_review(a,"Provider date is outside the invoice period.")
    if a.mode=="sandbox":
        a.provider_id=txid;a.verified_on=timezone.localdate();a.state="sandbox_verified";a.checkout_url="";a.detail="Test payment verified; no receipt or access change."
        try:
            with transaction.atomic():a.save(update_fields=["provider_id","verified_on","state","checkout_url","detail","updated_at"])
        except IntegrityError:return mark_review(SaasPaymentAttempt.objects.get(pk=a.pk),"Provider transaction already allocated.")
        return a.state
    if not o.is_active or not mt1.platform(a.authorized_by):
        return mark_review(a,"Original platform authorization unavailable; manual review required.")
    # The provider result is not a settlement statement. Credit the exact
    # invoice amount only, with the provider's recorded transaction date.
    if a.currency_id!=inv.currency_id or s.net_paid(inv)+amount>inv.total or inv.receipts.filter(received_on__gt=date).exists():
        return mark_review(a,"Invoice balance or date changed; manual allocation required.")
    ref=f"FLW-LIVE-{a.merchant_id}-{txid}"
    if SaasReceipt.objects.filter(reference=ref).exists():return mark_review(a,"Provider receipt reference already exists.")
    try:
        with transaction.atomic():
            receipt=SaasReceipt.objects.create(invoice=inv,amount=amount,reference=ref,received_on=date,
                reason="Server verified Flutterwave payment; transaction date, not bank settlement. Platform-approved automation.",
                created_by=a.authorized_by)
            a.provider_id=txid;a.receipt=receipt;a.verified_on=timezone.localdate();a.state="verified";a.checkout_url="";a.detail="Verified provider payment recorded."
            a.save(update_fields=["provider_id","receipt","verified_on","state","checkout_url","detail","updated_at"])
            notice(inv.term,"paid")
            mt1.audit(a.authorized_by,"mt6_payment_verified",o,reason="Delegated automated provider verification; no ledger posting",source="automation",
                      attempt_id=a.pk,receipt_id=receipt.pk,invoice_id=inv.pk,mode=a.mode,amount=str(amount),currency=a.currency_id,policy_revision=a.policy_revision)
    except IntegrityError:return mark_review(SaasPaymentAttempt.objects.get(pk=a.pk),"Duplicate or conflicting provider receipt.")
    return a.state

def reconcile(attempt_id,cfg=None):
    cfg=cfg or provider.config()
    if not cfg:return "disabled"
    ref=claim_check(attempt_id,cfg)
    if ref is None:return "not_checked"
    try:data=provider.verify(cfg,ref)
    except provider.ProviderError:return "unavailable"
    return complete(attempt_id,cfg,data)

@transaction.atomic
def close_checkout(actor,org_id,attempt_id,reason):
    # Only after actual merchant-side link disablement and no allocated payment.
    o,a=s.account_lock(actor,org_id)
    reason=s.text(reason,300,20)
    p=SaasPaymentAttempt.objects.select_for_update().filter(pk=attempt_id,invoice__term__account=a).first()
    s.need(bool(p and p.state not in TERMINAL and p.state!="closed"),"Only an unresolved checkout can be closed.")
    s.need(p.state!="creating" or p.created_at<timezone.now()-dt.timedelta(minutes=2),"Checkout creation is still in progress.")
    p.state="closed";p.checkout_url="";p.detail="Administrator recorded provider-side link closure; late payments still reconciled."
    p.save(update_fields=["state","checkout_url","detail","updated_at"])
    mt1.audit(actor,"mt6_checkout_closed",o,reason=reason,attempt_id=p.pk)
    return p
