"""One bounded recurring billing job. Requires explicit --apply for writes."""
import json
from django.core.management.base import BaseCommand,CommandError
from django.db import IntegrityError
from django.core.exceptions import ValidationError
from django.db.models import F
from enterprise import saas_automation as a,saas_provider as p
from enterprise.saas_automation_models import SaasAutomationPolicy,SaasPaymentAttempt

class Command(BaseCommand):
    help="Process approved renewals, in-app notices and optional provider reconciliation. No automatic debits."
    def add_arguments(self,parser):
        parser.add_argument("--apply",action="store_true")
        parser.add_argument("--reconcile",action="store_true",help="Also verify unresolved attempts via configured provider")
        parser.add_argument("--payment-limit",type=int,default=25)
    def handle(self,*args,**opts):
        if not 1<=opts["payment_limit"]<=100:raise CommandError("Payment limit must be between 1 and 100.")
        cfg=p.config()
        summary={"apply":opts["apply"],"provider_mode":cfg.mode if cfg else "disabled","policies":SaasAutomationPolicy.objects.count(),
            "issued":0,"notices":0,"blocked":0,"account_errors":0,"payments_checked":0,"payment_results":{}}
        if opts["apply"]:
            for account_id in SaasAutomationPolicy.objects.order_by("pk").values_list("account_id",flat=True).iterator():
                try:
                    r=a.run_account(account_id)
                except (IntegrityError,ValidationError):summary["account_errors"]+=1
                else:
                    for k,v in r.items():summary[k]+=v
            if opts["reconcile"] and cfg:
                q=SaasPaymentAttempt.objects.filter(mode=cfg.mode,merchant_id=cfg.merchant_id).exclude(state__in=a.TERMINAL).order_by(F("last_checked_at").asc(nulls_first=True),"pk")
                for attempt_id in list(q.values_list("pk",flat=True)[:opts["payment_limit"]]):
                    result=a.reconcile(attempt_id,cfg)
                    summary["payments_checked"]+=1
                    summary["payment_results"][result]=summary["payment_results"].get(result,0)+1
        self.stdout.write(json.dumps(summary,sort_keys=True))
        if summary["account_errors"]:raise CommandError("One or more renewal accounts require review.")
