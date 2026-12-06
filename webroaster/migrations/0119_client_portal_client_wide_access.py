import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("webroaster", "0118_alter_invoice_status"),
    ]

    operations = [
        migrations.AddField(
            model_name="clientuseraccess",
            name="can_view_all_contracts",
            field=models.BooleanField(
                default=False,
                help_text="Allow access to all contracts belonging to this client.",
            ),
        ),
        migrations.AlterField(
            model_name="clientuseraccess",
            name="contract",
            field=models.ForeignKey(
                blank=True,
                help_text="Select a contract to limit this access. Blank alone does not grant client-wide access.",
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="client_user_access",
                to="webroaster.contract",
            ),
        ),
        migrations.AlterField(
            model_name="clientuseraccess",
            name="can_view_service_reports",
            field=models.BooleanField(
                default=False,
                help_text="Allow monthly reports for the selected contract's sites, or all client sites when client-wide access is enabled.",
            ),
        ),
    ]
