"""Read-only organization-scoped consolidated management report.

Never use legacy unscoped report querysets, salary recalculation or permission
fallbacks. A missing source/permission is explicitly reported, not treated as 0.
"""
from datetime import date, timedelta
from decimal import Decimal
from django.apps import apps
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Count, F, Q, Sum, Subquery
from django.http import HttpResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET
from django.contrib.auth.decorators import login_required
from enterprise.authorization import authorize
from enterprise.scoped_queries import eligible_grants
from enterprise.models import Organization, Department, EmployeeAssignment, Branch
from webroaster.scoped_operations_register import site_queryset

EXECUTIVE_ROLES = (
    "SECURE360 | CEO", "SECURE360 | General Manager",
    "SECURE360 | System Administrator",
)
BASE_PERMISSIONS = ("enterprise.view_organization", "enterprise.view_department")
ORDER = ("MGT", "HR", "OPS", "FIN", "PROC", "CS", "MKT", "FLT", "LEG", "QHSE", "ADM", "ICT", "AUD")

def permitted(user, org, permissions):
    from enterprise.platform_services import support_read
    if support_read(user,org,permissions):return True
    return all(authorize(user=user, organization_id=org, permission=p).allowed for p in permissions)

def executive_organizations(user):
    from enterprise.platform_services import support_org
    selected=support_org(user)
    if selected is not None:
        return list(Organization.objects.filter(pk=selected,is_active=True,departments__code="MGT",departments__is_active=True).distinct())
    if not (getattr(user, "is_authenticated", False) and user.is_active and user.is_staff):
        return []
    ids = eligible_grants(user, BASE_PERMISSIONS[0]).filter(
        role__name__in=EXECUTIVE_ROLES, branch__isnull=True, department__isnull=True
    ).values("organization_id")
    organizations = Organization.objects.filter(
        pk__in=Subquery(ids), is_active=True, departments__code="MGT",
        departments__is_active=True,
    ).distinct().order_by("name", "pk")
    from enterprise.saas_services import denied_organizations
    organizations=organizations.exclude(pk__in=denied_organizations("executive"))
    return [o for o in organizations if permitted(user, o.pk, BASE_PERMISSIONS)]

def period_from_query(query, today):
    preset = query.get("period", "monthly")
    if preset not in ("daily", "weekly", "monthly", "quarterly", "annual", "custom"):
        raise ValidationError("Invalid report period.")
    starts = {
        "daily": today, "weekly": today-timedelta(days=today.weekday()),
        "monthly": today.replace(day=1),
        "quarterly": today.replace(month=((today.month-1)//3)*3+1, day=1),
        "annual": today.replace(month=1, day=1),
    }
    if preset == "custom":
        try:
            start = date.fromisoformat(query.get("start", ""))
            end = date.fromisoformat(query.get("end", ""))
        except (ValueError, TypeError):
            raise ValidationError("Enter a valid custom start and end date.")
    else:
        start, end = starts[preset], today
    if start > end or end > today or (end-start).days > 365:
        raise ValidationError("Select a valid historical period of up to 366 days.")
    return preset, start, end

class ReportBuilder:
    def __init__(self, user, org, start, end):
        self.user = user
        self.org = org
        self.start = start
        self.end = end
        self.today = timezone.localdate()
        self.permission_cache = {}
        self.used_permissions = set(BASE_PERMISSIONS)
        self.actions = []
        self.sections = []
        self.current = None

    def model(self, label):
        return apps.get_model(label)._base_manager.using("default")

    def direct(self, label):
        return self.model(label).filter(organization_id=self.org.pk)

    def employee_owned(self, label):
        return self.model(label).filter(employee__organization_id=self.org.pk)

    def sites(self):
        return site_queryset(self.org.pk)

    def site_owned(self, label):
        return self.model(label).filter(site_id__in=Subquery(self.sites().values("pk")))

    def contracts(self):
        return self.model("webroaster.Contract").filter(client__organization_id=self.org.pk)

    def invoices(self):
        return self.model("webroaster.Invoice").filter(client__organization_id=self.org.pk).filter(
            Q(contract__isnull=True) | Q(contract__client_id=F("client_id")),
            status__in=("sent","overdue","paid"),
        )

    def payroll_runs(self):
        # Exclude unowned/mismatched periods. Avoid cross-tenant member salary totals.
        # A run containing a foreign or unowned employee salary must not be included.
        from django.db.models import Exists, OuterRef
        run = apps.get_model("webroaster","PayrollRun")
        broken = run.salaries.through.objects.filter(
            payrollrun_id=OuterRef("pk")
        ).exclude(salary__employee__organization_id=self.org.pk)
        return self.direct("webroaster.PayrollRun").filter(
            period__organization_id=self.org.pk,
            period__start_date__gte=self.start, period__end_date__lte=self.end,
        ).filter(~Exists(broken))

    def can(self, permissions):
        from enterprise.platform_services import support_org,support_read
        if support_org(self.user) is not None:
            if support_read(self.user,self.org.pk,permissions):
                self.used_permissions.update(permissions);return True
            return False
        for p in permissions:
            if p not in self.permission_cache:
                self.permission_cache[p] = authorize(
                    user=self.user, organization_id=self.org.pk, permission=p
                ).allowed
        if all(self.permission_cache[p] for p in permissions):
            self.used_permissions.update(permissions)
            return True
        return False

    def add(self, label, source, basis, permissions, calculate, unit="", action=""):
        row = {"label":label,"source":source,"basis":basis,"value":None,
               "unit":unit,"status":"Restricted","detail":"Requires existing organization-wide read permission."}
        if self.can(permissions):
            try:
                value=calculate()
            except (PermissionDenied, ValidationError):
                row.update(status="Unavailable",detail="Source scope or validation rejected the measure.")
            else:
                if value is None:
                    row.update(status="Unavailable",detail="The source could not establish a reliable total.")
                else:
                    row.update(status="Available",value=value,detail="")
                    if action and value > 0:
                        self.actions.append({"department":self.current["name"],"metric":label,"value":value,"unit":unit,"action":action})
        self.current["metrics"].append(row)

    def missing(self,label,source,reason):
        self.current["metrics"].append({"label":label,"source":source,"basis":"Not connected",
            "value":None,"unit":"","status":"Not connected","detail":reason})

    def count(self, label, source, basis, perms, queryset, action=""):
        self.add(label,source,basis,perms,lambda:queryset().count(),action=action)

    def total(self, label, source, basis, perms, queryset, field, unit="UGX", action=""):
        self.add(label,source,basis,perms,lambda:queryset().aggregate(n=Sum(field,default=Decimal("0.00")))["n"],unit,action)

    def assignment_count(self, code):
        # Current assignments, not an as-of historical staffing reconstruction.
        return EmployeeAssignment.objects.filter(
            department__organization_id=self.org.pk, department__code=code,
            department__is_active=True, branch__organization_id=self.org.pk,
            branch__is_active=True, employee__organization_id=self.org.pk,
            employee__status="active", is_current=True, end_date__isnull=True,
            start_date__lte=self.today,
        ).order_by().values("employee_id").distinct().count()

    def payable_evidence_days(self):
        from webroaster.historical_payroll_services import historical_attendance_rows,payable_dates_by_employee
        rows=historical_attendance_rows(organization_id=self.org.pk,start_date=self.start,end_date=self.end)
        eligible_ids=set(self.attendance().filter(verification_status="verified").values_list("pk",flat=True))
        return sum(len(days) for days in payable_dates_by_employee(row for row in rows if row[0] in eligible_ids).values())

    def attendance(self):
        return self.site_owned("webroaster.Attendance").filter(
            employee__organization_id=self.org.pk,scheduled_guard__organization_id=self.org.pk,
            date__range=(self.start,self.end),recorded_by__isnull=False,
        ).filter(Q(attended_guard__isnull=True)|Q(attended_guard__organization_id=self.org.pk))

    def payroll_approved_total(self, field):
        # Do not merge conflicting or overlapping selected approved/paid runs.
        qs=self.payroll_runs().filter(status__in=("approved","paid"))
        rows=list(qs.order_by("period__start_date","period__end_date","pk").values_list(
            "period__start_date","period__end_date",field)[:1001])
        if len(rows)>1000:
            return None
        prior=None
        total=Decimal("0.00")
        for first,last,value in rows:
            if prior is not None and first<=prior:
                return None
            prior=last
            total+=value
        return total

    def fill(self, code):
        s,e,t=self.start,self.end,self.today
        emp=("webroaster.view_employee",)
        site=("webroaster.view_site","webroaster.view_client")
        contract=("webroaster.view_contract","webroaster.view_client")
        attendance=site+emp+("webroaster.view_attendance",)
        invoice=contract+("webroaster.view_invoice",)
        payments=invoice+("webroaster.view_payment",)
        payroll=("webroaster.view_payrollrun","webroaster.view_payrollperiod","webroaster.view_salary","webroaster.view_employee")
        asset=("webroaster.view_asset",)
        supplier=("webroaster.view_supplier",)
        incident=site+("webroaster.view_incident",)
        if code=="MGT":
            self.count("Configured active departments","Department","Current organization catalogue",BASE_PERMISSIONS,
                lambda:Department.objects.filter(organization=self.org,is_active=True))
            self.count("Active workforce","Employee","Current status",emp,
                lambda:self.direct("webroaster.Employee").filter(status="active"))
        elif code=="ADM":
            self.count("Active branches","Branch","Current configuration",("enterprise.view_branch",),
                lambda:Branch.objects.filter(organization=self.org,is_active=True))
            self.count("Configured positions","Position","Current owned position records",("webroaster.view_position",),
                lambda:self.direct("webroaster.Position"))
            self.count("Owned non-vehicle asset records","Asset","Current register",asset,
                lambda:self.direct("webroaster.Asset").exclude(asset_type="vehicle"))
        elif code=="HR":
            self.count("Active employees","Employee","Current status",emp,lambda:self.direct("webroaster.Employee").filter(status="active"))
            self.count("Employees hired in period","Employee","Hire date; current organization ownership",emp,
                lambda:self.direct("webroaster.Employee").filter(hire_date__range=(s,e)))
            self.count("Leave applications overlapping period, pending","Leave","Selected dates; current approval state",emp+("webroaster.view_leave",),
                lambda:self.employee_owned("webroaster.Leave").filter(start_date__lte=e,end_date__gte=s,approval_status="pending"),"Review pending leave applications.")
            self.count("Training records ending in period","Training","Training end date; not assumed completed",emp+("webroaster.view_training",),
                lambda:self.employee_owned("webroaster.Training").filter(end_date__range=(s,e)))
            self.count("Disciplinary records created","Disciplinary action","Created in period",emp+("webroaster.view_disciplinary_action",),
                lambda:self.employee_owned("webroaster.Disciplinary_Action").filter(created_at__date__range=(s,e)))
            self.missing("Recruitment pipeline / turnover rate","Recruitment and exit history",
                         "Recruitment records lack an authoritative organization owner; current employee status is not historical turnover.")
        elif code=="OPS":
            self.count("Active sites","Site","Current status; direct client ownership",site,lambda:self.sites().filter(status="active"))
            self.count("Deployments overlapping period","Deployment","Date overlap; matching owned client and site",site+("webroaster.view_deployment",),
                lambda:self.site_owned("webroaster.Deployment").filter(client__organization_id=self.org.pk,client_id=F("site__client_id"),start_date__lte=e).filter(Q(end_date__isnull=True)|Q(end_date__gte=s)))
            for status,label,action in [
                ("pending","Pending recorded shifts","Operations reviewer must verify valid submitted shifts."),
                ("verified","Verified recorded shifts",""),
                ("rejected","Rejected recorded shifts","Review rejected records through the controlled review process."),
                ("exception","Recorded attendance exceptions","Investigate unresolved attendance exceptions.")]:
                self.count(label,"Attendance", "Work date in period; current decision status",attendance,
                           lambda st=status:self.attendance().filter(verification_status=st),action)
            self.add("Verified eligible employee-days","Historical attendance evidence","Selected work dates; one day per actual worker/date; not salary amount",attendance,
                self.payable_evidence_days,"days")
            self.count("Supervisor visits started","Supervisor visit","Visit start in period",site+("webroaster.view_supervisorvisit",),
                lambda:self.site_owned("webroaster.SupervisorVisit").filter(supervisor__organization_id=self.org.pk,visit_started_at__date__range=(s,e)))
        elif code=="FIN":
            from webroaster.integrated_financial_reports import append_finance_metrics
            from enterprise.platform_services import support_org
            from enterprise.saas_services import permits
            if support_org(self.user) is None and not permits(self.org.pk,"finance"):
                self.current["metrics"].append({"label":"Finance and accounting measures",
                    "source":"Financial reports","basis":"Subscription entitlement","value":None,
                    "unit":"","status":"Restricted","detail":"Finance module unavailable for this organization."})
            else:
                append_finance_metrics(self)
        elif code=="PROC":
            self.count("Active suppliers","Supplier","Current organization-owned supplier status",supplier,lambda:self.direct("webroaster.Supplier").filter(status="active"))
            self.count("Asset register records","Asset","Current organization-owned register; no item-level details",asset,lambda:self.direct("webroaster.Asset"))
            self.count("Asset records needing condition review","Asset","Current poor/damaged condition",asset,
                lambda:self.direct("webroaster.Asset").filter(condition__in=("poor","damaged")),"Review poor or damaged asset records.")
            self.missing("Procurement requisitions, purchase orders and deliveries","Procurement workflow",
                         "An authoritative organization ownership chain for these legacy requisitions is not connected.")
        elif code=="CS":
            self.count("Organization-owned client records","Client","Current organization ownership",("webroaster.view_client",),lambda:self.direct("webroaster.Client"))
            self.count("Open reported client-site incidents","Incident","Reported in period; not resolved or closed",incident,
                lambda:self.site_owned("webroaster.Incident").filter(date_time__date__range=(s,e)).exclude(status__in=("resolved","closed")),
                "Follow up unresolved client-site incidents.")
            self.missing("Client satisfaction / SLA score","Client feedback","No organization-owned client feedback or SLA outcome register is mapped.")
        elif code=="MKT":
            self.count("New client records","Client","Client created in period",("webroaster.view_client",),
                lambda:self.direct("webroaster.Client").filter(created_at__date__range=(s,e)))
            self.count("Active contracts","Contract","Current status with organization-owned client",contract,
                lambda:self.contracts().filter(contract_status="active"))
            self.count("Contracts expiring within next 30 days","Contract","Current status; forward from generation date",contract,
                lambda:self.contracts().filter(contract_status="active",contract_end_date__range=(t,t+timedelta(days=30))),
                "Plan contract renewals.")
            self.missing("Sales pipeline / marketing conversion","Marketing funnel","No authoritative organization-owned opportunity/funnel source is mapped.")
        elif code=="FLT":
            self.count("Vehicle asset records","Asset","Current scoped asset register; not vehicle availability",asset,
                lambda:self.direct("webroaster.Asset").filter(asset_type="vehicle"))
            self.count("Vehicles requiring condition review","Asset","Current poor/damaged vehicle records",asset,
                lambda:self.direct("webroaster.Asset").filter(asset_type="vehicle",condition__in=("poor","damaged")),
                "Review vehicle condition and maintenance requirements.")
            self.missing("Trips, mileage, fuel and maintenance history","Fleet performance","Dedicated organization-owned fleet operations register is not connected.")
        elif code=="LEG":
            self.count("Employee compliance records expiring in period","Employee compliance record","Expiry date; current employee ownership",emp+("webroaster.view_employeecompliancerecord",),
                lambda:self.employee_owned("webroaster.EmployeeComplianceRecord").filter(expiry_date__range=(s,e)),
                "Review expiring compliance records.")
            self.count("Pending employee compliance records","Employee compliance record","Current status",emp+("webroaster.view_employeecompliancerecord",),
                lambda:self.employee_owned("webroaster.EmployeeComplianceRecord").filter(status="pending"),
                "Complete compliance review.")
            self.count("Contract end dates in period","Contract","Contract end date; current owned client",contract,
                lambda:self.contracts().filter(contract_end_date__range=(s,e)))
            self.missing("Legal cases and regulatory filing outcomes","Legal register","No authoritative organization-owned legal case or filing register is mapped.")
        elif code=="QHSE":
            self.count("Site risk assessments performed","Site risk assessment","Assessment date in period",site+("webroaster.view_siteriskassessment",),
                lambda:self.site_owned("webroaster.SiteRiskAssessment").filter(assessment_date__range=(s,e)))
            self.count("High/critical site assessments due or overdue for review","Site risk assessment","Current next-review date on high/critical records",site+("webroaster.view_siteriskassessment",),
                lambda:self.site_owned("webroaster.SiteRiskAssessment").filter(risk_level__in=("high","critical"),next_review_date__lte=t),
                "Review high-risk assessments due for reassessment.")
            self.count("Reported high/critical incidents","Incident","Incident date in period; status not inferred",incident,
                lambda:self.site_owned("webroaster.Incident").filter(date_time__date__range=(s,e),severity_level__in=("high","critical")),
                "Review high-severity incident handling.")
            self.missing("Dedicated safety inspections / environmental indicators","QHSE register","No separate organization-owned inspection or environmental measure is mapped.")
        elif code=="ICT":
            self.missing("ICT service availability, tickets and resolution times","ICT service register",
                         "No authoritative organization-owned ICT service-desk or availability model is mapped.")
        elif code=="AUD":
            self.missing("Internal audit engagements, findings and closure","Internal Audit",
                         "Existing application audit logs are protected and have no organization owner. No audit finding totals are inferred.")
        else:
            self.missing("Department performance metrics","Department catalogue","No validated organization-owned source has been configured for this department.")

    def build(self):
        departments=list(Department.objects.filter(organization=self.org,is_active=True))
        departments.sort(key=lambda d:(ORDER.index(d.code) if d.code in ORDER else len(ORDER),d.name.casefold(),d.pk))
        for d in departments:
            self.current={"code":d.code,"name":d.name,"metrics":[]}
            # assignment_count already returns an integer. Use the scalar
            # measure path, not the QuerySet-only count wrapper.
            self.add("Currently assigned active employees","Employee assignment","Current active assignment; employees counted distinctly",
                     ("webroaster.view_employee","enterprise.view_branch","enterprise.view_department"),
                     lambda code=d.code:self.assignment_count(code))
            self.fill(d.code)
            rows=self.current["metrics"]
            self.current["available"]=sum(r["status"]=="Available" for r in rows)
            self.current["restricted"]=sum(r["status"]=="Restricted" for r in rows)
            self.current["unconnected"]=sum(r["status"] in ("Not connected","Unavailable") for r in rows)
            self.sections.append(self.current)
        # Recheck grants, including entry role, before returning any result or export.
        if self.org.pk not in {o.pk for o in executive_organizations(self.user)} or not permitted(
            self.user,self.org.pk,tuple(sorted(self.used_permissions))
        ):
            raise PermissionDenied("Executive report authorization changed.")
        return {"organization":self.org.name,"organization_id":self.org.pk,"start":self.start.isoformat(),
                "end":self.end.isoformat(),"generated":timezone.localtime().strftime("%Y-%m-%d %H:%M %Z"),
                "sections":self.sections,"actions":self.actions,
                "coverage":{"departments":len(self.sections),"available":sum(d["available"] for d in self.sections),
                             "restricted":sum(d["restricted"] for d in self.sections),
                             "unconnected":sum(d["unconnected"] for d in self.sections)}}

def private(response):
    response["Cache-Control"]="no-store, private"
    response["X-Content-Type-Options"]="nosniff"
    return response

@never_cache
@login_required
@require_GET
def consolidated_report(request):
    allowed_keys={"organization_id","period","start","end","format"}
    if set(request.GET)-allowed_keys or any(len(request.GET.getlist(k))!=1 for k in request.GET):
        raise PermissionDenied("Unexpected or duplicated report filters.")
    organizations=executive_organizations(request.user)
    if not organizations:
        raise PermissionDenied("Executive report authorization required.")
    selected=None
    raw=request.GET.get("organization_id")
    if raw:
        if not raw.isascii() or not raw.isdecimal() or len(raw)>18:
            raise PermissionDenied("Invalid organization.")
        selected=next((o for o in organizations if o.pk==int(raw)),None)
        if selected is None:raise PermissionDenied("Organization outside report scope.")
    elif len(organizations)==1:
        selected=organizations[0]
    fmt=request.GET.get("format","html")
    if fmt not in ("html","pdf","xlsx"):
        raise PermissionDenied("Unsupported export format.")
    try:
        preset,start,end=period_from_query(request.GET,timezone.localdate())
    except ValidationError as exc:
        return private(render(request,"webroaster/executive_management_report.html",{
            "organizations":organizations,"selected":selected,"error":exc.messages[0],"active_model":"executive-report",
            "preset":"custom","start":request.GET.get("start",""),"end":request.GET.get("end",""),
        },status=400))
    report=ReportBuilder(request.user,selected,start,end).build() if selected else None
    if fmt!="html":
        if report is None:raise PermissionDenied("Select an organization before exporting.")
        from webroaster.executive_report_exports import pdf_bytes,xlsx_bytes
        data=pdf_bytes(report) if fmt=="pdf" else xlsx_bytes(report)
        response=HttpResponse(data,content_type="application/pdf" if fmt=="pdf" else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        response["Content-Disposition"]='attachment; filename="SECURE360_Executive_%s_%s.%s"'%(start.isoformat(),end.isoformat(),fmt)
        return private(response)
    return private(render(request,"webroaster/executive_management_report.html",{
        "organizations":organizations,"selected":selected,"report":report,"preset":preset,"start":start.isoformat(),"end":end.isoformat(),
        "active_model":"executive-report",
    }))
