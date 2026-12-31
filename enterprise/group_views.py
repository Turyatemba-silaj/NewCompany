"""Explicitly selected portfolio reports; safe methods only."""
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import HttpResponse
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe
from django.utils import timezone
from enterprise import group_reporting as g, group_exports as exports
from enterprise.localization_models import LocalizationCurrency
from webroaster.executive_management_report import period_from_query, private
from webroaster.report_presentation import prepare_report

@never_cache
@login_required
@require_safe
def group_report(request):
    kind,allowed=g.scope(request.user)
    if not allowed:raise PermissionDenied("No authorized portfolio organizations.")
    valid_keys={"organization_id","period","start","end","currency","format"}
    if set(request.GET)-valid_keys or any(len(request.GET.getlist(k))!=1 for k in request.GET if k!="organization_id"):
        raise PermissionDenied("Unexpected or duplicate portfolio report filters.")
    selected=g.selection(request.GET.getlist("organization_id"),allowed)
    fmt=request.GET.get("format","html")
    if fmt not in ("html","pdf","xlsx") or (kind=="platform" and fmt!="html"):
        raise PermissionDenied("Platform support is HTML read-only; export requires the ordinary organization-scoped reporting authority.")
    choices=list(LocalizationCurrency.objects.order_by("code"))
    target=request.GET.get("currency","UGX")
    ctx={"organizations":allowed,"selected_ids":[o.pk for o in selected],"choices":choices,"target":target,"platform":kind=="platform",
         "back":reverse("mt1_home") if kind in ("platform","tenant") else reverse("s360_executive_report"),
         "max_orgs":g.MAX_ORGS}
    try:
        preset,start,end=period_from_query(request.GET,timezone.localdate())
        if target not in {c.pk for c in choices}:raise ValidationError("Select a registered presentation currency.")
        ctx.update(start=start.isoformat(),end=end.isoformat())
        if not selected and fmt!="html":raise PermissionDenied("Explicit organization selection required for export.")
        data=g.report(request.user,selected,start,end,target) if selected else None
    except ValidationError as e:
        return private(render(request,"enterprise/platform/group_report.html",dict(ctx,error=e.messages[0],start=request.GET.get("start",""),end=request.GET.get("end","")),status=400))
    if fmt!="html":
        content=exports.pdf_bytes(data) if fmt=="pdf" else exports.xlsx_bytes(data)
        resp=HttpResponse(content,content_type="application/pdf" if fmt=="pdf" else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        resp["Content-Disposition"]=f'attachment; filename="SECURE360_Group_{start}_{end}_{target}.{fmt}"'
        return private(resp)
    ctx["report"]=prepare_report(exports.presentation_report(data)) if data else None
    return private(render(request,"enterprise/platform/group_report.html",ctx))
