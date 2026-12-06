from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("webroaster", "0113_client_service_report_access"),
    ]

    operations = [
        migrations.AddField(
            model_name="site",
            name="required_supervisor_visits_per_month",
            field=models.PositiveIntegerField(
                default=0,
                help_text="Agreed supervisor visit target per calendar month; zero uses scheduled visit records only.",
            ),
        ),
    ]
