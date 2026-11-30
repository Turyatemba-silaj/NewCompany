from django import template
from banking.views import allowed, ROLES
register=template.Library()
@register.simple_tag
def banking_visible(user):
    return user.is_superuser or allowed(user,*ROLES)


@register.simple_tag
def banking_payroll_visible(user):
    from banking.payroll_workflow import WORKFLOW_ROLES

    return allowed(user, *WORKFLOW_ROLES)
