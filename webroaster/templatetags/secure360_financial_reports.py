from django import template
from webroaster.integrated_financial_reports import financial_organizations
register=template.Library()

@register.simple_tag(takes_context=True)
def secure360_financial_reports_visible(context):
    request=context.get("request")
    return bool(request and financial_organizations(request.user))
