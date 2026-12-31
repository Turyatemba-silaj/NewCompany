"""Synthetic subscription lifecycle acceptance; no actual payments or live data."""
import datetime as dt
from decimal import Decimal as D
from django.core.exceptions import PermissionDenied,ValidationError
from django.contrib.auth.models import Permission
from django.test import TestCase,Client
from django.urls import reverse
from django.utils import timezone
from enterprise import test_mt2,saas_services as s,platform_services as mt1
from enterprise.authorization import authorize
from enterprise.scoped_queries import eligible_grants
from enterprise.saas_models import SaasPlan,SaasAccount,SaasTerm,SaasInvoice,SaasReceipt
from enterprise.platform_models import TenantSubscription
from enterprise.models import Department,UserScopeGrant
from webroaster.models import Invoice,Payment,Attendance,Salary

class MT5Tests(TestCase):
    # Explicit shared fixture attributes: avoid the earlier UI.1 setup error.
    ref=test_mt2.MT2Tests.ref
    def setUp(self):
        test_mt2.MT2Tests.setUp(self)
        self.today=timezone.localdate()
        self.bill=reverse("mt5_billing",args=[self.a.pk])
        for o in (self.a,self.b):
            for code,name in (("MGT","Executive Management"),("FIN","Finance and Accounting"),("HR","Human Resources")):
                Department.objects.create(organization=o,code=code,name=name)
    def plan(self,code="TEST-BASIC-V1",currency="UGX",price="10000",cycle="monthly",trial_days=14,modules=None):
        return s.publish_plan(self.platform,code,"Synthetic plan",currency,price,cycle,trial_days,modules or ["administration","hr","executive","finance"],self.ref)
    def enroll(self,kind="trial",p=None,org=None):
        p=p or self.plan();org=org or self.a
        return s.enroll(self.platform,org.pk,p.pk,kind,self.ref)
    def user_account(self,org=None):
        return SaasAccount.objects.get(organization=org or self.a)
    def record(self,inv,amount,reference="SYNTHETIC-RECEIPT-1",org=None,currency=None):
        return s.receipt(self.platform,(org or self.a).pk,inv.pk,currency or inv.currency_id,amount,self.today,reference,self.ref)
    def test_legacy_no_defaults_no_restrictions(self):
        self.assertFalse(SaasPlan.objects.exists())
        self.assertFalse(SaasAccount.objects.exists())
        self.assertTrue(s.permits(self.a.pk,"finance"))
        self.assertTrue(s.permits(self.a.pk,"unknown"))
        self.assertTrue(authorize(user=self.tenant,organization_id=self.a.pk,permission="webroaster.view_employee").allowed)
        self.assertContains(self.client.get(self.bill),"Legacy / not enrolled")
    def test_plan_publication_validation_immutability_no_role_metadata(self):
        p=self.plan()
        self.assertEqual(p.price,D(10000))
        self.assertEqual(p.modules,sorted(p.modules))
        p.name="Changed"
        with self.assertRaises(ValidationError):p.save()
        with self.assertRaises(ValidationError):self.plan()
        with self.assertRaises(ValidationError):self.plan("BAD-FRACTION",price="1.01")
        with self.assertRaises(ValidationError):self.plan("BAD-MODULE",modules=["fictional"])
        self.assertFalse(Permission.objects.filter(content_type__app_label="enterprise",content_type__model__in=["saasplan","saasaccount","saasterm","saasinvoice","saasreceipt"]).exists())
    def test_trial_enrollment_monitoring_and_expiry(self):
        p=self.plan(modules=["finance"]);t=self.enroll(p=p)
        a=self.user_account()
        self.assertFalse(a.enforced);self.assertEqual(s.status(a)[0],"Trial")
        self.assertEqual(t.ends_before,self.today+dt.timedelta(days=14))
        self.assertFalse(SaasInvoice.objects.exists());self.assertTrue(s.permits(self.a.pk,"hr"))
        with self.assertRaises(ValidationError):self.enroll(p=p)
        s.change_control(self.platform,self.a.pk,"enable",self.ref)
        self.assertTrue(s.permits(self.a.pk,"finance"));self.assertFalse(s.permits(self.a.pk,"hr"))
        self.assertTrue(s.denied_organizations("finance",on=t.ends_before).filter(organization_id=self.a.pk).exists())
        self.assertTrue(s.permits(self.b.pk,"hr"))
    def test_paid_invoice_partial_full_and_enforcement(self):
        t=self.enroll("paid");inv=t.invoice;a=self.user_account()
        self.assertEqual(inv.total,D("10000"));self.assertEqual(inv.due_on,self.today)
        self.assertEqual(s.status(a)[0],"Unpaid")
        with self.assertRaises(ValidationError):s.change_control(self.platform,self.a.pk,"enable",self.ref)
        self.record(inv,"4000")
        self.assertEqual(s.invoice_state(inv)["status"],"Part paid")
        with self.assertRaises(ValidationError):self.record(inv,"7000","EXCESS")
        with self.assertRaises(ValidationError):self.record(inv,"6000","WRONG-CURRENCY",currency="USD")
        self.record(inv,"6000","SYNTHETIC-RECEIPT-2")
        self.assertEqual(s.invoice_state(inv)["balance"],D(0))
        self.assertEqual(s.status(a)[0],"Active")
        s.change_control(self.platform,self.a.pk,"enable",self.ref)
        self.assertTrue(s.permits(self.a.pk,"finance"))
    def test_duplicate_receipt_and_full_reversal(self):
        inv=self.enroll("paid").invoice
        original=self.record(inv,"10000")
        s.change_control(self.platform,self.a.pk,"enable",self.ref)
        with self.assertRaises(ValidationError):self.record(inv,"1")
        rv=s.reverse_receipt(self.platform,self.a.pk,original.pk,self.today,"ACTUAL-REVERSAL-1",self.ref)
        self.assertEqual(rv.amount,D(-10000));self.assertEqual(s.net_paid(inv),D(0))
        self.assertTrue(SaasReceipt.objects.filter(pk=original.pk).exists())
        self.assertFalse(s.permits(self.a.pk,"finance"))
        with self.assertRaises(ValidationError):s.reverse_receipt(self.platform,self.a.pk,original.pk,self.today,"ACTUAL-REVERSAL-2",self.ref)
        self.record(inv,"10000","REPLACEMENT-RECEIPT")
        self.assertTrue(s.permits(self.a.pk,"finance"))
    def test_renewal_nonoverlap_and_no_trial_invoice(self):
        p=self.plan();trial=self.enroll(p=p)
        t=s.renew(self.platform,self.a.pk,p.pk,"Synthetic renewal reference 1")
        self.assertEqual(t.starts_on,trial.ends_before)
        self.assertEqual(t.ends_before,s.date_plus_months(t.starts_on,1))
        self.assertEqual(SaasInvoice.objects.count(),1)
        with self.assertRaises(ValidationError):s.renew(self.platform,self.a.pk,p.pk,"Synthetic renewal reference 2")
        self.assertEqual(SaasTerm.objects.count(),2)
        self.assertEqual(s.date_plus_months(dt.date(2024,1,31),1),dt.date(2024,2,29))
        self.assertEqual(s.date_plus_months(dt.date(2024,2,29),12),dt.date(2025,2,28))
    def test_suspension_reactivation_billing_recovery_and_support(self):
        self.enroll();s.change_control(self.platform,self.a.pk,"enable",self.ref)
        s.change_control(self.platform,self.a.pk,"suspend",self.ref)
        a=self.user_account()
        self.assertEqual(s.status(a)[0],"Suspended")
        self.assertFalse(s.permits(self.a.pk,"core"))
        self.assertContains(self.client.get(self.bill),"Suspended")
        self.assertEqual(self.client.get(reverse("mt1_record",args=[self.a.pk,"employees"])).status_code,403)
        self.assertEqual(self.client.post(reverse("mt1_tenant",args=[self.a.pk]),{"action":"profile"}).status_code,403)
        self.client.force_login(self.platform)
        self.assertContains(self.client.get(reverse("mt1_record",args=[self.a.pk,"employees"])),"Employee register")
        s.change_control(self.platform,self.a.pk,"reactivate",self.ref)
        self.assertTrue(s.permits(self.a.pk,"hr"))
        self.client.force_login(self.tenant)
        self.assertEqual(self.client.get(reverse("mt1_record",args=[self.a.pk,"employees"])).status_code,200)
    def test_central_scope_filter_retains_roles_and_excludes_module(self):
        self.assertTrue(eligible_grants(self.tenant,"webroaster.view_employee").filter(organization=self.a).exists())
        self.enroll(p=self.plan(modules=["finance"]))
        before=UserScopeGrant.objects.count()
        s.change_control(self.platform,self.a.pk,"enable",self.ref)
        decision=authorize(user=self.tenant,organization_id=self.a.pk,permission="webroaster.view_employee")
        self.assertFalse(decision.allowed);self.assertEqual(decision.reason,"SUBSCRIPTION_MODULE_UNAVAILABLE")
        self.assertFalse(eligible_grants(self.tenant,"webroaster.view_employee").filter(organization=self.a).exists())
        self.assertTrue(eligible_grants(self.other,"webroaster.view_employee").filter(organization=self.b).exists())
        self.assertEqual(UserScopeGrant.objects.count(),before)
        s.change_control(self.platform,self.a.pk,"monitor",self.ref)
        self.assertTrue(authorize(user=self.tenant,organization_id=self.a.pk,permission="webroaster.view_employee").allowed)
    def test_platform_only_mutations_and_tenant_invoice_scope(self):
        p=self.plan();inv=self.enroll("paid",p).invoice
        other=self.enroll("paid",p,self.b).invoice
        own=reverse("mt5_invoice",args=[self.a.pk,inv.pk])
        self.assertContains(self.client.get(own),inv.number)
        self.assertEqual(self.client.get(reverse("mt5_invoice",args=[self.a.pk,other.pk])).status_code,404)
        self.assertEqual(self.client.get(reverse("mt5_billing",args=[self.b.pk])).status_code,403)
        self.assertEqual(self.client.get(reverse("mt5_dashboard")).status_code,403)
        self.assertEqual(self.client.post(self.bill,{"action":"control","control":"suspend"}).status_code,403)
        with self.assertRaises(PermissionDenied):s.publish_plan(self.tenant,"FORBIDDEN","No","UGX","0","monthly",0,["finance"],self.ref)
        with self.assertRaises(ValidationError):self.record(other,"10000")
        self.assertEqual(SaasReceipt.objects.count(),0)
    def test_legacy_subscription_metadata_not_reclassified(self):
        old=TenantSubscription.objects.get(organization=self.a)
        self.enroll()
        old.refresh_from_db();self.assertEqual(old.state,"demo")
        with self.assertRaises(ValidationError):mt1.register_subscription(self.platform,self.a.pk,"active","New plan","Synthetic reference",self.ref)
        old.refresh_from_db();self.assertEqual(old.state,"demo")
    def test_currency_portfolio_separation_and_no_business_posting(self):
        counts=[m.objects.count() for m in (Invoice,Payment,Attendance,Salary)]
        ug=self.enroll("paid",self.plan()).invoice
        usd=self.enroll("paid",self.plan("USD-V1","USD","12.34"),self.b).invoice
        self.record(ug,"5000");self.record(usd,"2.34","USD-RECEIPT",org=self.b)
        data={x["currency_id"]:x for x in s.portfolio_totals()}
        self.assertEqual(data["UGX"]["outstanding"],D(5000));self.assertEqual(data["USD"]["outstanding"],D("10"))
        self.assertEqual([m.objects.count() for m in (Invoice,Payment,Attendance,Salary)],counts)
    def test_browser_plan_and_billing_modal_contract(self):
        self.client.force_login(self.platform)
        url=reverse("mt5_dashboard")
        self.assertContains(self.client.get(url),"Publish subscription plan")
        p=self.client.post(url,{"action":"plan","code":"SYN-V2","name":"Test","currency":"USD","price":"12.34","cycle":"annual","trial_days":"7","modules":["finance","executive"],"reference":self.ref})
        self.assertEqual(p.status_code,302)
        plan=SaasPlan.objects.get(code="SYN-V2")
        self.assertContains(self.client.get(self.bill),"Enroll subscription")
        r=self.client.post(self.bill,{"action":"enroll","plan_id":str(plan.pk),"kind":"paid","reference":self.ref})
        self.assertEqual(r.status_code,302)
        inv=SaasInvoice.objects.get(term__account__organization=self.a)
        self.assertContains(self.client.get(self.bill),"Record payment evidence")
        self.assertContains(self.client.get(reverse("mt5_invoice",args=[self.a.pk,inv.pk])),"SECURE360 subscription invoice")
        c=Client(enforce_csrf_checks=True);c.force_login(self.platform)
        self.assertEqual(c.post(self.bill,{"action":"control"}).status_code,403)
    def test_report_module_gate_and_portfolio_maintenance(self):
        self.enroll(p=self.plan(modules=["finance","clients","hr","operations"]))
        s.change_control(self.platform,self.a.pk,"enable",self.ref)
        self.assertEqual(self.client.get(reverse("mt4_group_report"),{"organization_id":str(self.a.pk)}).status_code,403)
        self.client.force_login(self.platform)
        self.assertEqual(self.client.get(reverse("mt4_group_report"),{"organization_id":str(self.a.pk)}).status_code,200)
    def test_executive_only_plan_withholds_finance_without_denial(self):
        self.enroll(p=self.plan(modules=["executive","hr"]))
        s.change_control(self.platform,self.a.pk,"enable",self.ref)
        self.assertContains(self.client.get(reverse("s360_executive_report"),{"organization_id":str(self.a.pk)}),"Finance module unavailable")
        self.assertEqual(self.client.get(reverse("s360_integrated_financial_reports"),{"organization_id":str(self.a.pk)}).status_code,403)
