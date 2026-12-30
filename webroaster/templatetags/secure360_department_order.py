"""Presentation-only ordering of already-authorized sidebar departments."""
from django import template

register = template.Library()

DEPARTMENT_ORDER = (
    ("ADM", "Administration"),
    ("CS", "Client Services"),
    ("MGT", "Executive Management"),
    ("FIN", "Finance and Accounting"),
    ("FLT", "Fleet and Transport"),
    ("HR", "Human Resources"),
    ("ICT", "Information and Communication Technology"),
    ("AUD", "Internal Audit"),
    ("LEG", "Legal and Compliance"),
    ("MKT", "Marketing and Business Development"),
)


def _normalized(value):
    return " ".join(str(value or "").strip().casefold().replace("&", " and ").split())


_CODE_RANK = {code.casefold(): index for index, (code, _) in enumerate(DEPARTMENT_ORDER)}
_NAME_RANK = {_normalized(name): index for index, (_, name) in enumerate(DEPARTMENT_ORDER)}
# Legacy display names already used by the application; no group is renamed.
_NAME_RANK.update({"finance": _CODE_RANK["fin"], "hr": _CODE_RANK["hr"],
                   "ict": _CODE_RANK["ict"]})


def _rank(group):
    # Existing navigation groups are dictionaries. Do not manufacture a group,
    # fetch its related objects, or change any permission-filtered link.
    if not isinstance(group, dict):
        return len(DEPARTMENT_ORDER)
    code = _normalized(group.get("code"))
    if code:
        return _CODE_RANK.get(code, len(DEPARTMENT_ORDER))
    return _NAME_RANK.get(_normalized(group.get("name")), len(DEPARTMENT_ORDER))


@register.filter(name="secure360_department_order")
def secure360_department_order(groups):
    if groups is None or isinstance(groups, str):
        return []
    # Python's stable sort retains the original order of unknown groups.
    return sorted(groups, key=_rank)


@register.simple_tag(takes_context=True)
def secure360_ordered_sidebar(context):
    """Reuse the existing navigation builder only if a page omits navigation."""
    if "sidebar_departments" in context:
        return secure360_department_order(context.get("sidebar_departments"))
    request = context.get("request")
    user = getattr(request, "user", None)
    if not getattr(user, "is_authenticated", False) or not getattr(user, "is_active", False):
        return []
    from django.core.exceptions import PermissionDenied
    from webroaster.views import build_navigation
    try:
        groups = build_navigation(user, context.get("active_model"))
    except PermissionDenied:
        return []
    return secure360_department_order(groups)
