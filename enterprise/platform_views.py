from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied,ValidationError
from django.core.paginator import Paginator
from django.db import IntegrityError
from django.http import Http404
from django.shortcuts import render,redirect,get_object_or_404
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods,require_safe,require_POST
from enterprise import platform_services as svc,platform_records as records
from enterprise.models import Organization,EnterpriseRole,EmployeeIdentity
from enterprise.platform_models import TenantAdministrator,TenantSubscription
from webroaster.executive_management_report import private

def context(user):
    k=svc.managed_kind(user)
    if k=="platform":svc.require_platform(user);return {"platform":True,"tenant":None}
    if k=="tenant":return {"platform":False,"tenant":svc.require_tenant(user)}
    raise PermissionDenied("Managed administration authority required.")
def selected(user,org):
    ctx=context(user)
    if not ctx["platform"] and ctx["tenant"].organization_id!=org:raise PermissionDenied("Tenant outside scope.")
    return get_object_or_404(Organization,pk=org),ctx

@never_cache
@login_required
@require_safe
def home(request):
    ctx=context(request.user)
    if ctx["platform"]:
        orgs=list(Organization.objects.order_by("name","pk"))
        subscriptions={s.organization_id:s for s in TenantSubscription.objects.all()}
        assignments={t.organization_id:t for t in TenantAdministrator.objects.filter(active=True).select_related("user")}
        rows=[{"org":o,"subscription":subscriptions.get(o.pk),"administrator":assignments.get(o.pk)} for o in orgs]
        svc.audit(request.user,"mt1_platform_overview",resource="tenant_catalogue")
        return private(render(request,"enterprise/platform/home.html",dict(ctx,rows=rows)))
    return redirect("mt1_tenant",org=ctx["tenant"].organization_id)

@never_cache
@login_required
@require_http_methods(["GET","HEAD","POST"])
def tenant(request,org):
    o,ctx=selected(request.user,org)
    if request.method=="POST":
        if not ctx["platform"]:
            from enterprise.saas_services import require_module
            require_module(org,"administration")
        f=request.POST;action=f.get("action")
        try:
            if ctx["platform"] and action=="subscription":
                svc.register_subscription(request.user,org,f.get("state"),f.get("plan"),f.get("reference"),f.get("reason"))
            elif ctx["platform"] and action=="appoint":
                svc.appoint_tenant(request.user,org,f.get("username"),f.get("reason"))
            elif ctx["platform"] and action in ("invite","resend"):
                if action=="invite":
                    assignment=svc.create_and_appoint(request.user,org,f.get("username"),f.get("email"),f.get("reason"))
                else:
                    assignment=TenantAdministrator.objects.filter(organization=o,active=True,user__is_active=True).select_related("user").first()
                    if not assignment or assignment.user.has_usable_password():raise PermissionDenied("Only a pending setup invitation can be resent.")
                from webroaster.accounts import send_account_password_link,AccountEmailDeliveryError
                try:send_account_password_link(request,assignment.user,invitation=True)
                except AccountEmailDeliveryError:
                    messages.warning(request,"Account appointed; email invitation not delivered. Configure the existing secure email workflow and retry.")
                else:messages.success(request,"Password setup invitation sent.")
            elif not ctx["platform"] and action=="profile":
                svc.update_own_organization(request.user,f.get("name"),f.get("email"),f.get("phone"),f.get("address"),f.get("reason"))
            elif not ctx["platform"] and action=="structure":
                svc.create_structure(request.user,f.get("kind"),f.get("code"),f.get("name"))
            elif not ctx["platform"] and action=="role":
                svc.appoint_department_role(request.user,int(f.get("role_id","")),int(f.get("user_id","")),f.get("reason"))
            else:raise PermissionDenied("Action outside administrative authority.")
        except (ValidationError,IntegrityError,ValueError,EnterpriseRole.DoesNotExist):
            messages.error(request,"Administrative request rejected. Check account, organization, role and evidence.")
        else:messages.success(request,"Administrative change recorded.")
        return redirect("mt1_tenant",org=org)
    if ctx["platform"]:svc.audit(request.user,"mt1_support_view",o,resource="tenant_overview")
    subscription=TenantSubscription.objects.filter(organization=o).first()
    admins=TenantAdministrator.objects.filter(organization=o,active=True).select_related("user")
    identities=[];roles=[]
    if not ctx["platform"]:
        identities=EmployeeIdentity.objects.filter(employee__organization=o,is_active=True,user__is_active=True,user__is_staff=True,user__is_superuser=False).exclude(user=request.user).select_related("user").order_by("user__username")
        roles=EnterpriseRole.objects.filter(is_active=True,group__name__in=svc.DEPARTMENTAL_ROLES).order_by("display_name")
    from enterprise.saas_models import SaasAccount
    from enterprise.saas_services import status,permits,MODULES,RECORD_MODULES
    billing=SaasAccount.objects.filter(organization=o).first()
    allowed=list(MODULES) if ctx["platform"] or not billing or not billing.enforced else [m for m in MODULES if permits(o.pk,m)]
    visible=[(k,label) for k,label in records.catalog() if ctx["platform"] or RECORD_MODULES.get(k,"other") in allowed]
    return private(render(request,"enterprise/platform/tenant.html",dict(ctx,org=o,subscription=subscription,administrators=admins,registers=visible,identities=identities,roles=roles,
        saas_enrolled=bool(billing),saas_status=status(billing)[0] if billing else "",saas_enforced=billing.enforced if billing else False,saas_allowed=allowed)))

@never_cache
@login_required
@require_POST
def create(request):
    svc.require_platform(request.user)
    try:o=svc.register_tenant(request.user,request.POST.get("name"),request.POST.get("code"),request.POST.get("reason"))
    except (ValidationError,IntegrityError):
        messages.error(request,"Tenant registration rejected.");return redirect("mt1_home")
    return redirect("mt1_tenant",org=o.pk)

@never_cache
@login_required
@require_safe
def record(request,org,resource):
    o,ctx=selected(request.user,org)
    if set(request.GET)-{"page"} or any(len(request.GET.getlist(k))!=1 for k in request.GET):raise PermissionDenied("Unexpected register filter.")
    if ctx["platform"]:svc.audit(request.user,"mt1_support_view",o,resource=resource)
    else:
        from enterprise.saas_services import require_module,RECORD_MODULES
        require_module(org,RECORD_MODULES.get(resource,"other"))
    title,headers,qs=records.query(request.user,o,resource)
    page=Paginator(qs,50).get_page(request.GET.get("page",1))
    return private(render(request,"enterprise/platform/records.html",dict(ctx,org=o,title=title,headers=headers,page=page)))

@never_cache
@login_required
@require_safe
def support_report(request,org,report):
    o,ctx=selected(request.user,org)
    if not ctx["platform"]:raise PermissionDenied("Platform report support only.")
    if request.GET.get("format","html")!="html" or request.GET.get("organization_id",str(org))!=str(org):raise PermissionDenied("Support view only; selected organization is fixed.")
    if report not in ("executive","finance","ledger"):raise Http404
    from webroaster.executive_management_report import consolidated_report
    from webroaster.integrated_financial_reports import financial_reports
    from webroaster.fin1_views import ledger
    views={"executive":consolidated_report,"finance":financial_reports,"ledger":ledger}
    original=request.GET
    params=original.copy();params["organization_id"]=str(org)
    # FIN.1 uses no format key for HTML.
    if report=="ledger":params.pop("format",None)
    request.GET=params
    try:
        with svc.support_context(request.user,org,report):return views[report](request)
    finally:request.GET=original
