"""MT.3 configuration, field API and existing scoped operations recording queue."""
import json,ipaddress
from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied,ValidationError,RequestDataTooBig
from django.db import IntegrityError,transaction
from django.http import JsonResponse
from django.shortcuts import render,redirect
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt,csrf_protect
from django.views.decorators.http import require_http_methods,require_safe
from django.utils import timezone
from enterprise import field_services as s,platform_services as mt1
from enterprise.platform_views import selected
from enterprise.localization_services import require_scope
from enterprise.field_models import FieldDevice,FieldSitePolicy,FieldSubject,FieldCapture
from enterprise.models import Organization
from webroaster.models import Employee
from webroaster.executive_management_report import private
from webroaster.scoped_attendance_views import lock_scope
from webroaster.secure_attendance_services import locked_identity,has_explicit_site_eligibility

def reason():return forms.CharField(min_length=12,max_length=300,label="Actual reference or reason (no secrets)",widget=forms.Textarea(attrs={"rows":2}))
class PolicyForm(forms.Form):
    site_id=forms.ChoiceField(label="Site")
    latitude=forms.CharField(max_length=30)
    longitude=forms.CharField(max_length=30)
    radius=forms.IntegerField(min_value=20,max_value=5000,label="Radius (metres)")
    accuracy=forms.IntegerField(min_value=5,max_value=200,label="Maximum GPS accuracy (metres)")
    time_zone=forms.CharField(max_length=80,label="IANA time zone")
    reason=reason()
    def __init__(self,*args,sites,**kwargs):
        super().__init__(*args,**kwargs);self.fields["site_id"].choices=sites
class DeviceForm(forms.Form):
    site_id=forms.ChoiceField(label="Site")
    name=forms.CharField(max_length=100)
    mode=forms.ChoiceField(choices=[("gps","GPS"),("nfc","NFC adapter"),("biometric","Biometric adapter")])
    days=forms.IntegerField(min_value=1,max_value=90,initial=30,label="Validity (days)")
    reason=reason()
    def __init__(self,*args,sites,**kwargs):
        super().__init__(*args,**kwargs);self.fields["site_id"].choices=sites
class SubjectForm(forms.Form):
    device_id=forms.ChoiceField(label="Enrolled biometric or NFC device")
    employee_id=forms.ChoiceField(label="Employee")
    reason=reason()
    def __init__(self,*args,devices,employees,**kwargs):
        super().__init__(*args,**kwargs);self.fields["device_id"].choices=devices;self.fields["employee_id"].choices=employees
class RevokeDeviceForm(forms.Form):
    device_id=forms.ChoiceField(label="Device")
    reason=reason()
    def __init__(self,*args,devices,**kwargs):
        super().__init__(*args,**kwargs);self.fields["device_id"].choices=devices
class RevokeSubjectForm(forms.Form):
    subject_id=forms.ChoiceField(label="Binding")
    reason=reason()
    def __init__(self,*args,subjects,**kwargs):
        super().__init__(*args,**kwargs);self.fields["subject_id"].choices=subjects
class PairForm(forms.Form):
    check_in_id=forms.IntegerField(min_value=1,label="Check-in event number")
    check_out_id=forms.IntegerField(min_value=1,label="Check-out event number")
    reason=reason()
class DismissForm(forms.Form):
    event_id=forms.IntegerField(min_value=1,label="Event number")
    reason=reason()
def action(request):
    if request.FILES or len(request.POST.getlist("action"))!=1 or any(len(request.POST.getlist(k))!=1 for k in request.POST):
        raise PermissionDenied("Invalid form submission.")
    return request.POST["action"]
def values(form):
    out=dict(form.cleaned_data)
    for k in ("site_id","employee_id","subject_id"):
        if k in out:out[k]=int(out[k])
    return out
def errors(form,e):
    form.add_error(None," ".join(e.messages) if isinstance(e,ValidationError) else "Configuration conflicts with an existing record.")

@never_cache
@login_required
@csrf_protect
@require_http_methods(["GET","HEAD","POST"])
def control(request,org):
    o,ctx=selected(request.user,org);require_scope(request.user,org)
    sites=[(str(x.pk),x.site_name) for x in s.site_queryset(org)]
    owned=s.site_queryset(org,active=False).values("pk")
    devices=FieldDevice.objects.filter(organization=o,site_id__in=owned).select_related("site")
    active=[(str(d.pk),d.name) for d in devices if d.active]
    adapters=[(str(d.pk),d.name) for d in devices if s.device_active(d,timezone.now()) and d.mode in ("biometric","nfc")]
    employees=[(str(e.pk),e.employee_number) for e in Employee.objects.filter(organization=o,status="active",role__in=("guard","supervisor")).order_by("employee_number")[:1000]]
    bindings=FieldSubject.objects.filter(device__organization=o,device__site_id__in=owned,employee__organization=o).select_related("device","employee").order_by("-pk")
    active_bindings=[(str(b.pk),f"{b.device.name} / {b.employee.employee_number}") for b in bindings if b.active]
    pf=PolicyForm(sites=sites);df=DeviceForm(sites=sites);sf=SubjectForm(devices=adapters,employees=employees)
    rd=RevokeDeviceForm(devices=active);rs=RevokeSubjectForm(subjects=active_bindings)
    once=None;kind=None
    if request.method=="POST":
        require_scope(request.user,org,write=True)
        a=action(request)
        if a=="policy":form=pf=PolicyForm(request.POST,sites=sites);fn=s.add_policy
        elif a=="device":form=df=DeviceForm(request.POST,sites=sites);fn=s.enroll_device
        elif a=="subject":form=sf=SubjectForm(request.POST,devices=adapters,employees=employees);fn=s.add_subject
        elif a=="revoke_device":form=rd=RevokeDeviceForm(request.POST,devices=active);fn=s.revoke_device
        elif a=="revoke_subject":form=rs=RevokeSubjectForm(request.POST,subjects=active_bindings);fn=s.revoke_subject
        else:raise PermissionDenied("Invalid field-control action.")
        if form.is_valid():
            try:
                result=fn(request.user,org,**values(form))
                if a in ("device","subject"):_,once=result;kind=a
                else:messages.success(request,"Field configuration recorded.");return redirect("mt3_control",org=org)
            except (ValidationError,IntegrityError) as e:errors(form,e)
    if ctx["platform"]:mt1.audit(request.user,"mt3_support_view",o,resource="field_control")
    events=FieldCapture.objects.filter(device__organization=o,device__site_id__in=owned,employee__organization=o,attendance__scheduled_guard__organization=o).select_related("device__site","employee","attendance","disposition","in_reconciliation","out_reconciliation").order_by("-received_at")[:100]
    policies=FieldSitePolicy.objects.filter(organization=o,site_id__in=owned).select_related("site")[:50]
    return private(render(request,"enterprise/platform/field_control.html",dict(ctx,org=o,policies=policies,devices=devices,bindings=bindings[:100],events=events,policy_form=pf,device_form=df,subject_form=sf,revoke_device_form=rd,revoke_subject_form=rs,once=once,kind=kind)))

@never_cache
@login_required
@csrf_protect
@require_http_methods(["GET","HEAD","POST"])
def operations(request,org):
    from enterprise.saas_services import require_module
    require_module(org,"field")
    if mt1.managed_kind(request.user):raise PermissionDenied("Use the tenant or platform field-control workspace.")
    with transaction.atomic():
        actor=lock_scope(request.user,org,s.PERMS)
        actor,emp,_=locked_identity(user=actor,organization_id=org)
        if emp.role not in ("supervisor","manager","operations_officer"):raise PermissionDenied("Authorized operations recorder required.")
        o=Organization.objects.get(pk=org,is_active=True)
    pf=PairForm();df=DismissForm()
    if request.method=="POST":
        a=action(request)
        if a=="pair":form=pf=PairForm(request.POST);fn=s.reconcile
        elif a=="dismiss":form=df=DismissForm(request.POST);fn=s.dismiss
        else:raise PermissionDenied("Invalid reconciliation action.")
        if form.is_valid():
            try:fn(request.user,org,**form.cleaned_data)
            except (ValidationError,IntegrityError) as e:errors(form,e)
            else:
                messages.success(request,"Evidence transferred to pending attendance; independent verification is required." if a=="pair" else "Evidence dismissed; no attendance or payroll change.")
                return redirect("mt3_operations",org=org)
    rows=[]
    events=FieldCapture.objects.filter(device__organization=o,employee__organization=o,attendance__scheduled_guard__organization=o).select_related("device__site","employee","attendance","disposition","in_reconciliation","out_reconciliation").order_by("-received_at")[:200]
    for e in events:
        try:
            with transaction.atomic():
                site=s.site_lock(org,e.device.site_id)
                actor,emp=s.operations_actor(request.user,org,site,e.attendance.date)
                if emp.pk!=e.employee_id:rows.append(e)
        except PermissionDenied:continue
    return private(render(request,"enterprise/platform/field_operations.html",{"platform":False,"org":o,"events":rows,"pair_form":pf,"dismiss_form":df}))

def safe_transport(request):
    if request.is_secure():return True
    try:local=ipaddress.ip_address(request.META.get("REMOTE_ADDR","")).is_loopback
    except ValueError:local=False
    return bool(settings.DEBUG and local and request.get_host().split(":")[0] in ("127.0.0.1","localhost"))
def json_unique(pairs):
    out={}
    for k,v in pairs:
        if k in out:raise ValueError("Duplicate key")
        out[k]=v
    return out
def receipt(ev,new):
    return {"status":"accepted" if new else "duplicate","capture_id":ev.pk,"event_id":str(ev.event_id),"state":ev.state,"issue":ev.issue,"geo_state":ev.geo_state,"payable":False}
def api_result(body,status=200):
    return private(JsonResponse(body,status=status))
def api_guard(request):
    if not safe_transport(request):raise PermissionDenied("Secure device transport required.")
    if request.user.is_authenticated:raise PermissionDenied("Session credentials do not authorize a device.")
    if request.GET and request.method=="POST":raise PermissionDenied("Query parameters not allowed.")
    header=request.headers.get("Authorization","")
    if not header.startswith("Bearer "):raise PermissionDenied("Device authentication required.")
    return header
@csrf_exempt
@never_cache
@require_http_methods(["POST"])
def ingest(request):
    # CSRF exemption is limited to this bearer-only endpoint, not browser sessions.
    try:
        header=api_guard(request)
        if request.content_type!="application/json":return api_result({"status":"invalid_content_type"},415)
        if len(request.body)>8192:return api_result({"status":"request_too_large"},413)
        data=json.loads(request.body.decode("utf-8"),object_pairs_hook=json_unique,parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
        ev,new=s.ingest(header,data)
        return api_result(receipt(ev,new),201 if new else 200)
    except PermissionDenied:return api_result({"status":"denied"},403)
    except s.Conflict:return api_result({"status":"idempotency_conflict"},409)
    except RequestDataTooBig:return api_result({"status":"request_too_large"},413)
    except (ValueError,UnicodeError,RecursionError,ValidationError):return api_result({"status":"invalid_event"},400)
    except IntegrityError:return api_result({"status":"conflict"},409)
@never_cache
@require_safe
def roster(request):
    try:
        header=api_guard(request)
        if set(request.GET)!={"date"} or len(request.GET.getlist("date"))!=1:return api_result({"status":"invalid_date"},400)
        return api_result(s.roster(header,request.GET["date"]))
    except PermissionDenied:return api_result({"status":"denied"},403)
    except ValidationError:return api_result({"status":"invalid_request"},400)

@never_cache
@require_safe
def capture_page(request):
    if not safe_transport(request):return api_result({"status":"secure_transport_required"},403)
    return private(render(request,"enterprise/platform/field_capture.html"))
