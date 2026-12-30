from django import template
from enterprise.administration.services import workspace_url
register=template.Library()

@register.simple_tag(takes_context=True)
def secure360_administration_url(context):
    request=context.get('request')
    return workspace_url(getattr(request,'user',None))
