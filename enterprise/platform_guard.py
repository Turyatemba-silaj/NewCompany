"""Fail-closed route boundary for explicitly managed administration accounts."""
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect
from django.urls import resolve,Resolver404
from enterprise import platform_services as svc
SAFE={"GET","HEAD"}
AUTH={"webroaster:login","webroaster:logout","webroaster:password_expired"}
REPORTS={"s360_executive_report","s360_integrated_financial_reports","s360_fin1"}
def gate(request):
    user=getattr(request,"user",None)
    kind=svc.managed_kind(user)
    if not kind:return None
    if request.method in SAFE and request.path_info.startswith("/static/"):return None
    try:
        match=resolve(request.path_info);name=match.view_name
    except Resolver404:raise PermissionDenied("Managed account route unavailable.")
    if name in AUTH:return None
    if name in {"mt6_return","mt6_webhook"}:return None
    if name in {"mt6_workspace","mt6_start","mt6_check","mt6_receipt"}:
        if kind=="platform":
            svc.require_platform(user)
            if name=="mt6_start":raise PermissionDenied("Only the tenant can initiate checkout.")
        else:
            t=svc.require_tenant(user)
            if match.kwargs.get("org")!=t.organization_id or (name in {"mt6_workspace","mt6_receipt"} and request.method not in SAFE):
                raise PermissionDenied("Subscription payment access limited to your own tenant.")
        return None
    if name in {"mt5_dashboard","mt5_billing","mt5_invoice"}:
        if kind=="platform":svc.require_platform(user)
        else:
            t=svc.require_tenant(user)
            if name=="mt5_dashboard" or request.method not in SAFE or match.kwargs.get("org")!=t.organization_id:
                raise PermissionDenied("Subscription billing is limited to your own tenant.")
        return None
    if kind=="tenant":
        t=svc.require_tenant(user)
        from enterprise.saas_services import require_module,RECORD_MODULES
        modules={"mt2_catalogue":"localization","mt2_tenant":"localization","mt3_control":"field",
                 "mt4_group_report":"executive","s360_executive_report":"executive",
                 "s360_integrated_financial_reports":"finance","s360_fin1":"finance"}
        module=modules.get(name)
        if name=="mt1_record":module=RECORD_MODULES.get(match.kwargs.get("resource"),"other")
        if name=="mt1_tenant" and request.method not in SAFE:module="administration"
        if module:require_module(t.organization_id,module)
    if name=="mt4_group_report" and request.method in SAFE:
        if kind=="platform":svc.require_platform(user)
        else:svc.require_tenant(user)
        return None
    if kind=="platform":
        svc.require_platform(user)
        allowed=name in {"mt1_home","mt1_tenant","mt1_record","mt1_support_report","mt1_create","mt2_catalogue","mt2_tenant","mt3_control"}
        if allowed:return None
    else:
        t=svc.require_tenant(user)
        if name in {"mt1_home","mt1_tenant","mt1_record","mt2_catalogue","mt2_tenant","mt3_control"}:return None
        if name in REPORTS and request.method in SAFE:
            if request.GET.get("organization_id",str(t.organization_id))!=str(t.organization_id):raise PermissionDenied("Tenant outside scope.")
            return None
    if name in {"webroaster:home","webroaster:public_home"} and request.method in SAFE:return redirect("mt1_home")
    raise PermissionDenied("Use the managed administration workspace; legacy access is disabled.")
