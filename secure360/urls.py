
"""

URL configuration for SECURE360 project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/6.0/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from django.contrib import admin
from django.conf import settings
from django.conf.urls.static import static
from django.urls import include, path

urlpatterns = [
    path("enterprise/", include("enterprise.urls")),
    path("admin/", admin.site.urls),
    path("banking/", include("banking.urls")),
    path("", include("webroaster.urls")),
]

if settings.DEBUG or settings.IS_VERCEL_RUNTIME:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
    urlpatterns += static('/demo/', document_root=settings.MEDIA_ROOT / 'demo')


# SECURE360 C6.3 scoped operational endpoints.
from django.urls import path as s360_path
from webroaster import scoped_attendance_views as s360_attendance

urlpatterns = [
    s360_path(
        "secure/organizations/<int:organization_id>/attendance/<int:attendance_id>/verify/",
        s360_attendance.verify_attendance,
        name="s360_scoped_attendance_verify",
    ),
    s360_path(
        "secure/organizations/<int:organization_id>/hr/attendance/",
        s360_attendance.historical_hr_report,
        name="s360_historical_hr_report",
    ),
] + list(urlpatterns)


# AR_2C_2A_SCOPED_OPERATIONS_REGISTER
from django.urls import path as ar2c_operations_path
from webroaster.scoped_operations_register import (
    operations_register as ar2c_operations_register,
)

urlpatterns = [
    ar2c_operations_path(
        "operations/secure-register/<str:resource>/",
        ar2c_operations_register,
        name="ar2c_operations_register",
    ),
] + urlpatterns


# SECURE360 ADM.1 - scoped administration workspace
from django.urls import include as s360_adm_include, path as s360_adm_path
urlpatterns = [s360_adm_path("administration/", s360_adm_include("enterprise.administration.urls"))] + urlpatterns

# Executive Management consolidated reporting (read-only).
from django.urls import path as s360_exec_path
from webroaster.executive_management_report import consolidated_report
urlpatterns = [s360_exec_path("executive-management/consolidated-report/", consolidated_report, name="s360_executive_report")] + urlpatterns

# Scoped Finance and Accounting reporting suite
from webroaster.integrated_financial_reports import financial_reports as s360_integrated_financial_reports
urlpatterns = [s360_exec_path("finance/integrated-reports/", s360_integrated_financial_reports, name="s360_integrated_financial_reports")] + urlpatterns

# FIN.1 accounting ledger
from webroaster.fin1_views import ledger as fin1_ledger
urlpatterns = [path("finance/general-ledger/", fin1_ledger, name="s360_fin1")] + urlpatterns

# MT.1 platform/tenant administration workspace
from enterprise.platform_urls import urlpatterns as mt1_patterns
urlpatterns = list(mt1_patterns) + urlpatterns
