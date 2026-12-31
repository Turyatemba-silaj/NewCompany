"""FIN.1 transactional boundaries; no automatic posting or permission grants."""
import hashlib,re
from datetime import timedelta,date
from decimal import Decimal,InvalidOperation
from django.core.exceptions import PermissionDenied,ValidationError
from django.db import transaction
from django.utils import timezone
from enterprise.models import Organization
from enterprise.scoped_queries import eligible_grants
from webroaster.models.fin1 import FinAccount,FinPeriod,FinJournal,FinLine,FinAuditEvidence
from webroaster.fin1_statements import build_statements,digest

READ="webroaster.view_finperiod"
PREP=("SECURE360 | Finance Officer","SECURE360 | Head of Finance")
APPROVE=("SECURE360 | Head of Finance",)
AUDIT=("SECURE360 | Internal Auditor",)
READ_ROLES=PREP+AUDIT+("SECURE360 | CEO","SECURE360 | General Manager","SECURE360 | System Administrator")
SOURCE_TYPES=("manual","invoice","receipt","supplier_invoice","supplier_payment","expense","payroll","bank")
BASE=("enterprise.view_organization","enterprise.view_department")
def allowed(user,org,permission=READ,roles=READ_ROLES):
    from enterprise.platform_services import support_org,support_read
    if support_org(user) is not None:
        return permission==READ and support_read(user,org,(READ,))
    if not (getattr(user,"is_authenticated",False) and user.is_active and user.is_staff):return False
    qs=eligible_grants(user,permission).filter(organization_id=org,branch__isnull=True,department__isnull=True,role__name__in=roles)
    if not qs.exists():return False
    return all(eligible_grants(user,p).filter(organization_id=org,branch__isnull=True,department__isnull=True).exists() for p in BASE)

def require_access(user,org,permission=READ,roles=READ_ROLES):
    if not allowed(user,org) or not allowed(user,org,permission,roles):raise PermissionDenied("FIN.1 explicit organization-wide permission required.")

def organizations(user):
    from enterprise.platform_services import support_org
    selected=support_org(user)
    if selected is not None:
        return list(Organization.objects.filter(pk=selected,is_active=True,departments__code="FIN",departments__is_active=True).distinct())
    return [o for o in Organization.objects.filter(is_active=True,departments__code="FIN",departments__is_active=True).distinct().order_by("name","pk") if allowed(user,o.pk)]

def fail(cond,msg):
    if not cond:raise ValidationError(msg)

def text(value,limit=400,minlen=1):
    value=str(value or "").strip()
    fail(minlen<=len(value)<=limit,"Required text has invalid length.")
    return value

def decimal(value):
    try:v=Decimal(str(value or "0"))
    except InvalidOperation:raise ValidationError("Invalid monetary amount.")
    fail(v.is_finite() and v>=0 and v<Decimal("1000000000000000000") and v==v.quantize(Decimal(".01")),"Enter a nonnegative amount with up to two decimal places.")
    return v

def lock_org(org):
    return Organization.objects.select_for_update().get(pk=org,is_active=True)

def get_period(org,pk,lock=False):
    q=FinPeriod.objects.filter(organization_id=org)
    if lock:q=q.select_for_update()
    p=q.filter(pk=pk).first()
    if not p:raise PermissionDenied("Period outside organization.")
    return p

@transaction.atomic
def create_period(user,org,start,end,basis,reason):
    require_access(user,org,"webroaster.add_finperiod",PREP);lock_org(org)
    fail(isinstance(start,date) and isinstance(end,date) and start<=end and (end-start).days<=365 and start<=timezone.localdate(),"Invalid accounting period (maximum 366 days; start cannot be future).")
    prior=FinPeriod.objects.filter(organization_id=org).order_by("-end").first()
    if prior:fail(prior.state=="closed" and start==prior.end+timedelta(days=1) and basis=="carry","The next period must follow the last closed period without a gap.")
    else:fail(basis in ("zero","journal"),"Select zero opening or a reconciled opening journal.")
    return FinPeriod.objects.create(organization_id=org,start=start,end=end,opening_basis=basis,opening_reason=text(reason,2000,12),created_by=user)

@transaction.atomic
def create_account(user,org,code,name,category,cash=False):
    require_access(user,org,"webroaster.add_finaccount",PREP);lock_org(org)
    code=text(code,20).upper();fail(bool(re.fullmatch(r"[A-Z0-9_-]+",code)),"Invalid account code.")
    fail(category in ("asset","liability","equity","revenue","expense") and (not cash or category=="asset"),"Invalid account classification.")
    fail(not FinAccount.objects.filter(organization_id=org,code=code).exists(),"Account code already exists.")
    return FinAccount.objects.create(organization_id=org,code=code,name=text(name,160),category=category,cash=bool(cash))

def check_source(user,org,period,kind,ref):
    # A source link confirms scoped record existence and relevant status only,
    # not a particular journal valuation or accounting treatment.
    fail(kind in SOURCE_TYPES,"Unknown transaction source.")
    if kind=="manual":return
    from webroaster.integrated_financial_reports import FinancialBuilder,CLIENT,RECEIPT,AP,EXPENSE,PAYROLL,BANK
    b=FinancialBuilder(user,Organization.objects.get(pk=org),period.start,period.end)
    if not ref.isascii() or not ref.isdecimal() or len(ref)>18:raise ValidationError("Use the actual numeric source record ID.")
    if kind=="invoice":perms,q=CLIENT,b.invoices().filter(invoice_date__range=(period.start,period.end))
    elif kind=="receipt":perms,q=RECEIPT,b.model("webroaster.Payment").filter(invoice_id__in=b.invoices().values("pk"),payment_date__range=(period.start,period.end))
    elif kind=="supplier_invoice":perms,q=AP,b.supplier_invoices().filter(purchase_order__currency__iexact="UGX",status__in=("approved","partially_paid","paid"),invoice_date__range=(period.start,period.end))
    elif kind=="supplier_payment":perms,q=AP,b.model("webroaster.SupplierPayment").filter(supplier_invoice_id__in=b.supplier_invoices().filter(purchase_order__currency__iexact="UGX").values("pk"),payment_status="paid",payment_date__range=(period.start,period.end))
    elif kind=="expense":perms,q=EXPENSE,b.expenses().filter(approval_status="approved",expense_date__range=(period.start,period.end))
    elif kind=="payroll":perms,q=PAYROLL,b.payroll_runs().filter(status__in=("approved","paid"))
    else:perms,q=BANK,b.bank_scope_entries().filter(account__currency__iexact="UGX")
    if not b.can(perms) or not q.filter(pk=int(ref)).exists():raise PermissionDenied("Source record unavailable in permitted organization, period or status.")

def validate_lines(j,lines):
    fail(2<=len(lines)<=100,"Provide 2–100 journal lines.")
    totald=totalc=Decimal("0");transfer=Decimal("0")
    for a,d,c,f in lines:
        fail(a.organization_id==j.organization_id and ((d>0 and c==0) or (c>0 and d==0)),"Journal line invalid or outside organization.")
        if j.kind=="opening":fail(a.category in ("asset","liability","equity") and f=="","Opening balances must use balance sheet accounts only.")
        else:
            fail((a.cash and f in ("operating","investing","financing","transfer")) or (not a.cash and not f),"Classify every cash line; non-cash lines must be unclassified.")
            if f=="transfer":transfer+=d-c
        totald+=d;totalc+=c
    fail(totald==totalc and totald>0 and transfer==0,"Debits and credits must balance; internal cash transfers must net to zero.")

@transaction.atomic
def create_journal(user,org,period_id,entry_date,kind,reference,source_type,source_ref,memo,rows):
    require_access(user,org,"webroaster.add_finjournal",PREP);lock_org(org)
    p=get_period(org,period_id,True);fail(p.state=="open" and p.start<=entry_date<=p.end and entry_date<=timezone.localdate(),"Select an open period and a non-future journal date.")
    fail(kind in ("opening","normal"),"Invalid journal kind.")
    reference=text(reference,100).upper();source_ref=text(source_ref,100).upper() if source_type=="manual" else text(source_ref,100)
    if source_type!="manual":
        fail(source_ref.isascii() and source_ref.isdecimal() and len(source_ref)<=18,"Use the actual numeric source record ID.")
        source_ref=str(int(source_ref))
    if kind=="opening":
        fail(p.opening_basis=="journal" and entry_date==p.start and source_type=="manual" and not p.journals.filter(kind="opening").exclude(state="rejected").exists(),"Opening journal must be unique, manual and on first day.")
    fail(not FinJournal.objects.filter(organization_id=org,reference=reference).exists(),"Duplicate journal reference.")
    fail(not FinJournal.objects.filter(organization_id=org,source_type=source_type,source_ref=source_ref).exclude(state="rejected").exists(),"Source record already reserved or posted.")
    check_source(user,org,p,source_type,source_ref)
    j=FinJournal(organization_id=org,period=p,date=entry_date,kind=kind,reference=reference,source_type=source_type,source_ref=source_ref,memo=text(memo,2000,8),created_by=user)
    lines=[]
    for pk,d,c,f in rows:
        a=FinAccount.objects.filter(organization_id=org,pk=pk).first()
        if not a:raise PermissionDenied("Account outside organization.")
        lines.append((a,decimal(d),decimal(c),f))
    validate_lines(j,lines);j.save()
    FinLine.objects.bulk_create([FinLine(journal=j,account=a,debit=d,credit=c,cash_flow=f) for a,d,c,f in lines])
    return j

@transaction.atomic
def decide_journal(user,org,period_id,journal_id,approve,reason):
    require_access(user,org,"webroaster.post_finjournal",APPROVE);lock_org(org)
    p=get_period(org,period_id,True)
    j=FinJournal.objects.select_for_update().filter(organization_id=org,period=p,pk=journal_id).first()
    if not j:raise PermissionDenied("Journal outside organization.")
    fail(p.state=="open" and j.state=="draft" and j.created_by_id!=user.pk,"Another authorized user must decide this pending journal.")
    if approve:
        check_source(user,org,p,j.source_type,j.source_ref)
        validate_lines(j,[(l.account,l.debit,l.credit,l.cash_flow) for l in j.lines.select_related("account")])
    j.state="posted" if approve else "rejected";j.decided_by=user;j.decided_at=timezone.now();j.decision_reason=text(reason,1000,8)
    j.save(update_fields=["state","decided_by","decided_at","decision_reason"]);return j

def ledger_snapshot(p):
    # No unowned, future or unapproved record may enter financial statements.
    # Integrity of historical periods also rechecked.
    q=FinJournal.objects.filter(organization_id=p.organization_id,state="posted",date__lte=p.end).select_related("period").prefetch_related("lines__account").order_by("date","pk")
    records=[]
    for j in q:
        fail(j.period.organization_id==p.organization_id and (j.period_id==p.pk or j.period.state=="closed") and j.period.start<=j.date<=j.period.end and j.decided_by_id and j.decided_at and j.created_by_id!=j.decided_by_id,"Journal history integrity failure.")
        lines=[]
        for l in sorted(j.lines.all(),key=lambda v:v.pk):
            fail(l.account.organization_id==p.organization_id,"Ledger contains out-of-scope account.")
            lines.append(dict(code=l.account.code,name=l.account.name,category=l.account.category,cash=l.account.cash,debit=str(l.debit),credit=str(l.credit),flow=l.cash_flow))
        records.append(dict(id=j.pk,date=j.date.isoformat(),kind=j.kind,reference=j.reference,source_type=j.source_type,source_ref=j.source_ref,memo=j.memo,lines=lines,prepared_by=j.created_by_id,approved_by=j.decided_by_id,approved_at=j.decided_at.isoformat(),decision_reason=j.decision_reason))
    try:result=build_statements({"start":p.start.isoformat(),"end":p.end.isoformat()},records)
    except ValueError as exc:raise ValidationError(str(exc))
    result.update(organization_id=p.organization_id,period_id=p.pk,opening_basis=p.opening_basis,opening_reason=p.opening_reason,notes=p.notes,close_reason=p.close_reason)
    return result

def verified_snapshot(period):
    fail(period.state=="closed" and bool(period.snapshot) and digest(period.snapshot)==period.snapshot_sha256,"Closed statement integrity not established.")
    fail(ledger_snapshot(period)==period.snapshot,"Posted ledger differs from closed statement.")
    return period.snapshot

@transaction.atomic
def request_close(user,org,pk,reason,notes):
    require_access(user,org,"webroaster.review_finperiod",PREP);lock_org(org)
    p=get_period(org,pk,True);fail(p.state=="open" and p.end<=timezone.localdate(),"Period must be open and have reached its closing date.")
    fail(not p.journals.filter(state="draft").exists(),"Decide all pending journals before closing.")
    if p.opening_basis=="journal":fail(p.journals.filter(kind="opening",state="posted").count()==1,"Reconciled opening journal required.")
    if p.opening_basis=="zero":fail(not p.journals.filter(kind="opening",state="posted").exists(),"Opening basis contradiction.")
    p.close_reason=text(reason,4000,20);p.notes=text(notes,12000,20)
    p.snapshot=ledger_snapshot(p);p.snapshot_sha256=digest(p.snapshot);p.review_by=user;p.review_at=timezone.now();p.state="review"
    p.save(update_fields=["close_reason","notes","snapshot","snapshot_sha256","review_by","review_at","state"]);return p

@transaction.atomic
def decide_close(user,org,pk,approve,reason):
    require_access(user,org,"webroaster.close_finperiod",APPROVE);lock_org(org)
    p=get_period(org,pk,True);fail(p.state=="review" and p.review_by_id!=user.pk and p.created_by_id!=user.pk,"An independently authenticated finance approver is required.")
    p.close_decision_reason=text(reason,1000,8)
    if approve:
        fail(digest(p.snapshot)==p.snapshot_sha256 and ledger_snapshot(p)==p.snapshot,"Close snapshot integrity failure.")
        p.state="closed";p.closed_by=user;p.closed_at=timezone.now()
        p.save(update_fields=["state","closed_by","closed_at","close_decision_reason"])
    else:
        p.state="open";p.snapshot={};p.snapshot_sha256="";p.review_by=None;p.review_at=None;p.close_reason="";p.notes=""
        p.save(update_fields=["state","snapshot","snapshot_sha256","review_by","review_at","close_reason","notes","close_decision_reason"])
    return p

@transaction.atomic
def record_audit(user,org,pk,firm,auditor,issued,opinion,verification,statement_sha,report):
    require_access(user,org,"webroaster.record_finauditevidence",AUDIT);lock_org(org)
    p=get_period(org,pk,True);verified_snapshot(p)
    fail(user.pk not in (p.created_by_id,p.review_by_id,p.closed_by_id),"Separate audit evidence recorder required.")
    fail(not FinAuditEvidence.objects.filter(period=p).exists(),"Audit evidence already registered.")
    fail(statement_sha.upper()==p.snapshot_sha256 and p.end<=issued<=timezone.localdate(),"Audit report must identify this finalized statement and valid issue date.")
    fail(opinion in ("unmodified","qualified","adverse","disclaimer"),"Enter the opinion actually issued by the external auditor.")
    fail(isinstance(report,bytes) and 8<=len(report)<=10*1024*1024 and report.startswith(b"%PDF-"),"Supply actual signed external report as PDF (maximum 10 MB).")
    return FinAuditEvidence.objects.create(period=p,recorded_by=user,firm=text(firm,200),auditor=text(auditor,200),issued_on=issued,opinion=opinion,verification=text(verification,4000,30),statement_sha256=p.snapshot_sha256,report_sha256=hashlib.sha256(report).hexdigest().upper(),report_pdf=report)
