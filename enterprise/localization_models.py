"""Jurisdiction and currency reference configuration. No live calculation hooks."""
from django.conf import settings
from django.db import models
from django.db.models import Q

class LocalizationCurrency(models.Model):
    code=models.CharField(primary_key=True,max_length=3)
    name=models.CharField(max_length=100)
    minor_units=models.PositiveSmallIntegerField(default=2)
    reference=models.CharField(max_length=300)
    created_by=models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.PROTECT,null=True,blank=True,related_name="+")
    created_at=models.DateTimeField(auto_now_add=True)
    class Meta:
        default_permissions=()
        constraints=[models.CheckConstraint(condition=Q(minor_units__lte=4),name="mt2_currency_minor_units")]
        ordering=["code"]
    def __str__(self):return self.code

class LocalizationCountry(models.Model):
    code=models.CharField(primary_key=True,max_length=2)
    name=models.CharField(max_length=100)
    default_currency=models.ForeignKey(LocalizationCurrency,on_delete=models.PROTECT,related_name="+")
    time_zone=models.CharField(max_length=80)
    language=models.CharField(max_length=32)
    reference=models.CharField(max_length=300)
    created_by=models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.PROTECT,null=True,blank=True,related_name="+")
    created_at=models.DateTimeField(auto_now_add=True)
    class Meta:
        default_permissions=()
        ordering=["name","code"]
    def __str__(self):return f"{self.name} ({self.code})"

class TenantLocalization(models.Model):
    id=models.BigAutoField(primary_key=True)
    organization=models.ForeignKey("enterprise.Organization",on_delete=models.PROTECT,related_name="+")
    country=models.ForeignKey(LocalizationCountry,on_delete=models.PROTECT,related_name="+")
    base_currency=models.ForeignKey(LocalizationCurrency,on_delete=models.PROTECT,related_name="+")
    time_zone=models.CharField(max_length=80)
    language=models.CharField(max_length=32)
    fiscal_start_month=models.PositiveSmallIntegerField(default=1)
    fiscal_start_day=models.PositiveSmallIntegerField(default=1)
    effective_from=models.DateField()
    reference=models.CharField(max_length=300)
    created_by=models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.PROTECT,related_name="+")
    created_at=models.DateTimeField(auto_now_add=True)
    class Meta:
        default_permissions=()
        ordering=["-effective_from","-pk"]
        constraints=[
            models.UniqueConstraint(fields=["organization","effective_from"],name="mt2_unique_tenant_profile_date"),
            models.CheckConstraint(condition=Q(fiscal_start_month__gte=1,fiscal_start_month__lte=12,fiscal_start_day__gte=1,fiscal_start_day__lte=31),name="mt2_fiscal_start_range"),
        ]

class TenantStatutoryRule(models.Model):
    id=models.BigAutoField(primary_key=True)
    profile=models.ForeignKey(TenantLocalization,on_delete=models.PROTECT,related_name="+")
    code=models.CharField(max_length=40)
    name=models.CharField(max_length=140)
    category=models.CharField(max_length=24,choices=[("payroll_tax","Payroll tax"),("social_security","Social security"),("employer","Employer contribution"),("employee","Employee deduction"),("other_tax","Other tax"),("compliance","Compliance")])
    formula=models.CharField(max_length=16,choices=[("reference","Reference only"),("percentage","Percentage"),("fixed","Fixed amount"),("progressive","Progressive brackets")])
    parameters=models.JSONField(default=dict)
    effective_from=models.DateField()
    reference=models.CharField(max_length=300)
    created_by=models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.PROTECT,related_name="+")
    created_at=models.DateTimeField(auto_now_add=True)
    class Meta:
        default_permissions=()
        ordering=["code","-effective_from","-pk"]
        constraints=[
            models.UniqueConstraint(fields=["profile","code","effective_from"],name="mt2_unique_policy_revision"),
            models.CheckConstraint(condition=Q(formula__in=["reference","percentage","fixed","progressive"]),name="mt2_policy_formula"),
            models.CheckConstraint(condition=Q(category__in=["payroll_tax","social_security","employer","employee","other_tax","compliance"]),name="mt2_policy_category"),
        ]

class TenantExchangeRate(models.Model):
    id=models.BigAutoField(primary_key=True)
    profile=models.ForeignKey(TenantLocalization,on_delete=models.PROTECT,related_name="+")
    quote_currency=models.ForeignKey(LocalizationCurrency,on_delete=models.PROTECT,related_name="+")
    rate_date=models.DateField()
    quote_per_base=models.DecimalField(max_digits=24,decimal_places=12)
    reference=models.CharField(max_length=300)
    created_by=models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.PROTECT,related_name="+")
    created_at=models.DateTimeField(auto_now_add=True)
    class Meta:
        default_permissions=()
        ordering=["-rate_date","quote_currency_id"]
        constraints=[
            models.UniqueConstraint(fields=["profile","quote_currency","rate_date"],name="mt2_unique_daily_rate"),
            models.CheckConstraint(condition=Q(quote_per_base__gt=0),name="mt2_positive_rate"),
        ]
