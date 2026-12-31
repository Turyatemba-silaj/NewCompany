"""MT.4 read-only portfolio management reporting using existing scoped report services.

This is not a legal consolidation or ledger translation. Independent tenants never
gain access to one another. Existing source currency is not changed by localization.
"""
from collections import defaultdict
from contextlib import nullcontext
from decimal import Decimal, ROUND_HALF_UP, localcontext
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Sum, Count
from django.db.models.functions import Upper, Trim
from django.utils import timezone
from enterprise import platform_services as mt1
from enterprise.localization_models import LocalizationCurrency, TenantLocalization, TenantExchangeRate
from enterprise.models import Organization
from webroaster.executive_management_report import ReportBuilder, executive_organizations, permitted
from webroaster.integrated_financial_reports import FinancialBuilder, financial_organizations, BANK, PO

MAX_ORGS=12
MAX_CURRENCIES=50
NOTE=("Authorized portfolio management snapshot; not a legal group, statutory consolidation or independent audit. "
      "No elimination of intercompany transactions, ownership adjustments or accounting-period translation. "
      "Legacy amounts explicitly reported in UGX remain UGX even when the tenant localization base differs. "
      "Selected money metrics use exact dated tenant FX references at the report end date for management comparison only; "
      "the underlying source amounts and period ledgers are not altered. No estimated/stale rate fallback. "
      "Each source-currency bucket is rounded to the target minor units, then displayed amounts are summed. "
      "Totals are withheld if any selected member is restricted, unavailable or has missing FX. "
      "Current-state counts remain current-state, not historical closing snapshots. "
      "Measures overlap; never add them together. Native detail retains the existing report basis and source currency.")
# Only metrics with a common measurement basis and disjoint tenant ownership
# are summed across selected entities. Exact section/label contracts avoid
# selecting similarly named but different calculations.
SPECS=(
    ("MGT","Active workforce",""),
    ("HR","Employees hired in period",""),
    ("OPS","Active sites",""),
    ("OPS","Pending recorded shifts",""),
    ("OPS","Verified recorded shifts",""),
    ("OPS","Rejected recorded shifts",""),
    ("OPS","Verified eligible employee-days","days"),
    ("FIN","Issued client invoice value","UGX"),
    ("FIN","Recorded client receipts","UGX"),
    ("FIN","Client outstanding (positive balances)","UGX"),
    ("FIN","Approved client-linked expenses","UGX"),
    ("FIN","Approved/paid run gross","UGX"),
    ("FIN","Approved/paid run net","UGX"),
    ("FIN","Supplier outstanding (positive balances)","UGX"),
    ("FIN","Complete recorded UGX closing bank balance","UGX"),
)
MULTI_SPECS=(
    ("Imported net bank movement by recorded currency","Bank account / statement / entry","Entry date; signed imported movement, including possible transfers; not a statement of cash flows."),
    ("Issued purchase orders by recorded currency","Owned supplier / purchase order","Order date; excludes draft/cancelled; face value, not expense or payment."),
)
KEYS=tuple(x[1] for x in SPECS)+tuple(x[0] for x in MULTI_SPECS)
def deny(ok,message="Portfolio report authorization required."):
    if not ok:raise PermissionDenied(message)
def require(ok,message):
    if not ok:raise ValidationError(message)

def scope(user):
    kind=mt1.managed_kind(user)
    if kind=="platform":
        mt1.require_platform(user)
        return kind,list(Organization.objects.filter(is_active=True).order_by("name","pk"))
    if kind=="tenant":
        t=mt1.require_tenant(user)
        # Tenant administrator can never select any other organization.
        return kind,[o for o in executive_organizations(user) if o.pk==t.organization_id]
    return "executive",executive_organizations(user)

def selection(raw,allowed):
    deny(len(raw)<=MAX_ORGS and len(raw)==len(set(raw)),"Invalid or duplicate organization selection.")
    ids=[]
    for x in raw:
        deny(isinstance(x,str) and x.isascii() and x.isdecimal() and len(x)<=18 and x==str(int(x)) and int(x)>0,"Invalid organization selection.")
        ids.append(int(x))
    by_id={o.pk:o for o in allowed}
    deny(all(i in by_id for i in ids),"Organization outside authorized portfolio.")
    # Stable ordering makes repeated reports deterministic.
    return [o for o in allowed if o.pk in ids]

def cutoff_profile(org,on):
    return TenantLocalization.objects.filter(organization=org,effective_from__lte=on).select_related("country","base_currency").first()

def quote_leg(profile,code,on):
    if code==profile.base_currency_id:return Decimal(1),None
    r=TenantExchangeRate.objects.filter(profile=profile,quote_currency_id=code,rate_date=on).first()
    if r is None or not r.quote_per_base.is_finite() or r.quote_per_base<=0:
        return None,None
    return r.quote_per_base,r

def rate_for(profile,source,target,on):
    """Target units per one source unit, with explicit quote provenance.

    Identity uses no rate. Direct, inverse and same-profile cross conversions
    require precisely the selected cutoff date. No other tenant or date is read.
    """
    if source==target:return Decimal(1),"Same recorded currency; no exchange rate applied."
    if profile is None:return None,"No localization profile effective at the cutoff."
    a,ar=quote_leg(profile,source,on);b,br=quote_leg(profile,target,on)
    missing=[]
    if a is None:missing.append(source)
    if b is None:missing.append(target)
    if missing:return None,"Missing exact "+on.isoformat()+" quote(s) to "+profile.base_currency_id+": "+", ".join(missing)+"."
    with localcontext() as ctx:
        ctx.prec=60
        result=b/a
    quotes=[]
    for r in (ar,br):
        if r is not None:
            quotes.append(f"{r.quote_currency_id} per {profile.base_currency_id} = {r.quote_per_base} (rate #{r.pk}; {r.rate_date}; {r.reference})")
    return result,"Target/source ratio at "+on.isoformat()+"; "+ "; ".join(quotes)+"."

def translate(value,source,target,profile,on,currencies):
    if source not in currencies:return None,"Unregistered or missing source currency; no conversion."
    rate,note=rate_for(profile,source,target,on)
    if rate is None:return None,note
    with localcontext() as ctx:
        ctx.prec=80
        v=(Decimal(value)*rate).quantize(Decimal(1).scaleb(-currencies[target].minor_units),rounding=ROUND_HALF_UP)
    return v,note

def row(label,source,basis,value=None,unit="",status="Available",detail=""):
    return {"label":label,"source":source,"basis":basis,"value":value if status=="Available" else None,"unit":unit,"status":status,"detail":detail}

def section(code,name,rows):
    return {"code":code,"name":name,"metrics":rows,
        "available":sum(r["status"]=="Available" for r in rows),
        "restricted":sum(r["status"]=="Restricted" for r in rows),
        "unconnected":sum(r["status"] not in ("Available","Restricted") for r in rows)}

def native_measure(sections,code,label,unit):
    matches=[r for d in sections if d["code"]==code for r in d["metrics"] if r["label"]==label]
    if len(matches)!=1:
        return row(label,"Existing executive report","Metric must be uniquely mapped",unit=unit,status="Not connected",detail="Required active department or source is absent or ambiguous.")
    source=dict(matches[0])
    if source["unit"]!=unit:
        return row(label,source["source"],source["basis"],unit=unit,status="Unavailable",detail="Source unit differs from the group metric contract.")
    return source

def convert_measure(native,profile,target,on, currencies):
    r=dict(native)
    unit=r["unit"]
    if unit not in currencies:
        return r   # Non-monetary measures; only predeclared units ("", "days").
    r["unit"]=target
    if r["status"]!="Available" or r["value"] is None:
        return r
    amount=r["value"]
    converted,reason=translate(amount,unit,target,profile,on,currencies)
    r.update(value=converted,status="Available" if converted is not None else "Unavailable",
             detail=f"Native {unit} {amount}; "+reason)
    return r

def multicurrency(user,org,start,end,profile,target,currencies):
    """Explicit-currency financial sources; do not infer currency from country."""
    empty=[]
    if org.pk not in {o.pk for o in financial_organizations(user)}:
        for label,source,basis in MULTI_SPECS:
            empty.append(row(label,source,basis,unit=target,status="Restricted",detail="Financial reporting scope required."))
        return empty,[]
    b=FinancialBuilder(user,org,start,end)
    definitions=(
        (MULTI_SPECS[0],BANK,lambda:b.bank_scope_entries(),"account__currency","amount"),
        (MULTI_SPECS[1],PO,lambda:b.po().filter(order_date__range=(start,end)).exclude(status__in=("draft","cancelled")),"currency","total_amount"),
    )
    totals=[];native=[]
    for (label,source,basis),perms,query,field,amount_field in definitions:
        if not b.can(perms):
            totals.append(row(label,source,basis,unit=target,status="Restricted",detail="Required source read permissions are absent."));continue
        groups=list(query().order_by().annotate(mt4_currency=Upper(Trim(field))).values("mt4_currency").annotate(amount=Sum(amount_field),records=Count("pk")).order_by("mt4_currency")[:MAX_CURRENCIES+1])
        if len(groups)>MAX_CURRENCIES:
            totals.append(row(label,source,basis,unit=target,status="Unavailable",detail="Source currency catalogue exceeds bounded report limit."));continue
        values=[];missing=[]
        for g in groups:
            code=g["mt4_currency"] or ""
            v=g["amount"]
            display_code=code if code in currencies else "Unknown"
            if v is None:
                native.append(row(label+" — "+display_code,source,basis,unit=display_code,status="Unavailable",detail="Missing amount."));missing.append(display_code);continue
            native.append(row(label+" — "+display_code,source,basis,v,display_code,detail=f"{g['records']} matching source records."))
            n,reason=translate(v,code,target,profile,end,currencies)
            native.append(row(label+" — "+display_code+" translated",source,basis,n,target,"Available" if n is not None else "Unavailable",reason))
            if n is None:missing.append(display_code)
            else:values.append(n)
        with localcontext() as ctx:
            ctx.prec=80
            summed=sum(values,Decimal(0))
        totals.append(row(label,source,basis,summed,target,"Unavailable" if missing else "Available",
                          "Missing translation: "+", ".join(missing) if missing else
                          ("All recorded currency buckets translated; see native breakdown." if groups else "No matching scoped source records.")))
    deny(org.pk in {o.pk for o in financial_organizations(user)} and permitted(user,org.pk,tuple(sorted(b.used_permissions))),"Financial scope changed.")
    return totals,native

def tenant_data(user,org,kind,start,end,target,currencies):
    # Each platform read separately enters the existing audited support context,
    # and never obtains a durable organization grant.
    with (mt1.support_context(user,org.pk,"mt4_group_report") if kind=="platform" else nullcontext()):
        p=cutoff_profile(org,end)
        report=None
        if org.pk in {o.pk for o in executive_organizations(user)}:
            report=ReportBuilder(user,org,start,end).build()
        details=report["sections"] if report else []
        if not any(d["code"]=="FIN" for d in details) and org.pk in {o.pk for o in financial_organizations(user)}:
            fin=FinancialBuilder(user,org,start,end).build()
            details=list(details)+[section("FIN","Finance and Accounting",[m for d in fin["sections"] for m in d["metrics"]])]
        summary=[];native_rows=[]
        for code,label,unit in SPECS:
            native=native_measure(details,code,label,unit)
            if unit in currencies:
                native_rows.append(native)
                summary.append(convert_measure(native,p,target,end,currencies))
            else:summary.append(native)
        additional,breakdown=multicurrency(user,org,start,end,p,target,currencies)
        summary.extend(additional);native_rows.extend(breakdown)
        d={
            "org":org,"country_code":p.country_id if p else "Unconfigured",
            "country_name":p.country.name if p else "Unconfigured country",
            "base":p.base_currency_id if p else "Unconfigured",
            "profile_id":p.pk if p else None,
            "summary":summary,"native":native_rows,
            "details":details,
            "actions":report["actions"] if report else [],
        }
        return d

def aggregate(members,target,currencies):
    totals=[]
    for label in KEYS:
        source=[next(r for r in d["summary"] if r["label"]==label) for d in members]
        units={r["unit"] for r in source}
        have=[r for r in source if r["status"]=="Available" and r["value"] is not None]
        status="Available"
        if any(r["status"]=="Restricted" for r in source):status="Restricted"
        elif len(have)!=len(members) or len(units)!=1:status="Unavailable"
        with localcontext() as ctx:
            ctx.prec=80
            value=sum((r["value"] for r in have),Decimal(0) if source[0]["unit"] in currencies else 0) if status=="Available" else None
        detail=f"{len(have)} of {len(members)} selected organizations available."
        if status!="Available":detail+=" Total withheld; unavailable inputs are not zero."
        totals.append(row(label,"Scoped entity reports",source[0]["basis"],value,source[0]["unit"],status,detail))
    return totals

def report(user,chosen,start,end,target):
    kind,allowed=scope(user)
    ids=[str(o.pk) for o in chosen]
    orgs=selection(ids,allowed)
    deny(bool(orgs),"Select at least one organization.")
    require(start<=end<=timezone.localdate() and (end-start).days<=365,"Select a historical period of up to 366 days.")
    currencies={c.pk:c for c in LocalizationCurrency.objects.all()}
    require(target in currencies,"Select a registered presentation currency.")
    require("UGX" in currencies,"Native UGX reference is missing.")
    data=[tenant_data(user,org,kind,start,end,target,currencies) for org in orgs]
    # Recheck every selected entry scope after collecting results.
    current_kind,current=scope(user)
    deny(kind==current_kind and set(ids)<={str(o.pk) for o in current},"Portfolio authorization changed.")
    group=aggregate(data,target,currencies)
    sections=[section("GROUP","Selected organizations — summary",group)]
    by_country=defaultdict(list)
    for d in data:by_country[d["country_code"]].append(d)
    for code,members in sorted(by_country.items()):
        sections.append(section("COUNTRY-"+code,members[0]["country_name"]+" — selected organizations",aggregate(members,target,currencies)))
    metadata=[]
    for d in data:
        org=d["org"]
        metadata.append(row(org.name,"MT.2 localization profile","Cutoff date "+end.isoformat(),d["country_name"],detail=f"Code {org.code}; base {d['base']}; profile #{d['profile_id'] or 'not configured'}. Country grouping uses configured reference, not address inference."))
    sections.append(section("SCOPE","Selected organization and currency coverage",metadata))
    actions=[]
    for d in data:
        org=d["org"];prefix=org.name+" ("+org.code+")"
        sections.append(section("ENTITY-"+str(org.pk),prefix+" — comparable measures",d["summary"]))
        if d["native"]:sections.append(section("NATIVE-"+str(org.pk),prefix+" — original currency and explicit-currency breakdown",d["native"]))
        for original in d["details"]:
            sections.append(section("D"+str(org.pk)+"-"+original["code"],prefix+" / "+original["name"]+" — native detail",original["metrics"]))
        for a in d["actions"]:
            actions.append(dict(a,department=prefix+" / "+a["department"]))
    title="Multinational Group Management Report" if kind!="platform" else "Multinational Tenant Portfolio Report"
    note=NOTE+(" Platform support comparison only; unrelated tenants are not represented as a single economic entity." if kind=="platform" else "")
    return {"title":title,"organization":f"{len(orgs)} selected organization(s) | Presentation currency: {target}","start":start.isoformat(),"end":end.isoformat(),
            "generated":timezone.localtime().strftime("%Y-%m-%d %H:%M %Z"),"sections":sections,"actions":actions,"section_label":"report sections",
            "coverage":{"departments":len(sections),"available":sum(d["available"] for d in sections),"restricted":sum(d["restricted"] for d in sections),"unconnected":sum(d["unconnected"] for d in sections)},
            "note":note,"detail":None}
