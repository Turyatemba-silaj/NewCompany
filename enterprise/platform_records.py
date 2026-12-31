"""Read-only maintenance catalogue. Explicit business ownership, columns and pagination."""
from django.apps import apps
from django.db.models import Q,F,Subquery,Exists,OuterRef
from django.utils import timezone
from django.core.exceptions import PermissionDenied
from webroaster.integrated_financial_reports import FinancialBuilder
from webroaster.executive_management_report import ReportBuilder

# No password hashes, tokens, document binaries, raw bank identifiers or unscoped legacy records.
# Each resource maps explicit scalar columns and a reviewed ownership query.
DIRECT={
"branches":("enterprise.Branch","Branches",("code","name","is_active")),
"departments":("enterprise.Department","Departments",("code","name","is_active")),
"positions":("webroaster.Position","Job positions",("position_title","department","grade_level")),
"employees":("webroaster.Employee","Employee register",("employee_number","first_name","last_name","department","position","status","hire_date")),
"clients":("webroaster.Client","Clients",("client_name","contact_person","created_at")),
"assets":("webroaster.Asset","Assets and fleet",("asset_number","asset_name","asset_type","condition","quantity")),
"suppliers":("webroaster.Supplier","Suppliers",("supplier_code","supplier_name","status")),
"bank-accounts":("banking.Account","Bank accounts",("name","currency")),
"accounts":("webroaster.FinAccount","Chart of accounts",("code","name","category","cash")),
"periods":("webroaster.FinPeriod","Accounting periods",("start","end","state","opening_basis")),
}
EMP={
"training":("webroaster.Training","Training",("employee_id","training_name","start_date","end_date")),
"leave":("webroaster.Leave","Leave",("employee_id","leave_type","start_date","end_date","approval_status")),
"discipline":("webroaster.Disciplinary_Action","Disciplinary records",("employee_id","offence_committed","offence_date","status","approval_status")),
"compliance":("webroaster.EmployeeComplianceRecord","Employee compliance",("employee_id","compliance_type","expiry_date","status")),
"salaries":("webroaster.Salary","Salary records",("employee_id","pay_period","basic_salary","allowances","deductions","overtime_pay","bonus")),
"advances":("webroaster.Advance","Staff advances",("employee_id","amount_requested","disbursement_date","status")),
"deployment-areas":("webroaster.DeploymentArea","Deployment areas",("employee_id","region_id")),
}
SITE={
"site-posts":("webroaster.SitePost","Site posts",("site_id","pk")),
"risk":("webroaster.SiteRiskAssessment","Site risk assessments",("site_id","assessment_date","risk_level","next_review_date")),
"incidents":("webroaster.Incident","Incidents",("site_id","incident_type","date_time","severity_level","status")),
"patrols":("webroaster.Patrol_Log","Patrol logs",("site_id","patrol_date","patrol_route","duration")),
"patrol-routes":("webroaster.PatrolRoute","Patrol routes",("site_id","route_name","is_active")),
"supervisor-visits":("webroaster.SupervisorVisit","Supervisor visits",("site_id","visit_started_at","visit_completed_at","status")),
}
SPECIAL={
"contracts":("webroaster.Contract","Contracts",("contract_number","client_id","contract_start_date","contract_end_date","contract_status","contract_value")),
"sites":("webroaster.Site","Sites",("site_code","site_name","client_id","status")),
"deployments":("webroaster.Deployment","Deployments",("client_id","site_id","start_date","end_date","status","shift_coverage")),
"attendance":("webroaster.Attendance","Attendance",("site_id","scheduled_guard_id","attended_guard_id","date","present","verification_status")),
"payroll-periods":("webroaster.PayrollPeriod","Payroll periods",("name","start_date","end_date","status")),
"payroll-runs":("webroaster.PayrollRun","Payroll runs",("period_id","status","total_gross","total_deductions","total_net")),
"advance-recoveries":("webroaster.AdvanceRecovery","Advance recoveries",("employee_id","advance_id","salary_id","amount","balance","period_end_date")),
"invoices":("webroaster.Invoice","Client invoices",("invoice_number","client_id","invoice_date","due_date","total_amount","status")),
"receipts":("webroaster.Payment","Client receipts",("invoice_id","payment_date","amount","payment_method")),
"purchase-orders":("webroaster.PurchaseOrder","Purchase orders",("po_number","supplier_id","order_date","currency","total_amount","status")),
"goods-received":("webroaster.GoodsReceivedNote","Goods received",("grn_number","purchase_order_id","received_date","status")),
"supplier-invoices":("webroaster.SupplierInvoice","Supplier invoices",("invoice_number","supplier_id","invoice_date","total_amount","amount_paid","status")),
"supplier-payments":("webroaster.SupplierPayment","Supplier payments",("supplier_invoice_id","payment_date","amount","payment_status")),
"expenses":("webroaster.Expense","Client-linked expenses",("expense_code","expense_date","category","amount","approval_status","accountability_status")),
"bank-statements":("banking.Statement","Bank statements",("account_id","period_start","period_end","opening_balance","closing_balance","state")),
"bank-entries":("banking.Entry","Bank transactions",("account_id","statement_id","date","amount","kind")),
"journals":("webroaster.FinJournal","General ledger journals",("period_id","date","reference","kind","source_type","state")),
"journal-lines":("webroaster.FinLine","Ledger lines",("journal_id","account_id","debit","credit","cash_flow")),
"asset-assignments":("webroaster.AssetAssignment","Asset assignments",("asset_id","assigned_date","quantity","status","accountability_status")),
"employee-assignments":("enterprise.EmployeeAssignment","Employee assignments",("employee_id","branch_id","department_id","start_date","end_date","is_current")),
}
CATALOG={**DIRECT,**EMP,**SITE,**SPECIAL}
def catalog():
    return [(k,v[1]) for k,v in CATALOG.items()]
def query(user,org,key):
    if key not in CATALOG:raise PermissionDenied("Unknown maintenance record register.")
    label,title,fields=CATALOG[key]
    model=apps.get_model(label);q=model._base_manager.using("default").all()
    o=org.pk
    now=timezone.localdate()
    b=FinancialBuilder(user,org,now.replace(day=1),now)
    sites=b.sites().values("pk")
    if key in DIRECT:q=q.filter(organization_id=o)
    elif key in EMP:q=q.filter(employee__organization_id=o)
    elif key in SITE:q=q.filter(site_id__in=Subquery(sites))
    elif key=="contracts":q=b.contracts()
    elif key=="sites":q=b.sites()
    elif key=="deployments":q=q.filter(client__organization_id=o,site_id__in=Subquery(sites),site__client_id=F("client_id")).filter(Q(guard__isnull=True)|Q(guard__organization_id=o))
    elif key=="attendance":q=q.filter(site_id__in=Subquery(sites),employee__organization_id=o,scheduled_guard__organization_id=o).filter(Q(attended_guard__isnull=True)|Q(attended_guard__organization_id=o))
    elif key=="payroll-periods":q=q.filter(organization_id=o)
    elif key=="payroll-runs":
        broken=model.salaries.through.objects.filter(payrollrun_id=OuterRef("pk")).exclude(salary__employee__organization_id=o)
        q=q.filter(organization_id=o,period__organization_id=o).filter(~Exists(broken))
    elif key=="advance-recoveries":q=q.filter(employee__organization_id=o,advance__employee_id=F("employee_id"),salary__employee_id=F("employee_id"))
    elif key=="invoices":q=q.filter(client__organization_id=o).filter(Q(contract__isnull=True)|Q(contract__client_id=F("client_id")))
    elif key=="receipts":q=q.filter(invoice__client__organization_id=o).filter(Q(invoice__contract__isnull=True)|Q(invoice__contract__client_id=F("invoice__client_id")))
    elif key=="purchase-orders":q=b.po()
    elif key=="goods-received":q=q.filter(purchase_order_id__in=Subquery(b.po().values("pk")))
    elif key=="supplier-invoices":q=b.supplier_invoices()
    elif key=="supplier-payments":q=q.filter(supplier_invoice_id__in=Subquery(b.supplier_invoices().values("pk")))
    elif key=="expenses":q=b.expenses()
    elif key=="bank-statements":q=b.statements()
    elif key=="bank-entries":q=b.entries()
    elif key=="journals":q=q.filter(organization_id=o,period__organization_id=o)
    elif key=="journal-lines":q=q.filter(journal__organization_id=o,journal__period__organization_id=o,account__organization_id=o)
    elif key=="asset-assignments":q=q.filter(asset__organization_id=o).filter(Q(site__isnull=True)|Q(site_id__in=Subquery(sites))).filter(Q(guard__isnull=True)|Q(guard__organization_id=o)).filter(Q(driver__isnull=True)|Q(driver__organization_id=o))
    elif key=="employee-assignments":q=q.filter(employee__organization_id=o,branch__organization_id=o,department__organization_id=o)
    else:raise PermissionDenied("Record ownership is not mapped.")
    columns=("pk",)+tuple(f for f in fields if f!="pk")
    return title,[x.replace("_"," ").title() if x!="pk" else "ID" for x in columns],q.order_by("pk").values_list(*columns)
