from datetime import date, datetime, time
from decimal import Decimal
from io import BytesIO
from xml.sax.saxutils import escape

from django.http import HttpResponse
from django.utils import timezone


def _money(value):
    return f"UGX {Decimal(value):,.2f}"


def _site_name(site):
    return f"{site.client.client_name} — {site.site_name}"


def _service_sections(context):
    site_rows = context["site_rows"]
    routes = []
    requirements = []
    for row in site_rows:
        site_name = _site_name(row["site"])
        if row["routes"]:
            routes.extend(
                [
                    site_name,
                    item["route"].route_name,
                    f"Every {item['route'].required_frequency_minutes} minutes",
                    item["checkpoint_count"],
                ]
                for item in row["routes"]
            )
        else:
            routes.append([site_name, "No active patrol route configured", "-", 0])

        requirements.extend([
            [
                site_name,
                "Patrols",
                row["required_patrols"],
                row["completed_patrols"],
                row["missed_patrols"],
                row["pending_patrols"],
            ],
            [
                site_name,
                "Supervisor visits",
                row["required_supervisor_visits"],
                row["completed_supervisor_visits"],
                row["missed_supervisor_visits"],
                row["pending_supervisor_visits"],
            ],
            [
                site_name,
                "Guard checks",
                row["verified_guard_checks"] + row["unverified_guard_checks"],
                row["verified_guard_checks"],
                row["unverified_guard_checks"],
                0,
            ],
        ])
    return routes, requirements


def client_service_excel_response(context):
    import xlsxwriter

    output = BytesIO()
    workbook = xlsxwriter.Workbook(output, {"in_memory": True, "strings_to_urls": False})
    navy = "#17324D"
    teal = "#087E8B"
    formats = {
        "title": workbook.add_format({
            "bold": True, "font_size": 18, "font_color": "#FFFFFF",
            "bg_color": navy, "valign": "vcenter",
        }),
        "subtitle": workbook.add_format({"font_color": "#526779", "italic": True}),
        "header": workbook.add_format({
            "bold": True, "font_color": "#FFFFFF", "bg_color": teal,
            "border": 0, "text_wrap": True, "valign": "vcenter",
        }),
        "text": workbook.add_format({"valign": "top", "text_wrap": True}),
        "date": workbook.add_format({"num_format": "dd mmm yyyy", "valign": "top"}),
        "datetime": workbook.add_format({"num_format": "dd mmm yyyy hh:mm", "valign": "top"}),
        "money": workbook.add_format({"num_format": '"UGX" #,##0.00;[Red]("UGX" #,##0.00)', "valign": "top"}),
        "integer": workbook.add_format({"num_format": "0", "valign": "top"}),
    }

    def write_value(sheet, row_index, column_index, value):
        if value is None:
            sheet.write_blank(row_index, column_index, None, formats["text"])
        elif isinstance(value, Decimal):
            sheet.write_number(row_index, column_index, float(value), formats["money"])
        elif isinstance(value, datetime):
            if timezone.is_aware(value):
                value = timezone.localtime(value).replace(tzinfo=None)
            sheet.write_datetime(row_index, column_index, value, formats["datetime"])
        elif isinstance(value, date):
            sheet.write_datetime(
                row_index, column_index,
                datetime.combine(value, time.min),
                formats["date"],
            )
        elif isinstance(value, int):
            sheet.write_number(row_index, column_index, value, formats["integer"])
        elif isinstance(value, float):
            sheet.write_number(row_index, column_index, value)
        else:
            sheet.write_string(row_index, column_index, str(value), formats["text"])

    def add_sheet(name, heading, headers, rows, widths):
        sheet = workbook.add_worksheet(name)
        sheet.set_tab_color(teal)
        sheet.merge_range(0, 0, 0, len(headers) - 1, heading, formats["title"])
        sheet.set_row(0, 30)
        sheet.merge_range(
            1, 0, 1, len(headers) - 1,
            f"Reporting period: {context['period_start']:%B %Y}  |  "
            f"Prepared: {timezone.localtime():%d %b %Y %H:%M}",
            formats["subtitle"],
        )
        header_row = 3
        for column, header in enumerate(headers):
            sheet.write_string(header_row, column, header, formats["header"])
            sheet.set_column(column, column, widths[column])
        sheet.set_row(header_row, 30)
        if rows:
            for row_number, values in enumerate(rows, start=header_row + 1):
                for column, value in enumerate(values):
                    write_value(sheet, row_number, column, value)
            sheet.autofilter(header_row, 0, header_row + len(rows), len(headers) - 1)
        else:
            sheet.merge_range(header_row + 1, 0, header_row + 1, len(headers) - 1, "No records for this reporting period.", formats["text"])
        sheet.freeze_panes(header_row + 1, 0)
        sheet.set_landscape()
        sheet.fit_to_pages(1, 0)
        sheet.set_margins(0.3, 0.3, 0.5, 0.5)
        sheet.set_header("&LNewCompany | Client Account Portal&R" + name)
        sheet.set_footer("&LConfidential client report&CPage &P of &N&R" + context["period_start"].strftime("%B %Y"))
        sheet.repeat_rows(header_row, header_row)
        sheet.hide_gridlines(2)
        return sheet

    routes, requirements = _service_sections(context)
    if context["show_service_reports"]:
        summary_rows = []
        for row in context["site_rows"]:
            summary_rows.append([
                _site_name(row["site"]),
                row["required_patrols"],
                row["completed_patrols"],
                row["missed_patrols"],
                row["pending_patrols"],
                row["required_supervisor_visits"],
                row["completed_supervisor_visits"],
                row["missed_supervisor_visits"],
                row["pending_supervisor_visits"],
                row["verified_guard_checks"],
                row["unverified_guard_checks"],
                sum(1 for item in context["follow_up_rows"] if item["site"].pk == row["site"].pk),
            ])

        add_sheet("Monthly Summary", "Monthly Service Summary",
                  ["Site", "Patrols required", "Patrols completed", "Patrols missed", "Patrols pending",
                   "Visits required", "Visits completed", "Visits missed", "Visits pending",
                   "Guard checks verified", "Guard checks unverified", "Open follow-ups"],
                  summary_rows, [34, 17, 18, 16, 17, 16, 17, 15, 16, 21, 23, 18])
        add_sheet("Agreed Routes", "Agreed Patrol Routes",
                  ["Site", "Route", "Interval", "Active checkpoints"],
                  routes, [36, 34, 22, 20])
        add_sheet("Requirements", "Monthly Requirements",
                  ["Site", "Requirement", "Required", "Completed / Verified", "Missed / Unverified", "Pending"],
                  requirements, [34, 24, 16, 22, 23, 14])
        add_sheet("Patrol Checkpoints", "Recorded Patrol Checkpoints",
                  ["Site", "Route", "Checkpoint", "Recorded at", "Verification method"],
                  [[_site_name(item["site"]), item["route"].route_name, item["checkpoint"].checkpoint_name,
                    item["visited_at"], item["verification_method"]]
                   for item in context["checkpoint_visit_rows"]],
                  [34, 26, 28, 22, 24])
        add_sheet("Supervisor Visits", "Supervisor Visits and Verification",
                  ["Site", "Visit time", "Supervisor", "Status", "Guard check results", "Visit notes"],
                  [[_site_name(item["site"]), item["visit"].visit_started_at,
                    str(item["visit"].supervisor or "-"), item["visit"].get_status_display(),
                    item["verification_summary"], item["visit"].remarks or "-"]
                   for item in context["supervisor_visit_rows"]],
                  [34, 22, 24, 18, 30, 42])
        add_sheet("Follow-up", "Missed Requirements and Follow-up",
                  ["Site", "Date", "Requirement", "Gap", "Follow-up / notes"],
                  [[_site_name(item["site"]), item["occurred_at"], item["requirement"],
                    item["gap"], item["follow_up"]]
                   for item in context["follow_up_rows"]],
                  [34, 22, 28, 48, 48])

    if context["show_invoices"]:
        add_sheet("Invoices", "Invoices and Outstanding Balances",
                  ["Invoice", "Contract", "Invoice date", "Due date", "Total", "Paid", "Outstanding", "Status"],
                  [[item["invoice"].invoice_number or item["invoice"].pk,
                    item["invoice"].contract.contract_number or item["invoice"].contract.pk,
                    item["invoice"].invoice_date, item["invoice"].due_date,
                    item["invoice"].total_amount, item["paid"], item["balance"],
                    item["invoice"].get_status_display()]
                   for item in context["invoice_rows"]],
                  [24, 22, 18, 18, 20, 20, 20, 20])
        add_sheet("Payment Receipts", "Payment Receipts",
                  ["Receipt", "Invoice", "Payment date", "Method", "Reference", "Amount"],
                  [[f"RCT-{payment.pk:06d}", payment.invoice.invoice_number or payment.invoice.pk,
                    payment.payment_date, payment.get_payment_method_display(),
                    payment.transaction_ref or "-", payment.amount]
                   for payment in context["receipts"]],
                  [20, 24, 18, 24, 30, 20])
        add_sheet("Financial Summary", "Financial Summary",
                  ["Measure", "Amount"],
                  [["Total invoiced", context["total_invoiced"]],
                   ["Total paid", context["total_paid"]],
                   ["Outstanding balance", context["total_outstanding"]]],
                  [36, 24])

    workbook.close()
    response = HttpResponse(
        output.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = (
        f'attachment; filename="client-account-report-{context["period_start"]:%Y-%m}.xlsx"'
    )
    return response


def client_service_pdf_response(context):
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_LEFT
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import (
        Paragraph,
        SimpleDocTemplate,
        Spacer,
        Table,
        TableStyle,
    )

    output = BytesIO()
    page_size = landscape(A4)
    doc = SimpleDocTemplate(
        output,
        pagesize=page_size,
        leftMargin=12 * mm,
        rightMargin=12 * mm,
        topMargin=17 * mm,
        bottomMargin=15 * mm,
        title=f"Client Account Report — {context['period_start']:%B %Y}",
        author="NewCompany",
    )
    navy = colors.HexColor("#17324D")
    teal = colors.HexColor("#087E8B")
    pale = colors.HexColor("#EAF2F6")
    border = colors.HexColor("#CBD5E1")
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "ClientReportTitle", parent=styles["Title"], fontName="Helvetica-Bold",
        fontSize=20, leading=24, textColor=navy, alignment=TA_LEFT,
        spaceAfter=4 * mm,
    )
    subtitle_style = ParagraphStyle(
        "ClientReportSubtitle", parent=styles["Normal"], fontName="Helvetica",
        fontSize=9, leading=12, textColor=colors.HexColor("#526779"),
    )
    section_style = ParagraphStyle(
        "ClientReportSection", parent=styles["Heading2"], fontName="Helvetica-Bold",
        fontSize=12, leading=15, textColor=navy, spaceBefore=5 * mm, spaceAfter=2 * mm,
    )
    cell_style = ParagraphStyle(
        "ClientReportCell", parent=styles["BodyText"], fontName="Helvetica",
        fontSize=7.5, leading=9.5, textColor=colors.HexColor("#263746"),
    )
    header_style = ParagraphStyle(
        "ClientReportHeader", parent=cell_style, fontName="Helvetica-Bold",
        textColor=colors.white,
    )
    story = [
        Paragraph("CLIENT ACCOUNT REPORT", title_style),
        Paragraph(
            f"<b>Reporting period:</b> {context['period_start']:%B %Y}"
            f" &nbsp;&nbsp; <b>Prepared:</b> {timezone.localtime():%d %B %Y, %H:%M}",
            subtitle_style,
        ),
        Spacer(1, 4 * mm),
    ]

    def cell(value, header=False):
        text = "-" if value in (None, "") else str(value)
        text = escape(text).replace("\n", "<br/>")
        return Paragraph(text, header_style if header else cell_style)

    def add_table(title, headers, rows, widths):
        story.append(Paragraph(escape(title), section_style))
        data = [[cell(header, header=True) for header in headers]]
        if rows:
            data.extend([[cell(value) for value in row] for row in rows])
        else:
            data.append([cell("No records for this reporting period.")] + [cell("") for _ in headers[1:]])
        table = Table(data, colWidths=widths, repeatRows=1, hAlign="LEFT")
        table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), teal),
            ("BACKGROUND", (0, 1), (-1, -1), colors.white),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, pale]),
            ("GRID", (0, 0), (-1, -1), 0.35, border),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 5),
            ("RIGHTPADDING", (0, 0), (-1, -1), 5),
            ("TOPPADDING", (0, 0), (-1, -1), 5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ]))
        story.extend([table, Spacer(1, 2 * mm)])

    page_width = page_size[0] - 24 * mm
    if context["show_service_reports"]:
        routes, requirements = _service_sections(context)
        add_table("Agreed Patrol Routes",
                  ["Client / Site", "Route", "Interval", "Active checkpoints"], routes,
                  [page_width * 0.37, page_width * 0.31, page_width * 0.18, page_width * 0.14])
        add_table("Monthly Requirements",
                  ["Site", "Requirement", "Required", "Completed / Verified", "Missed / Unverified", "Pending"],
                  requirements,
                  [page_width * 0.28, page_width * 0.18, page_width * 0.12, page_width * 0.17, page_width * 0.16, page_width * 0.09])
        add_table("Recorded Patrol Checkpoints",
                  ["Site", "Route", "Checkpoint", "Recorded at", "Verification method"],
                  [[_site_name(item["site"]), item["route"].route_name, item["checkpoint"].checkpoint_name,
                    item["visited_at"], item["verification_method"]]
                   for item in context["checkpoint_visit_rows"]],
                  [page_width * 0.29, page_width * 0.19, page_width * 0.21, page_width * 0.19, page_width * 0.12])
        add_table("Supervisor Visits and Verification",
                  ["Site", "Visit time", "Supervisor", "Status", "Guard checks", "Visit notes"],
                  [[_site_name(item["site"]), item["visit"].visit_started_at,
                    item["visit"].supervisor or "-", item["visit"].get_status_display(),
                    item["verification_summary"], item["visit"].remarks or "-"]
                   for item in context["supervisor_visit_rows"]],
                  [page_width * 0.24, page_width * 0.16, page_width * 0.16, page_width * 0.12, page_width * 0.16, page_width * 0.16])
        add_table("Missed Requirements and Follow-up",
                  ["Site", "Date", "Requirement", "Gap", "Follow-up / notes"],
                  [[_site_name(item["site"]), item["occurred_at"], item["requirement"],
                    item["gap"], item["follow_up"]]
                   for item in context["follow_up_rows"]],
                  [page_width * 0.23, page_width * 0.14, page_width * 0.18, page_width * 0.23, page_width * 0.22])
    if context["show_invoices"]:
        add_table("Invoices and Outstanding Balances",
                  ["Invoice", "Contract", "Invoice date", "Due date", "Total", "Paid", "Outstanding", "Status"],
                  [[item["invoice"].invoice_number or item["invoice"].pk,
                    item["invoice"].contract.contract_number or item["invoice"].contract.pk,
                    item["invoice"].invoice_date, item["invoice"].due_date,
                    _money(item["invoice"].total_amount), _money(item["paid"]),
                    _money(item["balance"]), item["invoice"].get_status_display()]
                   for item in context["invoice_rows"]],
                  [page_width * 0.13, page_width * 0.13, page_width * 0.12, page_width * 0.12,
                   page_width * 0.13, page_width * 0.12, page_width * 0.13, page_width * 0.12])
        add_table("Payment Receipts",
                  ["Receipt", "Invoice", "Payment date", "Method", "Reference", "Amount"],
                  [[f"RCT-{payment.pk:06d}", payment.invoice.invoice_number or payment.invoice.pk,
                    payment.payment_date, payment.get_payment_method_display(),
                    payment.transaction_ref or "-", _money(payment.amount)]
                   for payment in context["receipts"]],
                  [page_width * 0.15, page_width * 0.17, page_width * 0.15, page_width * 0.17, page_width * 0.20, page_width * 0.16])
        financial_rows = [
            ["Total invoiced", _money(context["total_invoiced"])],
            ["Total paid", _money(context["total_paid"])],
            ["Outstanding balance", _money(context["total_outstanding"])],
        ]
        add_table("Financial Summary", ["Measure", "Amount"], financial_rows,
                  [page_width * 0.6, page_width * 0.4])

    def draw_page(canvas, document):
        canvas.saveState()
        canvas.setStrokeColor(border)
        canvas.setLineWidth(0.5)
        canvas.line(doc.leftMargin, page_size[1] - 12 * mm, page_size[0] - doc.rightMargin, page_size[1] - 12 * mm)
        canvas.setFont("Helvetica-Bold", 8)
        canvas.setFillColor(navy)
        canvas.drawString(doc.leftMargin, page_size[1] - 9 * mm, "NEWCOMPANY  |  SECURITY SERVICES")
        canvas.setFont("Helvetica", 7)
        canvas.setFillColor(colors.HexColor("#526779"))
        canvas.drawString(doc.leftMargin, 8 * mm, "Confidential client report")
        canvas.drawRightString(page_size[0] - doc.rightMargin, 8 * mm, f"Page {document.page}")
        canvas.restoreState()

    doc.build(story, onFirstPage=draw_page, onLaterPages=draw_page)
    response = HttpResponse(output.getvalue(), content_type="application/pdf")
    response["Content-Disposition"] = (
        f'attachment; filename="client-account-report-{context["period_start"]:%Y-%m}.pdf"'
    )
    return response
