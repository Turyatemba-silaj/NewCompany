"""Organization-scoped FIN.1 accounting workspace with explicit action permissions."""
from datetime import date
from decimal import Decimal
from django.core.exceptions import PermissionDenied,ValidationError
from django.db import IntegrityError
from django.core.paginator import Paginator
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import HttpResponse
from django.shortcuts import render,redirect
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods
from webroaster import fin1_services as service
from webroaster.models.fin1 import FinPeriod,FinAccount,FinJournal,FinAuditEvidence
from webroaster.executive_management_report import private
from webroaster.integrated_financial_reports import financial_organizations
from webroaster.fin1_statements import digest

from webroaster.fin1_statements import MEASURES

def blocks(snap):
    return [{"name":name,"rows":[(label,Decimal(snap["totals"][key])) for key,label in fields]} for name,fields in MEASURES]

def payload(p,snap,organization,audit):
    sections=[]
    for n,block in enumerate(blocks(snap),1):
        rows=[dict(label=label,source="Approved FIN.1 journal ledger",basis="Exact selected closed accounting period; UGX",value=value,unit="UGX",status="Available",detail="") for label,value in block["rows"]]
        sections.append(dict(code="ledger"+str(n),name=block["name"],metrics=rows,available=len(rows),restricted=0,unconnected=0))
    note=("Management-approved ledger statement. Audit report authenticity and audit conclusions are not validated by SECURE360. "
          "Snapshot SHA256: "+p.snapshot_sha256+". Supporting notes appear in the disclosures section.")
    disclosure_rows=[]
    for label,value in (("Opening balance evidence",p.opening_reason),("Period-close reconciliation",p.close_reason),("Accounting policies and notes",p.notes),("Finance close decision",p.close_decision_reason)):
        for n in range(0,len(value),500):
            disclosure_rows.append(dict(label=label+(" — part "+str(n//500+1) if len(value)>500 else ""),source="Management close record",basis=value[n:n+500],value="Recorded",unit="",status="Available",detail="Human-supplied evidence reference; not audit assurance."))
    sections.append(dict(code="disclosures",name="Accounting notes and supporting disclosures",metrics=disclosure_rows,available=len(disclosure_rows),restricted=0,unconnected=0))
    if audit:note+=" External report registered: "+audit.get_opinion_display()+"; report SHA256: "+audit.report_sha256+"."
    rows=[(r["code"],r["name"],Decimal(r["opening_debit"]),Decimal(r["opening_credit"]),Decimal(r["debit"]),Decimal(r["credit"]),Decimal(r["closing_debit"]),Decimal(r["closing_credit"])) for r in snap["trial_balance"]]
    return dict(title="Finalized financial statements",section_label="report sections",organization=organization.name,organization_id=organization.pk,
        start=p.start.isoformat(),end=p.end.isoformat(),generated=p.closed_at.isoformat(),sections=sections,actions=[],
        note=note,coverage=dict(departments=len(sections),available=sum(d["available"] for d in sections),restricted=0,unconnected=0),
        detail=dict(status="Available",headers=["Account code","Account","Opening debit UGX","Opening credit UGX","Movement debit UGX","Movement credit UGX","Closing debit UGX","Closing credit UGX"],rows=rows,truncated=False))

def ident(s):
    if not str(s).isascii() or not str(s).isdecimal() or len(str(s))>18:raise ValidationError("Invalid record identifier.")
    return int(s)

def dates(s):
    try:return date.fromisoformat(s)
    except (TypeError,ValueError):raise ValidationError("Invalid date.")
def home(org,p=None):
    return reverse("s360_fin1")+"?organization_id="+str(org)+("&period="+str(p) if p else "")

@never_cache
@login_required
@require_http_methods(["GET","POST"])
def ledger(request):
    user=request.user
    orgs=service.organizations(user)
    if not orgs:
        if not financial_organizations(user):raise PermissionDenied("FIN.1 ledger authorization required.")
        return private(render(request,"webroaster/fin1_ledger.html",{"access_required":True}))
    if set(request.GET)-{"organization_id","period","journal","format","page"} or any(len(request.GET.getlist(k))!=1 for k in request.GET):raise PermissionDenied("Unexpected or repeated ledger filter.")
    raw=request.GET.get("organization_id")
    try:selected=next((o for o in orgs if o.pk==ident(raw)),None) if raw else (orgs[0] if len(orgs)==1 else None)
    except ValidationError:raise PermissionDenied("Invalid organization.")
    if raw and selected is None:raise PermissionDenied("Organization outside ledger scope.")
    if selected is None:
        if request.method=="POST" or request.GET.get("format"):raise PermissionDenied("Select authorized organization.")
        return private(render(request,"webroaster/fin1_ledger.html",{"organizations":orgs}))
    org=selected.pk
    service.require_access(user,org)
    periods=FinPeriod.objects.filter(organization=selected).order_by("-end")
    raw_p=request.GET.get("period")
    try:p=service.get_period(org,ident(raw_p)) if raw_p else periods.first()
    except ValidationError:raise PermissionDenied("Invalid period.")
    if request.method=="POST":
        f=request.POST
        try:
            action=f.get("action")
            if action=="account":
                service.create_account(user,org,f.get("code"),f.get("name"),f.get("category"),f.get("cash")=="on")
            elif action=="period":
                p=service.create_period(user,org,dates(f.get("start")),dates(f.get("end")),f.get("basis"),f.get("reason"))
            elif not p:raise ValidationError("Select a period.")
            elif action=="journal":
                arrays=[f.getlist(k) for k in ("account","debit","credit","flow")]
                if len(set(map(len,arrays)))!=1 or len(arrays[0])>100:raise ValidationError("Invalid journal line input.")
                lines=[(ident(a),d,c,flow) for a,d,c,flow in zip(*arrays) if a]
                service.create_journal(user,org,p.pk,dates(f.get("date")),f.get("kind"),f.get("reference"),f.get("source_type"),f.get("source_ref"),f.get("memo"),lines)
            elif action in ("post","reject"):
                service.decide_journal(user,org,p.pk,ident(f.get("journal")),action=="post",f.get("reason"))
            elif action=="request_close":
                service.request_close(user,org,p.pk,f.get("reason"),f.get("notes"))
            elif action in ("close","return"):
                service.decide_close(user,org,p.pk,action=="close",f.get("reason"))
            elif action=="audit":
                upload=request.FILES.get("report")
                if not upload or upload.size>10*1024*1024:raise ValidationError("Select a signed external audit PDF, maximum 10 MB.")
                service.record_audit(user,org,p.pk,f.get("firm"),f.get("auditor"),dates(f.get("issued_on")),f.get("opinion"),f.get("verification"),f.get("statement_sha",""),upload.read())
            else:raise PermissionDenied("Unsupported FIN.1 action.")
        except ValidationError as exc:messages.error(request,"; ".join(exc.messages))
        except IntegrityError:messages.error(request,"Ledger integrity or duplicate record rejected. No partial entry saved.")
        else:messages.success(request,"FIN.1 action recorded.")
        return redirect(home(org,p.pk if p else None))
    accounts=FinAccount.objects.filter(organization=selected).order_by("code")
    snap=None;notice="";audit=None;entries=[];journal=None
    if p:
        entries=Paginator(p.journals.filter(organization=selected).select_related("created_by","decided_by").order_by("-date","-pk"),100).get_page(request.GET.get("page",1))
        try:
            if p.state=="closed":snap=service.verified_snapshot(p)
            elif p.state=="review":
                if digest(p.snapshot)!=p.snapshot_sha256 or service.ledger_snapshot(p)!=p.snapshot:raise ValidationError("Close snapshot no longer matches ledger.")
                snap=p.snapshot
            else:snap=service.ledger_snapshot(p)
        except ValidationError as exc:notice="; ".join(exc.messages)
        audit=FinAuditEvidence.objects.filter(period=p).defer("report_pdf").first() if service.allowed(user,org,"webroaster.view_finauditevidence") else None
        if request.GET.get("journal"):
            journal=p.journals.filter(organization=selected,pk=ident(request.GET["journal"])).prefetch_related("lines__account").first()
            if not journal:raise PermissionDenied("Journal outside organization.")
            if any(l.account.organization_id!=org for l in journal.lines.all()):raise PermissionDenied("Journal scope integrity failure.")
    fmt=request.GET.get("format")
    if fmt:
        if not p or p.state!="closed" or not snap:raise PermissionDenied("Export requires verified finalized statements.")
        if fmt=="audit":
            if not audit or audit.statement_sha256!=p.snapshot_sha256:raise PermissionDenied("No matching external audit evidence.")
            import hashlib
            binary=bytes(audit.report_pdf)
            if hashlib.sha256(binary).hexdigest().upper()!=audit.report_sha256:raise PermissionDenied("Audit document integrity failure.")
            response=HttpResponse(binary,content_type="application/pdf");response["Content-Disposition"]='attachment; filename="SECURE360_external_audit.pdf"'
        elif fmt in ("pdf","xlsx","ledger_xlsx"):
            from webroaster.executive_report_exports import pdf_bytes,xlsx_bytes
            data=payload(p,snap,selected,audit)
            if fmt=="ledger_xlsx":
                lines=p.journals.filter(organization=selected,state="posted").prefetch_related("lines__account").order_by("date","pk")
                schedule=[]
                for j in lines:
                    for l in j.lines.all():
                        if l.account.organization_id!=org:raise PermissionDenied("Journal scope integrity failure.")
                        schedule.append((j.date,j.reference,j.source_type,j.source_ref,l.account.code,l.account.name,l.debit,l.credit,l.cash_flow))
                        if len(schedule)>50000:return private(HttpResponse("Journal export exceeds 50,000 lines. Use a bounded workpaper.",status=400))
                data["title"]="Posted general ledger — finalized period"
                data["detail"]={"status":"Available","headers":["Date","Journal","Source","Source ref","Account code","Account","Debit UGX","Credit UGX","Cash flow"],"rows":schedule,"truncated":False}
            response=HttpResponse(pdf_bytes(data) if fmt=="pdf" else xlsx_bytes(data),content_type="application/pdf" if fmt=="pdf" else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
            response["Content-Disposition"]='attachment; filename="SECURE360_finalized_statements_'+p.end.isoformat()+'.'+('xlsx' if fmt=='ledger_xlsx' else fmt)+'"'
        else:raise PermissionDenied("Unsupported format.")
        service.require_access(user,org);return private(response)
    perms={key:service.allowed(user,org,perm,roles) for key,perm,roles in (
        ("account","webroaster.add_finaccount",service.PREP),("period","webroaster.add_finperiod",service.PREP),
        ("journal","webroaster.add_finjournal",service.PREP),("post","webroaster.post_finjournal",service.APPROVE),
        ("review","webroaster.review_finperiod",service.PREP),("close","webroaster.close_finperiod",service.APPROVE),
        ("audit","webroaster.record_finauditevidence",service.AUDIT))}
    service.require_access(user,org)
    return private(render(request,"webroaster/fin1_ledger.html",dict(organizations=orgs,selected=selected,periods=periods,p=p,accounts=accounts,entries=entries,journal=journal,perms=perms,
        blocks=blocks(snap) if snap else [],snapshot=snap,notice=notice,audit=audit,audit_visible=service.allowed(user,org,"webroaster.view_finauditevidence"),base_url=home(org,p.pk if p else None),source_types=service.SOURCE_TYPES)))
