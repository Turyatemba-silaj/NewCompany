"""Flutterwave v3 hosted checkout; secrets belong to the server environment.

Official contract: /v3/payments, /v3/transactions/verify_by_reference,
and the v3 verif-hash callback. No card or mobile-money credentials are collected.
"""
import json
import os
import re
from dataclasses import dataclass
from decimal import Decimal
from urllib.parse import urlsplit,urlencode
from urllib.request import Request,build_opener,ProxyHandler,HTTPRedirectHandler
from urllib.error import HTTPError,URLError
from django.core.exceptions import ValidationError

OPTIONS={"UGX":"card,mobilemoneyuganda","KES":"card,mpesa","TZS":"card,mobilemoneytanzania","USD":"card","EUR":"card","GBP":"card"}
REF=re.compile(r"S360-[a-f0-9]{32}\Z")
NUMBER=re.compile(r"[1-9][0-9]{0,19}\Z")
API="https://api.flutterwave.com/v3"
class ProviderError(Exception):pass

@dataclass(frozen=True,repr=False)
class Config:
    mode:str
    key:str
    merchant_id:str
    webhook_hash:str
    origin:str

def config():
    mode=os.getenv("SECURE360_MT6_MODE","disabled").strip().lower()
    if mode=="disabled":return None
    key=os.getenv("SECURE360_MT6_FLW_SECRET_KEY","")
    merchant=os.getenv("SECURE360_MT6_FLW_ACCOUNT_ID","")
    wh=os.getenv("SECURE360_MT6_FLW_WEBHOOK_HASH","")
    origin=os.getenv("SECURE360_MT6_PUBLIC_ORIGIN","").rstrip("/")
    try:u=urlsplit(origin)
    except ValueError:return None
    key_pattern=r"FLWSECK_TEST-[A-Za-z0-9-]{16,}" if mode=="sandbox" else r"FLWSECK-[A-Za-z0-9-]{16,}"
    if (mode not in ("sandbox","live") or not re.fullmatch(key_pattern,key) or
        not NUMBER.fullmatch(merchant) or not re.fullmatch(r"[A-Za-z0-9_-]{32,128}",wh) or
        u.scheme!="https" or not u.hostname or u.username or u.password or u.path or u.query or u.fragment or
        (mode=="live" and os.getenv("SECURE360_MT6_LIVE_CONFIRM")!="ALLOW_VERIFIED_REAL_SUBSCRIPTION_PAYMENTS")):
        return None
    return Config(mode,key,merchant,wh,origin)

def safe_checkout(url):
    if not isinstance(url,str) or len(url)>500 or any(ord(c)<33 or ord(c)>126 for c in url):return False
    try:
        o=urlsplit(url)
        return bool(o.scheme=="https" and o.netloc=="checkout.flutterwave.com" and
            o.path.startswith("/v3/hosted/pay/") and o.path!="/v3/hosted/pay/" and not o.fragment)
    except ValueError:return False

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):return None

def request(cfg,path,body=None):
    if os.getenv("SECURE360_MT6_INSTALL_TEST")=="1":raise ProviderError("External provider calls disabled during installer tests.")
    # Accept only fixed operations. Ref must be generated locally and checked before use.
    if path!="/payments" and not path.startswith("/transactions/verify_by_reference?tx_ref="):
        raise ProviderError("Provider operation unavailable.")
    data=json.dumps(body,separators=(",",":")).encode() if body is not None else None
    req=Request(API+path,data=data,headers={"Authorization":"Bearer "+cfg.key,"Content-Type":"application/json","Accept":"application/json"},
                method="POST" if body is not None else "GET")
    try:
        with build_opener(ProxyHandler({}),NoRedirect()).open(req,timeout=12) as response:
            raw=response.read(262145)
        if len(raw)>262144:raise ProviderError("Provider response too large.")
        payload=json.loads(raw,parse_float=Decimal)
    except (HTTPError,URLError,TimeoutError,OSError,ValueError,UnicodeError):
        raise ProviderError("Provider response unavailable; reconcile before retrying.") from None
    if not isinstance(payload,dict) or payload.get("status")!="success" or not isinstance(payload.get("data"),dict):
        raise ProviderError("Provider has not confirmed the requested operation.")
    return payload["data"]

def checkout(cfg,attempt,email,name,return_path):
    if attempt.currency_id not in OPTIONS or not REF.fullmatch(attempt.reference):
        raise ValidationError("Currency or payment reference unsupported.")
    body={"tx_ref":attempt.reference,"amount":format(attempt.amount,"f"),"currency":attempt.currency_id,
          "redirect_url":cfg.origin+return_path,"customer":{"email":email,"name":name[:100]},
          "payment_options":OPTIONS[attempt.currency_id],"session_duration":30,"max_retry_attempt":3,
          "customizations":{"title":"SECURE360 subscription"+(" — SANDBOX" if cfg.mode=="sandbox" else ""),
                              "description":attempt.invoice.number}}
    result=request(cfg,"/payments",body)
    link=result.get("link")
    if not safe_checkout(link):raise ProviderError("Provider returned an unsupported checkout location.")
    return link

def verify(cfg,reference):
    if not REF.fullmatch(reference):raise ProviderError("Unknown payment reference.")
    return request(cfg,"/transactions/verify_by_reference?"+urlencode({"tx_ref":reference}))
