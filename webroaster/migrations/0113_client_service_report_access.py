from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("webroaster", "0112_employee_is_reliever"),
    ]

    operations = [
        migrations.AddField(
            model_name="clientuseraccess",
            name="can_view_service_reports",
            field=models.BooleanField(
                default=False,
                help_text="Allow the linked user to view monthly reports for this client's sites.",
            ),
        ),
    ]
