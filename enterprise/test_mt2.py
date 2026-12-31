import datetime as dt
from decimal import Decimal
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group,Permission
from django.core.exceptions import PermissionDenied,ValidationError
from django.db import connection
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from enterprise.models import Organization,EnterpriseRole,UserScopeGrant,Branch
from enterprise.platform_models import PlatformAuthority,TenantSubscription
from enterprise import platform_services as s,localization_services as l
from enterprise.localization_models import LocalizationCountry,LocalizationCurrency,TenantLocalization,TenantStatutoryRule,TenantExchangeRate
from enterprise.role_services import available_role_permissions
from webroaster.models import AccessChangeLog,Attendance,Salary
from webroaster.models.fin1 import FinJournal

class MT2Tests(TestCase):
    day=dt.date(2025,1,1)
    ref="Synthetic reference evidence only"
    def setUp(self):
        self.assertTrue(connection.settings_dict["NAME"].startswith("test_s360_executive_"))
        U=get_user_model()
        self.recovery=U.objects.create_superuser(username="mt2-recovery",password=None)
        self.platform=U.objects.create_user(username="mt2-platform",is_staff=True,password=None)
        self.tenant=U.objects.create_user(username="mt2-tenant",is_staff=True,password=None)
        self.other=U.objects.create_user(username="mt2-other",is_staff=True,password=None)
        self.a=Organization.objects.create(name="Synthetic localization A",code="MT2A")
        self.b=Organization.objects.create(name="Synthetic localization B",code="MT2B")
        for org in (self.a,self.b):
            TenantSubscription.objects.create(organization=org,state="demo",updated_by=self.recovery)
            Branch.objects.create(organization=org,name="Synthetic branch",code="MAIN")
        PlatformAuthority.objects.create(user=self.platform,approved_by=self.recovery,reason=self.ref)
        group,_=Group.objects.get_or_create(name=s.TENANT_ROLE)
        role,_=EnterpriseRole.objects.get_or_create(group=group,defaults={"display_name":"System Administrator"})
        role.is_active=True;role.save()
        role.permissions.set([available_role_permissions().get(content_type__app_label=p.split(".")[0],codename=p.split(".")[1]) for p in s.REPORT_READS])
        s.appoint_tenant(self.platform,self.a.pk,self.tenant.username,self.ref)
        s.appoint_tenant(self.platform,self.b.pk,self.other.username,self.ref)
        self.client.force_login(self.tenant)
    def profile(self,user=None,org=None,cc="UG",currency="UGX",day=None):
        return l.add_profile(user or self.tenant,(org or self.a).pk,cc,currency,"Africa/Kampala","en-UG",1,1,day or self.day,self.ref)
    def rule(self,formula="reference",params=None,day=None,code="TEST_RULE"):
        return l.add_rule(self.tenant,self.a.pk,code,"Synthetic rule","payroll_tax",formula,params if params is not None else {},day or self.day,self.ref)
    def test_reference_seed_no_business_defaults(self):
        self.assertEqual(set(LocalizationCountry.objects.values_list("pk",flat=True)),{"UG","KE","TZ"})
        self.assertEqual(set(LocalizationCurrency.objects.values_list("pk",flat=True)),{"UGX","KES","TZS","USD","EUR","GBP"})
        self.assertFalse(TenantLocalization.objects.exists());self.assertFalse(TenantStatutoryRule.objects.exists());self.assertFalse(TenantExchangeRate.objects.exists())
    def test_platform_catalogue_administration(self):
        c=l.add_currency(self.platform,"RWF","Rwanda franc",0,self.ref)
        k=l.add_country(self.platform,"RW","Rwanda",c.pk,"Africa/Kigali","en-RW",self.ref)
        self.assertEqual(k.default_currency_id,"RWF")
        self.assertTrue(AccessChangeLog.objects.filter(actor=self.platform,action="mt2_country_register").exists())
        with self.assertRaises(PermissionDenied):l.add_currency(self.tenant,"ZAR","Rand",2,self.ref)
    def test_invalid_catalogue_inputs(self):
        with self.assertRaises(ValidationError):l.add_currency(self.platform,"UGX","Duplicate",0,self.ref)
        with self.assertRaises(ValidationError):l.add_currency(self.platform,"X1Z","Bad",2,self.ref)
        with self.assertRaises(ValidationError):l.add_currency(self.platform,"RWF","Bad",5,self.ref)
        with self.assertRaises(ValidationError):l.add_country(self.platform,"RW","Rwanda","UGX","Invalid/Zone","en",self.ref)
    def test_tenant_scope_and_platform_read_only(self):
        self.profile()
        self.assertIsNone(l.profile_for(self.other,self.b.pk,self.day))
        with self.assertRaises(PermissionDenied):l.profile_for(self.other,self.a.pk,self.day)
        with self.assertRaises(PermissionDenied):self.profile(self.platform,self.a)
        self.assertEqual(l.profile_for(self.platform,self.a.pk,self.day).organization_id,self.a.pk)
        self.client.force_login(self.platform)
        self.assertContains(self.client.get(reverse("mt2_tenant",args=[self.a.pk])),"Configuration only")
        self.assertNotContains(self.client.get(reverse("mt2_tenant",args=[self.a.pk])),"Record profile revision")
        self.assertEqual(self.client.post(reverse("mt2_tenant",args=[self.a.pk]),{"action":"profile"}).status_code,403)
    def test_tenant_localization_route_isolation(self):
        self.assertContains(self.client.get(reverse("mt2_tenant",args=[self.a.pk])),"Record profile revision")
        self.assertEqual(self.client.get(reverse("mt2_tenant",args=[self.b.pk])).status_code,403)
        self.assertEqual(self.client.post(reverse("mt2_tenant",args=[self.b.pk]),{"action":"profile"}).status_code,403)
        self.assertEqual(self.client.post(reverse("mt2_catalogue"),{"action":"currency"}).status_code,403)
    def test_browser_profile_post(self):
        f={"action":"profile","country_code":"UG","base_currency":"UGX","time_zone":"Africa/Kampala","locale":"en-UG","fiscal_month":"7","fiscal_day":"1","effective_from":"2025-01-01","reference":self.ref}
        self.assertEqual(self.client.post(reverse("mt2_tenant",args=[self.a.pk]),f).status_code,302)
        self.assertEqual(TenantLocalization.objects.get(organization=self.a).fiscal_start_month,7)
    def test_profile_revisions_and_effective_date(self):
        one=self.profile()
        two=self.profile(cc="KE",currency="KES",day=dt.date(2025,2,1))
        self.assertEqual(l.profile_for(self.tenant,self.a.pk,self.day).pk,one.pk)
        self.assertEqual(l.profile_for(self.tenant,self.a.pk,dt.date(2025,2,1)).pk,two.pk)
        one.refresh_from_db();self.assertEqual(one.country_id,"UG")
        with self.assertRaises(ValidationError):self.profile(day=self.day)
    def test_invalid_fiscal_reference_and_timezone(self):
        for args in [("Africa/Kampala","en-UG",2,29,self.ref),("Invalid/Zone","en-UG",1,1,self.ref),("Africa/Kampala","!",1,1,self.ref),("Africa/Kampala","en-UG",1,1,"x")]:
            with self.assertRaises(ValidationError):l.add_profile(self.tenant,self.a.pk,"UG","UGX",*args[:4],self.day,args[4])
        self.assertFalse(TenantLocalization.objects.exists())
    def test_statutory_draft_requires_profile_and_valid_code(self):
        with self.assertRaises(ValidationError):self.rule()
        self.profile();r=self.rule("percentage",{"rate_percent":"5.125"})
        self.assertEqual(r.parameters,{"rate_percent":"5.125"})
        with self.assertRaises(ValidationError):self.rule("percentage",{"rate_percent":"100.1"},code="INVALID")
        with self.assertRaises(ValidationError):self.rule("percentage",{"rate_percent":5.1},code="INVALID")
        self.assertTrue(AccessChangeLog.objects.filter(action="mt2_rule_draft",actor=self.tenant).exists())
    def test_progressive_rule_validates_contiguous_brackets(self):
        self.profile()
        data={"bands":[{"from":"0","to":"100","rate_percent":"0"},{"from":"100","to":None,"rate_percent":"12.5"}]}
        r=self.rule("progressive",data)
        self.assertEqual(r.parameters,data)
        data["bands"][1]["from"]="101"
        with self.assertRaises(ValidationError):self.rule("progressive",data,code="GAP")
    def test_rule_revision_retains_prior(self):
        self.profile();old=self.rule();new=self.rule("reference",{},dt.date(2025,2,1))
        self.assertNotEqual(old.pk,new.pk);old.refresh_from_db();self.assertEqual(old.effective_from,self.day)
        with self.assertRaises(ValidationError):self.rule(day=self.day)
    def test_dated_exchange_preview_rounding(self):
        self.profile()
        l.add_rate(self.tenant,self.a.pk,"USD",self.day,"0.000260000000",self.ref)
        v=l.preview(self.tenant,self.a.pk,"USD",self.day,"10001")
        self.assertEqual(v["output"],Decimal("2.60"))
        with self.assertRaises(ValidationError):l.preview(self.tenant,self.a.pk,"USD",dt.date(2025,1,2),"10001")
    def test_rate_validation(self):
        self.profile()
        for quote,on,amount in [("USD",self.day,"0"),("UGX",self.day,"1"),("USD",timezone.localdate()+dt.timedelta(days=2),"0.1"),("USD",self.day,"0.1234567890123")]:
            with self.assertRaises(ValidationError):l.add_rate(self.tenant,self.a.pk,quote,on,amount,self.ref)
        l.add_rate(self.tenant,self.a.pk,"USD",self.day,"0.00025",self.ref)
        with self.assertRaises(ValidationError):l.add_rate(self.tenant,self.a.pk,"USD",self.day,"0.00026",self.ref)
    def test_rate_country_scope(self):
        self.profile()
        self.profile(self.other,self.b,"KE","KES")
        l.add_rate(self.other,self.b.pk,"USD",self.day,"0.01",self.ref)
        with self.assertRaises(ValidationError):l.preview(self.tenant,self.a.pk,"USD",self.day,"100")
        with self.assertRaises(PermissionDenied):l.preview(self.tenant,self.b.pk,"USD",self.day,"100")
        self.client.force_login(self.platform)
        self.assertEqual(self.client.post(reverse("mt2_tenant",args=[self.b.pk]),{"action":"rate"}).status_code,403)
    def test_future_profile_does_not_invalidate_prior_rule_or_rate(self):
        self.profile()
        l.add_rate(self.tenant,self.a.pk,"USD",dt.date(2025,2,1),"0.001",self.ref)
        with self.assertRaises(ValidationError):self.profile(day=dt.date(2025,1,2))
        self.rule(day=dt.date(2025,3,1))
        with self.assertRaises(ValidationError):self.profile(day=dt.date(2025,2,2))
    def test_no_permission_or_business_record_changes(self):
        counts=(Attendance.objects.count(),Salary.objects.count(),FinJournal.objects.count(),UserScopeGrant.objects.count(),Permission.objects.count())
        self.profile();self.rule();l.add_rate(self.tenant,self.a.pk,"USD",self.day,"0.00025",self.ref)
        self.assertEqual(counts,(Attendance.objects.count(),Salary.objects.count(),FinJournal.objects.count(),UserScopeGrant.objects.count(),Permission.objects.count()))
        self.assertFalse(Permission.objects.filter(content_type__app_label="enterprise",content_type__model__in=["localizationcountry","localizationcurrency","tenantlocalization","tenantstatutoryrule","tenantexchangerate"]).exists())
