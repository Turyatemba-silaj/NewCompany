"""Opt-in subscription contracts, recorded billing evidence, and scoped entitlements.

No payment provider, cash transfer, tenant ledger posting, tax determination or
role grant is performed. Existing/unmanaged tenants are unaffected.
"""
import calendar
import datetime as dt
import re
from decimal import Decimal, InvalidOperation
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Q,F,Sum,Count,Subquery,DecimalField,Value
from django.db.models.functions import Coalesce
from django.utils import timezone
from enterprise import platform_services as mt1
from enterprise.models import Organization
from enterprise.localization_models import LocalizationCurrency
from enterprise.saas_models import SaasAccount,SaasPlan,SaasTerm,SaasInvoice,SaasReceipt

MODULES={
    "administration":"Organization administration",
    "hr":"Human resources",
    "operations":"Guard operations and attendance",
    "finance":"Finance, accounting, banking and payroll",
    "procurement":"Procurement and suppliers",
    "assets":"Assets and fleet",
    "clients":"Clients and contracts",
    "executive":"Executive and group reports",
    "localization":"Country and currency configuration",
    "field":"Field device management and reconciliation",
    "workflow":"Scoped workflow decisions",
    "other":"Other classified scoped business permissions",
}
# Exact model names avoid unsafe substring matching of custom permission names.
HR=set("employee employeeassignment position employeeidentity leave training disciplinary_action employeecompliancerecord recruitment jobapplication".split())
OPS=set("attendance deployment deploymentarea shift roster rosterassignment region site sitepost supervisorvisit siteriskassessment incident patrol_log patrolroute".split())
FIN=set("salary payroll payrollperiod payrollrun payrolldeduction advance advancerecovery loan budget expense invoice payment finaccount finperiod finjournal finline finauditevidence".split())
PROC=set("supplier procurementrequisition purchaseorder goodsreceivednote supplierinvoice supplierpayment".split())
ASSETS=set("asset assetassignment vehicle fleetvehicle vehiclemaintenance fuelrecord".split())
CLIENTS=set("client contract clientuseraccess".split())
CORE=set("organization branch department".split())
RECORD_MODULES={
    "branches":"administration","departments":"administration","employee-assignments":"hr","positions":"hr","employees":"hr",
    "training":"hr","leave":"hr","discipline":"hr","compliance":"hr","clients":"clients","contracts":"clients",
    "assets":"assets","asset-assignments":"assets","suppliers":"procurement","purchase-orders":"procurement","goods-received":"procurement",
    "supplier-invoices":"procurement","supplier-payments":"procurement","salary":"finance","salaries":"finance","advances":"finance",
    "advance-recoveries":"finance","payroll-periods":"finance","payroll-runs":"finance","invoices":"finance","receipts":"finance",
    "expenses":"finance","bank-accounts":"finance","bank-statements":"finance","bank-entries":"finance","accounts":"finance",
    "periods":"finance","journals":"finance","journal-lines":"finance","deployment-areas":"operations","site-posts":"operations",
    "risk":"operations","incidents":"operations","patrols":"operations","patrol-routes":"operations","supervisor-visits":"operations",
    "sites":"operations","deployments":"operations","attendance":"operations",
}
ZERO=Decimal("0")
def need(condition,msg):
    if not condition:raise ValidationError(msg)
def text(value,n=300,m=1):
    return mt1.txt(value,n,m)
def day(value):
    if isinstance(value,dt.date) and not isinstance(value,dt.datetime):return value
    try:return dt.date.fromisoformat(str(value))
    except (ValueError,TypeError):raise ValidationError("Enter a valid date.")
def money(value,currency,*,zero=False):
    try:d=Decimal(str(value))
    except (InvalidOperation,ValueError,TypeError):raise ValidationError("Enter an exact monetary amount.")
    need(d.is_finite() and abs(d)<Decimal("10000000000000000"),"Amount is outside supported range.")
    need(d>=ZERO if zero else d>ZERO,"Amount must be positive." if not zero else "Amount cannot be negative.")
    q=Decimal(1).scaleb(-currency.minor_units)
    need(d==d.quantize(q),"Amount exceeds the currency's configured minor units.")
    return d.quantize(q)
def date_plus_months(d,n):
    y,m=divmod(d.year*12+d.month-1+n,12)
    return d.replace(year=y,month=m+1,day=min(d.day,calendar.monthrange(y,m+1)[1]))
def org_lock(actor,org_id):
    mt1.require_platform(actor)
    try:return Organization.objects.select_for_update().get(pk=org_id,is_active=True)
    except Organization.DoesNotExist:raise ValidationError("Select an active tenant.")
def account_lock(actor,org_id):
    o=org_lock(actor,org_id)
    try:return o,SaasAccount.objects.select_for_update().get(organization=o)
    except SaasAccount.DoesNotExist:raise ValidationError("Enroll this tenant first.")
def plan_by_id(plan_id):
    try:return SaasPlan.objects.select_related("currency").get(pk=plan_id)
    except (SaasPlan.DoesNotExist,ValueError,TypeError):raise ValidationError("Select a published subscription plan.")

@transaction.atomic
def publish_plan(actor,code,name,currency,price,cycle,trial_days,modules,reference):
    mt1.require_platform(actor)
    code=text(code,40).upper();name=text(name,120);reference=text(reference,300,12)
    need(re.fullmatch(r"[A-Z0-9][A-Z0-9_-]{1,39}",code) is not None,"Use a unique plan version code.")
    need(not SaasPlan.objects.filter(code=code).exists(),"Plan version already exists; publish a new version.")
    try:cur=LocalizationCurrency.objects.get(pk=currency)
    except LocalizationCurrency.DoesNotExist:raise ValidationError("Select a registered currency.")
    need(cycle in ("monthly","annual"),"Invalid billing cycle.")
    need(type(trial_days) is int and 0<=trial_days<=90,"Trial duration must be 0–90 days.")
    need(isinstance(modules,(list,tuple)) and modules and len(set(modules))==len(modules) and set(modules)<=set(MODULES),"Select valid, distinct modules.")
    p=SaasPlan.objects.create(code=code,name=name,currency=cur,price=money(price,cur,zero=True),cycle=cycle,trial_days=trial_days,
        modules=sorted(modules),reference=reference,created_by=actor)
    mt1.audit(actor,"mt5_plan_publish",reason=reference,plan_id=p.pk,code=p.code,currency=cur.pk,price=str(p.price),modules=p.modules)
    return p

def current_term(account,on=None):
    on=on or timezone.localdate()
    rows=list(account.terms.filter(starts_on__lte=on,ends_before__gt=on).select_related("plan","plan__currency")[:2])
    return rows[0] if len(rows)==1 else None

def net_paid(invoice,on=None):
    q=invoice.receipts.all()
    if on is not None:q=q.filter(received_on__lte=on)
    return q.aggregate(n=Sum("amount",default=ZERO))["n"]
def invoice_state(invoice,on=None):
    on=on or timezone.localdate();paid=net_paid(invoice,on)
    balance=invoice.total-paid
    status="Paid" if balance==0 else ("Overdue" if invoice.due_on<on else ("Part paid" if paid>0 else "Unpaid"))
    return {"invoice":invoice,"paid":paid,"balance":balance,"status":status,"overdue":balance>0 and invoice.due_on<on}

def status(account,on=None,*,ignore_suspension=False):
    on=on or timezone.localdate()
    term=current_term(account,on)
    if account.state=="suspended" and not ignore_suspension:return "Suspended",term
    if not term:
        # A conflicting current term is never interpreted as an active subscription.
        return ("Expired" if account.terms.filter(ends_before__lte=on).exists() else "Not started"),None
    if term.kind=="trial":return "Trial",term
    try:inv=term.invoice
    except SaasInvoice.DoesNotExist:return "Unpaid",term
    return ("Active" if net_paid(inv,on)==inv.total else "Unpaid"),term

def new_term(actor,account,plan,kind,starts,reference):
    need(not account.terms.filter(reference=reference).exists(),"This subscription reference is already recorded.")
    ends=starts+dt.timedelta(days=plan.trial_days) if kind=="trial" else date_plus_months(starts,1 if plan.cycle=="monthly" else 12)
    need(starts<ends,"Trial is not available for this plan.")
    need(not account.terms.filter(starts_on__lt=ends,ends_before__gt=starts).exists(),"Subscription terms cannot overlap.")
    t=SaasTerm.objects.create(account=account,plan=plan,kind=kind,starts_on=starts,ends_before=ends,reference=reference,created_by=actor)
    if kind=="paid":
        SaasInvoice.objects.create(term=t,number=f"S360-SUB-{t.pk:09d}",currency=plan.currency,total=plan.price,
            issued_on=timezone.localdate(),due_on=starts,created_by=actor)
    mt1.audit(actor,"mt5_term_issue",account.organization_id,reason=reference,term_id=t.pk,plan_id=plan.pk,kind=kind,start=str(starts),end_exclusive=str(ends))
    return t

@transaction.atomic
def enroll(actor,org_id,plan_id,kind,reference):
    o=org_lock(actor,org_id);p=plan_by_id(plan_id);reference=text(reference,300,12)
    need(kind in ("trial","paid"),"Select trial or paid service.")
    need(not SaasAccount.objects.filter(organization=o).exists(),"Tenant is already enrolled.")
    a=SaasAccount.objects.create(organization=o,reference=reference,created_by=actor,enforced=False)
    t=new_term(actor,a,p,kind,timezone.localdate(),reference)
    mt1.audit(actor,"mt5_account_enroll",o,reason=reference,account_id=a.pk,enforced=False)
    return t

@transaction.atomic
def renew(actor,org_id,plan_id,reference):
    o,a=account_lock(actor,org_id);p=plan_by_id(plan_id);reference=text(reference,300,12)
    today=timezone.localdate();last=a.terms.order_by("-ends_before","-pk").first()
    need(not last or last.starts_on<=today,"A future renewal is already scheduled.")
    starts=max(today,last.ends_before) if last else today
    return new_term(actor,a,p,"paid",starts,reference)

@transaction.atomic
def change_control(actor,org_id,action,reason):
    o,a=account_lock(actor,org_id);reason=text(reason,300,12)
    old={"state":a.state,"enforced":a.enforced}
    usable=status(a,ignore_suspension=True)[0] in ("Trial","Active")
    if action=="enable":
        need(not a.enforced and a.state=="enabled" and usable,"Enforcement requires a current paid or trial term.")
        a.enforced=True
    elif action=="suspend":
        need(a.enforced and a.state=="enabled","Enable enforcement before suspension.")
        a.state="suspended"
    elif action=="reactivate":
        need(a.enforced and a.state=="suspended" and usable,"Reactivation requires a current paid or trial term.")
        a.state="enabled"
    elif action=="monitor":
        need(a.enforced and a.state=="enabled","Reactivate a suspended account before disabling enforcement.")
        a.enforced=False
    else:raise ValidationError("Unsupported subscription control action.")
    a.save(update_fields=["state","enforced"])
    mt1.audit(actor,"mt5_control_"+action,o,reason=reason,previous=old,state=a.state,enforced=a.enforced)
    return a

def invoice_lock(a,invoice_id):
    try:return SaasInvoice.objects.select_related("currency","term").select_for_update(of=("self",)).get(pk=invoice_id,term__account=a)
    except (SaasInvoice.DoesNotExist,ValueError,TypeError):raise ValidationError("Select an invoice belonging to this tenant.")

@transaction.atomic
def receipt(actor,org_id,invoice_id,currency,amount,received_on,reference,reason):
    o,a=account_lock(actor,org_id);inv=invoice_lock(a,invoice_id)
    reference=text(reference,160).upper();reason=text(reason,300,12);on=day(received_on)
    need(not reference.startswith("FLW-LIVE-"),"Provider receipt references are reserved for verified automated payments.")
    need(currency==inv.currency_id,"Receipt currency must match the invoice currency.")
    need(inv.issued_on<=on<=timezone.localdate(),"Receipt date must be from invoice issue through today.")
    need(not inv.receipts.filter(received_on__gt=on).exists(),"Evidence date must not precede existing later-dated entries.")
    need(not SaasReceipt.objects.filter(reference=reference).exists(),"Receipt reference is already recorded.")
    v=money(amount,inv.currency);need(v<=inv.total-net_paid(inv),"Receipt exceeds the outstanding invoice amount.")
    r=SaasReceipt.objects.create(invoice=inv,amount=v,reference=reference,received_on=on,reason=reason,created_by=actor)
    mt1.audit(actor,"mt5_receipt_record",o,reason=reason,invoice_id=inv.pk,receipt_id=r.pk,currency=inv.currency_id,amount=str(v))
    return r

@transaction.atomic
def reverse_receipt(actor,org_id,receipt_id,received_on,reference,reason):
    o,a=account_lock(actor,org_id);reference=text(reference,160).upper();reason=text(reason,300,12);on=day(received_on)
    try:original=SaasReceipt.objects.select_related("invoice").get(pk=receipt_id,invoice__term__account=a,amount__gt=0,reverses__isnull=True)
    except (SaasReceipt.DoesNotExist,ValueError,TypeError):raise ValidationError("Select an original receipt belonging to this tenant.")
    inv=invoice_lock(a,original.invoice_id)
    need(original.received_on<=on<=timezone.localdate(),"Reversal date must follow the receipt and not be future-dated.")
    need(not inv.receipts.filter(received_on__gt=on).exists(),"Evidence date must not precede existing later-dated entries.")
    need(not SaasReceipt.objects.filter(Q(reverses=original)|Q(reference=reference)).exists(),"Receipt was reversed or reference already recorded.")
    need(net_paid(inv)>=original.amount,"Recorded receipts would become negative.")
    r=SaasReceipt.objects.create(invoice=inv,amount=-original.amount,reference=reference,received_on=on,reverses=original,reason=reason,created_by=actor)
    mt1.audit(actor,"mt5_receipt_reverse",o,reason=reason,invoice_id=inv.pk,original_receipt_id=original.pk,reversal_id=r.pk,currency=inv.currency_id,amount=str(r.amount))
    return r

def module_for_permission(app,model,codename):
    if app=="banking":return "finance"
    if app=="enterprise":
        if model in CORE:return "core" if codename.startswith("view_") else "administration"
        if model in HR:return "hr"
        if model.startswith("workflow"):return "workflow"
        return "administration"
    if app=="webroaster":
        for values,module in ((HR,"hr"),(OPS,"operations"),(FIN,"finance"),(PROC,"procurement"),(ASSETS,"assets"),(CLIENTS,"clients")):
            if model in values:return module
        return "other"
    return None

def denied_organizations(module,on=None):
    """Reusable SQL scope exclusion. Legacy and monitoring tenants are untouched."""
    on=on or timezone.localdate()
    terms=SaasTerm.objects.filter(starts_on__lte=on,ends_before__gt=on)
    conflicts=terms.order_by().values("account_id").annotate(n=Count("pk")).filter(n__gt=1).values("account_id")
    allowed=terms.filter(account__state="enabled").exclude(account_id__in=Subquery(conflicts))
    if module!="core":
        allowed=allowed.filter(plan__modules__contains=[module]) if module in MODULES else allowed.none()
    # Use dated signed receipt evidence; never infer payment from invoice issue.
    net=Coalesce(Sum("invoice__receipts__amount",filter=Q(invoice__receipts__received_on__lte=on)),Value(ZERO),output_field=DecimalField(max_digits=24,decimal_places=4))
    allowed=allowed.annotate(net=net).filter(Q(kind="trial")|Q(kind="paid",invoice__total__isnull=False,net=F("invoice__total")))
    return SaasAccount.objects.filter(enforced=True).exclude(pk__in=Subquery(allowed.order_by().values("account_id"))).order_by().values("organization_id")

def permits(org_id,module):
    return not denied_organizations(module).filter(organization_id=org_id).exists()
def require_module(org_id,module):
    if not permits(org_id,module):raise PermissionDenied("Subscription access unavailable. Contact your tenant administrator or view subscription billing.")
def subscribed(org_id):
    return SaasAccount.objects.filter(organization_id=org_id).exists()

def invoice_rows(account):
    return [invoice_state(v) for v in SaasInvoice.objects.filter(term__account=account).select_related("currency","term__plan")[:100]]

def portfolio_totals():
    # Lifetime issued amounts and dated net receipt evidence; separate currency
    # buckets, no exchange-rate mixing and no claim of revenue recognition.
    today=timezone.localdate()
    invoices=SaasInvoice.objects.filter(issued_on__lte=today)
    rows=invoices.order_by().values("currency_id").annotate(billed=Sum("total"),count=Count("pk"))
    paid={r["invoice__currency_id"]:r["paid"] for r in SaasReceipt.objects.filter(received_on__lte=today).order_by().values("invoice__currency_id").annotate(paid=Sum("amount"))}
    overdue_rows=invoices.filter(due_on__lt=today).order_by().values("currency_id").annotate(billed=Sum("total"))
    overdue_paid={r["invoice__currency_id"]:r["paid"] for r in SaasReceipt.objects.filter(invoice__due_on__lt=today,received_on__lte=today).order_by().values("invoice__currency_id").annotate(paid=Sum("amount"))}
    overdue={r["currency_id"]:r["billed"]-overdue_paid.get(r["currency_id"],ZERO) for r in overdue_rows}
    return [dict(r,paid=paid.get(r["currency_id"],ZERO),outstanding=r["billed"]-paid.get(r["currency_id"],ZERO),overdue=overdue.get(r["currency_id"],ZERO)) for r in rows]
