"""Read-only administration projections over existing enterprise authorization."""
from django.apps import apps
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from enterprise import scoped_queries as scope
from enterprise import tenant_queries

SECTIONS = (
    ('organizations', 'Company profiles', 'enterprise.view_organization', 'Organization configuration and company structures.'),
    ('branches', 'Branches and head office', 'enterprise.view_branch', 'Registered offices and branch structures.'),
    ('regions', 'Regional structure', 'enterprise.view_branch', 'Regions represented by authorized branches.'),
    ('departments', 'Departments', 'enterprise.view_department', 'Departmental structures and responsibilities.'),
    ('positions', 'Job positions and designations', 'webroaster.view_position', 'Organization-owned job-position records.'),
    ('assignments', 'Employee assignments', 'webroaster.view_employee', 'Current authorized branch and department assignments.'),
)
BY_KEY = {x[0]: x for x in SECTIONS}


def active(user):
    return bool(getattr(user, 'is_authenticated', False) and getattr(user, 'is_active', False))


def may_open(user):
    # The ADM department must itself be visible under the existing scope policy.
    return active(user) and scope.scoped_departments(user).filter(code__iexact='ADM').exists()


def allowed(user, permission):
    return active(user) and scope.eligible_grants(user, permission).exists()


def workspace_sections(user):
    if not may_open(user):
        return []
    return [dict(key=k, title=t, description=d, url=reverse('secure360_administration:section', kwargs={'section': k}))
            for k,t,p,d in SECTIONS if allowed(user,p)]


def workspace_url(user):
    if not may_open(user):
        return ''
    return reverse('secure360_administration:overview')


def _field(model, names):
    fields={f.name for f in model._meta.concrete_fields if not f.is_relation}
    return next((x for x in names if x in fields), None)


def scoped_section(user, section):
    if not may_open(user) or section not in BY_KEY or not allowed(user,BY_KEY[section][2]):
        raise PermissionDenied('Administration section unavailable.')
    # No unscoped manager fallback is permitted. Each query originates in the
    # existing tenant/scoped query service. Read-only data projections only.
    if section == 'organizations':
        qs=scope.scoped_organizations(user).order_by('name','pk')
        return ('Code','Company'), qs.values_list('code','name')
    if section == 'branches':
        qs=scope.scoped_branches(user).order_by('organization_id','name','pk')
        return ('Code','Branch','Organization','Head office'), qs.values_list('code','name','organization__name','is_headquarters')
    if section == 'regions':
        qs=scope.scoped_branches(user).exclude(region__isnull=True)
        region=apps.get_model('webroaster','Region')
        label=_field(region,('region_name','name','title'))
        if not label:
            raise PermissionDenied('Regional label contract unavailable.')
        return ('Region','Organization'), qs.order_by('region__'+label,'organization_id').values_list('region__'+label,'organization__name').distinct()
    if section == 'departments':
        qs=scope.scoped_departments(user).order_by('organization_id','name','pk')
        return ('Code','Department','Organization'), qs.values_list('code','name','organization__name')
    if section == 'positions':
        model=apps.get_model('webroaster','Position')
        label=_field(model,('position_name','name','title','position_title','designation','position'))
        if not label:
            raise PermissionDenied('Position label contract unavailable.')
        qs=tenant_queries.scoped_business_queryset(user=user,model=model,action='view').order_by('organization_id',label,'pk')
        return ('Job position','Organization'), qs.values_list(label,'organization__name')
    if section == 'assignments':
        qs=scope.scoped_employee_assignments(user).order_by('branch_id','department_id','employee_id','pk')
        return ('Employee record ID','Branch','Department','Effective from'), qs.values_list('employee_id','branch__name','department__name','start_date')
    raise PermissionDenied('Administration section unavailable.')


def management_url(user, section):
    """Link to the existing management entry points; no new write authority."""
    from django.urls import NoReverseMatch
    if not may_open(user) or section not in BY_KEY or not allowed(user, BY_KEY[section][2]):
        return ''
    # Legacy enterprise management views retain their own authorization gates.
    # No management link is displayed to a user outside their admin profile.
    if not getattr(user,'is_staff',False) or not getattr(user,'is_superuser',False):
        return ''
    targets={
        'organizations':('enterprise:records',('organizations',)),
        'branches':('enterprise:records',('branches',)),
        'departments':('enterprise:records',('departments',)),
        'assignments':('enterprise:employee_assignments',()),
        'positions':('webroaster:list',('positions',)),
    }
    if section not in targets:return ''
    name,args=targets[section]
    try:return reverse(name,args=args)
    except NoReverseMatch:return ''
