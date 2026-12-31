"""Non-mutating presentation adapter for the already-authorized report payload."""
from datetime import date, datetime
from decimal import Decimal

NOTE=("Live management snapshot, not an audited close. Current-state measures reflect generation time. "
      "Measures may overlap and must not be added together. Restricted or unconnected measures are not zero.")
STATUSES=("Available","Restricted","Not connected","Unavailable")
FINANCE_GROUPS=("Billing, revenue and collections","Client receivables and aging","Supplier payables and aging",
    "Expenses and budget control","Procurement and commitments","Payroll and salary records","Staff advances and recoveries",
    "Bank movement and reconciliation","Tax and statutory evidence","Formal accounting statements","Audit readiness and exceptions")
EXEC_KEYS=(
    ("Active workforce","Active workforce"),("Active sites","Active sites"),
    ("Pending recorded shifts","Shifts pending verification"),("Verified recorded shifts","Verified recorded shifts"),
    ("Issued client invoice value","Issued client billings"),("Client outstanding (positive balances)","Client receivables"),
    ("Approved/paid run net","Approved / paid payroll net"),
)
FIN_KEYS=(
    ("Issued client invoice value","Issued client billings"),("Recorded client receipts","Client receipts"),
    ("Client outstanding (positive balances)","Client receivables"),("Supplier outstanding (positive balances)","Supplier payables"),
    ("Approved/paid run net","Approved / paid payroll net"),("Complete recorded UGX closing bank balance","Recorded UGX bank closing balance"),
)
SECTION_KEYS={
 "billing":("Issued client invoice value","Net billed amount excluding invoice tax","Recorded client receipts","Issued invoices"),
 "ar":("Client outstanding (positive balances)","Client balances due before cutoff","Client credit / overpayment (signed)"),
 "ap":("Supplier outstanding (positive balances)","Approved or partly paid supplier debt","Recorded completed supplier payments (UGX)"),
 "expense":("Approved client-linked expenses","Client-linked expenses pending approval","Client-linked expense accountability exceptions"),
 "procurement":("Issued supplier purchase orders (UGX)","Open orders awaiting complete delivery","Accepted goods receipt notes"),
 "payroll":("Approved/paid run gross","Approved/paid run deductions","Approved/paid run net","Payroll runs awaiting further action"),
 "advances":("Recorded advance disbursements in period","Recorded matched recoveries in period","Outstanding positive advance balances"),
 "bank":("Complete recorded UGX closing bank balance","Bank credits (UGX)","Bank debits (UGX, signed)","Net bank movement (UGX)"),
 "tax":("Client invoice tax recorded","Supplier invoice tax recorded (UGX)"),
 "audit":("Client invoices with excess receipts","Supplier invoices with excess recorded payments",
          "Approved/paid runs with gross less deductions differing from net","Bank statements with recorded balance vs book balance discrepancy"),
}

def status_class(status):
    return {"Available":"available","Restricted":"restricted","Not connected":"unconnected","Unavailable":"unavailable"}.get(status,"unavailable")

def date_text(value):
    try:
        return (value if isinstance(value,date) else date.fromisoformat(str(value))).strftime("%d %b %Y")
    except (TypeError,ValueError):
        return str(value or "—")

def number_text(value, unit="", *, plain=False):
    if value is None:return "—"
    if isinstance(value,bool):return str(value)
    if isinstance(value,Decimal) or (unit=="UGX" and isinstance(value,(int,float))):
        n=f"{abs(value):,.2f}"
        n=f"({n})" if value<0 else n
    elif isinstance(value,int):
        n=str(value) if plain else f"{value:,}"
    elif isinstance(value,float):
        n=f"{abs(value):,.2f}"
        n=f"({n})" if value<0 else n
    else:
        n=str(value)
    if unit=="UGX":return "UGX "+n
    return (n+" "+unit).strip()

def value_text(metric):
    if metric.get("status")!="Available":return "—"
    return number_text(metric.get("value"),metric.get("unit",""))

def _metric(row):
    # Copies only; no recalculation, no reads or permission expansion.
    r=dict(row)
    if r.get("status")!="Available":r["value"]=None
    r["display"]=value_text(r)
    r["status_class"]=status_class(r.get("status"))
    r["basis_display"]=r.get("basis","")
    return r

def prepare_report(report):
    finance=bool(report.get("section_label"))
    title=report.get("title","Consolidated Management Report")
    groups=[]
    index={}
    for ordinal,source in enumerate(report.get("sections",()),1):
        group=dict(source)
        group["anchor"]=f"report-section-{ordinal}"
        rows=[_metric(row) for row in source.get("metrics",())]
        group["metrics"]=rows
        for row in rows:index.setdefault(row["label"],row)
        # In the executive Finance section the source service already prefixes
        # each metric with its originating report name. Preserve basis text and
        # original order while using that exact prefix as a visual group.
        blocks=[]
        for row in rows:
            heading=""
            if not finance and source["code"]=="FIN":
                prefix,sep,remainder=row["basis"].partition(" | ")
                if sep and prefix in FINANCE_GROUPS:
                    heading=prefix
                    row["basis_display"]=remainder
            if not blocks or blocks[-1]["heading"]!=heading:
                blocks.append({"heading":heading,"rows":[]})
            blocks[-1]["rows"].append(row)
        group["blocks"]=blocks
        groups.append(group)
    if finance and len(groups)==1:
        selected=SECTION_KEYS.get(groups[0]["code"],())
        keys=tuple((key,key) for key in selected)
    else:
        keys=FIN_KEYS if finance else EXEC_KEYS
    kpis=[]
    for key,caption in keys:
        if key in index:
            r=dict(index[key]);r["caption"]=caption;kpis.append(r)
    c=dict(report["coverage"])
    total=c["available"]+c["restricted"]+c["unconnected"]
    # Presentation-only proportions of data coverage, not business performance.
    a=100*c["available"]/total if total else 0
    b=100*c["restricted"]/total if total else 0
    u=max(0,100-a-b) if total else 0
    for key,value in (("available_pct",a),("restricted_pct",b),("unconnected_pct",u)):
        c[key]=f"{value:.3f}"
    c["total"]=total
    actions=[]
    for row in report.get("actions",()):
        r=dict(row);r["display"]=number_text(r.get("value"),r.get("unit",""))
        actions.append(r)
    detail=report.get("detail")
    if detail:
        detail=dict(detail)
        cells=[]
        if detail.get("status")=="Available":
            for raw in detail.get("rows",()):
                parts=[]
                for header,value in zip(detail["headers"],raw):
                    plain=header.upper().endswith(" ID") or header.upper()=="ID"
                    if isinstance(value,(date,datetime)):
                        text=date_text(value)
                    elif isinstance(value,(int,float,Decimal)) and not isinstance(value,bool):
                        text=number_text(value,plain=plain)
                    else:text="—" if value is None or value=="" else str(value)
                    parts.append({"display":text,"numeric":isinstance(value,(int,float,Decimal)) and not isinstance(value,bool)})
                cells.append(parts)
        else:detail["rows"]=[]
        detail["display_rows"]=cells
    return {"title":title,"kind":"finance" if finance else "executive",
       "area":"Finance and Accounting" if finance else "Executive Management",
       "section_caption":"Report sections" if finance else "Active departments",
       "start":date_text(report["start"]),"end":date_text(report["end"]),
       "organization":report["organization"],"generated":report["generated"],"coverage":c,"kpis":kpis,
       "sections":groups,"actions":actions,"detail":detail,"note":report.get("note",NOTE)}
