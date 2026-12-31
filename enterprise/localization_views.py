"""Protected MT.2 reference workspace. Tenant data mutations restricted to tenant administrators."""
import json
from django import forms
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.core.exceptions import PermissionDenied,ValidationError
from django.db import IntegrityError
from django.shortcuts import render,redirect
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods
from django.utils import timezone
from enterprise.platform_views import context,selected
from enterprise import platform_services as mt1,localization_services as svc
from enterprise.localization_models import (
    LocalizationCountry,LocalizationCurrency,TenantLocalization,
    TenantStatutoryRule,TenantExchangeRate,
)
from webroaster.executive_management_report import private

class DateInput(forms.DateInput):
    input_type="date"
def reference():
    return forms.CharField(min_length=12,max_length=300,label="Supporting reference or actual reason (no secrets)",widget=forms.Textarea(attrs={"rows":2}))
class CurrencyForm(forms.Form):
    code=forms.CharField(min_length=3,max_length=3,label="Three-letter currency code")
    name=forms.CharField(max_length=100)
    minor_units=forms.IntegerField(min_value=0,max_value=4,initial=2)
    reference=reference()
class CountryForm(forms.Form):
    code=forms.CharField(min_length=2,max_length=2,label="Two-letter country code")
    name=forms.CharField(max_length=100)
    default_currency=forms.ModelChoiceField(queryset=LocalizationCurrency.objects.all())
    time_zone=forms.CharField(max_length=80,help_text="IANA zone, e.g. Africa/Kampala")
    locale=forms.CharField(max_length=32,label="Language tag",help_text="e.g. en-UG")
    reference=reference()
class ProfileForm(forms.Form):
    country_code=forms.ModelChoiceField(queryset=LocalizationCountry.objects.all(),label="Country / legal jurisdiction")
    base_currency=forms.ModelChoiceField(queryset=LocalizationCurrency.objects.all(),label="Proposed accounting base currency")
    time_zone=forms.CharField(max_length=80,label="Time zone")
    locale=forms.CharField(max_length=32,label="Language tag")
    fiscal_month=forms.IntegerField(min_value=1,max_value=12,initial=1,label="Fiscal year start month")
    fiscal_day=forms.IntegerField(min_value=1,max_value=31,initial=1,label="Fiscal year start day")
    effective_from=forms.DateField(widget=DateInput)
    reference=reference()
class StatutoryForm(forms.Form):
    code=forms.CharField(max_length=40)
    name=forms.CharField(max_length=140)
    category=forms.ChoiceField(choices=TenantStatutoryRule._meta.get_field("category").choices)
    formula=forms.ChoiceField(choices=TenantStatutoryRule._meta.get_field("formula").choices)
    params=forms.CharField(max_length=8000,initial="{}",label="Parameters (JSON; decimal values as strings)",widget=forms.Textarea(attrs={"rows":4}))
    effective_from=forms.DateField(widget=DateInput)
    reference=reference()
    def clean_params(self):
        def unique(pairs):
            out={}
            for k,v in pairs:
                if k in out:raise ValueError("Duplicate key")
                out[k]=v
            return out
        try:return json.loads(self.cleaned_data["params"],object_pairs_hook=unique,parse_constant=lambda _: (_ for _ in ()).throw(ValueError("Invalid constant")))
        except (ValueError,RecursionError):raise forms.ValidationError("Enter a valid JSON object with unique keys.")
class RateForm(forms.Form):
    quote=forms.ModelChoiceField(queryset=LocalizationCurrency.objects.all(),label="Quote currency")
    rate_date=forms.DateField(widget=DateInput,label="Observed rate date")
    rate=forms.CharField(max_length=40,label="Quote currency units per one base currency unit")
    reference=reference()
class PreviewForm(forms.Form):
    quote=forms.ModelChoiceField(queryset=LocalizationCurrency.objects.all(),label="Convert to")
    on=forms.DateField(widget=DateInput,label="Exact rate date")
    amount=forms.CharField(max_length=40,label="Base currency amount")
def clean_pk(data):
    return {k:(v.pk if isinstance(v,(LocalizationCountry,LocalizationCurrency)) else v) for k,v in data.items()}
def form_error(form,e):
    if isinstance(e,ValidationError):
        form.add_error(None," ".join(e.messages))
    else:form.add_error(None,"A duplicate or conflicting configuration was rejected.")
def action(request):
    if len(request.POST.getlist("action"))!=1 or any(len(request.POST.getlist(k))!=1 for k in request.POST):
        raise PermissionDenied("Duplicate or missing form action.")
    return request.POST["action"]

@never_cache
@login_required
@require_http_methods(["GET","HEAD","POST"])
def catalogue(request):
    ctx=context(request.user)
    cf=CurrencyForm();co=CountryForm()
    if request.method=="POST":
        mt1.require_platform(request.user)
        a=action(request)
        if a=="currency":form=cf=CurrencyForm(request.POST);fn=svc.add_currency
        elif a=="country":form=co=CountryForm(request.POST);fn=svc.add_country
        else:raise PermissionDenied("Unsupported reference operation.")
        if form.is_valid():
            try:fn(request.user,**clean_pk(form.cleaned_data))
            except (ValidationError,IntegrityError) as e:form_error(form,e)
            else:messages.success(request,"Reference entry recorded.");return redirect("mt2_catalogue")
    if ctx["platform"]:mt1.audit(request.user,"mt2_catalogue_view",resource="localization")
    return private(render(request,"enterprise/platform/localization_catalogue.html",dict(ctx,currency_form=cf,country_form=co,currencies=LocalizationCurrency.objects.all(),countries=LocalizationCountry.objects.select_related("default_currency"))))

@never_cache
@login_required
@require_http_methods(["GET","HEAD","POST"])
def tenant_localization(request,org):
    o,ctx=selected(request.user,org)
    svc.require_scope(request.user,org)
    today=timezone.localdate()
    profile=svc.profile_for(request.user,org,today)
    initial=dict(effective_from=today)
    if profile:
        initial.update(country_code=profile.country_id,base_currency=profile.base_currency_id,time_zone=profile.time_zone,locale=profile.language,fiscal_month=profile.fiscal_start_month,fiscal_day=profile.fiscal_start_day)
    pf=ProfileForm(initial=initial);sf=StatutoryForm(initial={"effective_from":today});rf=RateForm(initial={"rate_date":today});vf=PreviewForm(initial={"on":today})
    result=None
    if request.method=="POST":
        svc.require_scope(request.user,org,write=True)
        a=action(request)
        # Preview computes no stored values and remains tenant-scoped.
        if a=="preview":
            vf=PreviewForm(request.POST)
            if vf.is_valid():
                try:result=svc.preview(request.user,org,**clean_pk(vf.cleaned_data))
                except ValidationError as e:form_error(vf,e)
        else:
            if a=="profile":form=pf=ProfileForm(request.POST);fn=svc.add_profile
            elif a=="rule":form=sf=StatutoryForm(request.POST);fn=svc.add_rule
            elif a=="rate":form=rf=RateForm(request.POST);fn=svc.add_rate
            else:raise PermissionDenied("Unsupported tenant localization operation.")
            if form.is_valid():
                try:fn(request.user,org,**clean_pk(form.cleaned_data))
                except (ValidationError,IntegrityError) as e:form_error(form,e)
                else:messages.success(request,"Reference configuration recorded; operational calculations are unchanged.");return redirect("mt2_tenant",org=org)
    if ctx["platform"]:mt1.audit(request.user,"mt2_support_view",o,resource="localization",preview=bool(result))
    profiles=TenantLocalization.objects.filter(organization=o).select_related("country","base_currency")
    rules=TenantStatutoryRule.objects.filter(profile__organization=o).select_related("profile__country","profile__base_currency").order_by("-effective_from","code")
    rates=TenantExchangeRate.objects.filter(profile__organization=o).select_related("profile__base_currency","quote_currency")
    return private(render(request,"enterprise/platform/localization_tenant.html",dict(ctx,org=o,profile=profile,profiles=profiles[:50],rules=rules[:50],rates=rates[:50],branches=o.branches.filter(is_active=True).order_by("code"),profile_form=pf,rule_form=sf,rate_form=rf,preview_form=vf,result=result)))
