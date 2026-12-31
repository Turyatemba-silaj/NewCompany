"""Read-only shared finance and audit-readiness measures.

No journal entries, opening balances, statutory filings or audit opinions are
manufactured. Current-state subledgers are explicitly not closed-period books.
"""
from datetime import timedelta
from decimal import Decimal
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import F, Q, Sum, Subquery
from django.http import HttpResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET
from enterprise.models import Organization
from enterprise.scoped_queries import eligible_grants
from webroaster.executive_management_report import (
    ReportBuilder, BASE_PERMISSIONS, permitted, period_from_query, private,
)

ZERO=Decimal("0.00")
FIN_ROLES=("SECURE360 | CEO","SECURE360 | General Manager","SECURE360 | System Administrator",
           "SECURE360 | Head of Finance","SECURE360 | Finance Officer","SECURE360 | Internal Auditor")
NOTE=("Management financial reports and audit-readiness workpapers only. No independent audit opinion, "
      "certification or closed-period financial statements. Current statuses may change; dates filter the listed source. "
      "Restricted/unconnected measures are not zero. Do not add overlapping measures or currencies.")

def financial_organizations(user):
    from enterprise.platform_services import support_org
    selected=support_org(user)
    if selected is not None:
        return list(Organization.objects.filter(pk=selected,is_active=True,departments__code="FIN",departments__is_active=True).distinct())
    if not (getattr(user,"is_authenticated",False) and user.is_active and user.is_staff):
        return []
    ids=eligible_grants(user,BASE_PERMISSIONS[0]).filter(role__name__in=FIN_ROLES,
        branch__isnull=True,department__isnull=True).values("organization_id")
    orgs=Organization.objects.filter(pk__in=Subquery(ids),is_active=True,departments__code="FIN",
        departments__is_active=True).distinct().order_by("name","pk")
    from enterprise.saas_services import denied_organizations
    orgs=orgs.exclude(pk__in=denied_organizations("finance"))
    return [org for org in orgs if permitted(user,org.pk,BASE_PERMISSIONS)]

SECTIONS=(
    ("billing","Billing, revenue and collections"),
    ("ar","Client receivables and aging"),
    ("ap","Supplier payables and aging"),
    ("expense","Expenses and budget control"),
    ("procurement","Procurement and commitments"),
    ("payroll","Payroll and salary records"),
    ("advances","Staff advances and recoveries"),
    ("bank","Bank movement and reconciliation"),
    ("tax","Tax and statutory evidence"),
    ("statements","Formal accounting statements"),
    ("audit","Audit readiness and exceptions"),
)
CLIENT=("webroaster.view_client","webroaster.view_contract","webroaster.view_invoice")
RECEIPT=CLIENT+("webroaster.view_payment",)
PO=("webroaster.view_supplier","webroaster.view_purchaseorder","webroaster.view_procurementrequisition","webroaster.view_employee")
AP=PO+("webroaster.view_supplierinvoice","webroaster.view_goodsreceivednote","webroaster.view_supplierpayment")
EXPENSE=("webroaster.view_expense","webroaster.view_client","webroaster.view_contract","webroaster.view_site")
PAYROLL=("webroaster.view_payrollrun","webroaster.view_payrollperiod","webroaster.view_salary","webroaster.view_employee")
ADVANCE=("webroaster.view_advance","webroaster.view_advancerecovery","webroaster.view_employee","webroaster.view_salary")
ACCOUNT=("banking.view_account",)
BANK=ACCOUNT+("banking.view_statement","banking.view_entry")
BATCH=PAYROLL+ACCOUNT+("banking.view_payrollpaymentbatch","banking.view_payrollpaymentbatchline","banking.view_payrollbankreconciliation","banking.view_payrollrunline","banking.view_payrollworkflow","banking.view_entry","banking.view_statement")

class FinancialBuilder(ReportBuilder):
    def po(self):
        # Supplier is directly owned. Requisition references must not
        # contradict that ownership; no ownership inferred from staff alone.
        return self.model("webroaster.PurchaseOrder").filter(supplier__organization_id=self.org.pk).filter(
            Q(requisition__preferred_supplier__isnull=True)|Q(requisition__preferred_supplier_id=F("supplier_id"))
        ).filter(Q(requisition__requested_by__isnull=True)|Q(requisition__requested_by__organization_id=self.org.pk))

    def supplier_invoices(self):
        return self.model("webroaster.SupplierInvoice").filter(
            supplier__organization_id=self.org.pk,purchase_order_id__in=Subquery(self.po().values("pk")),
            purchase_order__supplier_id=F("supplier_id"),goods_received_note__purchase_order_id=F("purchase_order_id"),
        ).exclude(status="cancelled")

    def expenses(self):
        # Only directly client-linked site/contract transactions. Never treat a
        # legacy budget, requester or approver as proof of organization ownership.
        sites=Subquery(self.sites().values("pk"))
        owned_contract=Q(contract__client__organization_id=self.org.pk)
        owned_site=Q(site_id__in=sites)
        return self.model("webroaster.Expense").filter(
            (owned_contract & Q(site__isnull=True)) |
            (owned_site & Q(contract__isnull=True)) |
            (owned_contract & owned_site & Q(contract__client_id=F("site__client_id")) &
             (Q(site__contract__isnull=True)|Q(site__contract_id=F("contract_id"))))
        )

    def client_balances(self):
        # Native single currency client invoice model, current issue status.
        return self.invoices().filter(invoice_date__lte=self.end).annotate(
            received=Sum("payments__amount",filter=Q(payments__payment_date__lte=self.end),default=ZERO)
        ).annotate(open_balance=F("total_amount")-F("received"))

    def supplier_balances(self):
        return self.supplier_invoices().filter(invoice_date__lte=self.end,purchase_order__currency__iexact="UGX").annotate(
            received=Sum("payments__amount",filter=Q(payments__payment_date__lte=self.end,payments__payment_status="paid"),default=ZERO)
        ).annotate(open_balance=F("total_amount")-F("received"))

    def aging(self,query,perms,source,prefix):
        e=self.end
        self.total(prefix+" outstanding (positive balances)",source,"As of end date; current status; positive balances only",perms,
            lambda:query().filter(open_balance__gt=0),"open_balance")
        self.total(prefix+" balances due before cutoff",source,"Positive overdue balances as of end date",perms,
            lambda:query().filter(open_balance__gt=0,due_date__lt=e),"open_balance",action="Review overdue balances.")
        bands=(("Current",Q(due_date__gte=e)),
            ("1–30 days",Q(due_date__lt=e,due_date__gte=e-timedelta(days=30))),
            ("31–60 days",Q(due_date__lt=e-timedelta(days=30),due_date__gte=e-timedelta(days=60))),
            ("61–90 days",Q(due_date__lt=e-timedelta(days=60),due_date__gte=e-timedelta(days=90))),
            ("Over 90 days",Q(due_date__lt=e-timedelta(days=90))))
        for label,criteria in bands:
            self.total(prefix+" aging: "+label,source,"Positive balances, due date versus selected end date",perms,
                lambda q=criteria:query().filter(q,open_balance__gt=0),"open_balance")
        self.total(prefix+" credit / overpayment (signed)",source,"Negative open balances only; not netted against debtors/creditors",perms,
            lambda:query().filter(open_balance__lt=0),"open_balance")

    def advances(self):
        return self.employee_owned("webroaster.Advance").filter(status__in=("disbursed","recovered"),disbursement_date__lte=self.end)

    def recoveries(self):
        return self.employee_owned("webroaster.AdvanceRecovery").filter(
            advance_id__in=Subquery(self.advances().values("pk")),advance__employee_id=F("employee_id"),
            salary__employee_id=F("employee_id"),period_end_date__lte=self.end)

    def advance_open(self):
        # Only matched recoveries. Don't silently offset employee over-recoveries.
        a=self.advances().annotate(recovered=Sum("recoveries__amount",filter=Q(
            recoveries__employee_id=F("employee_id"),recoveries__salary__employee_id=F("employee_id"),
            recoveries__period_end_date__lte=self.end),default=ZERO)).annotate(open_balance=F("amount_requested")-F("recovered"))
        return a

    def statements(self):
        return self.model("banking.Statement").filter(account__organization_id=self.org.pk)

    def entries(self):
        return self.model("banking.Entry").filter(account__organization_id=self.org.pk,statement__account_id=F("account_id"))

    def selected_statements(self):
        return self.statements().filter(period_start__lte=self.end,period_end__gte=self.start)

    def bank_imbalance(self):
        q=self.selected_statements().filter(opening_balance__isnull=False,closing_balance__isnull=False)
        q=q.annotate(movement=Sum("entries__amount",filter=Q(entries__account_id=F("account_id")),default=ZERO))
        return q.exclude(closing_balance=F("opening_balance")+F("movement"))

    def bank_scope_entries(self):
        return self.entries().filter(date__range=(self.start,self.end))

    def complete_ugx_closing_balance(self):
        # A bank balance is only available if every currently owned UGX account
        # has exactly one complete closed statement ending at the cutoff.
        total=ZERO
        seen=False
        for account in self.direct("banking.Account").filter(currency__iexact="UGX").order_by("pk"):
            seen=True
            matches=list(self.statements().filter(account_id=account.pk,period_end=self.end,state="closed",
                period_start__isnull=False,opening_balance__isnull=False,closing_balance__isnull=False,book_balance__isnull=False)[:2])
            if len(matches)!=1:return None
            statement=matches[0]
            if statement.period_start>self.end or statement.closing_balance!=statement.book_balance:return None
            if self.statements().filter(account_id=account.pk,period_start__lte=self.end,
                period_end__gte=statement.period_start).exclude(pk=statement.pk).exists():return None
            entries=self.model("banking.Entry").filter(statement_id=statement.pk)
            if entries.exclude(account_id=account.pk).exists() or entries.filter(
                Q(date__lt=statement.period_start)|Q(date__gt=self.end)|Q(kind="")).exists():return None
            if statement.opening_balance+entries.aggregate(n=Sum("amount",default=ZERO))["n"]!=statement.closing_balance:return None
            total+=statement.closing_balance
        return total if seen else None

    def payroll_bank_matches(self):
        # Reconciled batch line must link to the same owned bank account and
        # employee, same workflow, same currency, and a consistent statement.
        return self.model("banking.PayrollBankReconciliation").filter(
            line__batch__organization_id=self.org.pk,line__employee__organization_id=self.org.pk,
            line__batch__account__organization_id=self.org.pk,line__batch__workflow__run__organization_id=self.org.pk,
            line__batch__workflow__run__period__organization_id=self.org.pk,
            line__snapshot__workflow_id=F("line__batch__workflow_id"),
            line__snapshot__salary__employee_id=F("line__employee_id"),
            entry__account_id=F("line__batch__account_id"),entry__statement__account_id=F("entry__account_id"),
            line__batch__currency__iexact="UGX",entry__account__currency__iexact="UGX",
            entry__date__range=(self.start,self.end),
        )

    def fill_finance(self,code):
        s,e=self.start,self.end
        in_period=lambda:self.invoices().filter(invoice_date__range=(s,e))
        pay_period=lambda:self.model("webroaster.Payment").filter(invoice_id__in=Subquery(self.invoices().values("pk")),payment_date__range=(s,e))
        supplier_period=lambda:self.supplier_invoices().filter(purchase_order__currency__iexact="UGX",invoice_date__range=(s,e))
        supplier_payments=lambda:self.model("webroaster.SupplierPayment").filter(
            supplier_invoice_id__in=Subquery(self.supplier_invoices().filter(purchase_order__currency__iexact="UGX").values("pk")),
            payment_status="paid",payment_date__range=(s,e))
        if code=="billing":
            self.total("Issued client invoice value","Invoice","Invoice date; current issued/overdue/paid status; gross billings, not recognized revenue",CLIENT,in_period,"total_amount")
            self.total("Issued client tax amount","Invoice","Stored invoice tax in selected period",CLIENT,in_period,"tax_amount")
            self.add("Net billed amount excluding invoice tax","Invoice","Gross billing minus stored invoice tax; not a profit and loss statement",CLIENT,
                lambda:in_period().aggregate(total=Sum(F("total_amount")-F("tax_amount"),default=ZERO))["total"],"UGX")
            self.total("Recorded client receipts","Payment","Payment date; signed amounts include recorded reversals; no double counting bank allocations",RECEIPT,pay_period,"amount")
            self.count("Issued invoices","Invoice","Selected invoice dates",CLIENT,in_period)
        elif code=="ar":
            self.aging(self.client_balances,RECEIPT,"Invoice / Payment","Client")
            self.total("Client balances scheduled due within next 30 days","Invoice / Payment","Due after cutoff through next 30 days; positive balance only; not collection prediction",RECEIPT,
                lambda:self.client_balances().filter(open_balance__gt=0,due_date__gt=e,due_date__lte=e+timedelta(days=30)),"open_balance")
        elif code=="ap":
            self.total("Supplier invoices received (UGX)","Supplier invoice","Invoice date; matching owned supplier/PO/GRN; includes non-cancelled unapproved/disputed invoices",AP,supplier_period,"total_amount")
            self.total("Recorded completed supplier payments (UGX)","Supplier payment","Payment date, current paid status only; excludes initiated/rejected payments",AP,supplier_payments,"amount")
            self.aging(self.supplier_balances,AP,"Supplier invoice / payment","Supplier")
            self.total("Approved or partly paid supplier debt","Supplier invoice","Current approval state and positive balance as of cutoff; UGX only",AP,
                lambda:self.supplier_balances().filter(status__in=("approved","partially_paid"),open_balance__gt=0),"open_balance")
            self.total("Approved supplier balances scheduled due next 30 days","Supplier invoice / payment","Due after cutoff through next 30 days; positive approved/partially-paid UGX balance; not a cash forecast",AP,
                lambda:self.supplier_balances().filter(status__in=("approved","partially_paid"),open_balance__gt=0,due_date__gt=e,due_date__lte=e+timedelta(days=30)),"open_balance")
            self.count("Non-UGX supplier invoices (not converted)","Supplier invoice","Current scoped non-cancelled invoice register to end date",AP,
                lambda:self.supplier_invoices().filter(invoice_date__lte=e).exclude(purchase_order__currency__iexact="UGX"))
        elif code=="expense":
            self.total("Approved client-linked expenses","Expense","Only directly owned site/contract expenses; selected expense date, current approval; not company-wide cost",EXPENSE,
                lambda:self.expenses().filter(expense_date__range=(s,e),approval_status="approved"),"amount")
            self.total("Client-linked expenses pending approval","Expense","Selected expense dates; pending current approval state",EXPENSE,
                lambda:self.expenses().filter(expense_date__range=(s,e),approval_status="pending"),"amount",action="Review pending expense approvals.")
            self.count("Client-linked expense accountability exceptions","Expense","Selected expense dates; overdue or rejected accountability",EXPENSE,
                lambda:self.expenses().filter(expense_date__range=(s,e),accountability_status__in=("overdue","rejected")), "Resolve outstanding accountability.")
            self.missing("Organization-wide budget allocation, actuals and variance","Budget / Expense","Legacy budget rows lack an authoritative organization owner. Client-linked expense subset is not full budget spend.")
        elif code=="procurement":
            self.total("Issued supplier purchase orders (UGX)","Purchase order","Selected order dates; excludes draft/cancelled, matching directly owned supplier",PO,
                lambda:self.po().filter(order_date__range=(s,e),currency__iexact="UGX").exclude(status__in=("draft","cancelled")),"total_amount")
            self.count("Open orders awaiting complete delivery","Purchase order","Current issued/partially received status, order date through cutoff",PO,
                lambda:self.po().filter(order_date__lte=e,status__in=("issued","partially_received")), "Follow up incomplete deliveries.")
            self.count("Accepted goods receipt notes","Goods received note","Selected receipt dates, matching owned order",PO+("webroaster.view_goodsreceivednote",),
                lambda:self.model("webroaster.GoodsReceivedNote").filter(purchase_order_id__in=Subquery(self.po().values("pk")),received_date__range=(s,e),status="accepted"))
            self.missing("Organization-wide purchase commitments and full budget reconciliation","Procurement requisition / Budget","No independently owned requisition/budget chain; purchase-order subset does not establish all commitments.")
        elif code=="payroll":
            self.count("Payroll runs in complete selected periods","Payroll run","Both run and period owned; no period proration",PAYROLL,self.payroll_runs)
            self.count("Payroll runs awaiting further action","Payroll run","Complete selected periods; current open/calculated/reviewed/approved",PAYROLL,
                lambda:self.payroll_runs().filter(status__in=("open","calculated","reviewed","approved")),"Review outstanding payroll runs.")
            self.count("Salary records linked to approved/paid runs","Salary / payroll run","Distinct stored salary records in complete periods",PAYROLL,
                lambda:self.model("webroaster.Salary").filter(employee__organization_id=self.org.pk,
                    pk__in=Subquery(self.payroll_runs().filter(status__in=("approved","paid")).values("salaries"))).distinct())
            for label,field in (("Approved/paid run gross","total_gross"),("Approved/paid run deductions","total_deductions"),("Approved/paid run net","total_net")):
                self.add(label,"Stored payroll run totals","Complete non-overlapping approved/paid periods; not recalculated or payment confirmation",PAYROLL,
                    lambda f=field:self.payroll_approved_total(f),"UGX")
            self.total("Bank-reconciled payroll batch amounts","Bank payroll reconciliation","Bank entry date; matched scoped batch, line, workflow and currency; not all payroll disbursements",BATCH,self.payroll_bank_matches,"amount")
        elif code=="advances":
            self.total("Recorded advance disbursements in period","Advance","Current disbursed/recovered status; dated disbursement; current employee ownership",ADVANCE,
                lambda:self.advances().filter(disbursement_date__gte=s),"amount_requested")
            self.total("Recorded matched recoveries in period","Advance recovery","Recovery period end in range; employee, advance and salary match",ADVANCE,
                lambda:self.recoveries().filter(period_end_date__gte=s),"amount")
            self.total("Outstanding positive advance balances","Advance and recovery","Through end date, same employee and salary; positive balances only",ADVANCE,
                lambda:self.advance_open().filter(open_balance__gt=0),"open_balance")
            self.count("Advance records with excess recovery","Advance / recovery","Through end date; negative calculated balance",ADVANCE,
                lambda:self.advance_open().filter(open_balance__lt=0),"Check excess advance recovery.")
            self.missing("Loan portfolio, interest and principal reconciliation","Loan ledger","No dedicated organization-owned loan schedule is mapped.")
        elif code=="bank":
            self.count("Owned bank accounts","Bank account","Current organization-owned register",ACCOUNT,lambda:self.direct("banking.Account"))
            self.add("Complete recorded UGX closing bank balance","Bank statement / entry","Exact cutoff; all owned UGX accounts require one closed statement, matching book balance and reconciled arithmetic; not independently audited",BANK,
                self.complete_ugx_closing_balance,"UGX")
            self.count("Non-UGX bank accounts (not converted)","Bank account","Current owned register; no cross-currency totals",ACCOUNT,
                lambda:self.direct("banking.Account").exclude(currency__iexact="UGX"))
            for label,q in (("Bank credits (UGX)",Q(amount__gt=0)),("Bank debits (UGX, signed)",Q(amount__lt=0)),("Net bank movement (UGX)",Q())):
                self.total(label,"Imported bank transaction","Entry date; matching account and statement; all current statement states; transfers may be included; not a cash flow statement",BANK,
                    lambda predicate=q:self.bank_scope_entries().filter(predicate,account__currency__iexact="UGX"),"amount")
            self.count("Statements overlapping selected period","Bank statement","Current statement records, matching organization-owned account",BANK,self.selected_statements)
            self.count("Statements with recorded closed state","Bank statement","Current state only; no independent audit or digest revalidation claimed",BANK,
                lambda:self.selected_statements().filter(state="closed"))
            self.count("Unclassified bank entries","Bank entry","Selected entry dates; blank classification",BANK,
                lambda:self.bank_scope_entries().filter(kind=""),"Complete bank reconciliation.")
            self.count("Statements with balance arithmetic exceptions","Bank statement / entry","Overlapping statements with opening and closing balances; opening plus matching entries differs from closing",BANK,self.bank_imbalance,"Investigate statement differences.")
            self.count("Statements missing declared balances","Bank statement","Overlapping statements missing one or both balances",BANK,
                lambda:self.selected_statements().filter(Q(opening_balance__isnull=True)|Q(closing_balance__isnull=True)), "Complete statement evidence.")
        elif code=="tax":
            self.total("Client invoice tax recorded","Invoice","Selected invoice period; stored tax only, not tax payable",CLIENT,in_period,"tax_amount")
            self.total("Supplier invoice tax recorded (UGX)","Supplier invoice","Selected invoice date; stored tax on non-cancelled matched invoice, not recoverable tax assertion",AP,supplier_period,"tax_amount")
            self.missing("VAT return, PAYE, NSSF and statutory filing reconciliation","Tax liability and filing ledgers","Stored invoice tax and payroll deductions are not complete tax ledgers or filed returns.")
        elif code=="statements":
            from webroaster.fin1_reporting import append_statements
            if append_statements(self):return
            for label,reason in (
                ("Chart of accounts and general ledger","No accessible exact finalized FIN.1 period; configure scoped chart of accounts and approved journals in General Ledger."),
                ("Trial balance","Requires complete balanced journals and opening balances."),
                ("Profit and loss / income statement","Billed sales and selected costs do not establish accrual revenue, complete expenses, depreciation or adjustments."),
                ("Statement of financial position / balance sheet","Requires controlled account balances, assets, liabilities, equity and closing entries."),
                ("Statement of cash flows","Bank entries alone cannot classify operating, investing and financing cash movements or reconcile non-bank cash."),
                ("Statement of changes in equity","Requires equity balances and authorized equity journal postings."),
                ("Fixed asset valuation and depreciation schedule","Asset register lacks controlled acquisition valuation, depreciation and impairment ledger."),
                ("Formal notes and supporting disclosures","Requires approved complete period-close statements and disclosures.")):
                self.missing(label,"Accounting ledger / period close",reason)
        elif code=="audit":
            self.count("Client invoices with excess receipts","Invoice / Payment","Negative balances as of cutoff; may be legitimate prepayments or reversals; review, not finding of wrongdoing",RECEIPT,
                lambda:self.client_balances().filter(open_balance__lt=0),"Review customer credits and overpayments.")
            self.count("Supplier invoices with excess recorded payments","Supplier invoice / payment","UGX negative balances as of cutoff",AP,
                lambda:self.supplier_balances().filter(open_balance__lt=0),"Review supplier overpayments.")
            self.count("Approved/paid runs with gross less deductions differing from net","Payroll run","Stored totals in complete selected periods",PAYROLL,
                lambda:self.payroll_runs().filter(status__in=("approved","paid")).exclude(total_net=F("total_gross")-F("total_deductions")),"Reconcile payroll totals.")
            self.count("Bank statements with recorded balance vs book balance discrepancy","Bank statement","Overlapping statements with both values; arithmetic check, not approval verification",BANK,
                lambda:self.selected_statements().filter(closing_balance__isnull=False,book_balance__isnull=False).exclude(closing_balance=F("book_balance")),"Trace book-to-bank differences.")
            from webroaster.fin1_reporting import append_audit
            if append_audit(self):return
            self.missing("Independent auditor's report / signed audit opinion","External audit evidence","NOT AUDITED. Requires a genuine independent auditor's completed report and approved underlying statements. This system generates audit-readiness workpapers only.")

    def schedule(self,section):
        """Bounded auditable source schedule, separate from complete totals."""
        s,e=self.start,self.end
        configs={
            "billing":(CLIENT,lambda:self.invoices().filter(invoice_date__range=(s,e)),("Invoice ID","Invoice date","Due date","Gross UGX","Tax UGX","Current status"),("pk","invoice_date","due_date","total_amount","tax_amount","status")),
            "ar":(RECEIPT,lambda:self.client_balances().filter(open_balance__gt=0),("Invoice ID","Client ID","Due date","Invoice UGX","Receipts UGX","Open UGX"),("pk","client_id","due_date","total_amount","received","open_balance")),
            "ap":(AP,lambda:self.supplier_balances().filter(open_balance__gt=0),("Invoice ID","Supplier ID","Due date","Invoice UGX","Paid UGX","Open UGX"),("pk","supplier_id","due_date","total_amount","received","open_balance")),
            "expense":(EXPENSE,lambda:self.expenses().filter(expense_date__range=(s,e)),("Expense ID","Date","Category","Amount UGX","Approval","Accountability"),("pk","expense_date","category","amount","approval_status","accountability_status")),
            "procurement":(PO,lambda:self.po().filter(order_date__range=(s,e)).exclude(status__in=("draft","cancelled")),("Order ID","Supplier ID","Order date","Currency","Total","Status"),("pk","supplier_id","order_date","currency","total_amount","status")),
            "payroll":(PAYROLL,self.payroll_runs,("Run ID","Period start","Period end","Gross UGX","Deductions UGX","Net UGX","Status"),("pk","period__start_date","period__end_date","total_gross","total_deductions","total_net","status")),
            "bank":(BANK,self.bank_scope_entries,("Entry ID","Account ID","Entry date","Currency","Signed amount","Classification"),("pk","account_id","date","account__currency","amount","kind")),
            "advances":(ADVANCE,self.advance_open,("Advance ID","Disbursement date","Recorded amount UGX","Recovered UGX","Signed balance UGX"),("pk","disbursement_date","amount_requested","recovered","open_balance")),
        }
        if section not in configs:return None
        perms,query,headers,fields=configs[section]
        if not self.can(perms):return {"status":"Restricted","headers":headers,"rows":[],"truncated":False}
        result=list(query().order_by("pk").values_list(*fields)[:501])
        # This limit applies only to detail display; all totals use complete queries.
        return {"status":"Available","headers":headers,"rows":result[:500],"truncated":len(result)>500}

    def build(self,detail_section=None):
        if self.org.pk not in {o.pk for o in financial_organizations(self.user)}:
            raise PermissionDenied("Financial reporting scope required.")
        for code,name in SECTIONS:
            self.current={"code":code,"name":name,"metrics":[]}
            self.fill_finance(code)
            rows=self.current["metrics"]
            self.current.update(available=sum(r["status"]=="Available" for r in rows),
                restricted=sum(r["status"]=="Restricted" for r in rows),
                unconnected=sum(r["status"] in ("Not connected","Unavailable") for r in rows))
            self.sections.append(self.current)
        detail=self.schedule(detail_section) if detail_section else None
        if self.org.pk not in {o.pk for o in financial_organizations(self.user)} or not permitted(self.user,self.org.pk,tuple(sorted(self.used_permissions))):
            raise PermissionDenied("Financial authorization changed.")
        return {"organization":self.org.name,"organization_id":self.org.pk,"start":self.start.isoformat(),"end":self.end.isoformat(),
            "generated":timezone.localtime().strftime("%Y-%m-%d %H:%M %Z"),"sections":self.sections,"actions":self.actions,
            "title":"Financial and Accounting Reports","section_label":"report sections","note":NOTE,"detail":detail,
            "coverage":{"departments":len(self.sections),"available":sum(d["available"] for d in self.sections),
                "restricted":sum(d["restricted"] for d in self.sections),"unconnected":sum(d["unconnected"] for d in self.sections)}}

def append_finance_metrics(builder):
    # The Finance department of the executive report consumes the same exact
    # calculations, on the same filters, and rechecks every used permission.
    fin=FinancialBuilder(builder.user,builder.org,builder.start,builder.end)
    report=fin.build()
    for section in report["sections"]:
        for metric in section["metrics"]:
            row=dict(metric)
            row["basis"]=section["name"]+" | "+row["basis"]
            builder.current["metrics"].append(row)
    builder.used_permissions.update(fin.used_permissions)
    builder.actions.extend(dict(a,department=builder.current["name"]) for a in report["actions"])

@never_cache
@login_required
@require_GET
def financial_reports(request):
    keys={"organization_id","period","start","end","format","section"}
    if set(request.GET)-keys or any(len(request.GET.getlist(k))!=1 for k in request.GET):
        raise PermissionDenied("Unexpected or duplicate report filters.")
    organizations=financial_organizations(request.user)
    if not organizations:raise PermissionDenied("Financial report authorization required.")
    raw=request.GET.get("organization_id")
    selected=None
    if raw:
        if not raw.isascii() or not raw.isdecimal() or len(raw)>18:raise PermissionDenied("Invalid organization.")
        selected=next((o for o in organizations if o.pk==int(raw)),None)
        if selected is None:raise PermissionDenied("Organization outside report scope.")
    elif len(organizations)==1:selected=organizations[0]
    fmt=request.GET.get("format","html")
    section=request.GET.get("section","all")
    choices=(("all","All financial reports"),)+SECTIONS
    if fmt not in ("html","pdf","xlsx") or section not in dict(choices):raise PermissionDenied("Unsupported report option.")
    ctx={"organizations":organizations,"selected":selected,"section":section,"choices":choices,"active_model":"integrated-finance"}
    try:
        preset,start,end=period_from_query(request.GET,timezone.localdate())
    except ValidationError as exc:
        return private(render(request,"webroaster/integrated_financial_reports.html",dict(ctx,error=exc.messages[0],
            preset="custom",start=request.GET.get("start",""),end=request.GET.get("end","")),status=400))
    report=FinancialBuilder(request.user,selected,start,end).build(detail_section=section if section!="all" else None) if selected else None
    if report and section!="all":
        report["sections"]=[d for d in report["sections"] if d["code"]==section]
        report["actions"]=[a for a in report["actions"] if a["department"]==dict(choices)[section]]
        report["title"]=dict(choices)[section]+" — Financial Report"
        report["coverage"]={"departments":1,**{k:sum(d[k] for d in report["sections"]) for k in ("available","restricted","unconnected")}}
    if fmt!="html":
        if report is None:raise PermissionDenied("Select an organization before export.")
        from webroaster.executive_report_exports import pdf_bytes,xlsx_bytes
        content=pdf_bytes(report) if fmt=="pdf" else xlsx_bytes(report)
        response=HttpResponse(content,content_type="application/pdf" if fmt=="pdf" else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        response["Content-Disposition"]='attachment; filename="SECURE360_Finance_%s_%s_%s.%s"'%(section,start.isoformat(),end.isoformat(),fmt)
        return private(response)
    return private(render(request,"webroaster/integrated_financial_reports.html",dict(ctx,report=report,preset=preset,start=start.isoformat(),end=end.isoformat())))
