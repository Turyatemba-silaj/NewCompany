"""Synthetic only: MT.3 field synchronization and independent review."""
import datetime as dt,json,os,uuid
from decimal import Decimal
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group,Permission
from django.core.exceptions import PermissionDenied,ValidationError
from django.test import TestCase,Client as HttpClient,override_settings
from django.urls import reverse
from django.utils import timezone
from enterprise import test_mt2,field_services as s,field_client as fc
from enterprise.models import EnterpriseRole,UserScopeGrant
from enterprise.field_models import FieldSitePolicy,FieldDevice,FieldSubject,FieldCapture,FieldReconciliation,FieldDisposition
from enterprise.identity_services import verify_employee_identity
from enterprise.authorization import authorize
from enterprise.role_services import ROLE_PREFIX
from webroaster.models import Attendance,Client,Deployment,Employee,Region,Roster,RosterAssignment,Salary,Shift,Site
from webroaster.secure_attendance_services import verify_scoped_attendance,require_delegated_record_editable
from webroaster.historical_payroll_services import historical_shift_count

class MT3Tests(TestCase):
    ref="Synthetic reference evidence only"
    def setUp(self):
        test_mt2.MT2Tests.setUp(self)
        self.org=self.a
        self.day=timezone.localdate()-dt.timedelta(days=1)
        self.region=Region.objects.create(region_name="Synthetic MT3 area")
        c=Client.objects.create(organization=self.a,client_name="Synthetic MT3 client",contact_person="Test",phone_number="0700000000",email="test@example.test",address="Synthetic")
        self.site=Site.objects.create(client=c,region=self.region,site_name="Synthetic MT3 site",site_address="Synthetic",day_shift_guards=1,night_shift_guards=0)
        self.guard=self.employee("guard","security_guard")
        self.rec_emp=self.employee("manager","operations_officer")
        self.ver_emp=self.employee("manager","operations_officer")
        self.site.guards.add(self.guard,self.rec_emp,self.ver_emp)
        self.shift=Shift.objects.create(start_time=dt.time(7,11),end_time=dt.time(18,11),hours_per_shift=0)
        dep=Deployment.objects.create(client=c,site=self.site,shift=self.shift,shift_coverage="day",start_date=self.day,end_date=self.day,status="active")
        roster=Roster.objects.create(period_start=self.day,period_end=self.day,deployment_area=self.region,status="draft")
        assignment=RosterAssignment.objects.create(roster=roster,guard=self.guard,site=self.site,shift=self.shift,deployment=dep,date=self.day)
        self.record=Attendance.objects.create(deployment=dep,roster_assignment=assignment,site=self.site,shift=self.shift,scheduled_guard=self.guard,employee=self.guard,present=False,reason="Awaiting supervisor verification",date=self.day,time_in=self.shift.start_time,attendance_source="deployment_roster")
        # Match the existing dedicated role contract, not a direct Django group.
        group=Group.objects.create(name=ROLE_PREFIX+"Synthetic MT3 operations")
        self.operations_group=group
        role=EnterpriseRole(group=group,display_name="Synthetic MT3 operations",is_active=True)
        role.full_clean();role.save()
        role.permissions.set(Permission.objects.filter(content_type__app_label="webroaster",codename__in=("view_attendance","change_attendance","add_attendance")))
        U=get_user_model()
        self.recorder=U.objects.create_user(username="mt3-recorder",is_staff=True,password=None)
        self.verifier=U.objects.create_user(username="mt3-verifier",is_staff=True,password=None)
        for user,emp in ((self.recorder,self.rec_emp),(self.verifier,self.ver_emp)):
            verify_employee_identity(actor=self.recovery,employee_id=emp.pk,user_id=user.pk,reason=self.ref)
            grant=UserScopeGrant(user=user,role=group,organization=self.a,valid_from=timezone.now(),granted_by=self.recovery,grant_reason=self.ref,is_active=True)
            grant.full_clean();grant.save()
        self.policy=s.add_policy(self.tenant,self.a.pk,self.site.pk,"0.3","32.5",100,30,"Africa/Kampala",self.ref)
        self.stamp=s.wall_utc(self.day,self.shift.start_time,s.ZoneInfo("Africa/Kampala"))
        self.earlier=self.stamp-dt.timedelta(hours=1)
        FieldSitePolicy.objects.filter(pk=self.policy.pk).update(effective_from=self.earlier)
        self.device,self.key=self.device_for("gps")
    def employee(self,role,position,org=None):
        token=uuid.uuid4().hex[:12]
        return Employee.objects.create(organization=org or self.a,first_name="Synthetic",last_name=role,date_of_birth=dt.date(1990,1,1),gender="M",phone_number="0700000000",email=token+"@example.test",address="Synthetic",national_id="MT3-"+token,role=role,position=position,department="operations",hire_date=dt.date(2020,1,1),status="active")
    def device_for(self,mode):
        d,k=s.enroll_device(self.tenant,self.a.pk,self.site.pk,"Synthetic "+mode,mode,30,self.ref)
        FieldDevice.objects.filter(pk=d.pk).update(created_at=self.earlier)
        return d,k
    def binding(self,d):
        b,key=s.add_subject(self.tenant,self.a.pk,d.pk,self.guard.pk,self.ref)
        FieldSubject.objects.filter(pk=b.pk).update(created_at=self.earlier)
        return b,key
    def event(self,direction="in",**changes):
        stamp=self.stamp if direction=="in" else s.wall_utc(self.day,self.shift.end_time,s.ZoneInfo("Africa/Kampala"))
        event={"event_id":str(uuid.uuid4()),"attendance_id":self.record.pk,"employee_id":self.guard.pk,"method":"gps","direction":direction,"captured_at":stamp.isoformat(),"latitude":"0.3","longitude":"32.5","accuracy_m":"8.00"}
        event.update(changes);return event
    def submit(self,event,key=None):
        return s.ingest("Bearer "+(key or self.key),event)
    def http(self,event,key=None,**kw):
        return HttpClient().post(reverse("mt3_ingest"),json.dumps(event),content_type="application/json",HTTP_AUTHORIZATION="Bearer "+(key or self.key),secure=True,**kw)
    def pair(self):
        e,_=self.submit(self.event());f,_=self.submit(self.event("out"))
        return e,f
    def transfer(self):
        e,f=self.pair()
        return s.reconcile(self.recorder,self.a.pk,e.pk,f.pk,self.ref)
    def count(self):
        return historical_shift_count(organization_id=self.a.pk,employee_id=self.guard.pk,start_date=self.day,end_date=self.day)
    def test_dedicated_operations_role_contract(self):
        # This checks the real authorizer, rather than mocking it or weakening
        # it to accommodate an invalid synthetic fixture.
        for user in (self.recorder,self.verifier):
            for permission in s.PERMS:
                result=authorize(user=user,permission=permission,organization_id=self.a.pk)
                self.assertTrue(result.allowed,result.reason)
                self.assertIsNotNone(result.grant_id)
                other=authorize(user=user,permission=permission,organization_id=self.b.pk)
                self.assertFalse(other.allowed)
        # In this rolled-back test transaction only, remove the prefix and
        # demonstrate denial even though the scope grant and permissions exist.
        Group.objects.filter(pk=self.operations_group.pk).update(name="Synthetic MT3 invalid unprefixed role")
        for permission in s.PERMS:
            result=authorize(user=self.recorder,permission=permission,organization_id=self.a.pk)
            self.assertFalse(result.allowed)
            self.assertEqual(result.reason,"NO_MATCHING_AUTHORIZED_GRANT")
        e,f=self.pair()
        with self.assertRaises(PermissionDenied):
            s.reconcile(self.recorder,self.a.pk,e.pk,f.pk,self.ref)
        self.assertFalse(FieldReconciliation.objects.exists())
        self.record.refresh_from_db()
        self.assertIsNone(self.record.recorded_by_id)

    def test_platform_and_other_tenant_cannot_configure(self):
        for user,org in ((self.platform,self.a),(self.other,self.a)):
            with self.assertRaises(PermissionDenied):s.enroll_device(user,org.pk,self.site.pk,"Denied","gps",1,self.ref)
        self.client.force_login(self.platform)
        url=reverse("mt3_control",args=[self.a.pk])
        self.assertContains(self.client.get(url),"Read-only support view")
        self.assertNotContains(self.client.get(url),"Enroll device")
        self.assertEqual(self.client.post(url,{"action":"device"}).status_code,403)
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(url).status_code,403)
    def test_control_tenant_render_and_secret_not_stored(self):
        self.assertContains(self.client.get(reverse("mt3_control",args=[self.a.pk])),"Enroll device")
        self.assertNotContains(self.client.get(reverse("mt3_control",args=[self.a.pk])),self.key)
        self.assertEqual(FieldDevice.objects.get(pk=self.device.pk).token_hash,s.digest(self.key.split(".")[1]))
    def test_policy_validation(self):
        for lat,acc,z in (("100",20,"Africa/Kampala"),("0.3",200,"Africa/Kampala"),("0.3",20,"No/Such_Zone")):
            with self.assertRaises(ValidationError):s.add_policy(self.tenant,self.a.pk,self.site.pk,lat,"32.5",100,acc,z,self.ref)
    def test_roster_device_bound(self):
        r=HttpClient().get(reverse("mt3_roster"),{"date":str(self.day)},HTTP_AUTHORIZATION="Bearer "+self.key,secure=True)
        self.assertEqual(r.status_code,200)
        self.assertEqual(r.json()["rows"][0]["attendance_id"],self.record.pk)
        self.assertEqual(r.json()["site_id"],self.site.pk)
    def test_bearer_required_and_session_not_device(self):
        self.assertEqual(self.http(self.event(),key=self.key[:-1]+"!").status_code,403)
        self.client.logout();self.client.force_login(self.verifier)
        r=self.client.post(reverse("mt3_ingest"),json.dumps(self.event()),content_type="application/json",HTTP_AUTHORIZATION="Bearer "+self.key,secure=True)
        self.assertEqual(r.status_code,403)
        self.assertFalse(FieldCapture.objects.exists())
    @override_settings(DEBUG=False)
    def test_non_tls_denied(self):
        r=HttpClient().post(reverse("mt3_ingest"),json.dumps(self.event()),content_type="application/json",HTTP_AUTHORIZATION="Bearer "+self.key)
        self.assertEqual(r.status_code,403)
    def test_capture_does_not_record_or_pay(self):
        before=list(Salary.objects.values())
        r=self.http(self.event())
        self.assertEqual(r.status_code,201);self.assertEqual(r.json()["state"],"candidate");self.assertFalse(r.json()["payable"])
        self.record.refresh_from_db();self.assertIsNone(self.record.recorded_by_id);self.assertFalse(self.record.present)
        self.assertEqual(self.count(),0);self.assertEqual(before,list(Salary.objects.values()))
    def test_idempotent_replay_conflict(self):
        event=self.event();first=self.http(event);second=self.http(event)
        self.assertEqual((first.status_code,second.status_code),(201,200))
        self.assertEqual(second.json()["status"],"duplicate")
        event["direction"]="out";self.assertEqual(self.http(event).status_code,409)
        self.assertEqual(FieldCapture.objects.count(),1)
    def test_other_tenant_employee_rejected(self):
        other=self.employee("guard","security_guard",self.b)
        self.assertEqual(self.http(self.event(employee_id=other.pk)).status_code,403)
        self.assertFalse(FieldCapture.objects.exists())
    def test_geofence_exceptions(self):
        for changes in ({"latitude":"0.4"},{"accuracy_m":"90.00"},{"captured_at":(self.stamp+dt.timedelta(hours=3)).isoformat()}):
            ev,_=self.submit(self.event(**changes));self.assertEqual(ev.state,"exception")
    def test_late_future_invalid(self):
        for stamp in (self.stamp-dt.timedelta(days=8),timezone.now()+dt.timedelta(minutes=5)):
            self.assertEqual(self.http(self.event(captured_at=stamp.isoformat())).status_code,400)
    def test_revocation(self):
        s.revoke_device(self.tenant,self.a.pk,self.device.pk,self.ref)
        self.assertEqual(self.http(self.event()).status_code,403)
    def test_nfc_and_biometric_contract(self):
        for mode in ("nfc","biometric"):
            d,k=self.device_for(mode);b,ref=self.binding(d)
            event=self.event(method=mode,subject_reference=ref)
            for name in ("latitude","longitude","accuracy_m"):event.pop(name)
            ev,new=self.submit(event,k)
            self.assertTrue(new);self.assertEqual(ev.geo_state,"device_site_only");self.assertEqual(ev.subject_id,b.pk)
            self.assertEqual(FieldSubject.objects.get(pk=b.pk).reference_hash,s.digest(ref))
            event["event_id"]=str(uuid.uuid4());event["subject_reference"]="X"*32
            self.assertEqual(self.http(event,k).status_code,403)
    def test_raw_fields_rejected(self):
        for k in ("fingerprint","card_uid","image","token"):
            self.assertEqual(self.http(self.event(**{k:"not permitted"})).status_code,400)
    def test_pair_pending_only(self):
        before=list(Salary.objects.values());link=self.transfer();self.record.refresh_from_db()
        self.assertEqual(link.attendance_id,self.record.pk);self.assertEqual(self.record.verification_status,"pending")
        self.assertEqual(self.record.recorded_by_id,self.recorder.pk);self.assertFalse(self.record.is_payable_shift)
        self.assertEqual(self.count(),0);self.assertEqual(before,list(Salary.objects.values()))
        with self.assertRaises(PermissionDenied):require_delegated_record_editable(self.record,self.recorder)
    def test_independent_review_to_payroll(self):
        self.transfer()
        with self.assertRaises(PermissionDenied):verify_scoped_attendance(user=self.recorder,organization_id=self.a.pk,attendance_id=self.record.pk,reason=self.ref)
        result=verify_scoped_attendance(user=self.verifier,organization_id=self.a.pk,attendance_id=self.record.pk,reason=self.ref)
        self.assertEqual(result.verification_status,"verified")
        self.assertEqual(self.count(),1)
    def test_tamper_blocks_review(self):
        self.transfer()
        Attendance.objects.filter(pk=self.record.pk).update(remarks="Altered evidence")
        with self.assertRaises(PermissionDenied):verify_scoped_attendance(user=self.verifier,organization_id=self.a.pk,attendance_id=self.record.pk,reason=self.ref)
        self.assertEqual(self.count(),0)
    def test_dismiss_and_deny_used_event(self):
        e,f=self.pair();s.dismiss(self.recorder,self.a.pk,e.pk,self.ref)
        with self.assertRaises(ValidationError):s.reconcile(self.recorder,self.a.pk,e.pk,f.pk,self.ref)
        self.assertTrue(FieldDisposition.objects.filter(capture=e).exists())
        self.record.refresh_from_db();self.assertIsNone(self.record.recorded_by_id)
    def test_cross_tenant_and_platform_pair_denied(self):
        e,f=self.pair()
        for user,org in ((self.recorder,self.b),(self.platform,self.a),(self.tenant,self.a)):
            with self.assertRaises(PermissionDenied):s.reconcile(user,org.pk,e.pk,f.pk,self.ref)
        self.assertFalse(FieldReconciliation.objects.exists())
    def test_gps_render_and_operations_queue(self):
        self.assertContains(HttpClient().get(reverse("mt3_capture"),secure=True),"GPS attendance evidence")
        self.pair();self.client.force_login(self.recorder)
        self.assertContains(self.client.get(reverse("mt3_operations",args=[self.a.pk])),"Transfer a valid pair")
    def test_client_protocol_and_dpapi(self):
        event=self.event()
        self.assertEqual(fc.validate(event),event)
        with self.assertRaises(ValueError):fc.validate(dict(event,card_uid="not allowed"))
        with self.assertRaises(ValueError):fc.base_url("http://192.0.2.1")
        self.assertEqual(fc.base_url("http://127.0.0.1:8000",True),"http://127.0.0.1:8000")
        self.assertEqual(os.name,"nt")
        payload=fc.pack(event);encrypted=fc.crypt(payload,True)
        self.assertNotEqual(encrypted,payload);self.assertEqual(fc.crypt(encrypted,False),payload)
        with self.assertRaises(OSError):fc.crypt(b"not a DPAPI blob",False)
