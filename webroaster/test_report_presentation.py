"""Presentation-only regression tests, using fabricated records."""
from copy import deepcopy
from datetime import date
from decimal import Decimal
from io import BytesIO
from xml.etree import ElementTree as ET
from zipfile import ZipFile
from django.test import SimpleTestCase
from webroaster.report_presentation import prepare_report
from webroaster.executive_report_exports import pdf_bytes, xlsx_bytes


def row(label, value, status="Available", unit="UGX", basis="Synthetic source basis"):
    return dict(label=label,value=value,status=status,unit=unit,basis=basis,
                source="Synthetic source",detail="")


def section(code, name, rows):
    return dict(code=code,name=name,metrics=rows,
                available=sum(r["status"]=="Available" for r in rows),
                restricted=sum(r["status"]=="Restricted" for r in rows),
                unconnected=sum(r["status"] not in ("Available","Restricted") for r in rows))


def sample(finance=False):
    rows=[
        row("Issued client invoice value",Decimal("0.00"),
            basis="Billing, revenue and collections | Synthetic invoice basis"),
        row("Client outstanding (positive balances)",Decimal("-1234.50"),
            basis="Client receivables and aging | Synthetic balance basis"),
        row("Approved/paid run net",Decimal("999999.00"),"Restricted",
            basis="Payroll and salary records | Synthetic basis"),
        row("Trial balance",Decimal("777777.00"),"Not connected",
            basis="Formal accounting statements | Synthetic basis"),
        row("Exact large amount",Decimal("1234567890123456.78")),
    ]
    d=section("ar" if finance else "FIN","Client receivables and aging" if finance else "Finance and Accounting",rows)
    report={"organization":"=2+2","organization_id":1,"start":"2026-12-01","end":"2026-12-30",
            "generated":"2026-12-30 12:00 EAT","sections":[d],"actions":[],
            "coverage":{"departments":1,**{k:d[k] for k in ("available","restricted","unconnected")}}}
    if finance:
        report.update(title="Client receivables and aging — Financial Report",section_label="report sections",
                      detail=dict(status="Available",headers=["Invoice ID","Due date","Open UGX"],
                                  rows=[(12345,date(2026,12,1),Decimal("-1234.50"))],truncated=False))
    return report


class StandardReportPresentationTests(SimpleTestCase):
    def test_authorized_values_and_grouping_preserved(self):
        original=sample();before=deepcopy(original)
        p=prepare_report(original)
        self.assertEqual(original,before)
        d=p["sections"][0];r=d["metrics"]
        self.assertEqual(r[0]["display"],"UGX 0.00")
        self.assertEqual(r[1]["display"],"UGX (1,234.50)")
        self.assertIsNone(r[2]["value"]);self.assertEqual(r[2]["display"],"—")
        self.assertIsNone(r[3]["value"])
        self.assertEqual(r[0]["basis"],before["sections"][0]["metrics"][0]["basis"])
        self.assertEqual(r[0]["basis_display"],"Synthetic invoice basis")
        self.assertEqual(d["blocks"][1]["heading"],"Client receivables and aging")
        self.assertEqual([x["label"] for b in d["blocks"] for x in b["rows"]],[x["label"] for x in r])
        self.assertEqual(p["coverage"]["total"],5)
        self.assertEqual(p["coverage"]["available_pct"],"60.000")

    def test_selected_section_and_source_schedule(self):
        original=sample(True);p=prepare_report(original)
        self.assertEqual(p["kind"],"finance")
        self.assertEqual(p["kpis"][0]["label"],"Client outstanding (positive balances)")
        self.assertEqual([v["display"] for v in p["detail"]["display_rows"][0]],
                         ["12345","01 Dec 2026","(1,234.50)"])
        original["detail"]["status"]="Restricted"
        p=prepare_report(original)
        self.assertEqual(p["detail"]["rows"],[])
        self.assertEqual(p["detail"]["display_rows"],[])
        self.assertTrue(original["detail"]["rows"])

    def test_pdf_export_layout_and_pagination(self):
        for finance in (False,True):
            r=sample(finance)
            if finance:r["detail"]["rows"]*=100
            pdf=pdf_bytes(r)
            self.assertTrue(pdf.startswith(b"%PDF"))
            self.assertGreater(pdf.count(b"/Type /Page"),2)

    def test_excel_typed_values_no_restricted_values_or_formulas(self):
        ns={"s":"http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
        for finance in (False,True):
            with ZipFile(BytesIO(xlsx_bytes(sample(finance)))) as z:
                strings=z.read("xl/sharedStrings.xml")
                self.assertIn(b"=2+2",strings)
                self.assertIn(b"1234567890123456.78",strings)
                self.assertNotIn(b"999999",strings)
                self.assertNotIn(b"777777",strings)
                measures=ET.fromstring(z.read("xl/worksheets/sheet2.xml"))
                values={c.get("r"):c.find("s:v",ns) for c in measures.findall(".//s:c",ns)}
                self.assertEqual(Decimal(values["D2"].text),Decimal("0"))
                self.assertEqual(Decimal(values["D3"].text),Decimal("-1234.50"))
                self.assertIsNone(values["D4"])
                self.assertIsNone(values["D5"])
                self.assertIn(b"Financial measures" if finance else b"Department measures",z.read("xl/workbook.xml"))
                if finance:
                    schedule=ET.fromstring(z.read("xl/worksheets/sheet4.xml"))
                    self.assertIsNotNone(schedule.find(".//s:c[@r='B4']/s:v",ns))
                    self.assertIn(b"Source schedule",z.read("xl/workbook.xml"))
                for name in z.namelist():
                    if name.startswith("xl/worksheets/sheet") and name.endswith(".xml"):
                        self.assertEqual(ET.fromstring(z.read(name)).findall(".//s:f",ns),[])
