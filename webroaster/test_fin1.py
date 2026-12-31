"""FIN.1 tests operate only on the isolated synthetic database."""
from datetime import timedelta
from decimal import Decimal
from django.test import TestCase,SimpleTestCase
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied,ValidationError
from django.db import connection,transaction,DatabaseError
from django.urls import reverse
from django.utils import timezone
from enterprise.models import Organization,Department,EnterpriseRole,UserScopeGrant
from enterprise.role_services import available_role_permissions
from webroaster import fin1_services as s
from webroaster.models.fin1 import FinJournal,FinPeriod,FinLine
from webroaster.models import Client,Invoice
from webroaster.fin1_statements import build_statements
from webroaster.integrated_financial_reports import FinancialBuilder
from webroaster.executive_management_report import ReportBuilder

class FinStatementTests(SimpleTestCase):
    def test_unbalanced_and_invalid_cash_flow_rejected(self):
        p={"start":"2026-01-01","end":"2026-01-31"}
        a={"code":"100","name":"Cash","category":"asset","cash":True,"debit":"5","credit":"0","flow":"operating"}
        b={"code":"400","name":"Revenue","category":"revenue","cash":False,"debit":"0","credit":"4","flow":""}
        j={"id":1,"date":"2026-01-01","kind":"normal","lines":[a,b]}
        with self.assertRaises(ValueError):build_statements(p,[j])
        b["credit"]="5";a["flow"]="transfer"
        with self.assertRaises(ValueError):build_statements(p,[j])
        a["flow"]="operating";snap=build_statements(p,[j])
        self.assertEqual(snap["totals"]["profit"],"5.00")
        self.assertEqual(snap["totals"]["closing_cash"],"5.00")

class Fin1Tests(TestCase):
    def setUp(self):
        self.assertTrue(str(connection.settings_dict["NAME"]).startswith("test_s360_executive_"))
        self.day=timezone.localdate(); self.start=self.day-timedelta(days=2)
        self.org=Organization.objects.create(code="FIN1TEST",name="Synthetic ledger")
        self.other=Organization.objects.create(code="FIN1FOREIGN",name="Synthetic outside")
        for org in (self.org,self.other):
            Department.objects.create(organization=org,code="FIN",name="Finance")
            Department.objects.create(organization=org,code="MGT",name="Executive")
        U=get_user_model();self.admin=U.objects.create_superuser(username="fin1-admin",password=None)
        self.prep=self.actor("Finance Officer","prep")
        self.approver=self.actor("Head of Finance","approve")
        self.audit=self.actor("Internal Auditor","audit")
        self.ceo=self.actor("CEO","exec")
        self.cash=s.create_account(self.prep,self.org.pk,"100","Cash","asset",True)
        self.cap=s.create_account(self.prep,self.org.pk,"300","Capital","equity")
        self.rev=s.create_account(self.prep,self.org.pk,"400","Revenue","revenue")
        self.exp=s.create_account(self.prep,self.org.pk,"500","Expense","expense")
        self.p=s.create_period(self.prep,self.org.pk,self.start,self.day,"zero","Synthetic confirmed zero opening balances.")

    def actor(self,role_name,name):
        user=get_user_model().objects.create_user(username="fin1-"+name,is_staff=True,password=None)
        group,_=Group.objects.get_or_create(name="SECURE360 | "+role_name)
        role,_=EnterpriseRole.objects.get_or_create(group=group,defaults={"display_name":"Synthetic "+role_name})
        role.is_active=True;role.full_clean();role.save()
        role.permissions.set(available_role_permissions().filter(codename__startswith="view_") | available_role_permissions().filter(content_type__model__in=("finaccount","finperiod","finjournal","finline","finauditevidence")))
        grant=UserScopeGrant(user=user,role=group,organization=self.org,valid_from=timezone.now()-timedelta(minutes=1),is_active=True,granted_by=self.admin,grant_reason="Synthetic FIN.1 permission acceptance")
        grant.full_clean();grant.save();return user

    def journal(self,ref,a,b,value,flow="operating",debit_cash=True):
        d=Decimal(value)
        rows=[(a.pk,d,0,flow if a.cash else ""),(b.pk,0,d,flow if b.cash else "")]
        return s.create_journal(self.prep,self.org.pk,self.p.pk,self.day,"normal",ref,"manual",ref,"Synthetic reconciled evidence for "+ref,rows)
    def post(self,j):
        return s.decide_journal(self.approver,self.org.pk,self.p.pk,j.pk,True,"Synthetic independent posting approval")
    def close(self):
        self.post(self.journal("capital",self.cash,self.cap,"1000","financing"))
        self.post(self.journal("revenue",self.cash,self.rev,"500"))
        self.post(self.journal("expense",self.exp,self.cash,"200"))
        s.request_close(self.prep,self.org.pk,self.p.pk,"Synthetic reconciliation of complete ledger and opening balances.","Synthetic accounting disclosures and supporting workpapers.")
        self.p=s.decide_close(self.approver,self.org.pk,self.p.pk,True,"Synthetic closing approval")
        return s.verified_snapshot(self.p)

    def test_balanced_journal_close_and_financial_statements(self):
        snap=self.close()
        for k,v in {"assets":"1300.00","liabilities":"0.00","equity":"1300.00","revenue":"500.00","expenses":"200.00","profit":"300.00","operating":"300.00","financing":"1000.00","closing_cash":"1300.00"}.items():
            self.assertEqual(snap["totals"][k],v)
        self.assertEqual(snap["totals"]["trial_debit"],snap["totals"]["trial_credit"])
        finance=FinancialBuilder(self.ceo,self.org,self.start,self.day).build()
        executive=ReportBuilder(self.ceo,self.org,self.start,self.day).build()
        for report in (finance,executive):
            metric=next(r for d in report["sections"] for r in d["metrics"] if r["label"]=="Profit / loss")
            self.assertEqual(metric["value"],Decimal("300"));self.assertEqual(metric["status"],"Available")
        self.client.force_login(self.ceo)
        url=reverse("s360_fin1")+"?organization_id="+str(self.org.pk)+"&period="+str(self.p.pk)
        page=self.client.get(url);self.assertContains(page,"Management approved")
        self.assertTrue(self.client.get(url+"&format=pdf").content.startswith(b"%PDF"))
        self.assertTrue(self.client.get(url+"&format=xlsx").content.startswith(b"PK"))

    def test_pending_duplicate_and_cross_tenant_denied(self):
        j=self.journal("pending",self.cash,self.rev,"8")
        with self.assertRaises(ValidationError):self.journal("pending",self.cash,self.rev,"8")
        with self.assertRaises(ValidationError):s.request_close(self.prep,self.org.pk,self.p.pk,"Synthetic reconciliation evidence.","Synthetic supporting disclosures.")
        with self.assertRaises(PermissionDenied):s.decide_journal(self.ceo,self.org.pk,self.p.pk,j.pk,True,"Unauthorized")
        with self.assertRaises(PermissionDenied):s.create_account(self.prep,self.other.pk,"1","Outside","asset")
        with self.assertRaises(PermissionDenied):s.get_period(self.other.pk,self.p.pk)
        self.assertFalse(FinJournal.objects.filter(pk=j.pk,state="posted").exists())

    def test_unbalanced_and_same_actor_approval_rejected(self):
        with self.assertRaises(ValidationError):
            s.create_journal(self.prep,self.org.pk,self.p.pk,self.day,"normal","bad","manual","bad","Synthetic imbalance evidence",[(self.cash.pk,"10","0","operating"),(self.rev.pk,"0","9","")])
        j=s.create_journal(self.approver,self.org.pk,self.p.pk,self.day,"normal","same","manual","same","Synthetic journal prepared by approver",[(self.cash.pk,"10","0","operating"),(self.rev.pk,"0","10","")])
        with self.assertRaises(ValidationError):s.decide_journal(self.approver,self.org.pk,self.p.pk,j.pk,True,"Self approval not allowed")

    def test_database_guards_immutable_posted_lines_and_period(self):
        self.close();j=self.p.journals.first()
        with self.assertRaises(DatabaseError),transaction.atomic():FinJournal.objects.filter(pk=j.pk).update(memo="tampered")
        with self.assertRaises(DatabaseError),transaction.atomic():FinLine.objects.filter(journal=j).update(debit=Decimal("9.00"))
        with self.assertRaises(DatabaseError),transaction.atomic():FinPeriod.objects.filter(pk=self.p.pk).update(state="open")
        with self.assertRaises(ValidationError):self.journal("late",self.cash,self.rev,"4")

    def test_external_audit_evidence_is_not_self_certification(self):
        self.close()
        report=b"%PDF-1.4\n% synthetic external report fixture"
        with self.assertRaises(PermissionDenied):
            s.record_audit(self.prep,self.org.pk,self.p.pk,"Synthetic Firm","Synthetic Auditor",self.day,"unmodified","Synthetic verification evidence only, not a real audit.",self.p.snapshot_sha256,report)
        with self.assertRaises(ValidationError):
            s.record_audit(self.audit,self.org.pk,self.p.pk,"Synthetic Firm","Synthetic Auditor",self.day,"unmodified","Synthetic verification evidence only, not a real audit.","0"*64,report)
        record=s.record_audit(self.audit,self.org.pk,self.p.pk,"Synthetic Firm","Synthetic Auditor",self.day,"qualified","Synthetic verification evidence only, not a real audit.",self.p.snapshot_sha256,report)
        self.assertEqual(record.opinion,"qualified")
        self.client.force_login(self.ceo)
        url=reverse("s360_fin1")+"?organization_id="+str(self.org.pk)+"&period="+str(self.p.pk)
        self.assertContains(self.client.get(url),"authenticity not verified by software")
        self.assertEqual(self.client.get(url+"&format=audit").content,report)

    def test_linked_invoice_scope_and_duplicate_source(self):
        def invoice(org,number):
            c=Client.objects.create(organization=org,client_name="Synthetic "+number,contact_person="Test",phone_number="0700000000",email=number+"@example.test",address="Synthetic")
            inv=Invoice(client=c,invoice_date=self.day,due_date=self.day,total_amount=Decimal("10.00"),tax_amount=Decimal("0"),status="sent",invoice_number=number)
            Invoice.objects.bulk_create([inv]);return inv
        own=invoice(self.org,"FIN1-SYN-1")
        other=invoice(self.other,"FIN1-SYN-2")
        ar=s.create_account(self.prep,self.org.pk,"110","Receivables","asset")
        lines=[(ar.pk,"10.00","0",""),(self.rev.pk,"0","10.00","")]
        def prepare(ref,pk):
            return s.create_journal(self.prep,self.org.pk,self.p.pk,self.day,"normal",ref,"invoice",str(pk),"Synthetic invoice recognition source",lines)
        with self.assertRaises(PermissionDenied):prepare("outside",other.pk)
        j=prepare("own-invoice",own.pk)
        self.post(j)
        with self.assertRaises(ValidationError):prepare("duplicate-invoice",own.pk)
