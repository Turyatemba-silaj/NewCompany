"""MT.3 field evidence, distinct from verified attendance and payroll."""
import uuid
from django.conf import settings
from django.db import models
from django.db.models import Q

MODES=[("gps","GPS"),("nfc","NFC adapter"),("biometric","Biometric adapter")]
class FieldSitePolicy(models.Model):
    id=models.BigAutoField(primary_key=True)
    organization=models.ForeignKey("enterprise.Organization",on_delete=models.PROTECT,related_name="+")
    site=models.ForeignKey("webroaster.Site",on_delete=models.PROTECT,related_name="+")
    latitude=models.DecimalField(max_digits=10,decimal_places=7)
    longitude=models.DecimalField(max_digits=10,decimal_places=7)
    radius_m=models.PositiveIntegerField()
    max_accuracy_m=models.PositiveIntegerField()
    time_zone=models.CharField(max_length=80)
    reference=models.CharField(max_length=300)
    effective_from=models.DateTimeField()
    created_by=models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.PROTECT,related_name="+")
    class Meta:
        default_permissions=()
        ordering=["-effective_from","-pk"]
        constraints=[
            models.UniqueConstraint(fields=["site","effective_from"],name="mt3_site_policy_revision"),
            models.CheckConstraint(condition=Q(latitude__gte=-90,latitude__lte=90,longitude__gte=-180,longitude__lte=180),name="mt3_policy_coordinate_range"),
            models.CheckConstraint(condition=Q(radius_m__gte=20,radius_m__lte=5000,max_accuracy_m__gte=5,max_accuracy_m__lte=200)&Q(max_accuracy_m__lte=models.F("radius_m")),name="mt3_policy_radius_accuracy"),
        ]

class FieldDevice(models.Model):
    id=models.UUIDField(primary_key=True,default=uuid.uuid4,editable=False)
    organization=models.ForeignKey("enterprise.Organization",on_delete=models.PROTECT,related_name="+")
    site=models.ForeignKey("webroaster.Site",on_delete=models.PROTECT,related_name="+")
    name=models.CharField(max_length=100)
    mode=models.CharField(max_length=12,choices=MODES)
    token_hash=models.CharField(max_length=64,unique=True,editable=False)
    created_by=models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.PROTECT,related_name="+")
    created_at=models.DateTimeField(auto_now_add=True)
    valid_until=models.DateTimeField()
    reference=models.CharField(max_length=300)
    active=models.BooleanField(default=True)
    revoked_at=models.DateTimeField(null=True,blank=True)
    revoked_by=models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.PROTECT,related_name="+",null=True,blank=True)
    revocation_reason=models.CharField(max_length=300,blank=True)
    class Meta:
        default_permissions=()
        ordering=["name","id"]
        constraints=[
            models.CheckConstraint(condition=Q(mode__in=["gps","nfc","biometric"]),name="mt3_device_mode"),
            models.CheckConstraint(condition=Q(valid_until__gt=models.F("created_at")),name="mt3_device_expiry"),
        ]

class FieldSubject(models.Model):
    id=models.BigAutoField(primary_key=True)
    device=models.ForeignKey(FieldDevice,on_delete=models.PROTECT,related_name="+")
    employee=models.ForeignKey("webroaster.Employee",on_delete=models.PROTECT,related_name="+")
    reference_hash=models.CharField(max_length=64,unique=True,editable=False)
    enrollment_reference=models.CharField(max_length=300)
    created_at=models.DateTimeField(auto_now_add=True)
    created_by=models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.PROTECT,related_name="+")
    active=models.BooleanField(default=True)
    revoked_at=models.DateTimeField(null=True,blank=True)
    revoked_by=models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.PROTECT,null=True,blank=True,related_name="+")
    revocation_reason=models.CharField(max_length=300,blank=True)
    class Meta:
        default_permissions=()
        constraints=[models.UniqueConstraint(fields=["device","employee"],condition=Q(active=True),name="mt3_active_subject_binding")]

class FieldCapture(models.Model):
    id=models.BigAutoField(primary_key=True)
    device=models.ForeignKey(FieldDevice,on_delete=models.PROTECT,related_name="+")
    event_id=models.UUIDField()
    payload_hash=models.CharField(max_length=64,editable=False)
    attendance=models.ForeignKey("webroaster.Attendance",on_delete=models.PROTECT,related_name="+")
    employee=models.ForeignKey("webroaster.Employee",on_delete=models.PROTECT,related_name="+")
    policy=models.ForeignKey(FieldSitePolicy,on_delete=models.PROTECT,null=True,blank=True,related_name="+")
    subject=models.ForeignKey(FieldSubject,on_delete=models.PROTECT,null=True,blank=True,related_name="+")
    direction=models.CharField(max_length=3,choices=[("in","Check in"),("out","Check out")])
    captured_at=models.DateTimeField()
    received_at=models.DateTimeField(auto_now_add=True)
    latitude=models.DecimalField(max_digits=10,decimal_places=7,null=True,blank=True)
    longitude=models.DecimalField(max_digits=10,decimal_places=7,null=True,blank=True)
    accuracy_m=models.DecimalField(max_digits=8,decimal_places=2,null=True,blank=True)
    distance_m=models.DecimalField(max_digits=10,decimal_places=2,null=True,blank=True)
    geo_state=models.CharField(max_length=20)
    state=models.CharField(max_length=12,choices=[("candidate","Candidate evidence"),("exception","Exception")])
    issue=models.CharField(max_length=60,blank=True)
    class Meta:
        default_permissions=()
        ordering=["-received_at","-pk"]
        constraints=[
            models.UniqueConstraint(fields=["device","event_id"],name="mt3_device_event_idempotency"),
            models.CheckConstraint(condition=Q(direction__in=["in","out"],state__in=["candidate","exception"]),name="mt3_event_state_direction"),
        ]

class FieldReconciliation(models.Model):
    id=models.BigAutoField(primary_key=True)
    attendance=models.OneToOneField("webroaster.Attendance",on_delete=models.PROTECT,related_name="+")
    check_in=models.OneToOneField(FieldCapture,on_delete=models.PROTECT,related_name="in_reconciliation")
    check_out=models.OneToOneField(FieldCapture,on_delete=models.PROTECT,related_name="out_reconciliation")
    recorder=models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.PROTECT,related_name="+")
    reason=models.CharField(max_length=300)
    created_at=models.DateTimeField(auto_now_add=True)
    class Meta:
        default_permissions=()
        constraints=[models.CheckConstraint(condition=~Q(check_in=models.F("check_out")),name="mt3_different_pair_events")]

class FieldDisposition(models.Model):
    id=models.BigAutoField(primary_key=True)
    capture=models.OneToOneField(FieldCapture,on_delete=models.PROTECT,related_name="disposition")
    recorder=models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.PROTECT,related_name="+")
    reason=models.CharField(max_length=300)
    created_at=models.DateTimeField(auto_now_add=True)
    class Meta:
        default_permissions=()
