"""Presentation-only eligibility for the scoped payment batch workspace."""
from django import template
from banking.payment_batch_views import navigation_visible

register = template.Library()

@register.simple_tag
def payment_batch_visible(user, organization_id=None):
    return navigation_visible(user, organization_id)
