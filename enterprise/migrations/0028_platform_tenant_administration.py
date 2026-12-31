from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion

class Migration(migrations.Migration):
    dependencies=[("enterprise","0027_attendance_recorder_delegation"),migrations.swappable_dependency(settings.AUTH_USER_MODEL)]
    operations=[
        migrations.CreateModel(name="PlatformAuthority",fields=[
            ("id",models.BigAutoField(primary_key=True,serialize=False)),
            ("active",models.BooleanField(default=True)),("reason",models.TextField()),
            ("created_at",models.DateTimeField(auto_now_add=True)),
            ("user",models.OneToOneField(on_delete=django.db.models.deletion.PROTECT,related_name="+",to=settings.AUTH_USER_MODEL)),
            ("approved_by",models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,related_name="+",to=settings.AUTH_USER_MODEL)),
        ],options={"default_permissions":()}),
        migrations.CreateModel(name="TenantAdministrator",fields=[
            ("id",models.BigAutoField(primary_key=True,serialize=False)),("active",models.BooleanField(default=True)),
            ("created_at",models.DateTimeField(auto_now_add=True)),
            ("user",models.OneToOneField(on_delete=django.db.models.deletion.PROTECT,related_name="+",to=settings.AUTH_USER_MODEL)),
            ("organization",models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,related_name="+",to="enterprise.organization")),
            ("grant",models.OneToOneField(on_delete=django.db.models.deletion.PROTECT,related_name="+",to="enterprise.userscopegrant")),
            ("appointed_by",models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,related_name="+",to=settings.AUTH_USER_MODEL)),
        ],options={"default_permissions":()}),
        migrations.CreateModel(name="TenantSubscription",fields=[
            ("id",models.BigAutoField(primary_key=True,serialize=False)),
            ("state",models.CharField(choices=[("pending","Pending"),("demo","Demo"),("trial","Trial"),("active","Active"),("suspended","Suspended")],default="pending",max_length=16)),
            ("plan",models.CharField(blank=True,max_length=100)),("reference",models.CharField(blank=True,max_length=200)),
            ("updated_at",models.DateTimeField(auto_now=True)),
            ("organization",models.OneToOneField(on_delete=django.db.models.deletion.PROTECT,related_name="+",to="enterprise.organization")),
            ("updated_by",models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,related_name="+",to=settings.AUTH_USER_MODEL)),
        ],options={"default_permissions":(),"constraints":[models.CheckConstraint(condition=models.Q(state__in=["pending","demo","trial","active","suspended"]),name="mt1_subscription_state")]}),
    ]
