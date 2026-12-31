from django.conf import settings
from django.db import migrations,models
import django.db.models.deletion as deletion

def seed(apps,schema_editor):
    Currency=apps.get_model("enterprise","LocalizationCurrency")
    Country=apps.get_model("enterprise","LocalizationCountry")
    alias=schema_editor.connection.alias
    for code,name,units in [
        ("UGX","Ugandan shilling",0),("KES","Kenyan shilling",2),("TZS","Tanzanian shilling",2),
        ("USD","US dollar",2),("EUR","Euro",2),("GBP","Pound sterling",2),
    ]:
        Currency.objects.using(alias).create(code=code,name=name,minor_units=units,reference="Initial reference catalogue; confirm operational suitability before use.")
    for code,name,currency,zone,lang in [
        ("UG","Uganda","UGX","Africa/Kampala","en-UG"),
        ("KE","Kenya","KES","Africa/Nairobi","en-KE"),
        ("TZ","Tanzania","TZS","Africa/Dar_es_Salaam","sw-TZ"),
    ]:
        Country.objects.using(alias).create(code=code,name=name,default_currency_id=currency,time_zone=zone,language=lang,reference="Initial jurisdiction reference; no tax or employment rules are activated.")

class Migration(migrations.Migration):
    dependencies=[("enterprise","0028_platform_tenant_administration"),migrations.swappable_dependency(settings.AUTH_USER_MODEL)]
    operations=[
        migrations.CreateModel(name="LocalizationCurrency",fields=[
            ("code",models.CharField(max_length=3,primary_key=True,serialize=False)),
            ("name",models.CharField(max_length=100)),("minor_units",models.PositiveSmallIntegerField(default=2)),
            ("reference",models.CharField(max_length=300)),("created_at",models.DateTimeField(auto_now_add=True)),
            ("created_by",models.ForeignKey(blank=True,null=True,on_delete=deletion.PROTECT,related_name="+",to=settings.AUTH_USER_MODEL)),
        ],options={"default_permissions":(),"ordering":["code"],"constraints":[models.CheckConstraint(condition=models.Q(minor_units__lte=4),name="mt2_currency_minor_units")]}),
        migrations.CreateModel(name="LocalizationCountry",fields=[
            ("code",models.CharField(max_length=2,primary_key=True,serialize=False)),
            ("name",models.CharField(max_length=100)),("time_zone",models.CharField(max_length=80)),("language",models.CharField(max_length=32)),
            ("reference",models.CharField(max_length=300)),("created_at",models.DateTimeField(auto_now_add=True)),
            ("created_by",models.ForeignKey(blank=True,null=True,on_delete=deletion.PROTECT,related_name="+",to=settings.AUTH_USER_MODEL)),
            ("default_currency",models.ForeignKey(on_delete=deletion.PROTECT,related_name="+",to="enterprise.localizationcurrency")),
        ],options={"default_permissions":(),"ordering":["name","code"]}),
        migrations.CreateModel(name="TenantLocalization",fields=[
            ("id",models.BigAutoField(primary_key=True,serialize=False)),
            ("time_zone",models.CharField(max_length=80)),("language",models.CharField(max_length=32)),
            ("fiscal_start_month",models.PositiveSmallIntegerField(default=1)),("fiscal_start_day",models.PositiveSmallIntegerField(default=1)),
            ("effective_from",models.DateField()),("reference",models.CharField(max_length=300)),("created_at",models.DateTimeField(auto_now_add=True)),
            ("created_by",models.ForeignKey(on_delete=deletion.PROTECT,related_name="+",to=settings.AUTH_USER_MODEL)),
            ("organization",models.ForeignKey(on_delete=deletion.PROTECT,related_name="+",to="enterprise.organization")),
            ("country",models.ForeignKey(on_delete=deletion.PROTECT,related_name="+",to="enterprise.localizationcountry")),
            ("base_currency",models.ForeignKey(on_delete=deletion.PROTECT,related_name="+",to="enterprise.localizationcurrency")),
        ],options={"default_permissions":(),"ordering":["-effective_from","-pk"],"constraints":[
            models.UniqueConstraint(fields=["organization","effective_from"],name="mt2_unique_tenant_profile_date"),
            models.CheckConstraint(condition=models.Q(fiscal_start_month__gte=1,fiscal_start_month__lte=12,fiscal_start_day__gte=1,fiscal_start_day__lte=31),name="mt2_fiscal_start_range"),
        ]}),
        migrations.CreateModel(name="TenantStatutoryRule",fields=[
            ("id",models.BigAutoField(primary_key=True,serialize=False)),
            ("code",models.CharField(max_length=40)),("name",models.CharField(max_length=140)),
            ("category",models.CharField(max_length=24,choices=[("payroll_tax","Payroll tax"),("social_security","Social security"),("employer","Employer contribution"),("employee","Employee deduction"),("other_tax","Other tax"),("compliance","Compliance")])),
            ("formula",models.CharField(max_length=16,choices=[("reference","Reference only"),("percentage","Percentage"),("fixed","Fixed amount"),("progressive","Progressive brackets")])),
            ("parameters",models.JSONField(default=dict)),("effective_from",models.DateField()),
            ("reference",models.CharField(max_length=300)),("created_at",models.DateTimeField(auto_now_add=True)),
            ("created_by",models.ForeignKey(on_delete=deletion.PROTECT,related_name="+",to=settings.AUTH_USER_MODEL)),
            ("profile",models.ForeignKey(on_delete=deletion.PROTECT,related_name="+",to="enterprise.tenantlocalization")),
        ],options={"default_permissions":(),"ordering":["code","-effective_from","-pk"],"constraints":[
            models.UniqueConstraint(fields=["profile","code","effective_from"],name="mt2_unique_policy_revision"),
            models.CheckConstraint(condition=models.Q(formula__in=["reference","percentage","fixed","progressive"]),name="mt2_policy_formula"),
            models.CheckConstraint(condition=models.Q(category__in=["payroll_tax","social_security","employer","employee","other_tax","compliance"]),name="mt2_policy_category"),
        ]}),
        migrations.CreateModel(name="TenantExchangeRate",fields=[
            ("id",models.BigAutoField(primary_key=True,serialize=False)),
            ("rate_date",models.DateField()),("quote_per_base",models.DecimalField(max_digits=24,decimal_places=12)),
            ("reference",models.CharField(max_length=300)),("created_at",models.DateTimeField(auto_now_add=True)),
            ("created_by",models.ForeignKey(on_delete=deletion.PROTECT,related_name="+",to=settings.AUTH_USER_MODEL)),
            ("profile",models.ForeignKey(on_delete=deletion.PROTECT,related_name="+",to="enterprise.tenantlocalization")),
            ("quote_currency",models.ForeignKey(on_delete=deletion.PROTECT,related_name="+",to="enterprise.localizationcurrency")),
        ],options={"default_permissions":(),"ordering":["-rate_date","quote_currency_id"],"constraints":[
            models.UniqueConstraint(fields=["profile","quote_currency","rate_date"],name="mt2_unique_daily_rate"),
            models.CheckConstraint(condition=models.Q(quote_per_base__gt=0),name="mt2_positive_rate"),
        ]}),
        migrations.RunPython(seed,reverse_code=migrations.RunPython.noop),
    ]
