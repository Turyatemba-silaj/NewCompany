from collections import Counter
from urllib.parse import urlencode
from django.core.exceptions import FieldDoesNotExist, PermissionDenied
from django.core.paginator import Paginator
from django.db import models, transaction
from django.shortcuts import render
from django.utils.cache import patch_vary_headers
from django.utils import timezone
from webroaster.models import Employee

TEMPLATE="secure360_hris/workforce.html"
STATIC="secure360_hris/workforce.css"

def wants_html(request):
    fmt=request.GET.get("format")
    return fmt=="html" if fmt is not None else request.get_preferred_type(["application/json","text/html"])=="text/html"

def available_fields():
    required=("first_name","last_name","employee_number","status")
    result={}
    for name in required+("department","position_title","role_name"):
        try:
            field=Employee._meta.get_field(name)
        except FieldDoesNotExist:
            if name in required: raise RuntimeError("Missing employee field: "+name)
            continue
        if field.concrete and not field.is_relation and isinstance(field,(models.CharField,models.TextField)):
            result[name]=field
        elif name in required:
            raise RuntimeError("Unsupported employee field: "+name)
    owner=Employee._meta.get_field("organization")
    if not owner.is_relation or owner.attname!="organization_id":
        raise RuntimeError("Employee ownership contract differs")
    return result

def label_for(field,value):
    return "Not recorded" if value is None or not str(value).strip() else str(dict(field.flatchoices).get(value,value)).strip()

def load_authorized_rows(organization_id,authorized_rows):
    if not transaction.get_connection().in_atomic_block:
        raise RuntimeError("Authorization transaction required")
    fields=available_fields()
    if not isinstance(authorized_rows,list) or any(not isinstance(r,dict) or r.get("organization_id")!=organization_id or r.get("pk") is None for r in authorized_rows):
        raise PermissionDenied("Invalid scoped employee result")
    ids=[r["pk"] for r in authorized_rows]
    if len(ids)!=len(set(ids)): raise PermissionDenied("Duplicate employee identifiers")
    if not ids: return [],fields
    rows=list(Employee.objects.filter(organization_id=organization_id,pk__in=ids).values("pk","organization_id",*fields).order_by("employee_number","pk"))
    if {r["pk"] for r in rows}!=set(ids) or any(r["organization_id"]!=organization_id for r in rows):
        raise PermissionDenied("Scoped reconciliation failed")
    return rows,fields

def workforce_context(request,organization_id,raw_rows,fields):
    rows=[]
    for r in raw_rows:
        status=label_for(fields["status"],r["status"])
        key=str(r["status"] or "").strip().casefold()
        state="active" if "active" in (key,status.casefold()) else "inactive" if "inactive" in (key,status.casefold()) else "other"
        rows.append(dict(number=label_for(fields["employee_number"],r["employee_number"]),name=" ".join(str(r.get(k) or "").strip() for k in ("first_name","last_name")).strip() or "Not recorded",status=status,state=state,department=label_for(fields["department"],r.get("department")) if "department" in fields else "",position=label_for(fields["position_title"],r.get("position_title")) if "position_title" in fields and r.get("position_title") else label_for(fields["role_name"],r.get("role_name")) if "role_name" in fields else "Not recorded"))
    counts=Counter(r["state"] for r in rows)
    deps=Counter(r["department"] for r in rows) if "department" in fields else Counter()
    statuses=sorted({r["status"] for r in rows},key=str.casefold)
    q=request.GET.get("q","").strip()[:100]
    status=request.GET.get("status","")
    dep=request.GET.get("department","")
    if status not in statuses: status=""
    if dep not in deps: dep=""
    filtered=[r for r in rows if (not q or q.casefold() in " ".join((r["number"],r["name"],r["position"],r["department"])).casefold()) and (not status or r["status"]==status) and (not dep or r["department"]==dep)]
    page=Paginator(filtered,25).get_page(request.GET.get("page","1"))
    base=dict(organization_id=organization_id,report="staff",format="html")
    current=dict(base,q=q,status=status,department=dep)
    def link(d): return "?"+urlencode(d)
    return dict(organization_id=organization_id,total=len(rows),active=counts["active"],inactive=counts["inactive"],other=counts["other"],generated_at=timezone.now(),has_department="department" in fields,has_position=bool({"position_title","role_name"}&fields.keys()),departments=[dict(name=k,count=v,percent=round(v*100/len(rows))) for k,v in sorted(deps.items(),key=lambda x:(-x[1],x[0].casefold()))],department_options=sorted(deps,key=str.casefold),status_options=statuses,selected_status=status,selected_department=dep,q=q,page=page,filtered_count=len(filtered),reset_url=link(base),json_url=link(dict(base,format="json")),attendance_url=link(dict(organization_id=organization_id,report="attendance")),previous_url=link(dict(current,page=page.previous_page_number())) if page.has_previous() else "",next_url=link(dict(current,page=page.next_page_number())) if page.has_next() else "")

def render_workforce(request,organization_id,authorized_rows):
    rows,fields=load_authorized_rows(organization_id,authorized_rows)
    response=render(None,TEMPLATE,workforce_context(request,organization_id,rows,fields))
    response["Cache-Control"]="private, no-store"
    patch_vary_headers(response,("Accept",))
    return response
