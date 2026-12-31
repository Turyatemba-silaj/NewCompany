"""Exact decimal statements from a balanced, scoped posted ledger only."""
from decimal import Decimal
from collections import defaultdict
import hashlib,json

ZERO=Decimal("0.00")
CATS=("asset","liability","equity","revenue","expense")
FLOWS=("operating","investing","financing","transfer")

def digest(data):
    return hashlib.sha256(json.dumps(data,sort_keys=True,separators=(",",":"),ensure_ascii=True).encode("utf-8")).hexdigest().upper()

def amount(v):
    return format(v,".2f")

def build_statements(period, journals):
    """Input is normalized posted journal dictionaries, inclusive through cutoff.
    Opening entries enter beginning balances; current flows exclude opening
    journals. Prior period earnings are carried as equity without duplicating
    closing-transfer journals. All amounts natively UGX.
    """
    accounts={}; opening=defaultdict(lambda:ZERO); deb=defaultdict(lambda:ZERO); cre=defaultdict(lambda:ZERO)
    flows={k:ZERO for k in FLOWS}; seen=set()
    for j in journals:
        if j["id"] in seen:raise ValueError("Duplicate journal")
        seen.add(j["id"])
        prior=j["date"]<period["start"] or j["kind"]=="opening"
        if j["date"]>period["end"]:raise ValueError("Future journal in statement")
        dtotal=ctotal=ZERO; transfer=ZERO
        for line in j["lines"]:
            k=line["code"]; meta=(line["name"],line["category"],line["cash"])
            if k in accounts and accounts[k]!=meta:raise ValueError("Account classification changed")
            if meta[1] not in CATS or (meta[2] and meta[1]!="asset"):raise ValueError("Invalid account class")
            accounts[k]=meta
            d,c=Decimal(line["debit"]),Decimal(line["credit"])
            if not d.is_finite() or not c.is_finite() or not ((d>0 and c==0) or (c>0 and d==0)):raise ValueError("Invalid debit/credit")
            dtotal+=d;ctotal+=c
            f=line["flow"]
            if j["kind"]=="opening" and (meta[1] not in ("asset","liability","equity") or f):raise ValueError("Invalid opening journal")
            if j["kind"]!="opening":
                if (meta[2] and f not in FLOWS) or (not meta[2] and f):raise ValueError("Invalid cash flow classification")
                if f=="transfer":transfer+=d-c
            if prior:opening[k]+=d-c
            else:
                deb[k]+=d;cre[k]+=c
                if meta[2]:flows[f]+=d-c
        if len(j["lines"])<2 or dtotal<=0 or dtotal!=ctotal or transfer!=0:raise ValueError("Unbalanced journal or cash transfer")
    if not seen:raise ValueError("No posted history")
    current={k:deb[k]-cre[k] for k in accounts}
    closing={k:opening[k]+current[k] for k in accounts}
    if sum(opening.values(),ZERO)!=0 or sum(closing.values(),ZERO)!=0:raise ValueError("Trial balance not balanced")
    def cat(vals,kind):
        v=sum((vals[k] for k in accounts if accounts[k][1]==kind),ZERO)
        return v if kind in ("asset","expense") else -v
    def eq(vals):return cat(vals,"equity")+cat(vals,"revenue")-cat(vals,"expense")
    def cash(vals):return sum((vals[k] for k in accounts if accounts[k][2]),ZERO)
    rev,exp=cat(current,"revenue"),cat(current,"expense")
    profit=rev-exp
    assets,liab,equity=cat(closing,"asset"),cat(closing,"liability"),eq(closing)
    prior_equity=eq(opening); direct_equity=cat(current,"equity")
    if assets!=liab+equity or equity!=prior_equity+direct_equity+profit:raise ValueError("Position or equity reconciliation failed")
    if flows["transfer"]!=0 or cash(closing)!=cash(opening)+sum(flows.values(),ZERO):raise ValueError("Cash flow reconciliation failed")
    trial=[]
    for k,(name,kind,is_cash) in sorted(accounts.items()):
        trial.append({"code":k,"name":name,"category":kind,"cash":is_cash,
                      "opening_debit":amount(max(opening[k],ZERO)),"opening_credit":amount(max(-opening[k],ZERO)),
                      "debit":amount(deb[k]),"credit":amount(cre[k]),
                      "closing_debit":amount(max(closing[k],ZERO)),"closing_credit":amount(max(-closing[k],ZERO)),
                      "opening_signed":amount(opening[k]),"movement_signed":amount(current[k]),"closing_signed":amount(closing[k])})
    vals=dict(revenue=rev,expenses=exp,profit=profit,assets=assets,liabilities=liab,equity=equity,
              opening_cash=cash(opening),operating=flows["operating"],investing=flows["investing"],financing=flows["financing"],
              net_cash_change=sum(flows.values(),ZERO),closing_cash=cash(closing),opening_equity=prior_equity,
              direct_equity_movement=direct_equity,closing_equity=equity,
              trial_debit=sum((max(v,ZERO) for v in closing.values()),ZERO),trial_credit=sum((max(-v,ZERO) for v in closing.values()),ZERO))
    return {"version":1,"currency":"UGX","start":period["start"],"end":period["end"],"trial_balance":trial,
            "totals":{k:amount(v) for k,v in vals.items()},"journal_count":len(seen),"ledger_sha256":digest(journals)}

MEASURES=(
 ("Trial balance",(("trial_debit","Closing debit total"),("trial_credit","Closing credit total"))),
 ("Statement of profit or loss",(("revenue","Recognized revenue"),("expenses","Recognized expenses"),("profit","Profit / loss"))),
 ("Statement of financial position",(("assets","Total assets"),("liabilities","Total liabilities"),("equity","Total equity"))),
 ("Statement of cash flows",(("opening_cash","Opening cash"),("operating","Operating cash flows"),("investing","Investing cash flows"),("financing","Financing cash flows"),("net_cash_change","Net change in cash"),("closing_cash","Closing cash"))),
 ("Statement of changes in equity",(("opening_equity","Opening equity"),("direct_equity_movement","Direct equity movements"),("profit","Profit / loss"),("closing_equity","Closing equity"))),
)
