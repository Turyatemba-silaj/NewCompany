"""Only platform subscription automation; no tenant ledger or payment instrument data."""
from django.conf import settings
from django.db import models
from django.db.models import Q
from enterprise.saas_models import ImmutableRecord

MODES=[("sandbox","Sandbox"),("live","Live")]
ATTEMPT_STATES=[
    ("creating","Creating checkout"),("pending","Awaiting provider confirmation"),
    ("review","Requires reconciliation"),("closed","Checkout closed by administrator"),
    ("verified","Verified and recorded"),("sandbox_verified","Sandbox verified — not payment")]
NOTICE_KINDS=[
    ("renewal_due","Renewal approaching"),("renewal_issued","Renewal invoice issued"),
    ("unpaid","Invoice overdue"),("expired","Service term ended"),("paid","Verified payment recorded")]

class SaasAutomationPolicy(models.Model):
    id=models.BigAutoField(primary_key=True)
    account=models.OneToOneField("enterprise.SaasAccount",on_delete=models.PROTECT,related_name="+")
    checkout_enabled=models.BooleanField(default=False)
    renew_enabled=models.BooleanField(default=False)
    renew_plan=models.ForeignKey("enterprise.SaasPlan",on_delete=models.PROTECT,null=True,blank=True,related_name="+")
    notice_days=models.PositiveSmallIntegerField(default=7)
    approved_by=models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.PROTECT,related_name="+")
    reason=models.CharField(max_length=300)
    revision=models.PositiveIntegerField(default=1)
    updated_at=models.DateTimeField(auto_now=True)
    class Meta:
        default_permissions=()
        constraints=[
            models.CheckConstraint(condition=Q(notice_days__gte=1,notice_days__lte=30),name="mt6_notice_days"),
            models.CheckConstraint(condition=Q(renew_enabled=False)|Q(renew_plan__isnull=False),name="mt6_renew_plan_required")]
    def delete(self,*args,**kwargs):
        from django.core.exceptions import ValidationError
        raise ValidationError("Automation approval history must be retained; disable instead.")

class SaasPaymentAttempt(models.Model):
    id=models.BigAutoField(primary_key=True)
    invoice=models.ForeignKey("enterprise.SaasInvoice",on_delete=models.PROTECT,related_name="+")
    reference=models.CharField(max_length=48,unique=True)
    mode=models.CharField(max_length=8,choices=MODES)
    merchant_id=models.CharField(max_length=40)
    amount=models.DecimalField(max_digits=20,decimal_places=4)
    currency=models.ForeignKey("enterprise.LocalizationCurrency",on_delete=models.PROTECT,related_name="+")
    state=models.CharField(max_length=20,choices=ATTEMPT_STATES,default="creating")
    checkout_url=models.URLField(max_length=500,blank=True,default="")
    started_by=models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.PROTECT,related_name="+")
    authorized_by=models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.PROTECT,related_name="+")
    policy_revision=models.PositiveIntegerField()
    provider_id=models.CharField(max_length=40,blank=True,default="")
    verified_on=models.DateField(null=True,blank=True)
    receipt=models.OneToOneField("enterprise.SaasReceipt",null=True,blank=True,on_delete=models.PROTECT,related_name="+")
    last_checked_at=models.DateTimeField(null=True,blank=True)
    detail=models.CharField(max_length=120,blank=True,default="")
    created_at=models.DateTimeField(auto_now_add=True)
    updated_at=models.DateTimeField(auto_now=True)
    class Meta:
        default_permissions=()
        ordering=["-created_at","-pk"]
        constraints=[
            models.CheckConstraint(condition=Q(amount__gt=0,mode__in=["sandbox","live"]),name="mt6_valid_attempt"),
            models.CheckConstraint(condition=Q(state__in=[x[0] for x in ATTEMPT_STATES]),name="mt6_attempt_state"),
            models.CheckConstraint(condition=(Q(state="verified",mode="live",receipt__isnull=False)|(~Q(state="verified")&Q(receipt__isnull=True)))&(~Q(state="sandbox_verified")|Q(mode="sandbox")),name="mt6_receipt_mode"),
            models.UniqueConstraint(fields=["invoice","mode"],condition=Q(state__in=["creating","pending"]),name="mt6_one_open_checkout"),
            models.UniqueConstraint(fields=["mode","merchant_id","provider_id"],condition=~Q(provider_id=""),name="mt6_unique_provider_tx")]
    def delete(self,*args,**kwargs):
        from django.core.exceptions import ValidationError
        raise ValidationError("Payment attempts are retained for reconciliation.")

class SaasBillingNotice(ImmutableRecord):
    id=models.BigAutoField(primary_key=True)
    term=models.ForeignKey("enterprise.SaasTerm",on_delete=models.PROTECT,related_name="+")
    kind=models.CharField(max_length=20,choices=NOTICE_KINDS)
    created_at=models.DateTimeField(auto_now_add=True)
    class Meta:
        default_permissions=()
        ordering=["-created_at","-pk"]
        constraints=[models.UniqueConstraint(fields=["term","kind"],name="mt6_notice_once")]
