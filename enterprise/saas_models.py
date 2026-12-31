"""Platform subscription receivables, separate from tenant ERP business accounting."""
from django.conf import settings
from django.db import models
from django.db.models import Q,F
from django.core.exceptions import ValidationError

CYCLES=[("monthly","Monthly"),("annual","Annual")]
KINDS=[("trial","Trial"),("paid","Paid subscription")]
STATES=[("enabled","Enabled"),("suspended","Suspended")]

class ImmutableRecord(models.Model):
    class Meta:abstract=True
    def save(self,*args,**kwargs):
        if not self._state.adding:raise ValidationError("Published billing evidence is immutable.")
        return super().save(*args,**kwargs)
    def delete(self,*args,**kwargs):
        raise ValidationError("Billing evidence must be retained.")

class SaasPlan(ImmutableRecord):
    id=models.BigAutoField(primary_key=True)
    code=models.CharField(max_length=40,unique=True)
    name=models.CharField(max_length=120)
    currency=models.ForeignKey("enterprise.LocalizationCurrency",on_delete=models.PROTECT,related_name="+")
    price=models.DecimalField(max_digits=20,decimal_places=4)
    cycle=models.CharField(max_length=10,choices=CYCLES)
    trial_days=models.PositiveSmallIntegerField(default=0)
    modules=models.JSONField(default=list)
    reference=models.CharField(max_length=300)
    created_by=models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.PROTECT,related_name="+")
    created_at=models.DateTimeField(auto_now_add=True)
    class Meta:
        default_permissions=()
        ordering=["code"]
        constraints=[models.CheckConstraint(condition=Q(price__gte=0,cycle__in=["monthly","annual"],trial_days__lte=90),name="mt5_plan_positive_cycle")]

class SaasAccount(models.Model):
    id=models.BigAutoField(primary_key=True)
    organization=models.OneToOneField("enterprise.Organization",on_delete=models.PROTECT,related_name="+")
    state=models.CharField(max_length=12,choices=STATES,default="enabled")
    enforced=models.BooleanField(default=False)
    reference=models.CharField(max_length=300)
    created_by=models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.PROTECT,related_name="+")
    created_at=models.DateTimeField(auto_now_add=True)
    class Meta:
        default_permissions=()
        constraints=[models.CheckConstraint(condition=Q(state__in=["enabled","suspended"]),name="mt5_account_state")]
    def delete(self,*args,**kwargs):
        raise ValidationError("Subscription history must be retained.")

class SaasTerm(ImmutableRecord):
    id=models.BigAutoField(primary_key=True)
    account=models.ForeignKey("enterprise.SaasAccount",on_delete=models.PROTECT,related_name="terms")
    plan=models.ForeignKey("enterprise.SaasPlan",on_delete=models.PROTECT,related_name="+")
    kind=models.CharField(max_length=8,choices=KINDS)
    starts_on=models.DateField()
    ends_before=models.DateField()
    reference=models.CharField(max_length=300)
    created_by=models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.PROTECT,related_name="+")
    created_at=models.DateTimeField(auto_now_add=True)
    class Meta:
        default_permissions=()
        ordering=["-starts_on","-pk"]
        constraints=[
            models.CheckConstraint(condition=Q(ends_before__gt=F("starts_on"),kind__in=["trial","paid"]),name="mt5_term_range"),
            models.UniqueConstraint(fields=["account","starts_on"],name="mt5_term_start"),
            models.UniqueConstraint(fields=["account","reference"],name="mt5_term_reference"),
            models.UniqueConstraint(fields=["account"],condition=Q(kind="trial"),name="mt5_one_trial")]

class SaasInvoice(ImmutableRecord):
    id=models.BigAutoField(primary_key=True)
    term=models.OneToOneField("enterprise.SaasTerm",on_delete=models.PROTECT,related_name="invoice")
    number=models.CharField(max_length=40,unique=True)
    currency=models.ForeignKey("enterprise.LocalizationCurrency",on_delete=models.PROTECT,related_name="+")
    total=models.DecimalField(max_digits=20,decimal_places=4)
    issued_on=models.DateField()
    due_on=models.DateField()
    created_by=models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.PROTECT,related_name="+")
    created_at=models.DateTimeField(auto_now_add=True)
    class Meta:
        default_permissions=()
        ordering=["-issued_on","-pk"]
        constraints=[models.CheckConstraint(condition=Q(total__gte=0,due_on__gte=F("issued_on")),name="mt5_invoice_amount_dates")]

class SaasReceipt(ImmutableRecord):
    id=models.BigAutoField(primary_key=True)
    invoice=models.ForeignKey("enterprise.SaasInvoice",on_delete=models.PROTECT,related_name="receipts")
    amount=models.DecimalField(max_digits=20,decimal_places=4)
    reference=models.CharField(max_length=160,unique=True)
    received_on=models.DateField()
    reverses=models.OneToOneField("self",on_delete=models.PROTECT,related_name="reversal",null=True,blank=True)
    reason=models.CharField(max_length=300)
    created_by=models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.PROTECT,related_name="+")
    created_at=models.DateTimeField(auto_now_add=True)
    class Meta:
        default_permissions=()
        ordering=["-received_on","-pk"]
        constraints=[models.CheckConstraint(condition=Q(amount__gt=0,reverses__isnull=True)|Q(amount__lt=0,reverses__isnull=False),name="mt5_receipt_sign")]
