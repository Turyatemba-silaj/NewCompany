from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ("enterprise", "0026_unify_configuration_audit_reason"),
        ("webroaster", "0127_supervisor_pay_basis"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="AttendanceRecorderDelegation",
            fields=[
                ("id", models.BigAutoField(primary_key=True, serialize=False)),
                ("approved_at", models.DateTimeField()),
                ("approval_reason", models.TextField()),
                ("valid_from", models.DateTimeField()),
                ("valid_until", models.DateTimeField()),
                ("work_date_from", models.DateField()),
                ("work_date_until", models.DateField()),
                ("is_active", models.BooleanField(default=True)),
                ("revoked_at", models.DateTimeField(blank=True, null=True)),
                ("revocation_reason", models.TextField(blank=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("identity", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,
                          related_name="attendance_recording_delegations", to="enterprise.employeeidentity")),
                ("organization", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,
                          related_name="+", to="enterprise.organization")),
                ("site", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,
                          related_name="+", to="webroaster.site")),
                ("approved_by", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,
                          related_name="+", to=settings.AUTH_USER_MODEL)),
                ("revoked_by", models.ForeignKey(blank=True, null=True,
                          on_delete=django.db.models.deletion.PROTECT, related_name="+",
                          to=settings.AUTH_USER_MODEL)),
            ],
            options={
                "default_permissions": (),
                "constraints": [
                    models.CheckConstraint(condition=models.Q(valid_until__gt=models.F("valid_from")),
                                           name="ent_attdel_valid_window"),
                    models.CheckConstraint(condition=models.Q(work_date_until__gte=models.F("work_date_from")),
                                           name="ent_attdel_work_window"),
                    models.CheckConstraint(
                        condition=(models.Q(is_active=True, revoked_by__isnull=True, revoked_at__isnull=True)
                                   | models.Q(is_active=False, revoked_by__isnull=False, revoked_at__isnull=False)),
                        name="ent_attdel_revocation_state"),
                    models.UniqueConstraint(fields=("identity", "organization", "site"),
                                            condition=models.Q(is_active=True), name="ent_attdel_one_active"),
                ],
            },
        ),
    ]
