
from django.conf import settings
from django.db import migrations


MODEL_NAMES = (
    "configurationcategory",
    "configurationdefinition",
    "organizationconfiguration",
    "branchconfiguration",
    "configurationchangelog",
)


def remove_legacy_permissions(apps, schema_editor):

    alias = schema_editor.connection.alias

    Permission = apps.get_model("auth", "Permission")
    Group = apps.get_model("auth", "Group")

    User = apps.get_model(
        *settings.AUTH_USER_MODEL.split(".")
    )

    EnterpriseRole = apps.get_model(
        "enterprise", "EnterpriseRole"
    )

    for name in MODEL_NAMES:

        actions = (
            ("view",)
            if name == "configurationchangelog"
            else ("add", "change", "delete", "view")
        )

        codenames = [
            f"{action}_{name}"
            for action in actions
        ]

        candidates = list(
            Permission.objects.using(alias)
            .select_for_update()
            .filter(
                content_type__app_label="enterprise",
                content_type__model=name,
                codename__in=codenames,
            )
            .order_by("pk")
        )

        for permission in candidates:

            assigned = (
                Group.objects.using(alias).filter(
                    permissions=permission
                ).exists()
                or User.objects.using(alias).filter(
                    user_permissions=permission
                ).exists()
                or EnterpriseRole.objects.using(alias).filter(
                    permissions=permission
                ).exists()
            )

            if assigned:
                raise RuntimeError(
                    "Assigned configuration permission "
                    "requires manual security review: "
                    + permission.codename
                )

        Permission.objects.using(alias).filter(
            pk__in=[p.pk for p in candidates]
        ).delete()


class Migration(migrations.Migration):

    atomic = True

    dependencies = [
        (
            "enterprise",
            "0013_protect_configuration_permissions",
        ),
    ]

    operations = [
        migrations.RunPython(
            remove_legacy_permissions,
        ),
    ]
