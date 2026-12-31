"""FIN.1 organization-scoped ledger models. Use the transactional service, not generic CRUD."""
from django.conf import settings
from django.db import models


class FinAccount(models.Model):
    id = models.BigAutoField(primary_key=True, serialize=False)
    organization = models.ForeignKey("enterprise.Organization", on_delete=models.PROTECT, related_name="+")
    code = models.CharField(max_length=20)
    name = models.CharField(max_length=160)
    category = models.CharField(max_length=10, choices=[("asset","Asset"),("liability","Liability"),("equity","Equity"),("revenue","Revenue"),("expense","Expense")])
    cash = models.BooleanField(default=False)
    class Meta:
        constraints = [models.UniqueConstraint(fields=["organization","code"], name="fin1_account_org_code"), models.CheckConstraint(condition=models.Q(category__in=["asset","liability","equity","revenue","expense"]) & (models.Q(cash=False)|models.Q(category="asset")), name="fin1_account_class")]


class FinPeriod(models.Model):
    id = models.BigAutoField(primary_key=True, serialize=False)
    organization = models.ForeignKey("enterprise.Organization", on_delete=models.PROTECT, related_name="+")
    start = models.DateField()
    end = models.DateField()
    state = models.CharField(max_length=10, default="open", choices=[("open","Open"),("review","Closing review"),("closed","Closed")])
    opening_basis = models.CharField(max_length=10, choices=[("zero","Zero opening"),("journal","Opening journal"),("carry","Prior period")])
    opening_reason = models.TextField()
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    review_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    closed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    review_at = models.DateTimeField(null=True, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)
    close_reason = models.TextField(blank=True)
    close_decision_reason = models.TextField(blank=True)
    notes = models.TextField(blank=True)
    snapshot = models.JSONField(default=dict, blank=True)
    snapshot_sha256 = models.CharField(max_length=64, blank=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=["organization","start","end"], name="fin1_period_org_dates"), models.CheckConstraint(condition=models.Q(end__gte=models.F("start")), name="fin1_period_dates"), models.CheckConstraint(condition=models.Q(state__in=["open","review","closed"]), name="fin1_period_state")]
        permissions = [('review_finperiod', 'Request controlled financial close'), ('close_finperiod', 'Approve financial close')]


class FinJournal(models.Model):
    id = models.BigAutoField(primary_key=True, serialize=False)
    organization = models.ForeignKey("enterprise.Organization", on_delete=models.PROTECT, related_name="+")
    period = models.ForeignKey("webroaster.FinPeriod", on_delete=models.PROTECT, related_name="journals")
    date = models.DateField()
    reference = models.CharField(max_length=100)
    kind = models.CharField(max_length=10, choices=[("opening","Opening balances"),("normal","Normal / adjustment")])
    source_type = models.CharField(max_length=24)
    source_ref = models.CharField(max_length=100)
    memo = models.TextField()
    state = models.CharField(max_length=10, default="draft", choices=[("draft","Pending approval"),("posted","Posted"),("rejected","Rejected")])
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    decided_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    decided_at = models.DateTimeField(null=True, blank=True)
    decision_reason = models.TextField(blank=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=["organization","reference"], name="fin1_journal_org_ref"), models.UniqueConstraint(fields=["organization","source_type","source_ref"], condition=~models.Q(state="rejected"), name="fin1_journal_source_once"), models.CheckConstraint(condition=models.Q(state__in=["draft","posted","rejected"]) & models.Q(kind__in=["opening","normal"]), name="fin1_journal_state")]
        permissions = [('post_finjournal', 'Approve or reject pending ledger journal')]


class FinLine(models.Model):
    id = models.BigAutoField(primary_key=True, serialize=False)
    journal = models.ForeignKey("webroaster.FinJournal", on_delete=models.PROTECT, related_name="lines")
    account = models.ForeignKey("webroaster.FinAccount", on_delete=models.PROTECT, related_name="+")
    debit = models.DecimalField(max_digits=20, decimal_places=2, default=0)
    credit = models.DecimalField(max_digits=20, decimal_places=2, default=0)
    cash_flow = models.CharField(max_length=12, blank=True, choices=[("","Not cash"),("operating","Operating"),("investing","Investing"),("financing","Financing"),("transfer","Internal cash transfer")])
    class Meta:
        constraints = [models.CheckConstraint(condition=(models.Q(debit__gt=0,credit=0)|models.Q(credit__gt=0,debit=0)), name="fin1_line_one_side")]


class FinAuditEvidence(models.Model):
    id = models.BigAutoField(primary_key=True, serialize=False)
    period = models.OneToOneField("webroaster.FinPeriod", on_delete=models.PROTECT, related_name="audit_evidence")
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    firm = models.CharField(max_length=200)
    auditor = models.CharField(max_length=200)
    issued_on = models.DateField()
    opinion = models.CharField(max_length=24, choices=[("unmodified","Unmodified"),("qualified","Qualified"),("adverse","Adverse"),("disclaimer","Disclaimer of opinion")])
    verification = models.TextField()
    statement_sha256 = models.CharField(max_length=64)
    report_sha256 = models.CharField(max_length=64)
    report_pdf = models.BinaryField(editable=False)
    recorded_at = models.DateTimeField(auto_now_add=True)
    class Meta:
        constraints = []
        permissions = [('record_finauditevidence', 'Register independently issued audit evidence')]
