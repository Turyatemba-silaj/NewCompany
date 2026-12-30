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


# Department catalogue: display only records admitted by the existing scoped
# enterprise query. Existing module links remain controlled by the prior builder.
@register.simple_tag(takes_context=True, name="secure360_visible_departments")
def secure360_visible_departments(context):
    from django.core.exceptions import PermissionDenied
    from enterprise.scoped_queries import scoped_departments
    request = context.get("request")
    user = getattr(request, "user", None)
    if not getattr(user, "is_authenticated", False) or not getattr(user, "is_active", False):
        return []
    existing = secure360_ordered_sidebar(context)
    try:
        records = list(scoped_departments(user).values("organization_id", "code", "name").order_by("organization_id", "code", "name"))
    except PermissionDenied:
        return existing
    # No grant or membership is inferred from a legacy navigation label.
    # The only additional content is an authorized department name, never a link.
    return merge_visible_departments(existing, records)


def merge_visible_departments(existing, records):
    by_code = {}
    by_name = {}
    for record in records:
        code = _normalized(record["code"])
        name = _normalized(record["name"])
        by_code.setdefault(code, []).append(record)
        by_name.setdefault(name, []).append(record)
    used = set()
    output = []
    def key(record):
        return (record["organization_id"], _normalized(record["code"]))
    for group in existing:
        if not isinstance(group, dict):
            output.append(group)
            continue
        # Preserve every existing group and its links. A display label may be
        # updated only from one unambiguous authorized department record.
        copy = dict(group)
        code = _normalized(group.get("code"))
        candidates = by_code.get(code, []) if code else by_name.get(_normalized(group.get("name")), [])
        if not code and not candidates:
            rank = _NAME_RANK.get(_normalized(group.get("name")))
            if rank is not None:
                candidates = by_code.get(DEPARTMENT_ORDER[rank][0].casefold(), [])
        if len(candidates) == 1:
            record = candidates[0]
            used.add(key(record))
            copy["sidebar_label"] = record["name"]
            copy["sidebar_order_code"] = record["code"]
        output.append(copy)
    for record in records:
        if key(record) in used:
            continue
        used.add(key(record))
        output.append({"code": record["code"], "name": record["name"],
                       "sidebar_label": record["name"], "items": [],
                       "active": False, "catalog_only": True})
    def order(group):
        if isinstance(group, dict) and group.get("sidebar_order_code"):
            return _CODE_RANK.get(_normalized(group["sidebar_order_code"]), len(DEPARTMENT_ORDER))
        return _rank(group)
    return sorted(output, key=order)
