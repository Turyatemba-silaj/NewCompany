from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.http import Http404
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe
from . import services


@never_cache
@require_safe
@login_required
def overview(request):
    if not services.may_open(request.user):
        raise PermissionDenied('Administration workspace unavailable.')
    return render(request,'enterprise/administration/overview.html',{
        'administration_sections': services.workspace_sections(request.user),
        'active_model':'administration',
    })


@never_cache
@require_safe
@login_required
def section(request,section):
    if section not in services.BY_KEY:
        raise Http404('Unknown administration section.')
    headers,records=services.scoped_section(request.user,section)
    page=Paginator(records,50).get_page(request.GET.get('page',1))
    return render(request,'enterprise/administration/section.html',{
        'title':services.BY_KEY[section][1],
        'headers':headers,
        'management_url':services.management_url(request.user,section),
        'page':page,
        'administration_sections':services.workspace_sections(request.user),
        'active_model':'administration',
    })
