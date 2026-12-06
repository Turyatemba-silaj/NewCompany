from django import template

from banking.views import RECONCILE, ROLES, allowed

register = template.Library()


@register.simple_tag
def banking_menu_access(user):
    return {
        "dashboard": allowed(user, *ROLES),
        "upload": allowed(user, *RECONCILE, "Cashier"),
        "workflow": allowed(user, *RECONCILE, "Finance Manager", "Cashier"),
        "payments": allowed(user, *RECONCILE),
    }
