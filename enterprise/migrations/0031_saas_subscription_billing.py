"""Add only platform subscription tables. No data migration or permission grants."""
from django.conf import settings
from django.db import migrations,models
from django.db.models import Q,F

def actor():
    return models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.PROTECT,related_name="+")
def pk():
    return models.BigAutoField(primary_key=True,serialize=False)
def fk(name,related="+"):
    return models.ForeignKey(name,on_delete=models.PROTECT,related_name=related)
class Migration(migrations.Migration):
    dependencies=[("enterprise","0030_field_capture_synchronization"),migrations.swappable_dependency(settings.AUTH_USER_MODEL)]
    operations=[
        migrations.CreateModel(name="SaasPlan",fields=[
            ("id",pk()),("code",models.CharField(max_length=40,unique=True)),("name",models.CharField(max_length=120)),
            ("currency",fk("enterprise.localizationcurrency")),("price",models.DecimalField(max_digits=20,decimal_places=4)),
            ("cycle",models.CharField(max_length=10,choices=[("monthly","Monthly"),("annual","Annual")])),
            ("trial_days",models.PositiveSmallIntegerField(default=0)),("modules",models.JSONField(default=list)),
            ("reference",models.CharField(max_length=300)),("created_by",actor()),("created_at",models.DateTimeField(auto_now_add=True)),
        ],options={"default_permissions":(),"ordering":["code"],"constraints":[models.CheckConstraint(condition=Q(price__gte=0,cycle__in=["monthly","annual"],trial_days__lte=90),name="mt5_plan_positive_cycle")]}),
        migrations.CreateModel(name="SaasAccount",fields=[
            ("id",pk()),("organization",models.OneToOneField("enterprise.organization",on_delete=models.PROTECT,related_name="+")),
            ("state",models.CharField(max_length=12,choices=[("enabled","Enabled"),("suspended","Suspended")],default="enabled")),
            ("enforced",models.BooleanField(default=False)),("reference",models.CharField(max_length=300)),
            ("created_by",actor()),("created_at",models.DateTimeField(auto_now_add=True)),
        ],options={"default_permissions":(),"constraints":[models.CheckConstraint(condition=Q(state__in=["enabled","suspended"]),name="mt5_account_state")]}),
        migrations.CreateModel(name="SaasTerm",fields=[
            ("id",pk()),("account",fk("enterprise.saasaccount","terms")),("plan",fk("enterprise.saasplan")),
            ("kind",models.CharField(max_length=8,choices=[("trial","Trial"),("paid","Paid subscription")])),
            ("starts_on",models.DateField()),("ends_before",models.DateField()),("reference",models.CharField(max_length=300)),
            ("created_by",actor()),("created_at",models.DateTimeField(auto_now_add=True)),
        ],options={"default_permissions":(),"ordering":["-starts_on","-pk"],"constraints":[
            models.CheckConstraint(condition=Q(ends_before__gt=F("starts_on"),kind__in=["trial","paid"]),name="mt5_term_range"),
            models.UniqueConstraint(fields=["account","starts_on"],name="mt5_term_start"),
            models.UniqueConstraint(fields=["account","reference"],name="mt5_term_reference"),
            models.UniqueConstraint(fields=["account"],condition=Q(kind="trial"),name="mt5_one_trial")]}),
        migrations.CreateModel(name="SaasInvoice",fields=[
            ("id",pk()),("term",models.OneToOneField("enterprise.saasterm",on_delete=models.PROTECT,related_name="invoice")),
            ("number",models.CharField(max_length=40,unique=True)),("currency",fk("enterprise.localizationcurrency")),
            ("total",models.DecimalField(max_digits=20,decimal_places=4)),
            ("issued_on",models.DateField()),("due_on",models.DateField()),("created_by",actor()),("created_at",models.DateTimeField(auto_now_add=True)),
        ],options={"default_permissions":(),"ordering":["-issued_on","-pk"],"constraints":[models.CheckConstraint(condition=Q(total__gte=0,due_on__gte=F("issued_on")),name="mt5_invoice_amount_dates")]}),
        migrations.CreateModel(name="SaasReceipt",fields=[
            ("id",pk()),("invoice",fk("enterprise.saasinvoice","receipts")),
            ("amount",models.DecimalField(max_digits=20,decimal_places=4)),("reference",models.CharField(max_length=160,unique=True)),
            ("received_on",models.DateField()),("reverses",models.OneToOneField("enterprise.saasreceipt",on_delete=models.PROTECT,related_name="reversal",null=True,blank=True)),
            ("reason",models.CharField(max_length=300)),("created_by",actor()),("created_at",models.DateTimeField(auto_now_add=True)),
        ],options={"default_permissions":(),"ordering":["-received_on","-pk"],"constraints":[models.CheckConstraint(condition=Q(amount__gt=0,reverses__isnull=True)|Q(amount__lt=0,reverses__isnull=False),name="mt5_receipt_sign")]}),
    ]
