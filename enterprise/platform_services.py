"""MT.1 control plane. No generic role escalation; no tenant business writes."""
from contextlib import contextmanager
from contextvars import ContextVar
import re
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from enterprise.models import Organization, Branch, Department, EnterpriseRole, UserScopeGrant
from enterprise.platform_models import PlatformAuthority,TenantAdministrator,TenantSubscription
from enterprise.role_services import available_role_permissions
from enterprise.scope_services import validate_role,validate_scope,validate_period,overlapping_grants,validate_conflicts,grant_snapshot
from webroaster.models import AccessChangeLog

TENANT_ROLE="SECURE360 | System Administrator"
DEPARTMENTAL_ROLES=('SECURE360 | Administration Officer', 'SECURE360 | Branch Manager', 'SECURE360 | Cashier', 'SECURE360 | Client Services Officer', 'SECURE360 | Employee', 'SECURE360 | Finance Officer', 'SECURE360 | Fleet Manager', 'SECURE360 | Guard', 'SECURE360 | Head of Department', 'SECURE360 | Head of Finance', 'SECURE360 | Human Resources', 'SECURE360 | ICT Manager', 'SECURE360 | ICT Support Officer', 'SECURE360 | Internal Auditor', 'SECURE360 | Legal Officer', 'SECURE360 | Logistics Officer', 'SECURE360 | Marketing Manager', 'SECURE360 | Operations Manager', 'SECURE360 | Operations Officer', 'SECURE360 | Procurement Officer', 'SECURE360 | QHSE Manager', 'SECURE360 | QHSE Officer', 'SECURE360 | Regional Manager', 'SECURE360 | Secretary', 'SECURE360 | Supervisor')
# Explicit report checks from installed source; not generic model permission escalation.
REPORT_READS=frozenset(('banking.view_account', 'banking.view_entry', 'banking.view_payrollbankreconciliation', 'banking.view_payrollpaymentbatch', 'banking.view_payrollpaymentbatchline', 'banking.view_payrollrunline', 'banking.view_payrollworkflow', 'banking.view_statement', 'enterprise.view_branch', 'enterprise.view_department', 'enterprise.view_organization', 'webroaster.view_advance', 'webroaster.view_advancerecovery', 'webroaster.view_asset', 'webroaster.view_attendance', 'webroaster.view_client', 'webroaster.view_contract', 'webroaster.view_deployment', 'webroaster.view_disciplinary_action', 'webroaster.view_employee', 'webroaster.view_employeecompliancerecord', 'webroaster.view_expense', 'webroaster.view_finperiod', 'webroaster.view_goodsreceivednote', 'webroaster.view_incident', 'webroaster.view_invoice', 'webroaster.view_leave', 'webroaster.view_payment', 'webroaster.view_payrollperiod', 'webroaster.view_payrollrun', 'webroaster.view_position', 'webroaster.view_procurementrequisition', 'webroaster.view_purchaseorder', 'webroaster.view_salary', 'webroaster.view_site', 'webroaster.view_siteriskassessment', 'webroaster.view_supervisorvisit', 'webroaster.view_supplier', 'webroaster.view_supplierinvoice', 'webroaster.view_supplierpayment', 'webroaster.view_training'))
_SUPPORT=ContextVar("mt1_support",default=None)
def fail(condition,message):
    if not condition:raise ValidationError(message)
def txt(value,limit=200,minlen=1):
    s=str(value or "").strip();fail(minlen<=len(s)<=limit,"Invalid or missing value.");return s
def live_staff(user):
    return bool(getattr(user,"is_authenticated",False) and getattr(user,"pk",None) and get_user_model().objects.filter(pk=user.pk,is_active=True,is_staff=True,is_superuser=False).exists())
def platform(user):
    return live_staff(user) and PlatformAuthority.objects.filter(user_id=user.pk,active=True).exists() and not TenantAdministrator.objects.filter(user_id=user.pk,active=True).exists()
def tenant(user):
    if not live_staff(user) or PlatformAuthority.objects.filter(user_id=user.pk,active=True).exists():return None
    now=timezone.now()
    t=TenantAdministrator.objects.filter(user_id=user.pk,active=True,organization__is_active=True,grant__user_id=user.pk,grant__organization_id=models_F("organization_id"),grant__role__name=TENANT_ROLE,grant__role__enterprise_role__is_active=True,grant__is_active=True,
        grant__revoked_at__isnull=True,grant__revoked_by__isnull=True,grant__branch__isnull=True,grant__department__isnull=True,grant__valid_from__lte=now).filter(Q(grant__valid_until__isnull=True)|Q(grant__valid_until__gt=now)).select_related("organization","grant").first()
    if t and UserScopeGrant.objects.filter(user_id=user.pk,is_active=True).exclude(organization_id=t.organization_id).exists():return None
    return t
def models_F(name):
    from django.db.models import F
    return F(name)
def managed_kind(user):
    # Even disabled or malformed managed authority markers must not fall back to legacy routes.
    if not getattr(user,"is_authenticated",False) or not getattr(user,"pk",None):return None
    if PlatformAuthority.objects.filter(user_id=user.pk).exists():return "platform"
    if TenantAdministrator.objects.filter(user_id=user.pk).exists():return "tenant"
    return None
def require_platform(user):
    if not platform(user):raise PermissionDenied("Platform administration authority required.")
def require_tenant(user,org=None):
    t=tenant(user)
    if not t or (org is not None and t.organization_id!=org):raise PermissionDenied("Tenant administrator scope required.")
    return t
def audit(actor,action,org=None,subject=None,reason="",**extra):
    AccessChangeLog.objects.create(actor=actor,affected_user=subject,action=action,new_values={"organization_id":getattr(org,"pk",org),"reason":reason,**extra})
@contextmanager
def support_context(user,org,resource):
    require_platform(user)
    if not Organization.objects.filter(pk=org,is_active=True).exists():raise PermissionDenied("Active tenant required for reports.")
    audit(user,"mt1_support_view",org,resource=resource)
    token=_SUPPORT.set((user.pk,org))
    try:yield
    finally:_SUPPORT.reset(token)
def support_org(user):
    v=_SUPPORT.get()
    if v and v[0]==getattr(user,"pk",None) and platform(user):return v[1]
    return None
def support_read(user,org,permissions):
    return support_org(user)==org and bool(permissions) and set(permissions).issubset(REPORT_READS)
def role_for_tenant():
    r=EnterpriseRole.objects.select_related("group").get(group__name=TENANT_ROLE,is_active=True)
    validate_role(r)
    names={f"{a}.{c}" for a,c in r.permissions.values_list("content_type__app_label","codename")}
    fail(names and all(n.split(".")[1].startswith("view_") for n in names),"Tenant administrator profile must remain view-only.")
    fail(REPORT_READS.issubset(names),"Tenant administrator report profile incomplete.")
    fail("webroaster.view_finauditevidence" not in names,"Independent audit document permission must remain separate.")
    return r
def _make_grant(actor,target,org,role,reason,branch=None,department=None):
    """Restricted caller performs its own authority and target validation before this internal operation."""
    validate_role(role);validate_scope(org,branch,department)
    now=timezone.now();validate_period(now,None)
    overlap=overlapping_grants(target,org,branch,department,now,None)
    fail(not overlap.filter(role=role.group).exists(),"Overlapping role assignment.")
    validate_conflicts(role,overlap)
    g=UserScopeGrant(user=target,role=role.group,organization=org,branch=branch,department=department,valid_from=now,granted_by=actor,grant_reason=reason)
    g.full_clean();g.save()
    AccessChangeLog.objects.create(actor=actor,affected_user=target,affected_group=role.group,action="enterprise_grant_issue",new_values=grant_snapshot(g))
    return g
@transaction.atomic
def register_tenant(actor,name,code,reason):
    require_platform(actor);name=txt(name);code=txt(code,30).upper();reason=txt(reason,500,12)
    fail(re.fullmatch(r"[A-Z0-9_-]+",code) is not None,"Invalid tenant code.")
    fail(not Organization.objects.filter(code__iexact=code).exists(),"Tenant code already exists.")
    obj=Organization.objects.create(name=name,code=code,is_active=True)
    TenantSubscription.objects.create(organization=obj,state="pending",updated_by=actor)
    audit(actor,"mt1_tenant_create",obj,reason=reason)
    return obj
@transaction.atomic
def register_subscription(actor,org,state,plan,reference,reason):
    require_platform(actor)
    org=Organization.objects.select_for_update().get(pk=org)
    from enterprise.saas_services import subscribed
    fail(not subscribed(org.pk),"This tenant uses MT.5 subscription billing; use its lifecycle workspace.")
    fail(state in ("pending","demo","trial","active","suspended"),"Invalid subscription state.")
    plan=txt(plan,100,0);reference=txt(reference,200,0);reason=txt(reason,500,12)
    if state in ("trial","active"):fail(bool(plan and reference),"Record the actual plan and subscription evidence reference.")
    old=TenantSubscription.objects.filter(organization=org).first()
    previous=old.state if old else "unconfigured"
    obj,_=TenantSubscription.objects.update_or_create(organization=org,defaults={"state":state,"plan":plan,"reference":reference,"updated_by":actor})
    audit(actor,"mt1_subscription_record",org,reason=reason,previous=previous,state=state)
    return obj
@transaction.atomic
def appoint_tenant(actor,org,username,reason):
    require_platform(actor);reason=txt(reason,500,12)
    org=Organization.objects.select_for_update().get(pk=org,is_active=True)
    try:target=get_user_model().objects.select_for_update().get(username=txt(username,150),is_active=True,is_staff=True,is_superuser=False)
    except get_user_model().DoesNotExist:raise ValidationError("Select an existing active, non-superuser staff account.")
    fail(target.pk!=actor.pk,"Self-assignment is forbidden.")
    fail(not target.groups.exists() and not target.user_permissions.exists(),"Legacy global permissions must first be reconciled.")
    fail(not PlatformAuthority.objects.filter(user=target).exists() and not TenantAdministrator.objects.filter(user=target).exists(),"Account already has managed administration history.")
    fail(not UserScopeGrant.objects.filter(user=target,is_active=True).exists(),"Existing active scoped assignments require review.")
    fail(not TenantAdministrator.objects.filter(organization=org,active=True).exists(),"Tenant already has an administrator; replacement requires review.")
    subscription=TenantSubscription.objects.filter(organization=org,state__in=("trial","active","demo")).exists()
    from enterprise.saas_models import SaasAccount
    from enterprise.saas_services import status
    billing=SaasAccount.objects.filter(organization=org).first()
    if billing:subscription=status(billing)[0] in ("Trial","Active")
    fail(subscription,"Record a genuine trial, active subscription or demo status first.")
    if hasattr(target,"client_access"):fail(not target.client_access.exists(),"Client portal accounts cannot be appointed.")
    # Do not infer tenant ownership from an account name. If linked, require actual matching employee identity.
    from enterprise.models import EmployeeIdentity
    fail(not EmployeeIdentity.objects.filter(user=target).exclude(employee__organization=org).exists(),"Employee identity belongs to another tenant.")
    role=role_for_tenant()
    g=_make_grant(actor,target,org,role,reason)
    t=TenantAdministrator.objects.create(user=target,organization=org,grant=g,appointed_by=actor)
    audit(actor,"mt1_tenant_admin_appoint",org,subject=target,reason=reason,grant_id=g.pk)
    return t
@transaction.atomic
def appoint_department_role(actor,role_id,user_id,reason):
    t=require_tenant(actor);reason=txt(reason,500,12)
    org=Organization.objects.select_for_update().get(pk=t.organization_id,is_active=True)
    target=get_user_model().objects.select_for_update().get(pk=user_id,is_active=True,is_staff=True,is_superuser=False)
    fail(target.pk!=actor.pk,"Self-assignment is forbidden.")
    fail(not target.groups.exists() and not target.user_permissions.exists(),"Legacy global permissions require review.")
    fail(not PlatformAuthority.objects.filter(user=target).exists() and not TenantAdministrator.objects.filter(user=target).exists(),"Administrative roles are not delegable.")
    from enterprise.models import EmployeeIdentity
    fail(EmployeeIdentity.objects.filter(user=target,employee__organization=org,is_active=True,verified_at__isnull=False,revoked_at__isnull=True).exists(),"Active verified employee identity in this tenant required.")
    fail(not EmployeeIdentity.objects.filter(user=target,is_active=True).exclude(employee__organization=org).exists(),"Conflicting employee ownership.")
    fail(not UserScopeGrant.objects.filter(user=target,is_active=True).exclude(organization=org).exists(),"Other-tenant assignments require review.")
    role=EnterpriseRole.objects.select_for_update().get(pk=role_id,is_active=True)
    fail(role.group.name in DEPARTMENTAL_ROLES,"Administrative authority cannot be delegated.")
    # Existing active, validated enterprise role templates only; no global role editing.
    return _make_grant(actor,target,org,role,reason)
@transaction.atomic
def update_own_organization(actor,name,email,phone,address,reason):
    t=require_tenant(actor);reason=txt(reason,500,12)
    o=Organization.objects.select_for_update().get(pk=t.organization_id,is_active=True)
    old={"name":o.name,"email":o.email,"phone":o.phone,"address":o.address}
    o.name=txt(name,200);o.email=txt(email,254,0);o.phone=txt(phone,30,0);o.address=txt(address,2000,0)
    o.full_clean();o.save(update_fields=["name","email","phone","address","updated_at"])
    audit(actor,"mt1_tenant_profile_update",o,reason=reason,changed_fields=[k for k in old if old[k]!=getattr(o,k)])
    return o

@transaction.atomic
def create_and_appoint(actor,org,username,email,reason):
    require_platform(actor)
    from django.core.validators import validate_email
    from django.contrib.auth.validators import UnicodeUsernameValidator
    username=txt(username,150);email=txt(email,254);UnicodeUsernameValidator()(username);validate_email(email)
    U=get_user_model()
    fail(not U.objects.filter(Q(username__iexact=username)|Q(email__iexact=email)).exists(),"Account identifier or email already exists.")
    user=U.objects.create_user(username=username,email=email,password=None,is_staff=True,is_superuser=False,is_active=True)
    return appoint_tenant(actor,org,user.username,reason)

@transaction.atomic
def create_structure(actor,kind,code,name):
    t=require_tenant(actor);org=Organization.objects.select_for_update().get(pk=t.organization_id,is_active=True)
    code=txt(code,30).upper();fail(re.fullmatch(r"[A-Z0-9_-]+",code) is not None,"Invalid organizational code.")
    if kind=="branch":model=Branch;name=txt(name,150)
    elif kind=="department":model=Department;name=txt(name,150)
    else:raise ValidationError("Unsupported structure.")
    o=model(organization=org,code=code,name=name)
    o.full_clean();o.save()
    audit(actor,"mt1_structure_create",org,structure=kind,record_id=o.pk)
    return o
