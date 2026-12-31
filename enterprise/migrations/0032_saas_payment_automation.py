"""Add automation approval, payment attempts and durable renewal notices; no data seed."""
from django.conf import settings
from django.db import migrations,models
from django.db.models import Q

def pk():return models.BigAutoField(primary_key=True,serialize=False)
def actor():return models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.PROTECT,related_name="+")
def fk(name,**extra):return models.ForeignKey(name,on_delete=models.PROTECT,related_name="+",**extra)
def one(name,**extra):return models.OneToOneField(name,on_delete=models.PROTECT,related_name="+",**extra)
MODES=[("sandbox","Sandbox"),("live","Live")]
STATES=[("creating","Creating checkout"),("pending","Awaiting provider confirmation"),("review","Requires reconciliation"),("closed","Checkout closed by administrator"),("verified","Verified and recorded"),("sandbox_verified","Sandbox verified — not payment")]
KINDS=[("renewal_due","Renewal approaching"),("renewal_issued","Renewal invoice issued"),("unpaid","Invoice overdue"),("expired","Service term ended"),("paid","Verified payment recorded")]
class Migration(migrations.Migration):
    dependencies=[("enterprise","0031_saas_subscription_billing"),migrations.swappable_dependency(settings.AUTH_USER_MODEL)]
    operations=[
        migrations.CreateModel(name="SaasAutomationPolicy",fields=[
            ("id",pk()),("account",one("enterprise.saasaccount")),("checkout_enabled",models.BooleanField(default=False)),
            ("renew_enabled",models.BooleanField(default=False)),("renew_plan",fk("enterprise.saasplan",null=True,blank=True)),
            ("notice_days",models.PositiveSmallIntegerField(default=7)),("approved_by",actor()),("reason",models.CharField(max_length=300)),
            ("revision",models.PositiveIntegerField(default=1)),("updated_at",models.DateTimeField(auto_now=True)),
        ],options={"default_permissions":(),"constraints":[models.CheckConstraint(condition=Q(notice_days__gte=1,notice_days__lte=30),name="mt6_notice_days"),
            models.CheckConstraint(condition=Q(renew_enabled=False)|Q(renew_plan__isnull=False),name="mt6_renew_plan_required")]}),
        migrations.CreateModel(name="SaasPaymentAttempt",fields=[
            ("id",pk()),("invoice",fk("enterprise.saasinvoice")),("reference",models.CharField(max_length=48,unique=True)),
            ("mode",models.CharField(max_length=8,choices=MODES)),("merchant_id",models.CharField(max_length=40)),
            ("amount",models.DecimalField(max_digits=20,decimal_places=4)),("currency",fk("enterprise.localizationcurrency")),
            ("state",models.CharField(max_length=20,choices=STATES,default="creating")),("checkout_url",models.URLField(max_length=500,blank=True,default="")),
            ("started_by",actor()),("authorized_by",actor()),("policy_revision",models.PositiveIntegerField()),
            ("provider_id",models.CharField(max_length=40,blank=True,default="")),("verified_on",models.DateField(null=True,blank=True)),
            ("receipt",one("enterprise.saasreceipt",null=True,blank=True)),("last_checked_at",models.DateTimeField(null=True,blank=True)),
            ("detail",models.CharField(max_length=120,blank=True,default="")),("created_at",models.DateTimeField(auto_now_add=True)),("updated_at",models.DateTimeField(auto_now=True)),
        ],options={"default_permissions":(),"ordering":["-created_at","-pk"],"constraints":[
            models.CheckConstraint(condition=Q(amount__gt=0,mode__in=["sandbox","live"]),name="mt6_valid_attempt"),
            models.CheckConstraint(condition=Q(state__in=[x[0] for x in STATES]),name="mt6_attempt_state"),
            models.CheckConstraint(condition=(Q(state="verified",mode="live",receipt__isnull=False)|(~Q(state="verified")&Q(receipt__isnull=True)))&(~Q(state="sandbox_verified")|Q(mode="sandbox")),name="mt6_receipt_mode"),
            models.UniqueConstraint(fields=["invoice","mode"],condition=Q(state__in=["creating","pending"]),name="mt6_one_open_checkout"),
            models.UniqueConstraint(fields=["mode","merchant_id","provider_id"],condition=~Q(provider_id=""),name="mt6_unique_provider_tx")]}),
        migrations.CreateModel(name="SaasBillingNotice",fields=[
            ("id",pk()),("term",fk("enterprise.saasterm")),("kind",models.CharField(max_length=20,choices=KINDS)),("created_at",models.DateTimeField(auto_now_add=True)),
        ],options={"default_permissions":(),"ordering":["-created_at","-pk"],"constraints":[models.UniqueConstraint(fields=["term","kind"],name="mt6_notice_once")]}),
    ]
