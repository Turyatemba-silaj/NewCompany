"""Explicit platform and tenant control-plane authority; no Django superuser inheritance."""
from django.conf import settings
from django.db import models

class PlatformAuthority(models.Model):
    id = models.BigAutoField(primary_key=True)
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    active = models.BooleanField(default=True)
    reason = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)
    class Meta:
        default_permissions=()

class TenantAdministrator(models.Model):
    id = models.BigAutoField(primary_key=True)
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    organization = models.ForeignKey("enterprise.Organization", on_delete=models.PROTECT, related_name="+")
    grant = models.OneToOneField("enterprise.UserScopeGrant", on_delete=models.PROTECT, related_name="+")
    appointed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    class Meta:
        default_permissions=()

class TenantSubscription(models.Model):
    id = models.BigAutoField(primary_key=True)
    organization = models.OneToOneField("enterprise.Organization", on_delete=models.PROTECT, related_name="+")
    state = models.CharField(max_length=16, choices=[("pending","Pending"),("demo","Demo"),("trial","Trial"),("active","Active"),("suspended","Suspended")], default="pending")
    plan = models.CharField(max_length=100, blank=True)
    reference = models.CharField(max_length=200, blank=True)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    updated_at = models.DateTimeField(auto_now=True)
    class Meta:
        default_permissions=()
        constraints=[models.CheckConstraint(condition=models.Q(state__in=["pending","demo","trial","active","suspended"]),name="mt1_subscription_state")]
