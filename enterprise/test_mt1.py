from django.test import TestCase
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied,ValidationError
from django.db import connection
from django.urls import reverse
from django.utils import timezone
from enterprise.models import Organization,Department,EnterpriseRole,UserScopeGrant
from enterprise.platform_models import PlatformAuthority,TenantAdministrator,TenantSubscription
from enterprise import platform_services as s,platform_records as r
from enterprise.role_services import available_role_permissions
from enterprise.authorization import authorize
from webroaster.models import Client,AccessChangeLog
from webroaster.models.fin1 import FinAccount

class MT1Tests(TestCase):
    def setUp(self):
        self.assertTrue(connection.settings_dict["NAME"].startswith("test_s360_executive_"))
        U=get_user_model()
        self.recovery=U.objects.create_superuser(username="mt1-recovery",password=None)
        self.platform=U.objects.create_user(username="mt1-platform",is_staff=True,password=None)
        self.tenant=U.objects.create_user(username="mt1-tenant",is_staff=True,password=None)
        self.other=U.objects.create_user(username="mt1-other",is_staff=True,password=None)
        self.a=Organization.objects.create(name="Synthetic tenant A",code="MT1A")
        self.b=Organization.objects.create(name="Synthetic tenant B",code="MT1B")
        for org in (self.a,self.b):
            for code in ("FIN","MGT","OPS","ADM"):
                Department.objects.create(organization=org,code=code,name=code)
            TenantSubscription.objects.create(organization=org,state="demo",updated_by=self.recovery)
        PlatformAuthority.objects.create(user=self.platform,approved_by=self.recovery,reason="Synthetic independent bootstrap")
        group,_=Group.objects.get_or_create(name=s.TENANT_ROLE)
        role,_=EnterpriseRole.objects.get_or_create(group=group,defaults={"display_name":"System Administrator"})
        role.is_active=True;role.save()
        ids=[]
        for p in s.REPORT_READS:
            app,code=p.split(".")
            ids.append(available_role_permissions().get(content_type__app_label=app,codename=code).pk)
        role.permissions.set(ids)
        self.t=s.appoint_tenant(self.platform,self.a.pk,self.tenant.username,"Synthetic appointment evidence")
        self.client.force_login(self.platform)
    def test_platform_view_not_global_superuser(self):
        self.assertTrue(s.platform(self.platform));self.assertFalse(self.platform.is_superuser)
        self.assertFalse(authorize(user=self.platform,organization_id=self.a.pk,permission="webroaster.view_client").allowed)
        self.assertContains(self.client.get(reverse("mt1_home")),"Synthetic tenant B")
    def test_platform_legacy_write_direct_post_denied(self):
        url=reverse("s360_fin1")+"?organization_id="+str(self.a.pk)
        self.assertEqual(self.client.post(url,{"action":"account","code":"900","name":"Unauthorized","category":"asset"}).status_code,403)
        self.assertFalse(FinAccount.objects.exists())
        self.assertEqual(self.client.get("/admin/").status_code,403)
    def test_platform_records_isolated_by_selected_tenant(self):
        FinAccount.objects.create(organization=self.a,code="101",name="TEST ONLY A",category="asset")
        FinAccount.objects.create(organization=self.b,code="102",name="TEST ONLY B",category="asset")
        url=reverse("mt1_record",args=[self.a.pk,"accounts"])
        response=self.client.get(url)
        self.assertContains(response,"TEST ONLY A");self.assertNotContains(response,"TEST ONLY B")
        self.assertEqual(self.client.post(url,{"name":"forbidden"}).status_code,405)
        self.assertTrue(AccessChangeLog.objects.filter(actor=self.platform,action="mt1_support_view",new_values__organization_id=self.a.pk).exists())
    def test_tenant_cross_organization_denied(self):
        self.client.force_login(self.tenant)
        self.assertEqual(self.client.get(reverse("mt1_tenant",args=[self.b.pk])).status_code,403)
        self.assertEqual(self.client.get(reverse("mt1_record",args=[self.b.pk,"accounts"])).status_code,403)
        self.assertEqual(self.client.get(reverse("s360_fin1")+"?organization_id="+str(self.b.pk)).status_code,403)
    def test_tenant_may_update_own_profile_not_foreign(self):
        self.client.force_login(self.tenant)
        f={"action":"profile","name":"Updated A","email":"","phone":"","address":"","reason":"Synthetic authorized profile change"}
        self.assertEqual(self.client.post(reverse("mt1_tenant",args=[self.a.pk]),f).status_code,302)
        self.a.refresh_from_db();self.assertEqual(self.a.name,"Updated A")
        self.assertEqual(self.client.post(reverse("mt1_tenant",args=[self.b.pk]),f).status_code,403)
        self.b.refresh_from_db();self.assertEqual(self.b.name,"Synthetic tenant B")
    def test_platform_cannot_update_tenant_profile(self):
        self.assertEqual(self.client.post(reverse("mt1_tenant",args=[self.a.pk]),{"action":"profile","name":"Unauthorized"}).status_code,403)
        self.a.refresh_from_db();self.assertEqual(self.a.name,"Synthetic tenant A")
    def test_platform_can_register_and_appoint_other_tenant(self):
        org=s.register_tenant(self.platform,"Synthetic C","MT1C","Synthetic authorized tenant registration")
        self.assertRaises(ValidationError,s.appoint_tenant,self.platform,org.pk,self.other.username,"Synthetic appointment evidence")
        s.register_subscription(self.platform,org.pk,"trial","Test plan","Synthetic subscription ref","Synthetic verified subscription reference")
        t=s.appoint_tenant(self.platform,org.pk,self.other.username,"Synthetic appointment evidence")
        self.assertEqual(t.organization_id,org.pk);self.assertFalse(self.other.is_superuser)
        self.assertRaises(ValidationError,s.appoint_tenant,self.platform,self.b.pk,self.other.username,"Synthetic appointment evidence")
    def test_new_account_has_no_usable_password(self):
        t=s.create_and_appoint(self.platform,self.b.pk,"mt1-invite","mt1-invite@example.invalid","Synthetic appointment evidence")
        self.assertFalse(t.user.has_usable_password());self.assertFalse(t.user.is_superuser)
    def test_support_reports_and_scope_recheck(self):
        for name in ("executive","finance","ledger"):
            url=reverse("mt1_support_report",args=[self.a.pk,name])
            self.assertEqual(self.client.get(url).status_code,200,name)
            self.assertEqual(self.client.post(url,{"action":"account"}).status_code,405)
            self.assertEqual(self.client.get(url+"?organization_id="+str(self.b.pk)).status_code,403)
            self.assertEqual(self.client.get(url+"?format=xlsx").status_code,403)
        self.assertIsNone(s.support_org(self.platform))
        self.assertFalse(authorize(user=self.platform,organization_id=self.a.pk,permission="webroaster.view_finperiod").allowed)
    def test_catalogue_all_queries_compile(self):
        for key in r.CATALOG:
            title,headers,rows=r.query(self.platform,self.a,key)
            self.assertEqual(len(list(rows[:1])),0 if key not in ("departments",) else 1,key)
    def test_tenant_no_financial_write_and_no_platform_access(self):
        from webroaster.fin1_services import allowed,PREP
        self.assertTrue(allowed(self.tenant,self.a.pk))
        self.assertFalse(allowed(self.tenant,self.a.pk,"webroaster.add_finjournal",PREP))
        self.client.force_login(self.tenant)
        self.assertEqual(self.client.post(reverse("mt1_create"),{"name":"bad"}).status_code,403)
        self.assertEqual(self.client.post(reverse("s360_fin1"),{"action":"account"}).status_code,403)
    def test_inactive_marker_denies_fallback(self):
        PlatformAuthority.objects.filter(user=self.platform).update(active=False)
        self.assertEqual(self.client.get(reverse("mt1_home")).status_code,403)
        self.assertEqual(self.client.get("/admin/").status_code,403)

    def test_tenant_structure_owned_and_platform_denied(self):
        from enterprise.models import Branch
        self.client.force_login(self.tenant)
        form={"action":"structure","kind":"branch","code":"SYNTH","name":"Synthetic branch"}
        self.assertEqual(self.client.post(reverse("mt1_tenant",args=[self.a.pk]),form).status_code,302)
        self.assertTrue(Branch.objects.filter(organization=self.a,code="SYNTH").exists())
        self.assertEqual(self.client.post(reverse("mt1_tenant",args=[self.b.pk]),form).status_code,403)
        self.client.force_login(self.platform)
        self.assertEqual(self.client.post(reverse("mt1_tenant",args=[self.a.pk]),form).status_code,403)
