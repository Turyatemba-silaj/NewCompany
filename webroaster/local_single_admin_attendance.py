"""Explicit local-only recording policy; never an EmployeeIdentity or delegation approval."""
import datetime as dt
from contextlib import contextmanager
from contextvars import ContextVar
import hashlib
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

POLICY_ENV = "SECURE360_LOCAL_SINGLE_ADMIN_POLICY"
SEAL_ENV = "SECURE360_LOCAL_SINGLE_ADMIN_SHA256"
SOURCE = "local_single_admin"
POLICY_KIND = "LOCAL_SINGLE_ADMIN_RECORDING_ONLY"
ROOT = r"D:\business\SECURE360"


@dataclass(frozen=True)
class LocalRecordingPolicy:
    policy_id: str
    work_date: dt.date
    valid_until: dt.datetime
    database_identifier: str
    seal: str


def parse_policy(raw, expected_sha, *, now, work_date):
    """Pure fail-closed policy parser; no framework or database dependency."""
    seal = hashlib.sha256(raw).hexdigest().upper()
    if not re.fullmatch(r"[A-Fa-f0-9]{64}", expected_sha or "") or seal != expected_sha.upper():
        raise ValueError("Policy SHA256 mismatch")
    if len(raw) > 8192:
        raise ValueError("Policy size invalid")
    p = json.loads(raw.decode("utf-8"))
    keys = {"kind", "policy_id", "user_id", "organization_id", "site_id", "work_date", "issued_at", "valid_until", "database_identifier", "reason"}
    if type(p) is not dict or set(p) != keys or p["kind"] != POLICY_KIND:
        raise ValueError("Policy schema invalid")
    if any(type(p[k]) is not int or p[k] != 1 for k in ("user_id", "organization_id", "site_id")):
        raise ValueError("Policy scope invalid")
    if not re.fullmatch(r"[0-9a-f]{32}", p["policy_id"]):
        raise ValueError("Policy identifier invalid")
    if not re.fullmatch(r"[0-9]{10,25}", p["database_identifier"]):
        raise ValueError("Database identifier invalid")
    if not isinstance(p["reason"], str) or not 8 <= len(p["reason"].strip()) <= 400:
        raise ValueError("Explicit owner reason required")
    issued = dt.datetime.fromisoformat(p["issued_at"])
    until = dt.datetime.fromisoformat(p["valid_until"])
    if issued.tzinfo is None or until.tzinfo is None or now.tzinfo is None:
        raise ValueError("Aware timestamps required")
    if not issued <= now < until or until - issued > dt.timedelta(hours=24):
        raise ValueError("Policy expired or invalid duration")
    if dt.date.fromisoformat(p["work_date"]) != work_date or work_date < dt.date(2026, 12, 28):
        raise ValueError("Work date outside policy")
    return LocalRecordingPolicy(p["policy_id"], work_date, until, p["database_identifier"], seal)


def is_direct_local_request(request):
    if request is None or request.method != "POST" or request.path != "/attendance/":
        return False
    if request.META.get("REMOTE_ADDR") != "127.0.0.1" or request.get_host() != "127.0.0.1:8000":
        return False
    return not any(key.startswith("HTTP_X_FORWARDED_") or key in ("HTTP_FORWARDED", "HTTP_X_REAL_IP") for key in request.META)


def locked_local_recording_authority(*, user, site, organization_id, work_date, request):
    from django.apps import apps
    from django.conf import settings
    from django.contrib.auth import get_user_model
    from django.core.exceptions import PermissionDenied
    from django.db import connection
    from django.db.models import Q
    from django.utils import timezone

    path, seal = os.environ.get(POLICY_ENV), os.environ.get(SEAL_ENV)
    if not path and not seal:
        return None
    # Do not change any other user's normal independent authorization path.
    if getattr(user, "pk", None) != 1:
        return None
    def require(ok):
        if not ok:
            raise PermissionDenied("Local single-administrator recording policy denied.")
    require(bool(path and seal) and os.name == "nt" and settings.DEBUG and connection.in_atomic_block)
    require(Path(settings.BASE_DIR).resolve() == Path(ROOT).resolve())
    require(is_direct_local_request(request) and getattr(request.user, "pk", None) == user.pk and getattr(user, "is_authenticated", False))
    require(organization_id == 1 and site.pk == 1 and site.status == "active" and work_date <= timezone.localdate())
    require("django.middleware.csrf.CsrfViewMiddleware" in settings.MIDDLEWARE)
    try:
        supplied = Path(path)
        expected_parent = Path.home().resolve() / "secure360_backups"
        resolved = supplied.resolve(strict=True)
        require(not supplied.is_symlink() and resolved.name == "local_recording_policy.json" and resolved.parent.parent == expected_parent and resolved.parent.name.startswith("http403_attendance_rca_3c_local_"))
        require(resolved.stat().st_size <= 8192)
        policy = parse_policy(resolved.read_bytes(), seal, now=timezone.now(), work_date=work_date)
    except (OSError, ValueError, TypeError, KeyError, OverflowError) as exc:
        raise PermissionDenied("Local single-administrator recording policy invalid or expired.") from None
    cfg = connection.settings_dict
    require(connection.vendor == "postgresql" and str(cfg.get("HOST", "")).lower() in ("127.0.0.1", "localhost", "::1") and str(cfg.get("NAME")) == "NewCompany" and str(cfg.get("PORT") or "5432") == "5432")
    with connection.cursor() as cur:
        cur.execute("SELECT current_database(), inet_server_addr()::text, inet_server_port(), system_identifier::text FROM pg_control_system()")
        db, addr, port, sid = cur.fetchone()
    require(db == "NewCompany" and addr == "127.0.0.1/32" and port == 5432 and sid == policy.database_identifier)
    actor = get_user_model().objects.select_for_update().filter(pk=1, username="admin", is_active=True, is_staff=True, is_superuser=True).first()
    require(actor is not None)
    Org = apps.get_model("enterprise", "Organization")
    Role = apps.get_model("enterprise", "EnterpriseRole")
    Grant = apps.get_model("enterprise", "UserScopeGrant")
    require(Org.objects.select_for_update().filter(pk=1, is_active=True).exists())
    require(Role.objects.select_for_update().filter(group_id=9, is_active=True).exists())
    now = timezone.now()
    require(Grant.objects.select_for_update().filter(pk=30, user_id=1, role_id=9, organization_id=1, is_active=True, branch__isnull=True, department__isnull=True, revoked_at__isnull=True, revoked_by__isnull=True, valid_from__lte=now).filter(Q(valid_until__isnull=True) | Q(valid_until__gt=now)).exists())
    # This is the actual authenticated platform administrator, not a verified employee.
    # No EmployeeIdentity, independent approval, or organization-wide permission is created.
    return actor, policy


# Only the already-authorized recording service may enter this request-local context.
# A caller-controlled attendance_source string by itself cannot defer payroll.
_PENDING_LOCAL_SAVE = ContextVar("secure360_local_pending_attendance_save", default=None)


@contextmanager
def pending_local_recording(policy, actor):
    from django.core.exceptions import PermissionDenied
    from django.db import connection
    from django.utils import timezone
    if policy is None:
        yield
        return
    if (not isinstance(policy, LocalRecordingPolicy) or getattr(actor, "pk", None) != 1
            or not connection.in_atomic_block or timezone.now() >= policy.valid_until
            or _PENDING_LOCAL_SAVE.get() is not None):
        raise PermissionDenied("Invalid local pending recording context.")
    token = _PENDING_LOCAL_SAVE.set((policy, actor.pk))
    try:
        yield
    finally:
        _PENDING_LOCAL_SAVE.reset(token)


def defer_local_pending_payroll_refresh(attendance):
    from django.core.exceptions import PermissionDenied
    from django.db import connection
    from django.utils import timezone
    active = _PENDING_LOCAL_SAVE.get()
    if active is None:
        return False
    policy, actor_id = active
    if (not connection.in_atomic_block or timezone.now() >= policy.valid_until
            or attendance.recorded_by_id != actor_id or attendance.site_id != 1
            or attendance.date != policy.work_date or attendance.attendance_source != SOURCE
            or attendance.verification_status != "pending"
            or attendance.verified_by_id is not None or attendance.verified_at is not None):
        raise PermissionDenied("Invalid local pending attendance for payroll deferral.")
    return True


def payroll_snapshot():
    """Bounded local acceptance guard. Keep business data unchanged until normal verification."""
    from django.apps import apps
    from django.core.exceptions import PermissionDenied
    from django.db import connection
    if not connection.in_atomic_block:
        raise PermissionDenied("Payroll snapshot requires the recording transaction.")
    result = {}
    for name in ("Salary", "PayrollPeriod", "PayrollRun", "PayrollDeduction"):
        model = apps.get_model("webroaster", name)
        # Ignore only automatic modification metadata, not financial values or row creation.
        fields = [f.attname for f in model._meta.concrete_fields if f.name != "updated_at" or not getattr(f, "auto_now", False)]
        rows = list(model._base_manager.select_for_update().order_by("pk").values_list(*fields)[:5001])
        if len(rows) > 5000:
            raise PermissionDenied("Local payroll guard exceeded the bounded row count.")
        result[name] = rows
    return result


def verify_payroll_unchanged(before):
    from django.core.exceptions import PermissionDenied
    if payroll_snapshot() != before:
        raise PermissionDenied("Pending local attendance would change protected payroll values; recording rolled back.")


def audit_recording(*, policy, actor, attendance, created):
    from django.apps import apps
    from django.core.exceptions import PermissionDenied
    if attendance.verification_status != "pending" or attendance.verified_by_id is not None or attendance.verified_at is not None or attendance.recorded_by_id != actor.pk or attendance.attendance_source != SOURCE:
        raise PermissionDenied("Local attendance provenance or verification state invalid.")
    Audit = apps.get_model("webroaster", "AuditLog")
    # A separate immutable recording audit event, linked to the actual record and policy.
    event_path = "/attendance/?local_policy=%s&record=%s&operation=%s" % (policy.policy_id, attendance.pk, "create" if created else "update")
    Audit.objects.create(user=actor, username=actor.get_username(), action="create", path=event_path, method="POST", status_code=302)
