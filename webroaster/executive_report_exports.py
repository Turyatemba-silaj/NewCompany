"""Professional PDF and Excel renderers for the unchanged authorized report data."""
from datetime import date, datetime, time
from decimal import Decimal
from io import BytesIO
from textwrap import wrap
from xml.sax.saxutils import escape
from webroaster.report_presentation import prepare_report, value_text, number_text, NOTE, date_text

NAVY="#0F2F66"
TEAL="#0F766E"
INK="#172B43"
MUTED="#54677B"
LINE="#D7E0EA"
SOFT="#F3F6FA"
STATUS_COLORS={
    "Available":("#146449","#E6F4EF"),"Restricted":("#82510B","#FFF3DC"),
    "Not connected":("#43566B","#EDF1F5"),"Unavailable":("#43566B","#EDF1F5"),
}

def pdf_bytes(report):
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_LEFT,TA_RIGHT,TA_CENTER
    from reportlab.lib.pagesizes import A4,landscape
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.pdfgen.canvas import Canvas
    from reportlab.platypus import SimpleDocTemplate,Paragraph,Spacer,Table,TableStyle,LongTable,PageBreak
    data=prepare_report(report)
    out=BytesIO()
    pagesize=landscape(A4)
    margin=32
    doc=SimpleDocTemplate(out,pagesize=pagesize,leftMargin=margin,rightMargin=margin,
        topMargin=45,bottomMargin=35,title="SECURE360 | "+data["title"],author="SECURE360")
    # ReportLab's default frame reserves 6 points on each side.
    width=doc.width-12
    def sty(name,size=9,leading=None,**kw):
        return ParagraphStyle(name,fontName="Helvetica",fontSize=size,leading=leading or size*1.3,
            textColor=colors.HexColor(INK),spaceAfter=0,spaceBefore=0,**kw)
    normal=sty("Body",9)
    muted=ParagraphStyle(
        "Muted",parent=normal,fontSize=8.2,leading=10.8,textColor=colors.HexColor(MUTED))
    white=ParagraphStyle("White",parent=normal,textColor=colors.white)
    title=ParagraphStyle("Title",parent=white,fontName="Helvetica-Bold",fontSize=22,leading=27)
    subtitle=ParagraphStyle("Brand",parent=white,fontName="Helvetica-Bold",fontSize=10,leading=14)
    section=ParagraphStyle("Section",parent=normal,fontName="Helvetica-Bold",fontSize=13,leading=17,
        textColor=colors.HexColor(NAVY),spaceBefore=9,spaceAfter=5,keepWithNext=True)
    subhead=ParagraphStyle("Subsection",parent=section,fontSize=10.5,leading=13.2,spaceBefore=6,spaceAfter=4)
    th=ParagraphStyle("Header",parent=white,fontName="Helvetica-Bold",fontSize=8.5,leading=11)
    metric=ParagraphStyle("Metric",parent=normal,fontName="Helvetica-Bold",fontSize=8.6,leading=11)
    metric_value=ParagraphStyle("Number",parent=metric,alignment=TA_RIGHT,textColor=colors.HexColor(NAVY))
    metric_label=ParagraphStyle("Label",parent=muted,fontName="Helvetica-Bold",fontSize=8.5,leading=11)
    card_value=ParagraphStyle("Card value",parent=metric,fontSize=14,leading=18,textColor=colors.HexColor(NAVY))
    def p(value,style=normal):
        return Paragraph(escape(str(value if value is not None else "—")).replace("\n","<br/>"),style)
    def status(v):
        fg,bg=STATUS_COLORS.get(v,STATUS_COLORS["Unavailable"])
        st=ParagraphStyle("Status"+v,parent=metric_label,textColor=colors.HexColor(fg))
        return p(v,st)
    def table(headers,rows,weights,numeric=()):
        widths=[width*w/sum(weights) for w in weights]
        head=[p(h,ParagraphStyle("TH"+str(i),parent=th,alignment=TA_RIGHT if i in numeric else TA_LEFT)) for i,h in enumerate(headers)]
        t=LongTable([head]+rows,colWidths=widths,repeatRows=1,hAlign="LEFT",splitByRow=1)
        t.setStyle(TableStyle([
            ("BACKGROUND",(0,0),(-1,0),colors.HexColor(NAVY)),("VALIGN",(0,0),(-1,-1),"TOP"),
            ("ROWBACKGROUNDS",(0,1),(-1,-1),[colors.white,colors.HexColor(SOFT)]),
            ("LINEBELOW",(0,0),(-1,0),.6,colors.HexColor(NAVY)),
            ("LINEBELOW",(0,1),(-1,-1),.25,colors.HexColor(LINE)),
            ("LEFTPADDING",(0,0),(-1,-1),8),("RIGHTPADDING",(0,0),(-1,-1),8),
            ("TOPPADDING",(0,0),(-1,-1),6),("BOTTOMPADDING",(0,0),(-1,-1),6)]))
        return t
    story=[]
    banner=Table([[[p("SECURE360  |  "+data["area"],subtitle),Spacer(1,6),p(data["title"],title),
                     Spacer(1,6),p("MANAGEMENT USE  ·  NOT INDEPENDENTLY AUDITED",white)]]],colWidths=[width])
    banner.setStyle(TableStyle([("BACKGROUND",(0,0),(-1,-1),colors.HexColor(NAVY)),
        ("LINEBELOW",(0,0),(-1,-1),3,colors.HexColor(TEAL)),
        ("LEFTPADDING",(0,0),(-1,-1),16),("RIGHTPADDING",(0,0),(-1,-1),16),
        ("TOPPADDING",(0,0),(-1,-1),15),("BOTTOMPADDING",(0,0),(-1,-1),15)]))
    story.extend([banner,Spacer(1,9)])
    metadata=Table([[
        [p("REPORTING ORGANIZATION",metric_label),p(data["organization"],metric)],
        [p("REPORTING PERIOD",metric_label),p(data["start"]+" – "+data["end"],metric)],
        [p("GENERATED",metric_label),p(data["generated"],metric)]
    ]],colWidths=[width*.38,width*.35,width*.27])
    metadata.setStyle(TableStyle([("BACKGROUND",(0,0),(-1,-1),colors.HexColor(SOFT)),("VALIGN",(0,0),(-1,-1),"TOP"),
        ("BOX",(0,0),(-1,-1),.5,colors.HexColor(LINE)),("INNERGRID",(0,0),(-1,-1),.5,colors.HexColor(LINE)),
        ("LEFTPADDING",(0,0),(-1,-1),10),("RIGHTPADDING",(0,0),(-1,-1),10),
        ("TOPPADDING",(0,0),(-1,-1),8),("BOTTOMPADDING",(0,0),(-1,-1),8)]))
    story.append(metadata)
    story.append(p("Financial summary" if data["kind"]=="finance" else "Executive summary",section))
    if data["kpis"]:
        entries=[]
        for kpi in data["kpis"]:
            entries.append([p(kpi["caption"],metric_label),Spacer(1,3),p(kpi["display"],card_value),status(kpi["status"])])
        rows=[]
        for i in range(0,len(entries),4):
            cells=entries[i:i+4]
            rows.append(cells+[[]]*(4-len(cells)))
        t=Table(rows,colWidths=[width/4]*4,hAlign="LEFT")
        t.setStyle(TableStyle([("BACKGROUND",(0,0),(-1,-1),colors.HexColor(SOFT)),("BOX",(0,0),(-1,-1),.5,colors.HexColor(LINE)),
            ("INNERGRID",(0,0),(-1,-1),.5,colors.HexColor(LINE)),("VALIGN",(0,0),(-1,-1),"TOP"),
            ("LEFTPADDING",(0,0),(-1,-1),10),("RIGHTPADDING",(0,0),(-1,-1),10),
            ("TOPPADDING",(0,0),(-1,-1),8),("BOTTOMPADDING",(0,0),(-1,-1),8)]))
        story.append(t)
    c=data["coverage"]
    story.append(p("Data coverage",subhead))
    t=Table([[ [p(str(value),card_value),p(caption,metric_label)] for caption,value in (
        (data["section_caption"],c["departments"]),("Available measures",c["available"]),("Restricted measures",c["restricted"]),
        ("Unconnected / unavailable",c["unconnected"])) ]],colWidths=[width/4]*4)
    t.setStyle(TableStyle([("BACKGROUND",(0,0),(-1,-1),colors.HexColor(SOFT)),("BOX",(0,0),(-1,-1),.5,colors.HexColor(LINE)),
        ("INNERGRID",(0,0),(-1,-1),.5,colors.HexColor(LINE)),("VALIGN",(0,0),(-1,-1),"TOP"),
        ("TOPPADDING",(0,0),(-1,-1),8),("BOTTOMPADDING",(0,0),(-1,-1),8),
        ("LEFTPADDING",(0,0),(-1,-1),10),("RIGHTPADDING",(0,0),(-1,-1),10)]))
    story.extend([t,Spacer(1,8),p("Reporting basis",metric),p(data["note"],muted),
        p("Coverage counts indicate data access and connectivity, not business performance or audit assurance.",muted)])
    story.append(p("Management attention",section))
    if data["actions"]:
        rows=[[p(a["department"],metric),[p(a["action"]),p(a["metric"],muted)],p(a["display"],metric_value)] for a in data["actions"]]
        story.append(table(["Department / report section","Recommended action / measure","Indicator value"],rows,[24,55,21],(2,)))
    else:story.append(p("No action triggers identified in available measures. Restricted and unconnected areas have not been assessed.",muted))
    if len(data["sections"])>1:
        story.append(PageBreak())
        story.append(p("Report contents and data coverage",section))
        rows=[[p(d["name"],metric),p(d["available"],metric_value),p(d["restricted"],metric_value),
               p(d["unconnected"],metric_value)] for d in data["sections"]]
        story.append(table(["Department / report section","Available","Restricted","Unconnected / unavailable"],rows,[55,15,15,15],(1,2,3)))
    for d in data["sections"]:
        story.append(p(d["name"],section))
        if not d["blocks"]:story.append(p("No measures configured.",muted))
        for block in d["blocks"]:
            if block["heading"]:story.append(p(block["heading"],subhead))
            rows=[]
            for r in block["rows"]:
                basis=r.get("basis_display",r["basis"])
                rows.append([[p(r["label"],metric),p(r["source"],muted)],p(r["display"],metric_value),
                             status(r["status"]),[p(basis)]+([p(r["detail"],muted)] if r["detail"] else [])])
            if rows:story.append(table(["Measure / data source","Reported value","Availability","Reporting basis / limitations"],
                                        rows,[31,18,16,35],(1,)))
    detail=data.get("detail")
    if detail:
        story.append(p("Source record schedule",section))
        if detail["status"]!="Available":story.append(p("Restricted: existing read permissions are required.",muted))
        else:
            story.append(p("First 500 records only; report totals use the full scoped source." if detail["truncated"] else
                           "All matching source records in the displayed schedule.",muted))
            if detail["display_rows"]:
                rows=[[p(cell["display"],metric_value if cell["numeric"] else normal) for cell in row] for row in detail["display_rows"]]
                numeric=tuple(i for i,header in enumerate(detail["headers"]) if "UGX" in header or header in ("Total","Signed amount","Amount"))
                story.append(table(detail["headers"],rows,[1]*len(detail["headers"]),numeric))
            else:story.append(p("No matching source records.",muted))

    class NumberedCanvas(Canvas):
        """Draw consistent running header/footer and true final page count."""
        def __init__(self,*args,**kwargs):
            super().__init__(*args,**kwargs);self._states=[]
        def showPage(self):
            self._states.append(dict(self.__dict__));self._startPage()
        def save(self):
            states=self._states
            for state in states:
                self.__dict__.update(state)
                self._draw_footer(len(states))
                super().showPage()
            super().save()
        def _draw_footer(self,total):
            self.saveState()
            w,h=pagesize
            self.setStrokeColor(colors.HexColor(LINE));self.line(margin,h-34,w-margin,h-34)
            self.setFont("Helvetica-Bold",8.5);self.setFillColor(colors.HexColor(NAVY))
            self.drawString(margin,h-26,"SECURE360  |  "+data["area"])
            self.setFont("Helvetica",8);self.setFillColor(colors.HexColor(MUTED))
            self.drawRightString(w-margin,h-26,data["start"]+" – "+data["end"])
            self.line(margin,27,w-margin,27)
            self.drawString(margin,15,"Management report · Not independently audited")
            self.drawRightString(w-margin,15,f"Page {self._pageNumber} of {total}")
            self.restoreState()
    doc.build(story,canvasmaker=NumberedCanvas)
    return out.getvalue()

def xlsx_bytes(report):
    import xlsxwriter
    data=prepare_report(report)
    out=BytesIO()
    workbook=xlsxwriter.Workbook(out,{"in_memory":True,"strings_to_formulas":False,"strings_to_urls":False})
    workbook.set_properties({"title":data["title"],"subject":"SECURE360 "+data["area"],"author":"SECURE360",
        "comments":"Management use only; not independently audited."})
    central={"font_name":"Calibri","font_size":11,"font_color":INK,"valign":"top"}
    def fmt(**k):return workbook.add_format(dict(central,**k))
    head=fmt(bold=True,bg_color=NAVY,font_color="#FFFFFF",text_wrap=True,valign="vcenter")
    banner=fmt(bold=True,bg_color=NAVY,font_color="#FFFFFF",font_size=20,valign="vcenter",text_wrap=True)
    sub=fmt(bold=True,bg_color="#DCE8F5",font_color=NAVY,text_wrap=True,valign="vcenter")
    label=fmt(bold=True,font_color=MUTED,text_wrap=True)
    note=fmt(bg_color=SOFT,font_color=MUTED,text_wrap=True)
    stat=fmt(font_size=20,bold=True,font_color=NAVY,bg_color=SOFT,align="center",valign="vcenter")
    statlabel=fmt(font_size=10,bold=True,font_color=MUTED,bg_color=SOFT,align="center",text_wrap=True,valign="vcenter")
    styles={}
    for band in (0,1):
        bg="#FFFFFF" if band==0 else SOFT
        styles[band]={
            "text":fmt(bg_color=bg,text_wrap=True,bottom=1,bottom_color=LINE),
            "integer":fmt(bg_color=bg,align="right",num_format="#,##0;(#,##0);0",bottom=1,bottom_color=LINE),
            "number":fmt(bg_color=bg,align="right",num_format="#,##0.00;(#,##0.00);0.00",bottom=1,bottom_color=LINE),
            "date":fmt(bg_color=bg,num_format="dd mmm yyyy",bottom=1,bottom_color=LINE),
            "id":fmt(bg_color=bg,align="right",num_format="0",bottom=1,bottom_color=LINE),
        }
    status_formats={s:fmt(bold=True,font_color=fg,bg_color=bg,text_wrap=True,bottom=1,bottom_color=LINE) for s,(fg,bg) in STATUS_COLORS.items()}
    def standard(ws,headers=None):
        ws.hide_gridlines(2);ws.set_landscape();ws.set_paper(9);ws.fit_to_pages(1,0);ws.center_horizontally()
        ws.set_margins(.25,.25,.4,.4);ws.set_header("&LSECURE360&R"+data["area"])
        ws.set_footer("&LManagement use - Not independently audited&RPage &P of &N")
        if headers is not None:ws.repeat_rows(headers)
    def write_cell(ws,row,col,val,band=0,unit="",is_id=False):
        f=styles[band]
        if val is None:ws.write_blank(row,col,None,f["text"])
        elif isinstance(val,(date,datetime)):
            ws.write_datetime(row,col,datetime.combine(val,time()) if not isinstance(val,datetime) else val.replace(tzinfo=None),f["date"])
        elif isinstance(val,bool):ws.write_boolean(row,col,val,f["text"])
        elif isinstance(val,(int,Decimal,float)):
            exact=str(val) if isinstance(val,int) else format(val,"f") if isinstance(val,Decimal) else str(val)
            precision=len(Decimal(exact).as_tuple().digits)
            if precision>15:
                # Excel cannot exactly hold larger precision. Keep exact text.
                ws.write_string(row,col,exact,f["text"])
            else:
                ws.write_number(row,col,float(val),f["id"] if is_id else f["number"] if unit=="UGX" or isinstance(val,(Decimal,float)) else f["integer"])
        else:ws.write_string(row,col,str(val),f["text"])
    def height(values,widths):
        lines=1
        for val,w in zip(values,widths):
            text="" if val is None else str(val)
            lines=max(lines,sum(max(1,len(wrap(part,width=max(8,int(w*.9)),break_long_words=True))) for part in text.split("\n")))
        return min(409,max(24,lines*14+9))
    def set_columns(ws,widths):
        for i,w in enumerate(widths):ws.set_column(i,i,w)
    # 1. Executive/finance front sheet; other sheet names and ordering retained.
    summary=workbook.add_worksheet("Overview");standard(summary)
    set_columns(summary,(20,20,20,20,20,20,20,20))
    summary.merge_range("A1:H2",data["title"],banner);summary.set_row(0,25);summary.set_row(1,25)
    summary.merge_range("A3:H3","SECURE360 | "+data["area"]+" | NOT INDEPENDENTLY AUDITED",head);summary.set_row(2,26)
    summary.merge_range("A5:B5","Reporting organization",label);summary.merge_range("C5:H5",data["organization"],styles[0]["text"]);summary.set_row(4,height([data["organization"]],[120]))
    summary.merge_range("A6:B6","Period start",label);summary.write_datetime("C6",datetime.combine(date.fromisoformat(report["start"]),time()),styles[0]["date"])
    summary.write("D6","Period end",label);summary.write_datetime("E6",datetime.combine(date.fromisoformat(report["end"]),time()),styles[0]["date"])
    summary.merge_range("A7:B7","Generated",label);summary.merge_range("C7:H7",data["generated"],styles[0]["text"])
    c=data["coverage"]
    for i,(caption,val) in enumerate(((data["section_caption"],c["departments"]),("Available measures",c["available"]),
        ("Restricted measures",c["restricted"]),("Unconnected / unavailable",c["unconnected"]))):
        summary.merge_range(8,2*i,8,2*i+1,val,stat)
        summary.merge_range(9,2*i,9,2*i+1,caption,statlabel)
    summary.set_row(8,35);summary.set_row(9,32)
    n=11
    summary.merge_range(n,0,n,7,"Financial summary" if data["kind"]=="finance" else "Executive summary",sub);summary.set_row(n,25);n+=1
    if data["kpis"]:
        summary.merge_range(n,0,n,3,"Key measure",head);summary.merge_range(n,4,n,5,"Reported value / unit",head);summary.merge_range(n,6,n,7,"Availability",head);n+=1
        for i,k in enumerate(data["kpis"]):
            b=i%2
            summary.merge_range(n,0,n,3,k["caption"],styles[b]["text"])
            # Unmerge the amount/unit pair so quantities remain true numbers.
            write_cell(summary,n,4,k["value"],b,k["unit"])
            write_cell(summary,n,5,k["unit"],b)
            summary.merge_range(n,6,n,7,k["status"],status_formats.get(k["status"],styles[b]["text"]))
            if k["value"] is None:summary.write_blank(n,4,None,styles[b]["text"])
            summary.set_row(n,height([k["caption"],k["status"]],[80,40]));n+=1
    else:
        summary.merge_range(n,0,n,7,"See report coverage and individual measures.",note);n+=1
    n+=1;summary.merge_range(n,0,n,7,"Reporting basis",sub);n+=1
    summary.merge_range(n,0,n,7,data["note"],note);summary.set_row(n,height([data["note"]],[150]));n+=1
    summary.merge_range(n,0,n,7,"Coverage indicates data access and connectivity, not business performance or audit assurance. Numeric values beyond Excel's exact 15-digit precision are preserved as text.",note)
    summary.set_row(n,height(["Coverage indicates data access and connectivity, not business performance or audit assurance. Numeric values beyond Excel's exact 15-digit precision are preserved as text."],[150]));summary.print_area(0,0,n,7)
    # 2. All measures, preserving original payload labels, basis and source.
    ws=workbook.add_worksheet("Financial measures" if data["kind"]=="finance" else "Department measures");standard(ws,0)
    widths=[14,29,49,22,13,19,62,31,65]
    headers=["Section code","Department / report section","Measure","Value","Unit","Availability","Measurement basis","Data source","Coverage limitation"]
    set_columns(ws,widths);ws.write_row(0,0,headers,head);ws.set_row(0,32);ws.freeze_panes(1,3)
    n=1
    for d in data["sections"]:
        for r in d["metrics"]:
            vals=[d["code"],d["name"],r["label"],r["value"],r["unit"],r["status"],r["basis"],r["source"],r["detail"]]
            b=n%2
            for j,v in enumerate(vals):
                if j==5:ws.write_string(n,j,str(v),status_formats.get(v,styles[b]["text"]))
                else:write_cell(ws,n,j,v,b,r["unit"] if j==3 else "")
            ws.set_row(n,height(vals,widths));n+=1
    ws.autofilter(0,0,n-1,len(headers)-1);ws.print_area(0,0,n-1,len(headers)-1)
    # 3. Management follow-up.
    actions=workbook.add_worksheet("Management attention");standard(actions,0)
    widths=[33,51,23,13,72];set_columns(actions,widths);actions.freeze_panes(1,2)
    actions.write_row(0,0,["Department / report section","Measure","Value","Unit","Recommended action"],head);actions.set_row(0,30)
    for i,a in enumerate(data["actions"],1):
        vals=[a[k] for k in ("department","metric","value","unit","action")]
        for j,v in enumerate(vals):write_cell(actions,i,j,v,i%2,a["unit"] if j==2 else "")
        actions.set_row(i,height(vals,widths))
    if not data["actions"]:actions.merge_range("A2:E2","No action triggers identified in available measures. Restricted and unconnected areas have not been assessed.",note);actions.set_row(1,30)
    else:actions.autofilter(0,0,len(data["actions"]),4)
    # Detail schedule remains in the same position when present.
    detail=data.get("detail")
    if detail:
        schedule=workbook.add_worksheet("Source schedule");standard(schedule,2)
        headers=detail["headers"];widths=[max(15,min(29,len(h)+7)) for h in headers]
        set_columns(schedule,widths);schedule.freeze_panes(3,0)
        message="Restricted: existing read permissions are required." if detail["status"]!="Available" else (
            "First 500 records; aggregate measures use the full scoped source." if detail["truncated"] else "All matching scoped records in the displayed schedule.")
        schedule.merge_range(0,0,0,len(headers)-1,message,note);schedule.set_row(0,height([message],[sum(widths)]))
        schedule.write_row(2,0,headers,head);schedule.set_row(2,30)
        for i,row in enumerate(detail["rows"],3):
            for j,val in enumerate(row):
                h=headers[j];write_cell(schedule,i,j,val,i%2,"UGX" if "UGX" in h else "",h.upper().endswith(" ID") or h.upper()=="ID")
            schedule.set_row(i,height(row,widths))
        schedule.autofilter(2,0,max(2,len(detail["rows"])+2),len(headers)-1)
    coverage=workbook.add_worksheet("Coverage summary");standard(coverage,0)
    set_columns(coverage,[47,21,21,29]);coverage.freeze_panes(1,1)
    coverage.write_row(0,0,["Department / report section","Available","Restricted","Unconnected / unavailable"],head);coverage.set_row(0,32)
    for i,d in enumerate(data["sections"],1):
        vals=[d["name"],d["available"],d["restricted"],d["unconnected"]]
        for j,v in enumerate(vals):write_cell(coverage,i,j,v,i%2)
        coverage.set_row(i,height(vals,[47,21,21,29]))
    coverage.autofilter(0,0,len(data["sections"]),3)
    workbook.close()
    return out.getvalue()
