"""Professional exports of the exact, already authorized portfolio payload."""
from copy import deepcopy
from decimal import Decimal
from io import BytesIO

def presentation_report(report):
    # Existing presentation adapter otherwise formats every Decimal at 2 places.
    # Preserve actual recorded precision, including 0/3/4 minor-unit currencies.
    out=deepcopy(report)
    for section in out["sections"]:
        for r in section["metrics"]:
            if isinstance(r["value"],Decimal):
                r["value"]=format(r["value"],",f")
    for r in out["actions"]:
        if isinstance(r["value"],Decimal):r["value"]=format(r["value"],",f")
    return out

def pdf_bytes(report):
    from webroaster.executive_report_exports import pdf_bytes as build
    return build(presentation_report(report))

def xlsx_bytes(report):
    import xlsxwriter
    out=BytesIO()
    with xlsxwriter.Workbook(out,{"in_memory":True,"strings_to_formulas":False,"strings_to_urls":False}) as wb:
        wb.set_properties({"title":report["title"],"author":"SECURE360","comments":"Management report only; not a legal consolidation or audit."})
        h=wb.add_format({"bold":True,"bg_color":"#153C70","font_color":"#FFFFFF","text_wrap":True,"valign":"vcenter"})
        title=wb.add_format({"bold":True,"font_size":18,"bg_color":"#112E56","font_color":"#FFFFFF","valign":"vcenter"})
        text=wb.add_format({"text_wrap":True,"valign":"top","font_color":"#19283A"})
        note=wb.add_format({"text_wrap":True,"valign":"top","bg_color":"#E7F5F3","font_color":"#164E63"})
        num={}
        def write(ws,i,j,v):
            if v is None:ws.write_blank(i,j,None,text)
            elif isinstance(v,(int,Decimal)) and not isinstance(v,bool):
                d=Decimal(v);places=max(0,-d.as_tuple().exponent)
                if len(d.as_tuple().digits)>15 or places>12:
                    ws.write_string(i,j,format(d,"f"),text)
                else:
                    if places not in num:num[places]=wb.add_format({"num_format":"#,##0"+("."+"0"*places if places else ""),"valign":"top"})
                    ws.write_number(i,j,float(d),num[places])
            else:ws.write_string(i,j,str(v),text)
        overview=wb.add_worksheet("Overview")
        overview.set_column("A:A",28);overview.set_column("B:F",22)
        overview.merge_range("A1:F1","SECURE360 | "+report["title"],title);overview.set_row(0,36)
        for i,(k,v) in enumerate((("Scope",report["organization"]),("From",report["start"]),("To",report["end"]),("Generated",report["generated"]),("Report sections",report["coverage"]["departments"]),("Available",report["coverage"]["available"]),("Restricted",report["coverage"]["restricted"]),("Unavailable / unconnected",report["coverage"]["unconnected"])),1):
            overview.write(i,0,k,h);overview.merge_range(i,1,i,5,str(v),text)
        overview.merge_range("A11:F15",report["note"],note)
        ws=wb.add_worksheet("Group and entity measures")
        headers=("Section","Measure","Amount / value","Unit","Status","Source","Measurement basis","Coverage / FX provenance")
        ws.write_row(0,0,headers,h)
        for j,w in enumerate((44,52,23,14,18,32,72,85)):ws.set_column(j,j,w)
        ws.freeze_panes(1,2);ws.set_row(0,30)
        i=1
        for s in report["sections"]:
            for r in s["metrics"]:
                for j,v in enumerate((s["name"],r["label"],r["value"],r["unit"],r["status"],r["source"],r["basis"],r["detail"])):write(ws,i,j,v)
                ws.set_row(i,54);i+=1
        ws.autofilter(0,0,i-1,7)
        attention=wb.add_worksheet("Management attention")
        attention.write_row(0,0,["Organization / department","Measure","Amount","Unit","Recommended action"],h)
        for j,w in enumerate((44,55,22,14,90)):attention.set_column(j,j,w)
        for i,r in enumerate(report["actions"],1):
            for j,k in enumerate(("department","metric","value","unit","action")):write(attention,i,j,r[k])
            attention.set_row(i,42)
        attention.freeze_panes(1,1)
    return out.getvalue()
