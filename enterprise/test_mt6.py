"""Synthetic acceptance of provider boundary and renewal lifecycle.
The provider network is mocked. No real provider account or funds are used.
"""
import datetime as dt
import io
import json
import os
from decimal import Decimal
from unittest.mock import patch
from django.core.exceptions import PermissionDenied,ValidationError
from django.core.management import call_command
from django.contrib.auth.models import Permission
from django.test import TestCase,Client
from django.urls import reverse
from django.utils import timezone
from enterprise import test_mt2,saas_services as s,saas_automation as a,saas_provider as p
from enterprise.saas_models import SaasAccount,SaasInvoice,SaasReceipt,SaasTerm
from enterprise.saas_automation_models import SaasAutomationPolicy,SaasPaymentAttempt,SaasBillingNotice
from webroaster.models import Invoice,Payment,Attendance,Salary

class MT6Tests(TestCase):
    ref=test_mt2.MT2Tests.ref
    approval="Synthetic tenant-approved automation evidence"
    def setUp(self):
        test_mt2.MT2Tests.setUp(self)
        self.tenant.email="synthetic-payer@example.invalid";self.tenant.save(update_fields=["email"])
        self.other.email="other-payer@example.invalid";self.other.save(update_fields=["email"])
        self.plan=s.publish_plan(self.platform,"MT6-TEST-V1","Synthetic service","UGX","10000","monthly",7,["finance","hr"],self.ref)
        self.cfg=p.Config("live","synthetic-not-a-real-key","1234","x"*48,"https://example.invalid")
        self.sandbox=p.Config("sandbox","synthetic-not-a-real-key","1234","y"*48,"https://example.invalid")
        self.workspace=reverse("mt6_workspace",args=[self.a.pk])
        self.today=timezone.localdate()
    def enroll(self,kind="paid",org=None):
        o=org or self.a
        return s.enroll(self.platform,o.pk,self.plan.pk,kind,self.ref)
    def policy(self,org=None,checkout=True,renew=False):
        o=org or self.a
        return a.configure(self.platform,o.pk,checkout,renew,self.plan.pk if renew else None,7,self.approval)
    def attempt(self,inv,cfg=None):
        with patch.object(p,"checkout",return_value="https://checkout.flutterwave.com/v3/hosted/pay/synthetic") as mock:
            x=a.start(self.tenant,self.a.pk,inv.pk,cfg or self.cfg);self.assertEqual(mock.call_count,1)
        return x
    def data(self,x,**overrides):
        data={"id":5678,"account_id":1234,"tx_ref":x.reference,"currency":x.currency_id,
            "amount":x.amount,"status":"successful","created_at":timezone.now().isoformat()}
        data.update(overrides);return data
    def verify(self,x,cfg=None,**updates):
        with patch.object(p,"verify",return_value=self.data(x,**updates)):
            return a.reconcile(x.pk,cfg or self.cfg)
    def test_no_default_automation_or_permissions(self):
        self.assertFalse(SaasAutomationPolicy.objects.exists())
        self.assertFalse(SaasPaymentAttempt.objects.exists())
        self.assertFalse(Permission.objects.filter(content_type__app_label="enterprise",content_type__model__in=["saasautomationpolicy","saaspaymentattempt","saasbillingnotice"]).exists())
        self.assertContains(self.client.get(self.workspace),"No managed subscription yet")
    def test_explicit_platform_policy_and_no_default_enforcement(self):
        t=self.enroll("trial");acc=t.account
        with self.assertRaises(PermissionDenied):a.configure(self.tenant,self.a.pk,True,True,self.plan.pk,7,self.approval)
        self.policy(renew=True);acc.refresh_from_db()
        self.assertFalse(acc.enforced);self.assertEqual(SaasInvoice.objects.count(),0)
        self.assertContains(self.client.get(self.workspace),"Automatic renewal invoicing")
        self.assertEqual(self.client.post(self.workspace,{"action":"policy"}).status_code,403)
    def test_scheduled_renewal_is_idempotent_and_in_app_notice(self):
        t=self.enroll("trial");self.policy(renew=True)
        r=a.run_account(t.account_id);self.assertEqual(r["issued"],1)
        self.assertEqual(a.run_account(t.account_id)["issued"],0)
        new=SaasTerm.objects.exclude(pk=t.pk).get(account=t.account)
        self.assertEqual(new.starts_on,t.ends_before);self.assertEqual(new.invoice.total,Decimal(10000))
        self.assertEqual(SaasBillingNotice.objects.filter(term=t,kind="renewal_due").count(),1)
        self.assertEqual(SaasBillingNotice.objects.filter(term=new,kind="renewal_issued").count(),1)
        t.account.refresh_from_db();self.assertFalse(t.account.enforced)
    def test_unpaid_term_not_automatically_renewed(self):
        t=self.enroll();self.policy(renew=True)
        future=t.ends_before-dt.timedelta(days=3)
        with patch.object(timezone,"localdate",return_value=future):
            self.assertEqual(a.run_account(t.account_id)["issued"],0)
        self.assertEqual(SaasInvoice.objects.count(),1)
    def test_payment_configuration_fail_closed(self):
        with patch.dict(os.environ,{"SECURE360_MT6_MODE":"disabled"},clear=True):self.assertIsNone(p.config())
        vals={"SECURE360_MT6_MODE":"live","SECURE360_MT6_FLW_SECRET_KEY":"FLWSECK_TEST-"+("A"*32),
              "SECURE360_MT6_FLW_ACCOUNT_ID":"1234","SECURE360_MT6_FLW_WEBHOOK_HASH":"x"*48,
              "SECURE360_MT6_PUBLIC_ORIGIN":"https://example.invalid",
              "SECURE360_MT6_LIVE_CONFIRM":"ALLOW_VERIFIED_REAL_SUBSCRIPTION_PAYMENTS"}
        with patch.dict(os.environ,vals,clear=True):self.assertIsNone(p.config())
        vals["SECURE360_MT6_MODE"]="sandbox"
        with patch.dict(os.environ,vals,clear=True):self.assertEqual(p.config().mode,"sandbox")
        self.assertFalse(p.safe_checkout("https://checkout.flutterwave.com.evil.invalid/v3/hosted/pay/a"))
        self.assertFalse(p.safe_checkout("https://checkout.flutterwave.com@evil.invalid/v3/hosted/pay/a"))
    def test_checkout_own_invoice_opt_in_and_no_duplicate_attempt(self):
        inv=self.enroll().invoice;foreign=self.enroll(org=self.b).invoice
        with self.assertRaises(ValidationError):a.start(self.tenant,self.a.pk,inv.pk,self.cfg)
        self.policy()
        with self.assertRaises(PermissionDenied):a.start(self.tenant,self.b.pk,foreign.pk,self.cfg)
        with self.assertRaises(ValidationError):a.start(self.tenant,self.a.pk,foreign.pk,self.cfg)
        with self.assertRaises(PermissionDenied):a.start(self.platform,self.a.pk,inv.pk,self.cfg)
        x=self.attempt(inv)
        with patch.object(p,"checkout") as mock:
            self.assertEqual(a.start(self.tenant,self.a.pk,inv.pk,self.cfg).pk,x.pk);mock.assert_not_called()
        self.assertEqual(SaasPaymentAttempt.objects.count(),1);self.assertEqual(SaasReceipt.objects.count(),0)
    def test_checkout_network_timeout_holds_reference(self):
        inv=self.enroll().invoice;self.policy()
        with patch.object(p,"checkout",side_effect=p.ProviderError("Unknown outcome")):
            with self.assertRaises(ValidationError):a.start(self.tenant,self.a.pk,inv.pk,self.cfg)
        self.assertEqual(SaasPaymentAttempt.objects.get().state,"review")
        with self.assertRaises(ValidationError):a.start(self.tenant,self.a.pk,inv.pk,self.cfg)
        self.assertEqual(SaasReceipt.objects.count(),0)
    def test_live_exact_payment_creates_one_receipt_and_active_term(self):
        t=self.enroll();self.policy();inv=t.invoice
        before=[m.objects.count() for m in (Invoice,Payment,Attendance,Salary)]
        x=self.attempt(inv)
        self.assertEqual(self.verify(x),"verified")
        self.assertEqual(self.verify(x),"not_checked")
        x.refresh_from_db();self.assertEqual(x.receipt.amount,inv.total)
        self.assertEqual(SaasReceipt.objects.count(),1);self.assertEqual(s.status(t.account)[0],"Active")
        self.assertFalse(t.account.enforced)
        self.assertEqual([m.objects.count() for m in (Invoice,Payment,Attendance,Salary)],before)
    def test_sandbox_never_credits_subscription(self):
        t=self.enroll();self.policy();x=self.attempt(t.invoice,self.sandbox)
        self.assertEqual(self.verify(x,self.sandbox),"sandbox_verified")
        x.refresh_from_db();self.assertIsNone(x.receipt_id)
        self.assertEqual(SaasReceipt.objects.count(),0);self.assertEqual(s.status(t.account)[0],"Unpaid")
    def test_mismatch_amount_currency_merchant_or_reference_not_credited(self):
        inv=self.enroll().invoice;self.policy();x=self.attempt(inv)
        for v in ({"amount":"9999"},{"amount":"10001"},{"currency":"USD"},{"account_id":99},{"tx_ref":"FOREIGN"}):
            self.assertEqual(a.complete(x.pk,self.cfg,self.data(x,**v)),"review")
        self.assertEqual(SaasReceipt.objects.count(),0)
    def test_provider_pending_and_configuration_change_no_receipt(self):
        inv=self.enroll().invoice;self.policy();x=self.attempt(inv)
        self.assertEqual(a.complete(x.pk,self.cfg,self.data(x,status="pending")),"awaiting_confirmation")
        self.assertEqual(a.complete(x.pk,self.sandbox,self.data(x)),"configuration_mismatch")
        self.assertEqual(SaasReceipt.objects.count(),0)
    def test_manual_receipt_collision_requires_review_and_reserved_reference(self):
        inv=self.enroll().invoice;self.policy();x=self.attempt(inv)
        with self.assertRaises(ValidationError):
            s.receipt(self.platform,self.a.pk,inv.pk,"UGX","10000",self.today,"FLW-LIVE-1234-5678",self.approval)
        s.receipt(self.platform,self.a.pk,inv.pk,"UGX","10000",self.today,"MANUAL-RECEIPT",self.approval)
        self.assertEqual(self.verify(x),"review")
        self.assertEqual(SaasReceipt.objects.count(),1)
    def test_late_payment_after_documented_close_still_verified(self):
        inv=self.enroll().invoice;self.policy();x=self.attempt(inv)
        a.close_checkout(self.platform,self.a.pk,x.pk,self.approval)
        x.refresh_from_db();self.assertEqual(x.state,"closed")
        self.assertEqual(self.verify(x),"verified");self.assertEqual(SaasReceipt.objects.count(),1)
    def test_webhook_secret_and_repeat_callback(self):
        inv=self.enroll().invoice;self.policy();x=self.attempt(inv)
        c=Client(enforce_csrf_checks=True);url=reverse("mt6_webhook")
        raw=json.dumps({"data":{"tx_ref":x.reference,"id":5678}})
        with patch.object(p,"config",return_value=self.cfg),patch.object(p,"verify",return_value=self.data(x)) as mock:
            self.assertEqual(c.post(url,raw,content_type="application/json",secure=True,HTTP_VERIF_HASH="wrong").status_code,401)
            mock.assert_not_called()
            for _ in range(2):
                self.assertEqual(c.post(url,raw,content_type="application/json",secure=True,HTTP_VERIF_HASH=self.cfg.webhook_hash).status_code,200)
            self.assertEqual(mock.call_count,1)
        self.assertEqual(SaasReceipt.objects.count(),1)
    def test_browser_scope_csrf_payment_redirect_and_receipt(self):
        inv=self.enroll().invoice;self.policy()
        self.assertEqual(self.client.get(reverse("mt6_workspace",args=[self.b.pk])).status_code,403)
        start_url=reverse("mt6_start",args=[self.a.pk,inv.pk])
        c=Client(enforce_csrf_checks=True);c.force_login(self.tenant)
        self.assertEqual(c.post(start_url,{"confirm":"yes"}).status_code,403)
        with patch.object(p,"config",return_value=self.cfg),patch.object(p,"checkout",return_value="https://checkout.flutterwave.com/v3/hosted/pay/synthetic"):
            self.assertContains(self.client.get(self.workspace),"Pay outstanding balance")
            resp=self.client.post(start_url,{"confirm":"yes"},secure=True)
            self.assertEqual(resp.status_code,302);self.assertTrue(resp["Location"].startswith("https://checkout.flutterwave.com/"))
        x=SaasPaymentAttempt.objects.get();self.verify(x);x.refresh_from_db()
        self.assertContains(self.client.get(reverse("mt6_receipt",args=[self.a.pk,x.receipt_id])),"Provider-verified payment")
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(reverse("mt6_receipt",args=[self.a.pk,x.receipt_id])).status_code,403)
    def test_job_default_read_only_and_explicit_apply(self):
        t=self.enroll("trial");self.policy(renew=True)
        out=io.StringIO();call_command("mt6_billing_tick",stdout=out)
        self.assertEqual(json.loads(out.getvalue())["issued"],0);self.assertFalse(SaasInvoice.objects.exists())
        out=io.StringIO();call_command("mt6_billing_tick","--apply",stdout=out)
        self.assertEqual(json.loads(out.getvalue())["issued"],1);self.assertEqual(SaasInvoice.objects.count(),1)
    def test_provider_transaction_id_cannot_pay_two_invoices(self):
        inv=self.enroll().invoice;self.policy();x=self.attempt(inv);self.verify(x)
        nxt=s.renew(self.platform,self.a.pk,self.plan.pk,"Synthetic next term reference").invoice
        y=self.attempt(nxt)
        self.assertEqual(self.verify(y),"review");self.assertEqual(SaasReceipt.objects.count(),1)

    def test_hosted_adapter_contract_uses_exact_invoice_and_no_card_data(self):
        inv=self.enroll().invoice;self.policy()
        x,_=a.reserve(self.tenant,self.a.pk,inv.pk,self.cfg)
        with patch.object(p,"request",return_value={"link":"https://checkout.flutterwave.com/v3/hosted/pay/test"}) as call:
            result=p.checkout(self.cfg,x,self.tenant.email,"Synthetic tenant","/subscription-payments/return/")
            args=call.call_args.args;self.assertEqual(args[1],"/payments")
            body=args[2];self.assertEqual(Decimal(body["amount"]),inv.total)
            self.assertEqual(body["currency"],"UGX");self.assertEqual(body["payment_options"],"card,mobilemoneyuganda")
            self.assertEqual(body["tx_ref"],x.reference)
            self.assertNotIn("card_number",body);self.assertNotIn("payment_plan",body)
            self.assertTrue(p.safe_checkout(result))
        with patch.object(p,"request",return_value={"status":"pending"}) as call:
            p.verify(self.cfg,x.reference)
            self.assertEqual(call.call_args.args[1],"/transactions/verify_by_reference?tx_ref="+x.reference)
