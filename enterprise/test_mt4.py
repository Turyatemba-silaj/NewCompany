"""Synthetic MT.4 contract tests; never use live tenant data."""
import datetime as dt
from decimal import Decimal as D
from io import BytesIO
from zipfile import ZipFile
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from enterprise import test_mt2, group_reporting as g, localization_services as l
from enterprise.models import Department, EnterpriseRole, UserScopeGrant
from enterprise.localization_models import LocalizationCurrency, TenantExchangeRate
from enterprise.role_services import available_role_permissions
from webroaster.models import AccessChangeLog, Client, Invoice, Payment, Salary, Attendance
from banking.models import Account, Statement, Entry

class MT4Tests(TestCase):
    day=dt.date(2025,1,15)
    ref="Synthetic test evidence only"
    def setUp(self):
        test_mt2.MT2Tests.setUp(self)
        self.start=self.day-dt.timedelta(days=10)
        self.url=reverse("mt4_group_report")
        for org in (self.a,self.b):
            for code,name in (("MGT","Executive Management"),("FIN","Finance and Accounting"),("HR","Human Resources"),("OPS","Operations")):
                Department.objects.create(organization=org,code=code,name=name)
        self.profiles={}
        self.profiles[self.a.pk]=l.add_profile(self.tenant,self.a.pk,"UG","UGX","Africa/Kampala","en-UG",1,1,self.start,self.ref)
        self.profiles[self.b.pk]=l.add_profile(self.other,self.b.pk,"KE","KES","Africa/Nairobi","en-KE",1,1,self.start,self.ref)
        self.currencies={c.pk:c for c in LocalizationCurrency.objects.all()}
    def invoice(self,org,gross,tag):
        c=Client.objects.create(organization=org,client_name="Synthetic "+tag,contact_person="Test",
            phone_number="0700000000",email=tag+"@example.test",address="Synthetic")
        Invoice.objects.bulk_create([Invoice(client=c,invoice_number="MT4-"+tag,
            invoice_date=self.day-dt.timedelta(days=3),due_date=self.day,total_amount=D(gross),tax_amount=D("0"),status="sent")])
    def bank(self,org,currency,amount,tag):
        a=Account.objects.create(organization=org,name="Synthetic "+tag,number="MT4-"+tag,currency=currency)
        st=Statement.objects.create(account=a,digest=(tag+"0"*64)[:64],filename="synthetic.csv",
            period_start=self.start,period_end=self.day,opening_balance=D(0),closing_balance=D(amount),
            book_balance=D(amount),state="imported",uploaded_by=self.recovery)
        Entry.objects.create(account=a,statement=st,date=self.day,reference="MT4-"+tag,amount=D(amount),kind="")
    def rate(self,user,org,currency,value,on=None):
        return l.add_rate(user,org.pk,currency,on or self.day,value,self.ref)
    def report(self,orgs=None,currency="UGX",user=None):
        return g.report(user or self.platform,orgs or [self.a,self.b],self.start,self.day,currency)
    def find(self,r,label,section="GROUP"):
        return next(x for s in r["sections"] if s["code"]==section for x in s["metrics"] if x["label"]==label)
    def query(self,ids=None,currency="UGX",fmt="html"):
        return {"organization_id":ids if ids is not None else [self.a.pk],"period":"custom",
                "start":self.start.isoformat(),"end":self.day.isoformat(),"currency":currency,"format":fmt}
    def test_portfolio_no_implicit_selection_and_navigation(self):
        self.client.force_login(self.platform)
        r=self.client.get(self.url)
        self.assertContains(r,"Select the reporting organizations")
        self.assertNotContains(r,"Selected organizations — summary")
        self.assertContains(self.client.get(reverse("mt1_home")),"Multinational portfolio report")
        r=self.client.get(self.url,self.query([self.a.pk,self.b.pk]))
        self.assertContains(r,"Selected organizations — summary")
        self.assertContains(r,"Kenya")
        self.assertContains(r,"Uganda")
        self.assertIn("no-store",r.headers["Cache-Control"])
        self.assertTrue(AccessChangeLog.objects.filter(actor=self.platform,action="mt1_support_view").exists())
    def test_platform_denies_exports_and_writes(self):
        self.client.force_login(self.platform)
        for fmt in ("pdf","xlsx"):
            self.assertEqual(self.client.get(self.url,self.query(fmt=fmt)).status_code,403)
        self.assertEqual(self.client.post(self.url,self.query()).status_code,403)
    def test_tenant_scope_and_export_isolation(self):
        self.client.force_login(self.tenant)
        r=self.client.get(self.url,self.query())
        self.assertContains(r,self.a.name)
        self.assertNotContains(r,self.b.name)
        for fmt in ("html","pdf","xlsx"):
            self.assertEqual(self.client.get(self.url,self.query([self.a.pk,self.b.pk],fmt=fmt)).status_code,403)
        self.assertEqual(self.client.post(self.url,self.query()).status_code,403)
    def test_invalid_filters(self):
        self.client.force_login(self.tenant)
        self.assertEqual(self.client.get(self.url,self.query([self.a.pk,self.a.pk])).status_code,403)
        self.assertEqual(self.client.get(self.url,self.query(["01"])).status_code,403)
        self.assertEqual(self.client.get(self.url,self.query(currency="ZZZ")).status_code,400)
        q=self.query();q["end"]="2024-01-01"
        self.assertEqual(self.client.get(self.url,q).status_code,400)
        q=self.query();q["extra"]="unexpected"
        self.assertEqual(self.client.get(self.url,q).status_code,403)
    def test_unscoped_user_cannot_read(self):
        u=get_user_model().objects.create_user(username="mt4-outsider",is_staff=True,password=None)
        self.client.force_login(u)
        self.assertEqual(self.client.get(self.url,self.query()).status_code,403)
    def test_dated_direct_inverse_and_cross(self):
        self.rate(self.tenant,self.a,"USD","0.00025")
        self.rate(self.tenant,self.a,"KES","0.04")
        p=self.profiles[self.a.pk]
        for value,source,target,expected in (("10000","UGX","USD","2.50"),("2.5","USD","UGX","10000"),("400","KES","USD","2.50"),("25.12","USD","USD","25.12")):
            result,note=g.translate(D(value),source,target,p,self.day,self.currencies)
            self.assertEqual(result,D(expected));self.assertTrue(note)
        self.assertIsNone(g.translate(D(5),"UGX","USD",p,self.day-dt.timedelta(days=1),self.currencies)[0])
    def test_group_values_and_native_legacy_currency_not_relabelled(self):
        self.invoice(self.a,"10000","a");self.invoice(self.b,"10000","b")
        self.invoice(None,"90000","unowned")
        self.rate(self.tenant,self.a,"USD","0.00025")
        self.rate(self.other,self.b,"UGX","25")
        self.rate(self.other,self.b,"USD","0.0075")
        r=self.report(currency="USD")
        key="Issued client invoice value"
        for sec,expected in (("GROUP","5.50"),("COUNTRY-UG","2.50"),("COUNTRY-KE","3.00")):
            m=self.find(r,key,sec);self.assertEqual(m["status"],"Available");self.assertEqual(m["value"],D(expected))
        m=self.find(r,key,"NATIVE-"+str(self.b.pk))
        self.assertEqual((m["unit"],m["value"]),("UGX",D("10000")))
    def test_stale_or_missing_rate_withholds_group_not_native(self):
        self.invoice(self.a,"10000","a");self.invoice(self.b,"20000","b")
        self.rate(self.tenant,self.a,"USD","0.00025",self.day-dt.timedelta(days=1))
        self.rate(self.other,self.b,"UGX","25");self.rate(self.other,self.b,"USD","0.0075")
        r=self.report(currency="USD")
        key="Issued client invoice value"
        self.assertIsNone(self.find(r,key)["value"])
        self.assertEqual(self.find(r,key)["status"],"Unavailable")
        self.assertEqual(self.find(r,key,"NATIVE-"+str(self.a.pk))["value"],D(10000))
        self.assertEqual(self.find(r,key,"COUNTRY-KE")["value"],D(6))
    def test_explicit_currencies_and_bank_tenant_ownership(self):
        self.bank(self.a,"UGX","10000","a-ugx")
        self.bank(self.a,"USD","10","a-usd")
        self.bank(self.b,"USD","99","b-usd")
        self.rate(self.tenant,self.a,"USD","0.00025")
        r=self.report([self.a],"USD")
        m=self.find(r,"Imported net bank movement by recorded currency")
        self.assertEqual((m["status"],m["value"]),("Available",D("12.50")))
        native="NATIVE-"+str(self.a.pk)
        self.assertEqual(self.find(r,"Imported net bank movement by recorded currency — USD",native)["value"],D(10))
    def test_restricted_inputs_not_zero(self):
        U=get_user_model()
        u=U.objects.create_user(username="mt4-executive",is_staff=True,password=None)
        group,_=Group.objects.get_or_create(name="SECURE360 | CEO")
        role,_=EnterpriseRole.objects.get_or_create(group=group,defaults={"display_name":"CEO"})
        role.is_active=True;role.save()
        role.permissions.set([available_role_permissions().get(content_type__app_label="enterprise",codename=x) for x in ("view_organization","view_department")])
        grant=UserScopeGrant(user=u,role=group,organization=self.a,valid_from=timezone.now()-dt.timedelta(minutes=1),
            is_active=True,granted_by=self.recovery,grant_reason=self.ref)
        grant.full_clean();grant.save()
        self.client.force_login(u)
        self.assertEqual(self.client.get(self.url,self.query([self.b.pk])).status_code,403)
        r=self.report([self.a],user=u)
        m=self.find(r,"Issued client invoice value")
        self.assertEqual((m["status"],m["value"]),("Restricted",None))
    def test_pdf_and_xlsx_from_same_authorized_report(self):
        self.invoice(self.a,"12345","a")
        self.client.force_login(self.tenant)
        pdf=self.client.get(self.url,self.query(fmt="pdf"));self.assertEqual(pdf.status_code,200);self.assertTrue(pdf.content.startswith(b"%PDF"))
        x=self.client.get(self.url,self.query(fmt="xlsx"));self.assertEqual(x.status_code,200)
        with ZipFile(BytesIO(x.content)) as z:
            xml=z.read("xl/sharedStrings.xml").decode()
            self.assertIn("Multinational Group Management Report",xml)
            self.assertIn(self.a.name,xml);self.assertNotIn(self.b.name,xml)
            self.assertIn("Group and entity measures",z.read("xl/workbook.xml").decode())
    def test_report_does_not_post_business_or_currency_data(self):
        models=(Invoice,Payment,Attendance,Salary,TenantExchangeRate,Entry,UserScopeGrant)
        before=[m.objects.count() for m in models]
        self.report()
        self.assertEqual(before,[m.objects.count() for m in models])
