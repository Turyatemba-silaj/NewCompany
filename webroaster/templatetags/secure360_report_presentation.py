from django import template
from webroaster.report_presentation import prepare_report
register=template.Library()

@register.simple_tag
def standard_report_presentation(report):
    return prepare_report(report)
