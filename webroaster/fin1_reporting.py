"""Feed the same exact finalized ledger figures to financial and executive reports."""
from decimal import Decimal
from django.core.exceptions import ValidationError
from webroaster.models.fin1 import FinPeriod,FinAuditEvidence
from webroaster.fin1_services import READ,allowed,verified_snapshot
from webroaster.fin1_statements import MEASURES

def finalized(builder):
    # No draft/overlapping-period totals, no permission expansion, no zero
    # substituted when there is no exact finalized statement.
    if not allowed(builder.user,builder.org.pk) or not builder.can((READ,)):return None
    p=FinPeriod.objects.filter(organization=builder.org,start=builder.start,end=builder.end,state="closed").first()
    if not p:return None
    try:return p,verified_snapshot(p)
    except ValidationError:return None

def append_statements(builder):
    result=finalized(builder)
    if not result:return False
    p,snap=result
    for name,fields in MEASURES:
        for key,label in fields:
            builder.add(label,"Finalized FIN.1 ledger",name+" | Exact closed accounting period; management approved, not audit assurance",(READ,),lambda key=key:Decimal(snap["totals"][key]),"UGX")
    builder.add("Finalized statement SHA256","FIN.1 period close","Immutable management-approved snapshot",(READ,),lambda:p.snapshot_sha256)
    # Account-level trial balance and supporting statement notes are in the
    # separately authorized ledger workspace / final statement exports.
    return True

def append_audit(builder):
    result=finalized(builder)
    if not result:return False
    p,snap=result
    if not allowed(builder.user,builder.org.pk,"webroaster.view_finauditevidence") or not builder.can(("webroaster.view_finauditevidence",)):return False
    a=FinAuditEvidence.objects.filter(period=p,statement_sha256=p.snapshot_sha256).defer("report_pdf").first()
    if not a:return False
    # Only a registered human-supplied opinion, not software certification.
    builder.add("External auditor's recorded opinion","FIN.1 audit register","Signed report registered by authorized recorder; authenticity not independently verified by software",(READ,),lambda:a.get_opinion_display())
    builder.add("External audit document SHA256","FIN.1 audit register","Digest recorded for exact finalized statement",(READ,),lambda:a.report_sha256)
    return True
