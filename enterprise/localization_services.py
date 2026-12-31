"""Tenant-owned reference configuration; deliberately no statutory/ledger activation."""
import datetime as dt
import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, localcontext
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from django.core.exceptions import PermissionDenied,ValidationError
from django.db import transaction
from django.utils import timezone
from enterprise.models import Organization
from enterprise import platform_services as svc
from enterprise.localization_models import (
    LocalizationCountry,LocalizationCurrency,TenantLocalization,
    TenantStatutoryRule,TenantExchangeRate,
)
def fail(ok,message):
    if not ok:raise ValidationError(message)
def text(value,limit,minlen=1):
    value=str(value or "").strip()
    fail(minlen<=len(value)<=limit,"Invalid text length.")
    return value
def token(value,pattern,limit):
    result=text(value,limit).upper()
    fail(re.fullmatch(pattern,result) is not None,"Invalid code format.")
    return result
def zone(value):
    name=text(value,80)
    try:ZoneInfo(name)
    except (ZoneInfoNotFoundError,ValueError):raise ValidationError("Use a valid IANA time zone.")
    return name
def language(value):
    code=text(value,32)
    fail(re.fullmatch(r"[A-Za-z]{2,8}(?:-[A-Za-z0-9]{2,8}){0,3}",code) is not None,"Use a BCP-47-style language tag.")
    return code
def date(value):
    if isinstance(value,dt.datetime):raise ValidationError("Use a calendar date.")
    if isinstance(value,dt.date):return value
    try:return dt.date.fromisoformat(str(value or ""))
    except ValueError:raise ValidationError("Enter a valid calendar date.")
def number(value,places=12,maximum=Decimal("999999999999")):
    # Deliberately reject JSON floats and exponential notation to avoid binary rounding or huge exponents.
    if type(value) is bool or isinstance(value,float):raise ValidationError("Use decimal strings or integers.")
    raw=str(value)
    fail(len(raw)<=40 and re.fullmatch(r"[0-9]+(?:\.[0-9]+)?",raw) is not None,"Use a nonnegative decimal.")
    try:d=Decimal(raw)
    except InvalidOperation:raise ValidationError("Invalid decimal.")
    fail(d.is_finite() and d>=0 and d<=maximum and -d.as_tuple().exponent<=places,"Decimal outside permitted range or precision.")
    return d
def ref(value):return text(value,300,12)
def audit(user,action,org=None,**details):
    svc.audit(user,action,org,**details)
def require_scope(user,organization_id,write=False):
    k=svc.managed_kind(user)
    if k=="platform":
        svc.require_platform(user)
        if write:raise PermissionDenied("Platform support access is read-only for tenant localization.")
    elif k=="tenant":svc.require_tenant(user,organization_id)
    else:raise PermissionDenied("Managed administrator required.")
    try:return Organization.objects.get(pk=organization_id,is_active=True)
    except Organization.DoesNotExist:raise PermissionDenied("Organization unavailable.")
def lock(user,organization_id):
    require_scope(user,organization_id,write=True)
    org=Organization.objects.select_for_update().get(pk=organization_id,is_active=True)
    svc.require_tenant(user,organization_id)
    return org
def profile_for(user,organization_id,on):
    org=require_scope(user,organization_id)
    return TenantLocalization.objects.filter(organization=org,effective_from__lte=date(on)).select_related("country","base_currency").first()
def currency(code):
    try:return LocalizationCurrency.objects.get(pk=token(code,r"[A-Z]{3}",3))
    except LocalizationCurrency.DoesNotExist:raise ValidationError("Select a registered currency.")
def country(code):
    try:return LocalizationCountry.objects.get(pk=token(code,r"[A-Z]{2}",2))
    except LocalizationCountry.DoesNotExist:raise ValidationError("Select a registered country.")
@transaction.atomic
def add_currency(user,code,name,minor_units,reference):
    svc.require_platform(user)
    code=token(code,r"[A-Z]{3}",3)
    fail(type(minor_units) is int and 0<=minor_units<=4,"Minor units must be an integer from zero to four.")
    fail(not LocalizationCurrency.objects.filter(pk=code).exists(),"Currency code already registered.")
    obj=LocalizationCurrency.objects.create(code=code,name=text(name,100),minor_units=minor_units,reference=ref(reference),created_by=user)
    audit(user,"mt2_currency_register",resource="currency",code=code)
    return obj
@transaction.atomic
def add_country(user,code,name,default_currency,time_zone,locale,reference):
    svc.require_platform(user)
    code=token(code,r"[A-Z]{2}",2)
    fail(not LocalizationCountry.objects.filter(pk=code).exists(),"Country code already registered.")
    obj=LocalizationCountry.objects.create(code=code,name=text(name,100),default_currency=currency(default_currency),time_zone=zone(time_zone),language=language(locale),reference=ref(reference),created_by=user)
    audit(user,"mt2_country_register",resource="country",code=code)
    return obj
@transaction.atomic
def add_profile(user,organization_id,country_code,base_currency,time_zone,locale,fiscal_month,fiscal_day,effective_from,reference):
    org=lock(user,organization_id)
    c=country(country_code);cur=currency(base_currency);on=date(effective_from)
    fail(type(fiscal_month) is int and type(fiscal_day) is int,"Enter an annual fiscal start month and day.")
    # 2001 is a non-leap year: annual fiscal start must exist every year.
    try:dt.date(2001,fiscal_month,fiscal_day)
    except (ValueError,TypeError):raise ValidationError("Invalid annual fiscal start day/month.")
    prior=TenantLocalization.objects.filter(organization=org).first()
    fail(not prior or on>prior.effective_from,"Profile revisions must have a later start date; prior records remain unchanged.")
    fail(not TenantExchangeRate.objects.filter(profile__organization=org,rate_date__gte=on).exists(),"New profile would conflict with dated rates.")
    fail(not TenantStatutoryRule.objects.filter(profile__organization=org,effective_from__gte=on).exists(),"New profile would conflict with dated rules.")
    obj=TenantLocalization.objects.create(organization=org,country=c,base_currency=cur,time_zone=zone(time_zone),language=language(locale),fiscal_start_month=fiscal_month,fiscal_start_day=fiscal_day,effective_from=on,reference=ref(reference),created_by=user)
    audit(user,"mt2_profile_record",org,profile_id=obj.pk,country=c.pk,currency=cur.pk,effective_from=on.isoformat(),runtime_enabled=False)
    return obj
def canonical_parameters(formula,params,minor_units):
    fail(isinstance(params,dict),"Rule parameters must be a JSON object.")
    if formula=="reference":
        fail(not params,"Reference-only rules use an empty object.");return {}
    if formula=="percentage":
        fail(set(params)=={"rate_percent"},"Percentage requires only rate_percent.")
        return {"rate_percent":str(number(params["rate_percent"],6,Decimal("100")))}
    if formula=="fixed":
        fail(set(params)=={"amount"},"Fixed rule requires only amount.")
        return {"amount":str(number(params["amount"],minor_units))}
    if formula=="progressive":
        fail(set(params)=={"bands"} and isinstance(params["bands"],list) and 1<=len(params["bands"])<=20,"Progressive rule needs 1–20 bands.")
        previous=Decimal("0");out=[]
        for i,b in enumerate(params["bands"]):
            fail(isinstance(b,dict) and set(b)=={"from","to","rate_percent"},"Band requires from, to and rate_percent.")
            lo=number(b["from"],minor_units);hi=None if b["to"] is None else number(b["to"],minor_units)
            fail(lo==previous,"Bands must start at zero and be contiguous.")
            fail((hi is None and i==len(params["bands"])-1) or (hi is not None and hi>lo and i<len(params["bands"])-1),"Only the final band may be open-ended; boundaries must increase.")
            out.append({"from":str(lo),"to":None if hi is None else str(hi),"rate_percent":str(number(b["rate_percent"],6,Decimal("100")))})
            previous=hi
        return {"bands":out}
    raise ValidationError("Unsupported formula.")
@transaction.atomic
def add_rule(user,organization_id,code,name,category,formula,params,effective_from,reference):
    org=lock(user,organization_id);on=date(effective_from)
    p=profile_for(user,org.pk,on)
    fail(p is not None,"Create a localization profile effective on that date first.")
    code=token(code,r"[A-Z][A-Z0-9_-]{1,39}",40)
    fail(category in dict(TenantStatutoryRule._meta.get_field("category").choices),"Invalid statutory category.")
    previous=TenantStatutoryRule.objects.filter(profile__organization=org,code=code).order_by("-effective_from").first()
    fail(not previous or on>previous.effective_from,"Rule revisions must have a later start date.")
    values=canonical_parameters(formula,params,p.base_currency.minor_units)
    obj=TenantStatutoryRule.objects.create(profile=p,code=code,name=text(name,140),category=category,formula=formula,parameters=values,effective_from=on,reference=ref(reference),created_by=user)
    audit(user,"mt2_rule_draft",org,rule_id=obj.pk,code=code,effective_from=on.isoformat(),runtime_enabled=False)
    return obj
@transaction.atomic
def add_rate(user,organization_id,quote,rate_date,rate,reference):
    org=lock(user,organization_id);on=date(rate_date)
    p=profile_for(user,org.pk,on)
    fail(p is not None,"No localization profile effective on that date.")
    fail(on<=timezone.localdate(timezone=ZoneInfo(p.time_zone)),"Future exchange rates cannot be recorded as observed rates.")
    q=currency(quote);fail(q.pk!=p.base_currency_id,"Base and quote currency must differ.")
    rate=number(rate);fail(rate>0,"Rate must be positive.")
    fail(not TenantExchangeRate.objects.filter(profile=p,quote_currency=q,rate_date=on).exists(),"Rate already recorded for this date and currency pair.")
    obj=TenantExchangeRate.objects.create(profile=p,quote_currency=q,rate_date=on,quote_per_base=rate,reference=ref(reference),created_by=user)
    audit(user,"mt2_rate_record",org,rate_id=obj.pk,base=p.base_currency_id,quote=q.pk,rate_date=on.isoformat(),runtime_enabled=False)
    return obj
def preview(user,organization_id,quote,on,amount):
    org=require_scope(user,organization_id)
    on=date(on);p=profile_for(user,org.pk,on)
    fail(p is not None,"No localization profile effective on that date.")
    q=currency(quote);fail(q.pk!=p.base_currency_id,"Select a different quote currency.")
    rate=TenantExchangeRate.objects.filter(profile=p,quote_currency=q,rate_date=on).first()
    fail(rate is not None,"No exact dated exchange rate. No silent rate fallback.")
    n=number(amount,p.base_currency.minor_units)
    with localcontext() as ctx:
        ctx.prec=60
        result=(n*rate.quote_per_base).quantize(Decimal(1).scaleb(-q.minor_units),rounding=ROUND_HALF_UP)
    return {"base":p.base_currency_id,"quote":q.pk,"date":on,"rate":rate.quote_per_base,"input":n,"output":result}
