from django import template
from webroaster.executive_management_report import executive_organizations

register = template.Library()

@register.simple_tag(takes_context=True)
def secure360_executive_report_visible(context):
    request = context.get("request")
    return bool(request and executive_organizations(request.user))
