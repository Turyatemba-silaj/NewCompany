
from django.contrib.auth import get_user_model

from enterprise.models import Organization, Department


DEPARTMENT_ORDER = (
    "MGT", "HR", "OPS", "FIN", "ICT",
    "LEG", "QHSE", "PROC", "FLT",
    "MKT", "AUD", "ADM", "CS",
)

LEGACY_DEPARTMENTS = {
    "Operations": "OPS",
    "Human Resources": "HR",
    "Finance": "FIN",
}

MODULE_DEPARTMENTS = {
    "clients": "MKT",
    "contracts": "MKT",
    "site-risk-assessments": "QHSE",
    "procurement": "PROC",
    "assets": "PROC",
    "asset-assignments": "PROC",
}


def organize_navigation(user, legacy_navigation):

    if not getattr(user, "is_authenticated", False):
        return legacy_navigation

    if not getattr(user, "is_active", False):
        return legacy_navigation

    if not getattr(user, "is_superuser", False):
        return legacy_navigation

    if not get_user_model().objects.filter(
        pk=user.pk,
        is_active=True,
        is_superuser=True,
    ).exists():
        return legacy_navigation

    organizations = list(
        Organization.objects.all()[:2]
    )

    if len(organizations) != 1:
        return legacy_navigation

    organization = organizations[0]

    if not organization.is_active:
        return legacy_navigation

    records = list(
        Department.objects.filter(
            organization=organization,
            is_active=True,
        )
    )

    order = {
        code: index
        for index, code in enumerate(DEPARTMENT_ORDER)
    }

    records.sort(
        key=lambda record: (
            order.get(record.code, len(order)),
            record.name.casefold(),
            record.pk,
        )
    )

    result = {
        record.code: {
            "name": record.name,
            "code": record.code,
            "items": [],
            "active": False,
        }
        for record in records
    }

    unmapped = []

    for department in legacy_navigation:

        default_code = LEGACY_DEPARTMENTS.get(
            department["name"]
        )

        for item in department["items"]:

            code = MODULE_DEPARTMENTS.get(
                item["name"],
                default_code,
            )

            if code not in result:
                unmapped.append(dict(item))
                continue

            result[code]["items"].append(dict(item))

            if item.get("active"):
                result[code]["active"] = True

    navigation = list(result.values())

    if unmapped:
        navigation.append({
            "name": "Other Existing Modules",
            "code": "LEGACY",
            "items": unmapped,
            "active": any(
                item.get("active")
                for item in unmapped
            ),
        })

    return navigation
