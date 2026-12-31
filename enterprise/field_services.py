"""Device-authenticated field evidence; only an existing authorized recorder may transfer a pair."""
import datetime as dt
from decimal import Decimal
from hashlib import sha256
from hmac import compare_digest
import json,math,re,secrets,uuid
from zoneinfo import ZoneInfo
from django.core.exceptions import PermissionDenied,ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from enterprise import platform_services as mt1
from enterprise.localization_services import require_scope,zone
from enterprise.field_models import FieldSitePolicy,FieldDevice,FieldSubject,FieldCapture,FieldReconciliation,FieldDisposition
from webroaster.models import Attendance,Client,Contract,Deployment,Employee,RosterAssignment,Shift,Site
from webroaster.secure_attendance_services import locked_site_owner,locked_identity,has_explicit_site_eligibility,require_delegated_record_editable
from webroaster.scoped_attendance_views import lock_scope
UTC=dt.timezone.utc
PERMS=("webroaster.view_attendance","webroaster.add_attendance","webroaster.change_attendance")
MODES=("gps","nfc","biometric")
class Conflict(ValidationError):pass
def deny(ok):
    if not ok:raise PermissionDenied("Field operation outside authorized scope.")
def valid(ok,msg):
    if not ok:raise ValidationError(msg)
def reference(v):
    v=str(v or "").strip();valid(12<=len(v)<=300,"Provide the actual reference or reason (12–300 characters).");return v
def as_uuid(v):
    try:u=uuid.UUID(str(v))
    except (ValueError,TypeError,AttributeError):raise ValidationError("Invalid event or device identifier.")
    valid(str(u)==str(v),"Use a canonical UUID.");return u
def identifier(v):
    valid(type(v) is int and 0<v<=9223372036854775807,"Invalid identifier.");return v
def coordinate(v,limit,places=7,signed=True):
    valid(type(v) is str and len(v)<=30 and re.fullmatch(r"-?[0-9]+(?:\.[0-9]+)?",v) is not None,"Use decimal coordinate strings.")
    d=Decimal(v)
    valid(d.is_finite() and -limit<=d<=limit and (signed or d>=0) and -d.as_tuple().exponent<=places,"Coordinate or accuracy out of range.")
    return d
def parse_time(v):
    valid(type(v) is str and len(v)<=45,"Use an ISO 8601 timestamp with offset.")
    try:t=dt.datetime.fromisoformat(v.replace("Z","+00:00"))
    except ValueError:raise ValidationError("Invalid capture timestamp.")
    valid(timezone.is_aware(t),"Capture timestamp must include an offset.")
    try:return t.astimezone(UTC)
    except (ValueError,OverflowError):raise ValidationError("Invalid capture timestamp.")
def digest(v):return sha256(v.encode("ascii")).hexdigest()
def site_lock(org,site_id,active=True):
    try:site,owner=locked_site_owner(site_id)
    except (Site.DoesNotExist,Client.DoesNotExist,Contract.DoesNotExist):raise PermissionDenied("Site unavailable.")
    deny(owner==org and (not active or site.status=="active"))
    from enterprise.models import Organization
    deny(Organization.objects.filter(pk=org,is_active=True).exists())
    return site
def site_queryset(org,active=True):
    base=Site.objects.filter(status="active") if active else Site.objects.all()
    return base.filter(
        Q(client__organization_id=org,contract__isnull=True) |
        Q(client__isnull=True,contract__client__organization_id=org) |
        Q(client__organization_id=org,contract__client_id=models_F("client_id"))
    ).order_by("site_name","pk")
def models_F(name):
    from django.db.models import F
    return F(name)
def active_policy(org,site_id,at):
    return FieldSitePolicy.objects.filter(organization_id=org,site_id=site_id,effective_from__lte=at).first()
@transaction.atomic
def add_policy(user,org,site_id,latitude,longitude,radius,accuracy,time_zone,reason):
    require_scope(user,org,write=True);site=site_lock(org,site_id)
    deny(type(radius) is int and type(accuracy) is int)
    valid(20<=radius<=5000 and 5<=accuracy<=min(200,radius),"Invalid geofence radius or accuracy threshold.")
    p=FieldSitePolicy.objects.create(organization_id=org,site=site,latitude=coordinate(latitude,90),longitude=coordinate(longitude,180),radius_m=radius,max_accuracy_m=accuracy,time_zone=zone(time_zone),reference=reference(reason),effective_from=timezone.now(),created_by=user)
    mt1.audit(user,"mt3_site_policy",org,site_id=site.pk,policy_id=p.pk)
    return p
@transaction.atomic
def enroll_device(user,org,site_id,name,mode,days,reason):
    require_scope(user,org,write=True);site=site_lock(org,site_id)
    now=timezone.now();valid(active_policy(org,site.pk,now) is not None,"Record the site capture policy first.")
    name=str(name or "").strip();valid(1<=len(name)<=100 and mode in MODES,"Invalid device label or mode.")
    valid(type(days) is int and 1<=days<=90,"Device expiry must be 1–90 days.")
    token=secrets.token_urlsafe(32)
    d=FieldDevice.objects.create(organization_id=org,site=site,name=name,mode=mode,token_hash=digest(token),created_by=user,valid_until=now+dt.timedelta(days=days),reference=reference(reason))
    mt1.audit(user,"mt3_device_enroll",org,site_id=site.pk,device_id=str(d.pk),mode=mode)
    return d,f"{d.pk}.{token}"
def owned_device(org,device_id,active=True):
    d=FieldDevice.objects.filter(pk=device_id,organization_id=org).first()
    deny(d is not None);site_lock(org,d.site_id,active=active)
    return FieldDevice.objects.select_for_update().get(pk=d.pk,organization_id=org)
@transaction.atomic
def revoke_device(user,org,device_id,reason):
    require_scope(user,org,write=True);d=owned_device(org,device_id,active=False);deny(d.active)
    d.active=False;d.revoked_at=timezone.now();d.revoked_by=user;d.revocation_reason=reference(reason)
    d.save(update_fields=["active","revoked_at","revoked_by","revocation_reason"])
    mt1.audit(user,"mt3_device_revoke",org,device_id=str(d.pk))
def device_active(d,now):
    return bool(d.active and d.revoked_at is None and d.revoked_by_id is None and d.created_at<=now<d.valid_until)
@transaction.atomic
def add_subject(user,org,device_id,employee_id,reason):
    require_scope(user,org,write=True);d=owned_device(org,device_id)
    now=timezone.now();deny(device_active(d,now) and d.mode in ("nfc","biometric"))
    emp=Employee.objects.select_for_update().filter(pk=employee_id,organization_id=org,status="active",role__in=("guard","supervisor")).first();deny(emp is not None)
    p=active_policy(org,d.site_id,now);deny(p is not None)
    deny(has_explicit_site_eligibility(employee_id=emp.pk,site=d.site,work_date=now.astimezone(ZoneInfo(p.time_zone)).date()))
    valid(not FieldSubject.objects.filter(device=d,employee=emp,active=True).exists(),"An active device binding already exists.")
    secret=secrets.token_urlsafe(24)
    b=FieldSubject.objects.create(device=d,employee=emp,reference_hash=digest(secret),created_by=user,enrollment_reference=reference(reason))
    mt1.audit(user,"mt3_subject_enroll",org,device_id=str(d.pk),subject_id=b.pk,employee_id=emp.pk)
    return b,secret
@transaction.atomic
def revoke_subject(user,org,subject_id,reason):
    require_scope(user,org,write=True)
    initial=FieldSubject.objects.filter(pk=subject_id,device__organization_id=org).first();deny(initial is not None)
    d=owned_device(org,initial.device_id,active=False)
    b=FieldSubject.objects.select_for_update().get(pk=initial.pk,device=d);deny(b.active)
    b.active=False;b.revoked_at=timezone.now();b.revoked_by=user;b.revocation_reason=reference(reason)
    b.save(update_fields=["active","revoked_at","revoked_by","revocation_reason"])
    mt1.audit(user,"mt3_subject_revoke",org,device_id=str(d.pk),subject_id=b.pk)
def authenticate_device(header):
    deny(type(header) is str and len(header)<=110)
    m=re.fullmatch(r"Bearer ([0-9a-f-]{36})\.([A-Za-z0-9_-]{43})",header);deny(m is not None)
    try:device_id=uuid.UUID(m.group(1))
    except ValueError:raise PermissionDenied("Device authentication required.")
    deny(str(device_id)==m.group(1))
    secret_hash=digest(m.group(2))
    d=FieldDevice.objects.filter(pk=device_id).first()
    deny(d is not None and compare_digest(d.token_hash,secret_hash) and device_active(d,timezone.now()))
    site_lock(d.organization_id,d.site_id)
    cur=FieldDevice.objects.select_for_update().get(pk=d.pk)
    deny(cur.organization_id==d.organization_id and cur.site_id==d.site_id and compare_digest(cur.token_hash,secret_hash) and device_active(cur,timezone.now()))
    return cur
def matching_attendance(d,attendance_id,employee_id):
    a=Attendance.objects.select_for_update(of=("self",)).filter(pk=attendance_id,site_id=d.site_id,employee_id=employee_id,scheduled_guard_id=employee_id,employee__organization_id=d.organization_id,scheduled_guard__organization_id=d.organization_id,employee__status="active").first()
    deny(a is not None and a.shift_id is not None and a.deployment_id is not None and a.roster_assignment_id is not None)
    deny(a.attended_guard_id in (None,employee_id) and a.employee.role in ("guard","supervisor"))
    dep=Deployment.objects.select_for_update().filter(pk=a.deployment_id,site_id=d.site_id,client__organization_id=d.organization_id,status="active",start_date__lte=a.date).filter(Q(end_date__isnull=True)|Q(end_date__gte=a.date)).first()
    deny(dep is not None and dep.client_id==(d.site.contract.client_id if d.site.contract_id else d.site.client_id))
    deny(a.shift.shift_type in dep.covered_shift_types)
    assign=RosterAssignment.objects.select_for_update(of=("self",)).filter(pk=a.roster_assignment_id,guard_id=employee_id,site_id=d.site_id,shift_id=a.shift_id,deployment_id=dep.pk,date=a.date,status__in=("scheduled","confirmed","completed"),roster__period_start__lte=a.date,roster__period_end__gte=a.date).exclude(roster__status="cancelled").exclude(assignment_type="rest").first()
    deny(assign is not None)
    deny(has_explicit_site_eligibility(employee_id=employee_id,site=d.site,work_date=a.date))
    return a
def placeholder(a):
    return (a.verification_status=="pending" and a.recorded_by_id is None and a.verified_by_id is None and a.verified_at is None and a.reviewed_by_user_id is None and a.reviewed_by_employee_id is None and a.reviewed_at is None and not a.review_reason and
        a.attendance_source=="deployment_roster" and a.roster_assignment_id and not a.present and a.attended_guard_id is None and a.employee_id==a.scheduled_guard_id and a.reason=="Awaiting supervisor verification" and not a.remarks and not a.verification_method and a.time_out is None)
def geofence(p,lat,lon,accuracy):
    if lat is None:return "device_site_only",None
    a1,a2=math.radians(float(p.latitude)),math.radians(float(lat))
    dlat=a2-a1;dlon=math.radians(float(lon-p.longitude))
    h=max(0.0,min(1.0,math.sin(dlat/2)**2+math.cos(a1)*math.cos(a2)*math.sin(dlon/2)**2))
    distance=Decimal(str(6371008.8*2*math.asin(math.sqrt(h)))).quantize(Decimal("0.01"))
    if accuracy>p.max_accuracy_m:return "uncertain",distance
    if distance+accuracy<=p.radius_m:return "inside",distance
    if distance-accuracy>p.radius_m:return "outside",distance
    return "uncertain",distance
def wall_utc(day,t,z):
    naive=dt.datetime.combine(day,t.replace(tzinfo=None))
    a=naive.replace(tzinfo=z,fold=0);b=naive.replace(tzinfo=z,fold=1)
    valid(a.utcoffset()==b.utcoffset() and a.astimezone(UTC).astimezone(z).replace(tzinfo=None)==naive,"Ambiguous or nonexistent shift wall time.")
    return a.astimezone(UTC)
def in_window(a,p,stamp,direction):
    z=ZoneInfo(p.time_zone);sd=a.date;ed=sd+dt.timedelta(days=1) if a.shift.end_time<=a.shift.start_time else sd
    expected=wall_utc(sd,a.shift.start_time,z) if direction=="in" else wall_utc(ed,a.shift.end_time,z)
    return abs((stamp-expected).total_seconds())<=7200
@transaction.atomic
def roster(header,day):
    d=authenticate_device(header)
    try:day=dt.date.fromisoformat(day)
    except (TypeError,ValueError):raise ValidationError("Invalid roster date.")
    p=active_policy(d.organization_id,d.site_id,timezone.now());deny(p is not None)
    today=timezone.now().astimezone(ZoneInfo(p.time_zone)).date()
    valid(today-dt.timedelta(days=7)<=day<=today+dt.timedelta(days=1),"Roster date outside capture window.")
    q=Attendance.objects.filter(site_id=d.site_id,date=day,employee__organization_id=d.organization_id,scheduled_guard__organization_id=d.organization_id,verification_status="pending",recorded_by__isnull=True,attendance_source="deployment_roster",roster_assignment__isnull=False).order_by("pk")[:201]
    valid(len(q)<=200,"Too many roster rows; provision a narrower site.")
    rows=[]
    for a in q:
        try:matched=matching_attendance(d,a.pk,a.employee_id)
        except PermissionDenied:continue
        if placeholder(matched):
            rows.append({"attendance_id":a.pk,"employee_id":a.employee_id,"employee_number":a.employee.employee_number,"shift":a.shift.shift_type,"date":a.date.isoformat()})
    return {"site_id":d.site_id,"mode":d.mode,"date":day.isoformat(),"time_zone":p.time_zone,"rows":rows}

@transaction.atomic
def ingest(header,data):
    d=authenticate_device(header)
    required={"event_id","attendance_id","employee_id","method","direction","captured_at"}
    allowed=required|{"latitude","longitude","accuracy_m","subject_reference"}
    valid(type(data) is dict and required.issubset(data) and not set(data)-allowed,"Invalid field event schema.")
    event_id=as_uuid(data["event_id"]);aid=identifier(data["attendance_id"]);eid=identifier(data["employee_id"])
    valid(data["method"]==d.mode and data["direction"] in ("in","out"),"Device mode or direction mismatch.")
    payload_hash=sha256(json.dumps(data,sort_keys=True,separators=(",",":"),ensure_ascii=True).encode()).hexdigest()
    old=FieldCapture.objects.filter(device=d,event_id=event_id).first()
    if old:
        if not compare_digest(old.payload_hash,payload_hash):raise Conflict("Event identifier already used for another payload.")
        return old,False
    stamp=parse_time(data["captured_at"]);now=timezone.now()
    valid(d.created_at<=stamp<d.valid_until and now-dt.timedelta(days=7)<=stamp<=now+dt.timedelta(minutes=2),"Capture outside authorized time window.")
    a=matching_attendance(d,aid,eid)
    subject=None
    if d.mode in ("nfc","biometric"):
        raw=data.get("subject_reference")
        deny(type(raw) is str and re.fullmatch(r"[A-Za-z0-9_-]{32}",raw) is not None)
        subject=FieldSubject.objects.select_for_update().filter(device=d,employee_id=eid,reference_hash=digest(raw),active=True,revoked_at__isnull=True,revoked_by__isnull=True,created_at__lte=stamp).first()
        deny(subject is not None)
    else:valid("subject_reference" not in data,"GPS events do not use a biometric or NFC subject.")
    coords={"latitude","longitude","accuracy_m"};supplied=coords&set(data)
    valid(not supplied or supplied==coords,"All three GPS fields are required together.")
    valid(d.mode!="gps" or supplied==coords,"GPS evidence requires coordinates and accuracy.")
    lat=lon=acc=None
    if supplied:
        lat=coordinate(data["latitude"],90);lon=coordinate(data["longitude"],180);acc=coordinate(data["accuracy_m"],100000,2,False);valid(acc>0,"Accuracy must be positive.")
    p=active_policy(d.organization_id,d.site_id,stamp)
    issue="";geo="unconfigured";distance=None
    if not p:issue="NO_EFFECTIVE_SITE_POLICY"
    else:
        geo,distance=geofence(p,lat,lon,acc)
        if geo in ("outside","uncertain"):issue="GPS_OUTSIDE_OR_UNCERTAIN"
        try:
            if not in_window(a,p,stamp,data["direction"]):issue=issue or "OUTSIDE_SHIFT_WINDOW"
        except ValidationError:issue=issue or "AMBIGUOUS_SHIFT_TIME"
    if not placeholder(a):issue=issue or "TARGET_NOT_UNTOUCHED_PLACEHOLDER"
    ev=FieldCapture.objects.create(device=d,event_id=event_id,payload_hash=payload_hash,attendance=a,employee_id=eid,policy=p,subject=subject,direction=data["direction"],captured_at=stamp,latitude=lat,longitude=lon,accuracy_m=acc,distance_m=distance,geo_state=geo,state="exception" if issue else "candidate",issue=issue)
    return ev,True

def operations_actor(user,org,site,day):
    # No local owner policy or implicit superuser shortcut.
    deny(mt1.managed_kind(user) is None)
    a=lock_scope(user,org,PERMS)
    actor,emp,_=locked_identity(user=a,organization_id=org)
    deny(emp.role in ("supervisor","manager","operations_officer") and has_explicit_site_eligibility(employee_id=emp.pk,site=site,work_date=day))
    return actor,emp
def used(event):
    return FieldDisposition.objects.filter(capture=event).exists() or FieldReconciliation.objects.filter(Q(check_in=event)|Q(check_out=event)).exists()
@transaction.atomic
def reconcile(user,org,check_in_id,check_out_id,reason):
    initial=FieldCapture.objects.filter(pk=check_in_id,device__organization_id=org).first();deny(initial is not None)
    site=site_lock(org,initial.device.site_id)
    a=Attendance.objects.select_for_update(of=("self",)).get(pk=initial.attendance_id)
    actor,emp=operations_actor(user,org,site,a.date)
    deny(emp.pk not in (a.employee_id,a.scheduled_guard_id,a.attended_guard_id))
    events={e.pk:e for e in FieldCapture.objects.select_for_update(of=("self",)).filter(pk__in=(check_in_id,check_out_id),device__organization_id=org,device__site=site)}
    e=events.get(check_in_id);f=events.get(check_out_id)
    deny(e is not None and f is not None and e.direction=="in" and f.direction=="out" and e.attendance_id==f.attendance_id==a.pk and e.employee_id==f.employee_id==a.scheduled_guard_id)
    valid(e.state==f.state=="candidate" and not used(e) and not used(f),"Only unreconciled candidate evidence may be transferred.")
    deny(e.policy_id is not None and e.policy_id==f.policy_id and e.policy.organization_id==org and e.policy.site_id==site.pk)
    deny(e.device.mode in MODES and f.device.mode in MODES and e.device.active and f.device.active and e.device.revoked_at is None and f.device.revoked_at is None)
    for ev in (e,f):
        if ev.device.mode in ("nfc","biometric"):deny(ev.subject_id and ev.subject.active and ev.subject.revoked_at is None and ev.subject.device_id==ev.device_id and ev.subject.employee_id==a.scheduled_guard_id)
        matching_attendance(ev.device,a.pk,a.scheduled_guard_id)
        deny(in_window(a,ev.policy,ev.captured_at,ev.direction))
    now=timezone.now()
    valid(e.captured_at<f.captured_at<=now,"A chronological, completed pair is required.")
    deny(a.date<=timezone.localdate() and placeholder(a))
    require_delegated_record_editable(a,actor)
    valid(not FieldReconciliation.objects.filter(attendance=a).exists(),"Shift already reconciled.")
    note=reference(reason);z=ZoneInfo(e.policy.time_zone)
    a.present=True;a.attended_guard_id=a.scheduled_guard_id;a.employee_id=a.scheduled_guard_id
    a.recorded_by=actor;a.attendance_source="field_sync";a.reason="Field capture reconciled for independent review"
    a.remarks=note
    a.time_in=e.captured_at.astimezone(z).time().replace(tzinfo=None);a.time_out=f.captured_at.astimezone(z).time().replace(tzinfo=None)
    a.check_in_latitude=e.latitude;a.check_in_longitude=e.longitude;a.check_out_latitude=f.latitude;a.check_out_longitude=f.longitude
    aa=[x for x in (e.accuracy_m,f.accuracy_m) if x is not None];dd=[x for x in (e.distance_m,f.distance_m) if x is not None]
    a.location_accuracy=max(aa) if aa else None;a.distance_from_site=max(dd) if dd else None
    a.save()
    result=FieldReconciliation.objects.create(attendance=a,check_in=e,check_out=f,recorder=actor,reason=note)
    mt1.audit(actor,"mt3_pending_attendance_transfer",org,attendance_id=a.pk,reconciliation_id=result.pk,check_in=e.pk,check_out=f.pk,verified=False)
    return result
@transaction.atomic
def dismiss(user,org,event_id,reason):
    initial=FieldCapture.objects.filter(pk=event_id,device__organization_id=org).first();deny(initial is not None)
    site=site_lock(org,initial.device.site_id)
    actor,emp=operations_actor(user,org,site,initial.attendance.date)
    deny(emp.pk!=initial.employee_id)
    event=FieldCapture.objects.select_for_update(of=("self",)).get(pk=event_id)
    valid(not used(event),"Event has already been reconciled or dismissed.")
    obj=FieldDisposition.objects.create(capture=event,recorder=actor,reason=reference(reason))
    mt1.audit(actor,"mt3_capture_dismiss",org,event_id=event.pk,disposition_id=obj.pk)
    return obj

def assert_reconciliation_integrity(a):
    link=FieldReconciliation.objects.select_related("check_in__device","check_in__policy","check_out__device","check_out__policy").filter(attendance=a).first()
    if link is None:
        deny(a.attendance_source!="field_sync")
        return
    e,f=link.check_in,link.check_out
    deny(a.attendance_source=="field_sync" and a.present and a.recorded_by_id==link.recorder_id and a.remarks==link.reason)
    deny(e.state==f.state=="candidate" and e.direction=="in" and f.direction=="out" and e.attendance_id==f.attendance_id==a.pk and e.employee_id==f.employee_id==a.employee_id==a.scheduled_guard_id==a.attended_guard_id)
    deny(e.policy_id and e.policy_id==f.policy_id and e.device.site_id==f.device.site_id==a.site_id and e.device.organization_id==f.device.organization_id==e.policy.organization_id)
    z=ZoneInfo(e.policy.time_zone)
    aa=[x for x in (e.accuracy_m,f.accuracy_m) if x is not None];dd=[x for x in (e.distance_m,f.distance_m) if x is not None]
    deny(a.time_in==e.captured_at.astimezone(z).time().replace(tzinfo=None) and a.time_out==f.captured_at.astimezone(z).time().replace(tzinfo=None))
    deny((a.check_in_latitude,a.check_in_longitude,a.check_out_latitude,a.check_out_longitude,a.location_accuracy,a.distance_from_site)==(e.latitude,e.longitude,f.latitude,f.longitude,max(aa) if aa else None,max(dd) if dd else None))
    for ev in (e,f):
        matching_attendance(ev.device,a.pk,a.employee_id)
        deny(in_window(a,ev.policy,ev.captured_at,ev.direction))
