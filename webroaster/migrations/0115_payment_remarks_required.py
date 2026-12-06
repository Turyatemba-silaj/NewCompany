from django.db import migrations, models


def replace_null_remarks(apps, schema_editor):
    Payment = apps.get_model("webroaster", "Payment")
    Payment.objects.using(schema_editor.connection.alias).filter(remarks__isnull=True).update(remarks="")


class Migration(migrations.Migration):

    dependencies = [
        ("webroaster", "0114_site_supervisor_visit_target"),
    ]

    operations = [
        migrations.RunPython(replace_null_remarks, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="payment",
            name="remarks",
            field=models.TextField(blank=True, default=""),
        ),
    ]
