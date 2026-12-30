
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        (
            "webroaster",
            "0120_tenant_ownership_batch01",
        ),
        (
            "enterprise",
            "0026_unify_configuration_audit_reason",
        ),
    ]

    operations = [
        migrations.AddField(
            model_name="payrollperiod",
            name="organization",
            field=models.ForeignKey(
                to="enterprise.organization",
                on_delete=django.db.models.deletion.PROTECT,
                null=True,
                blank=True,
                related_name="+",
                db_index=True,
            ),
        ),
        migrations.AddField(
            model_name="payrollrun",
            name="organization",
            field=models.ForeignKey(
                to="enterprise.organization",
                on_delete=django.db.models.deletion.PROTECT,
                null=True,
                blank=True,
                related_name="+",
                db_index=True,
            ),
        ),
    ]
