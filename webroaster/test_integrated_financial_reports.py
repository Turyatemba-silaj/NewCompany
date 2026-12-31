"""Synthetic integration tests for Finance and Executive Management reporting."""
from datetime import timedelta
from decimal import Decimal
from io import BytesIO
from zipfile import ZipFile
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.db import connection
from django.urls import reverse
from django.test import TestCase
from django.utils import timezone
from enterprise.models import Department, EnterpriseRole, Organization, UserScopeGrant
from enterprise.role_services import available_role_permissions
from webroaster.models import Client, Invoice, Payment, Supplier, ProcurementRequisition, PurchaseOrder, GoodsReceivedNote, SupplierInvoice, SupplierPayment
from banking.models import Account, Statement, Entry
from webroaster.integrated_financial_reports import FinancialBuilder, SECTIONS
from webroaster.executive_management_report import ReportBuilder
D=Decimal

class IntegratedFinancialReportsTests(TestCase):
    def setUp(self):
        self.assertTrue(str(connection.settings_dict["NAME"]).startswith("test_s360_executive_"))
        self.day=timezone.localdate()
        self.org=Organization.objects.create(code="FIN_SYNTH",name="Synthetic finance organization")
        self.other=Organization.objects.create(code="FIN_OTHER",name="Synthetic foreign organization")
        for org in (self.org,self.other):
            for code,name in (("FIN","Finance and Accounting"),("MGT","Executive Management")):
                Department.objects.create(organization=org,code=code,name=name)
        User=get_user_model()
        self.admin=User.objects.create_superuser(username="finance_synth_admin",password=None)
        self.user=User.objects.create_user(username="finance_synth_reader",is_staff=True,password=None)
        group,_=Group.objects.get_or_create(name="SECURE360 | System Administrator")
        self.role,_=EnterpriseRole.objects.get_or_create(group=group,defaults={"display_name":"Synthetic finance role"})
        self.role.is_active=True;self.role.full_clean();self.role.save()
        self.role.permissions.set(available_role_permissions().filter(codename__startswith="view_"))
        grant=UserScopeGrant(user=self.user,role=group,organization=self.org,valid_from=timezone.now()-timedelta(minutes=1),
            is_active=True,granted_by=self.admin,grant_reason="Synthetic financial reporting acceptance")
        grant.full_clean();grant.save()
        self.url=reverse("s360_integrated_financial_reports")
        self.client.force_login(self.user)

    def report(self,detail=None):
        return FinancialBuilder(self.user,self.org,self.day-timedelta(days=10),self.day).build(detail_section=detail)

    def metric(self,report,label):
        return next(r for d in report["sections"] for r in d["metrics"] if r["label"]==label)

    def invoice(self,org,gross,paid,due,tag,tax="0.00",status="sent"):
        client=Client.objects.create(organization=org,client_name="Synthetic "+tag,contact_person="Test",
            phone_number="0700000000",email=tag+"@example.test",address="Synthetic")
        inv=Invoice(client=client,invoice_date=self.day-timedelta(days=3),due_date=due,total_amount=D(gross),
            tax_amount=D(tax),status=status,invoice_number="SYN-"+tag)
        Invoice.objects.bulk_create([inv])
        if paid:
            Payment.objects.bulk_create([Payment(invoice=inv,payment_date=self.day,amount=D(paid),payment_method="cash")])
        return inv

    def supplier_invoice(self,org,currency,total,paid,tag):
        supplier=Supplier(organization=org,supplier_name="Synthetic "+tag,supplier_code="SYN-"+tag,status="active")
        Supplier.objects.bulk_create([supplier])
        req=ProcurementRequisition(title="Synthetic "+tag,description="Test",required_date=self.day-timedelta(days=10),status="approved",preferred_supplier=supplier)
        ProcurementRequisition.objects.bulk_create([req])
        po=PurchaseOrder(requisition=req,supplier=supplier,order_date=self.day-timedelta(days=10),expected_delivery_date=self.day-timedelta(days=8),
            currency=currency,status="received",po_number="PO-"+tag,total_amount=D(total))
        PurchaseOrder.objects.bulk_create([po])
        grn=GoodsReceivedNote(purchase_order=po,received_date=self.day-timedelta(days=8),quantity_summary="Synthetic",status="accepted",grn_number="GRN-"+tag)
        GoodsReceivedNote.objects.bulk_create([grn])
        invoice=SupplierInvoice(supplier=supplier,purchase_order=po,goods_received_note=grn,invoice_date=self.day-timedelta(days=7),
            due_date=self.day-timedelta(days=5),invoice_number="INV-"+tag,total_amount=D(total),status="approved")
        SupplierInvoice.objects.bulk_create([invoice])
        if paid:
            SupplierPayment.objects.bulk_create([SupplierPayment(supplier_invoice=invoice,payment_date=self.day,amount=D(paid),
                payment_status="paid",approval_status="approved",payment_method="cash",paid_at=timezone.now())])
        return invoice

    def test_client_aging_receipts_and_tenant_exclusion(self):
        self.invoice(self.org,"100.00","30.00",self.day-timedelta(days=2),"mine","10.00")
        self.invoice(self.other,"900.00","90.00",self.day,"foreign")
        self.invoice(None,"800.00","80.00",self.day,"unowned")
        self.invoice(self.org,"500.00",None,self.day,"draft",status="draft")
        r=self.report("ar")
        for label,expected in (("Issued client invoice value",D("100")),("Net billed amount excluding invoice tax",D("90")),
            ("Recorded client receipts",D("30")),("Client outstanding (positive balances)",D("70")),("Client aging: 1–30 days",D("70"))):
            m=self.metric(r,label);self.assertEqual(m["status"],"Available");self.assertEqual(m["value"],expected)
        self.assertEqual(len(r["detail"]["rows"]),1)
        self.assertEqual(r["detail"]["rows"][0][-1],D("70"))

    def test_supplier_aging_paid_only_and_currency_separation(self):
        inv=self.supplier_invoice(self.org,"UGX","80","20","own")
        self.supplier_invoice(self.other,"UGX","90","10","foreign")
        self.supplier_invoice(self.org,"USD","100","30","usd")
        SupplierPayment.objects.bulk_create([SupplierPayment(supplier_invoice=inv,payment_date=self.day,
            amount=D("12"),payment_status="initiated",approval_status="pending",payment_method="cash")])
        r=self.report("ap")
        for label,expected in (("Supplier invoices received (UGX)",D("80")),("Recorded completed supplier payments (UGX)",D("20")),
            ("Supplier outstanding (positive balances)",D("60")),("Supplier aging: 1–30 days",D("60")),
            ("Non-UGX supplier invoices (not converted)",1)):
            m=self.metric(r,label);self.assertEqual(m["status"],"Available");self.assertEqual(m["value"],expected)
        self.assertEqual(len(r["detail"]["rows"]),1)

    def test_bank_scope_and_audit_arithmetic(self):
        for org,currency,tag,amount,closing in ((self.org,"UGX","own","50","160"),(self.other,"UGX","foreign","999","1099"),
            (self.org,"USD","usd","10","110")):
            account=Account.objects.create(organization=org,name="Synthetic "+tag,number="SYN-"+tag,currency=currency)
            stmt=Statement.objects.create(account=account,digest=(tag+"0"*64)[:64],filename="synthetic.csv",
                period_start=self.day-timedelta(days=1),period_end=self.day,opening_balance=D("100"),closing_balance=D(closing),
                book_balance=D(closing),state="imported",uploaded_by=self.admin)
            Entry.objects.create(account=account,statement=stmt,date=self.day,reference="SYN-"+tag,amount=D(amount),kind="")
        r=self.report("bank")
        for label,expected in (("Owned bank accounts",2),("Bank credits (UGX)",D("50")),("Net bank movement (UGX)",D("50")),
            ("Unclassified bank entries",2),("Statements with balance arithmetic exceptions",1)):
            m=self.metric(r,label);self.assertEqual(m["status"],"Available");self.assertEqual(m["value"],expected)
        self.assertEqual(len(r["detail"]["rows"]),2)

    def test_executive_finance_same_measures_and_unavailable_statements(self):
        self.invoice(self.org,"100","30",self.day,"own")
        finance=self.report()
        executive=ReportBuilder(self.user,self.org,self.day-timedelta(days=10),self.day).build()
        for label in ("Issued client invoice value","Client outstanding (positive balances)","Trial balance",
                      "Independent auditor's report / signed audit opinion"):
            a=self.metric(finance,label);b=self.metric(executive,label)
            self.assertEqual((a["status"],a["value"]),(b["status"],b["value"]))
        self.assertEqual([d["code"] for d in finance["sections"]],[c for c,_ in SECTIONS])
        self.assertEqual(self.metric(finance,"Trial balance")["status"],"Not connected")
        self.assertIsNone(self.metric(finance,"Independent auditor's report / signed audit opinion")["value"])

    def test_no_permission_no_detail_and_no_fabricated_zero(self):
        self.role.permissions.remove(Permission.objects.get(content_type__app_label="webroaster",codename="view_payment"))
        r=self.report("ar")
        self.assertEqual(r["detail"]["status"],"Restricted")
        self.assertEqual(r["detail"]["rows"],[])
        m=self.metric(r,"Client outstanding (positive balances)")
        self.assertEqual(m["status"],"Restricted");self.assertIsNone(m["value"])

    def test_routes_exports_and_audit_disclosure(self):
        self.invoice(self.org,"100","30",self.day,"own")
        response=self.client.get(self.url,{"section":"audit"})
        self.assertEqual(response.status_code,200)
        self.assertContains(response,"Not independently audited")
        self.assertContains(response,"Independent auditor")
        for fmt in ("pdf","xlsx"):
            response=self.client.get(self.url,{"section":"ar","format":fmt})
            self.assertEqual(response.status_code,200)
            self.assertIn("attachment",response["Content-Disposition"])
            if fmt=="pdf":self.assertTrue(response.content.startswith(b"%PDF"))
            else:
                with ZipFile(BytesIO(response.content)) as z:
                    self.assertIn(b"Source schedule",z.read("xl/workbook.xml"))
                    self.assertIn(b"Client outstanding",z.read("xl/sharedStrings.xml"))

    def test_invalid_organization_missing_grant_and_method_denied(self):
        self.assertEqual(self.client.get(self.url,{"organization_id":self.other.pk}).status_code,403)
        self.assertEqual(self.client.get(self.url+"?section=ar&section=all").status_code,403)
        self.assertEqual(self.client.post(self.url,{}).status_code,405)
        outsider=get_user_model().objects.create_superuser(username="finance_synth_outsider",password=None)
        self.client.force_login(outsider)
        self.assertEqual(self.client.get(self.url,{"format":"pdf"}).status_code,403)
