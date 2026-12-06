import csv
import io
import re
import zipfile
from collections import defaultdict
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from xml.etree import ElementTree as ET

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.mail import send_mail
from django.db import transaction
from django.db.models import F, Q
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from .access import can_access_model, require_model_access, require_view_access
from .client_notifications import notify_expiring_contracts
from .forms_operations import DutyRosterExportForm, DutyRosterUploadForm, IncidentGuardsOnDutyMixin, IncidentManagementForm, SupervisorDutyChecklistForm
from .models import (
    Asset,
    AssetAssignment,
    Attendance,
    ClientUserAccess,
    Expense,
    Client,
    Contract,
    Deployment,
    DeploymentArea,
    Employee,
    Incident,
    IncidentNotification,
    Invoice,
    Paymee,
    Payment,
    RosterAssignment,
    PatrolRoute,
    PatrolSession,
    Salary,
    Shift,
    Site,
    SupervisorVisit,
)
from .views import AssetStockGroup, asset_stock_groups, render_page


def attendance_query(request):
    require_model_access(request, "attendance")

    employee_number = request.GET.get("employee_number", "").strip()
    start_date = request.GET.get("start_date", "").strip()
    end_date = request.GET.get("end_date", "").strip()
    query_errors = []
    parsed_start_date = None
    parsed_end_date = None
    report_rows = []
    submitted = request.GET.get("run") == "1"

    if submitted:
        if start_date:
            try:
                parsed_start_date = date.fromisoformat(start_date)
            except ValueError:
                query_errors.append("Enter a valid start date.")
        if end_date:
            try:
                parsed_end_date = date.fromisoformat(end_date)
            except ValueError:
                query_errors.append("Enter a valid end date.")
        if parsed_start_date and parsed_end_date and parsed_start_date > parsed_end_date:
            query_errors.append("The start date must be on or before the end date.")

        attendances = Attendance.objects.select_related(
            "site",
            "shift",
            "scheduled_guard",
            "attended_guard",
            "verified_by",
            "recorded_by",
        ).order_by("-date", "site__site_name", "shift__shift_type", "scheduled_guard__employee_number")
        if employee_number:
            attendances = attendances.filter(
                Q(scheduled_guard__employee_number__icontains=employee_number)
                | Q(attended_guard__employee_number__icontains=employee_number)
            )
        if parsed_start_date:
            attendances = attendances.filter(date__gte=parsed_start_date)
        if parsed_end_date:
            attendances = attendances.filter(date__lte=parsed_end_date)

        if not query_errors:
            report_rows = list(attendances)
            if request.GET.get("export") == "csv":
                response = HttpResponse(content_type="text/csv; charset=utf-8")
                response["Content-Disposition"] = 'attachment; filename="attendance-query.csv"'
                writer = csv.writer(response)
                writer.writerow(
                    [
                        "Date scheduled",
                        "Site scheduled",
                        "Scheduled employee",
                        "Shift type",
                        "Attendance",
                        "Replacement",
                        "Recorded by",
                        "Date recorded",
                    ]
                )
                for attendance in report_rows:
                    replacement = (
                        str(attendance.attended_guard)
                        if attendance.attended_guard_id
                        and attendance.scheduled_guard_id != attendance.attended_guard_id
                        else "NONE"
                    )
                    attendance_label = (
                        str(attendance.attended_guard)
                        if attendance.present and attendance.attended_guard_id
                        else attendance.reason or "Absent"
                    )
                    writer.writerow(
                        [
                            attendance.date,
                            attendance.site or "-",
                            attendance.scheduled_guard or "-",
                            attendance.shift.get_shift_type_display() if attendance.shift_id else "-",
                            attendance_label,
                            replacement,
                            attendance.recorded_by.get_username() if attendance.recorded_by_id else "-",
                            timezone.localtime(attendance.created_at).strftime("%Y-%m-%d %H:%M:%S"),
                        ]
                    )
                return response

    context = {
        "title": "Attendance Query",
        "employee_number": employee_number,
        "start_date": start_date,
        "end_date": end_date,
        "query_errors": query_errors,
        "report_rows": report_rows,
        "submitted": submitted,
        "total_records": len(report_rows),
        "export_query": request.GET.urlencode(),
    }
    return render_page(request, "webroaster/attendance_query.html", context, "attendance")


def get_incident_authority_recipients():
    recipients = []

    supervisors = Employee.objects.filter(status="active", role="supervisor")
    for employee in supervisors:
        recipients.append((employee, "Supervisor"))

    managers = Employee.objects.filter(status="active", role="manager")
    for employee in managers:
        recipients.append((employee, "Manager"))

    hr_staff = Employee.objects.filter(status="active", department="hr")
    for employee in hr_staff:
        recipients.append((employee, "Human Resource"))

    seen = set()
    unique_recipients = []
    for employee, authority_group in recipients:
        key = (employee.pk, authority_group)
        if key not in seen:
            seen.add(key)
            unique_recipients.append((employee, authority_group))
    return unique_recipients


def build_incident_notification_message(incident):
    return (
        f"Incident alert: {incident.get_incident_type_display()} at {incident.site}. "
        f"Severity: {incident.get_severity_level_display()}. "
        f"Date: {incident.date_time}. Reported by: {incident.reported_by}."
    )


def deliver_incident_notification(notification):
    if not notification.recipient.email:
        notification.status = "pending"
        notification.delivery_note = "Recipient has no email address."
        notification.save(update_fields=["status", "delivery_note", "updated_at"])
        return

    if not getattr(settings, "EMAIL_HOST", "") or "console.EmailBackend" in getattr(settings, "EMAIL_BACKEND", ""):
        notification.status = "pending"
        notification.delivery_note = "SMTP email is not configured; notification was not sent to an inbox."
        notification.notified_at = timezone.now()
        notification.save(update_fields=["status", "delivery_note", "notified_at", "updated_at"])
        return

    try:
        send_mail(
            subject=f"Incident alert: {notification.incident.get_severity_level_display()}",
            message=notification.message,
            from_email=getattr(settings, "DEFAULT_FROM_EMAIL", None),
            recipient_list=[notification.recipient.email],
            fail_silently=False,
        )
        notification.status = "sent"
        notification.delivery_note = "Email notification sent."
    except Exception as exc:
        notification.status = "failed"
        notification.delivery_note = str(exc)[:255]
    notification.notified_at = timezone.now()
    notification.save(update_fields=["status", "delivery_note", "notified_at", "updated_at"])


def send_incident_notifications(incident):
    recipients = get_incident_authority_recipients()
    if not recipients:
        return {
            "total_recipients": 0,
            "sent_count": 0,
            "failed_count": 0,
            "pending_count": 0,
            "results": [],
        }

    message = build_incident_notification_message(incident)
    if incident.status == "reported":
        incident.status = "notified"
    incident.notification_summary = f"Authorities notified on {timezone.now().strftime('%Y-%m-%d %H:%M')}."
    incident.save(update_fields=["status", "notification_summary", "updated_at"])

    results = []
    for employee, authority_group in recipients:
        notification, created = IncidentNotification.objects.get_or_create(
            incident=incident,
            recipient=employee,
            authority_group=authority_group,
            defaults={"message": message, "status": "pending"},
        )
        if not created:
            notification.message = message
            notification.status = "pending"
            notification.delivery_note = ""
            notification.save(update_fields=["message", "status", "delivery_note", "updated_at"])
        deliver_incident_notification(notification)
        results.append(
            {
                "recipient_id": employee.pk,
                "recipient": str(employee),
                "email": employee.email,
                "authority_group": authority_group,
                "status": notification.status,
                "delivery_note": notification.delivery_note,
                "notified_at": notification.notified_at.isoformat() if notification.notified_at else None,
            }
        )

    return {
        "total_recipients": len(results),
        "sent_count": sum(1 for result in results if result["status"] == "sent"),
        "failed_count": sum(1 for result in results if result["status"] == "failed"),
        "pending_count": sum(1 for result in results if result["status"] == "pending"),
        "results": results,
    }


def relief_guard_capacity(required_count):
    return required_count + 1 if required_count > 0 else 0


def rotating_scheduled_guards(guards, required_count, work_date, cycle_start):
    if required_count <= 0:
        return []
    guards = list(guards)
    if len(guards) <= required_count:
        return guards[:required_count]
    if not work_date or not cycle_start:
        return guards[:required_count]

    days_elapsed = max((work_date - cycle_start).days, 0)
    rotation_index = days_elapsed % len(guards)
    rotated_guards = guards[rotation_index:] + guards[:rotation_index]
    return rotated_guards[:required_count]


def rotating_available_guards(guards, required_count, work_date, cycle_start, excluded_guard_ids=None):
    excluded_guard_ids = set(excluded_guard_ids or [])
    available_guards = [guard for guard in guards if guard.pk not in excluded_guard_ids]
    return rotating_scheduled_guards(available_guards, required_count, work_date, cycle_start)

def deployment_shift_guards(deployment, shift_type):
    if not deployment or not deployment.pk:
        return []
    if shift_type == "day":
        return list(deployment.day_guards.filter(status="active").order_by("employee_number", "first_name", "last_name"))
    if shift_type == "night":
        return list(deployment.night_guards.filter(status="active").order_by("employee_number", "first_name", "last_name"))
    return []

def site_roster_staff(site, work_date):
    if not site or not work_date:
        return []

    assigned_staff = site.guards.filter(
        role__in=("guard", "supervisor"),
        status="active",
    )
    active_deployments = site.deployments.filter(
        status="active",
        start_date__lte=work_date,
    ).filter(Q(end_date__isnull=True) | Q(end_date__gte=work_date))
    deployment_day_staff = Employee.objects.filter(
        day_shift_deployments__in=active_deployments,
        role__in=("guard", "supervisor"),
        status="active",
    )
    deployment_night_staff = Employee.objects.filter(
        night_shift_deployments__in=active_deployments,
        role__in=("guard", "supervisor"),
        status="active",
    )
    area_staff = Employee.objects.none()
    area_regions = site.deployment_area_regions()
    if area_regions.exists():
        area_staff = Employee.objects.filter(
            role__in=("guard", "supervisor"),
            status="active",
            deployment_areas__region__in=area_regions,
            deployment_areas__status="active",
            deployment_areas__start_date__lte=work_date,
        ).filter(
            Q(deployment_areas__end_date__isnull=True) | Q(deployment_areas__end_date__gte=work_date)
        )
    return list(
        (assigned_staff | area_staff | deployment_day_staff | deployment_night_staff).distinct().order_by("employee_number", "first_name", "last_name")
    )

def load_site_scheduled_guards(site, required_count, work_date):
    if required_count <= 0 or not site or not site.region_id or not work_date:
        return 0
    required_count = relief_guard_capacity(required_count)
    assigned_count = site.guards.filter(role__in=("guard", "supervisor"), status="active").count()
    if assigned_count >= required_count:
        return 0

    needed = required_count - assigned_count
    assigned_elsewhere = Employee.objects.filter(
        assigned_sites__isnull=False,
        is_reliever=False,
    ).exclude(assigned_sites=site)
    area_regions = site.deployment_area_regions()
    available_guards = Employee.objects.none()
    if area_regions.exists():
        available_guards = (
            Employee.objects.filter(
                role__in=("guard", "supervisor"),
                status="active",
                deployment_areas__region__in=area_regions,
                deployment_areas__status="active",
                deployment_areas__start_date__lte=work_date,
            )
            .filter(Q(deployment_areas__end_date__isnull=True) | Q(deployment_areas__end_date__gte=work_date))
            .exclude(pk__in=assigned_elsewhere.values("pk"))
            .exclude(assigned_sites=site)
            .distinct()
            .order_by("employee_number", "first_name", "last_name")[:needed]
        )
    guards_to_add = list(available_guards)
    if guards_to_add:
        site.guards.add(*guards_to_add)
    return len(guards_to_add)

def csv_value(row, *names):
    for name in names:
        value = row.get(name) or row.get(name.lower()) or row.get(name.upper())
        if value not in (None, ""):
            return str(value).strip()
    return ""


def normalize_header(value):
    return str(value or "").strip().lower().replace("_", " ")


def parse_roster_date(value):
    clean_value = str(value or "").strip()
    clean_value = re.sub(r"(?<=\d)(st|nd|rd|th)\b", "", clean_value, flags=re.IGNORECASE)
    clean_value = re.sub(r"(?<=[A-Za-z])(?=\d)", " ", clean_value)
    clean_value = re.sub(r"(?<=\d)(?=[A-Za-z])", " ", clean_value)
    for fmt in ("%Y-%m-%d", "%Y.%m.%d", "%d/%m/%Y", "%d/%m/%y", "%d-%m-%Y", "%d-%m-%y", "%d %m %Y", "%d %m %y", "%d %b %Y", "%d %B %Y", "%d-%b-%Y", "%d-%B-%Y"):
        try:
            return datetime.strptime(clean_value, fmt).date()
        except ValueError:
            continue
    raise ValueError(f"Invalid date '{value}'. Use YYYY-MM-DD.")


def parse_roster_time(value, default):
    if not value:
        return default
    clean_value = value.lower().replace("hrs", "").replace(" ", "").strip()
    for fmt in ("%H:%M", "%H%M"):
        try:
            return datetime.strptime(clean_value, fmt).time()
        except ValueError:
            continue
    raise ValueError(f"Invalid time '{value}'. Use HH:MM or 0700.")


def parse_scheduled_period(rows):
    date_pattern = r"\d{4}[-.]\d{2}[-.]\d{2}|\d{1,2}[-/]\d{1,2}[-/]\d{2,4}"
    for row in rows:
        line = " ".join(cell.strip() for cell in row if cell.strip())
        if "scheduled period" in line.lower():
            matches = re.findall(date_pattern, line)
            if len(matches) >= 2:
                return parse_roster_date(matches[0]), parse_roster_date(matches[1])
            _, _, period_text = line.partition(":")
            start_text, _, end_text = period_text.strip().partition(" to ")
            return parse_roster_date(start_text.strip()), parse_roster_date(end_text.strip())
    return None, None


def infer_site_name_from_matrix(rows):
    for row in rows[:8]:
        line = " ".join(cell.strip() for cell in row if cell.strip())
        if "site roster for" in line.lower():
            _, _, site_text = line.partition("Site Roster for")
            site_text = site_text.strip()
            if ":" in site_text:
                site_text = site_text.split(":", 1)[1].strip()
            return site_text
    return ""


def find_site_by_name(site_name):
    if not site_name:
        raise ValueError("Select a site or include a recognizable site name in the roster heading.")
    exact_code = Site.objects.filter(site_code__iexact=site_name).first()
    if exact_code:
        return exact_code
    exact = Site.objects.filter(site_name__iexact=site_name).first()
    if exact:
        return exact
    contains = Site.objects.filter(site_name__icontains=site_name).first()
    if contains:
        return contains
    raise ValueError(f"Site '{site_name}' was not found.")


def get_roster_site(row, selected_site):
    if selected_site:
        return selected_site
    site_id = csv_value(row, "site_id", "site")
    site_name = csv_value(row, "site_name")
    if site_id.isdigit():
        return Site.objects.get(pk=site_id)
    if site_name:
        return find_site_by_name(site_name)
    if site_id:
        return find_site_by_name(site_id)
    raise ValueError("Provide a site on the form or include site_id/site_name in the CSV.")


def get_roster_guard(row):
    guard_id = csv_value(row, "guard_id", "guard", "pers no", "pers_no", "emp id", "emp_id")
    employee_id = csv_value(row, "employee_id", "emp id", "emp_id")
    employee_name = csv_value(row, "employee_name", "guard_name", "scheduled_guard", "name", "emp name", "emp_name")
    if guard_id.isdigit():
        employee = Employee.objects.filter(pk=guard_id, role="guard").first()
        if employee:
            return employee
    if employee_id.isdigit():
        return Employee.objects.get(pk=employee_id, role="guard")
    if employee_name:
        normalized_name = " ".join(employee_name.casefold().split())
        normalized_guard_id = guard_id.casefold()
        if normalized_name == "shortage guard":
            return None
        if normalized_name == "shortage" and normalized_guard_id in ("", "zz", "shortage"):
            return None
        parts = employee_name.split()
        if len(parts) >= 2:
            return Employee.objects.get(
                role="guard",
                first_name__iexact=parts[0],
                last_name__iexact=" ".join(parts[1:]),
            )
    raise ValueError("Include guard_id, employee_id, or employee_name in the CSV.")


def is_xlsx_upload(uploaded_file):
    name = (getattr(uploaded_file, "name", "") or "").lower()
    content_type = (getattr(uploaded_file, "content_type", "") or "").lower()
    return name.endswith(".xlsx") or "spreadsheetml" in content_type


def xlsx_column_index(cell_ref):
    column_letters = re.sub(r"\d", "", cell_ref or "")
    index = 0
    for letter in column_letters:
        index = index * 26 + (ord(letter.upper()) - ord("A") + 1)
    return max(index - 1, 0)


def read_xlsx_shared_strings(archive):
    try:
        xml_data = archive.read("xl/sharedStrings.xml")
    except KeyError:
        return []
    root = ET.fromstring(xml_data)
    namespace = {"x": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    strings = []
    for item in root.findall("x:si", namespace):
        parts = [node.text or "" for node in item.findall(".//x:t", namespace)]
        strings.append("".join(parts))
    return strings


def read_xlsx_rows(raw_data):
    with zipfile.ZipFile(io.BytesIO(raw_data)) as archive:
        shared_strings = read_xlsx_shared_strings(archive)
        worksheet_name = "xl/worksheets/sheet1.xml"
        try:
            xml_data = archive.read(worksheet_name)
        except KeyError as exc:
            raise ValueError("The uploaded workbook does not contain a first worksheet.") from exc

    root = ET.fromstring(xml_data)
    namespace = {"x": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    rows = []
    for row_node in root.findall(".//x:sheetData/x:row", namespace):
        row_values = []
        for cell in row_node.findall("x:c", namespace):
            column_index = xlsx_column_index(cell.attrib.get("r", ""))
            while len(row_values) < column_index:
                row_values.append("")

            cell_type = cell.attrib.get("t")
            value_node = cell.find("x:v", namespace)
            inline_node = cell.find("x:is/x:t", namespace)
            value = ""
            if cell_type == "s" and value_node is not None:
                shared_index = int(value_node.text or 0)
                value = shared_strings[shared_index] if shared_index < len(shared_strings) else ""
            elif inline_node is not None:
                value = inline_node.text or ""
            elif value_node is not None:
                value = value_node.text or ""
            row_values.append(str(value).strip())
        rows.append(row_values)
    return rows

def decode_roster_file(raw_data):
    for encoding in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            return raw_data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw_data.decode("latin-1", errors="replace")

def detect_roster_dialect(decoded_file):
    sample = decoded_file[:2048]
    try:
        return csv.Sniffer().sniff(sample, delimiters=",\t;")
    except csv.Error:
        if "\t" in sample:
            return csv.excel_tab
        return csv.excel


def matrix_column_date(header, period_start, period_end):
    if not period_start or not period_end:
        return None
    clean_header = str(header or "").strip()
    if not clean_header:
        return None

    try:
        parsed_date = parse_roster_date(clean_header)
        if period_start <= parsed_date <= period_end:
            return parsed_date
    except ValueError:
        pass

    if re.fullmatch(r"\d+(\.0+)?", clean_header):
        number = int(float(clean_header))
        if number > 31:
            excel_date = datetime(1899, 12, 30).date() + timezone.timedelta(days=number)
            if period_start <= excel_date <= period_end:
                return excel_date

    candidates = []
    if "/" in clean_header:
        candidates.extend(re.findall(r"\d{1,2}", clean_header.split("/", 1)[1]))
    candidates.extend(re.findall(r"\d{1,2}", clean_header))
    seen = set()
    for candidate in candidates:
        day = int(candidate)
        if day in seen:
            continue
        seen.add(day)
        cursor = period_start
        while cursor <= period_end:
            if cursor.day == day:
                return cursor
            cursor += timezone.timedelta(days=1)
    return None


def attach_guard_to_site(site, guard):
    if not guard or site.guards.filter(pk=guard.pk).exists():
        return
    relief_guard_capacity = site.number_of_guards + 1 if site.number_of_guards > 0 else 0
    if site.guards.count() >= relief_guard_capacity:
        raise ValueError(f"{site} already has the required guards plus one relief guard.")
    site.guards.add(guard)

def create_roster_deployment(site, guard, shift_date, shift_type, shift=None, end_date=None):
    if guard:
        site.guards.add(guard)
        if site.region_id:
            DeploymentArea.objects.get_or_create(
                employee=guard,
                region=site.region,
                start_date=shift_date,
                defaults={"status": "active"},
            )
    if not shift:
        default_start = time(7, 0) if shift_type == "day" else time(18, 0)
        default_end = time(18, 0) if shift_type == "day" else time(7, 0)
        shift, _ = Shift.objects.get_or_create(
            start_time=default_start,
            end_time=default_end,
            defaults={"hours_per_shift": 0},
        )
    deployment, _created = Deployment.objects.get_or_create(
        client=site.client,
        site=site,
        shift=shift,
        start_date=shift_date,
        end_date=end_date or shift_date,
        status="active",
        defaults={"shift_coverage": shift_type},
    )
    if deployment.shift_coverage != shift_type:
        deployment.shift_coverage = shift_type
        deployment.save()
    if guard:
        guard_relation = deployment.day_guards if shift_type == "day" else deployment.night_guards
        guard_relation.add(guard)
    deployment.sync_operational_plan()


def import_matrix_roster(rows, selected_site):
    period_start, period_end = parse_scheduled_period(rows)
    if not period_start or not period_end:
        raise ValueError("Scheduled Period row was not found.")

    site = selected_site or find_site_by_name(infer_site_name_from_matrix(rows))
    header_index = None
    header = []
    for index, row in enumerate(rows):
        normalized = [normalize_header(cell) for cell in row]
        if "pers no" in normalized and "name" in normalized:
            header_index = index
            header = row
            break
    if header_index is None:
        raise ValueError("Pers No / Name header row was not found.")

    normalized_header = [normalize_header(cell) for cell in header]
    pers_index = normalized_header.index("pers no")
    name_index = normalized_header.index("name")
    date_columns = []
    for index, label in enumerate(header):
        shift_date = matrix_column_date(str(label).strip(), period_start, period_end)
        if shift_date:
            date_columns.append((index, shift_date))

    saved_count = 0
    for row_number, row in enumerate(rows[header_index + 1 :], start=header_index + 2):
        if not any(cell.strip() for cell in row):
            continue
        row += [""] * (len(header) - len(row))
        guard_name = row[name_index].strip()
        pers_no = row[pers_index].strip()
        if not guard_name:
            continue
        guard = get_roster_guard({"pers no": pers_no, "name": guard_name})
        for column_index, shift_date in date_columns:
            marker = row[column_index].strip().upper()
            if marker in ("", "O", "OFF", "R"):
                continue
            if marker == "D":
                shift_type = "day"
            elif marker == "N":
                shift_type = "night"
            else:
                raise ValueError(f"CSV row {row_number}: unknown duty marker '{marker}'. Use D, N, or O.")
            create_roster_deployment(site, guard, shift_date, shift_type)
            saved_count += 1
    return saved_count


def import_area_matrix_roster(rows, selected_area):
    section_starts = []
    for index, row in enumerate(rows):
        line = " ".join(cell.strip() for cell in row if cell.strip())
        if "site roster for" in line.casefold():
            section_starts.append(index)
    if not section_starts:
        raise ValueError("Each deployment-area roster block must include its site code in the Site Roster heading.")

    saved_count = 0
    for index, section_start in enumerate(section_starts):
        section_end = section_starts[index + 1] if index + 1 < len(section_starts) else len(rows)
        section = rows[section_start:section_end]
        site_name = infer_site_name_from_matrix(section)
        site = find_site_by_name(site_name)
        if site.region_id != selected_area.pk:
            raise ValueError(f"{site} is not in the selected deployment area.")
        if not is_matrix_roster(section):
            raise ValueError(f"The roster section for {site} is missing its Pers No / Name table.")
        saved_count += import_matrix_roster(section, site)
    return saved_count


def import_flat_roster(decoded_file, selected_site, selected_area=None):
    reader = csv.DictReader(io.StringIO(decoded_file, newline=""), dialect=detect_roster_dialect(decoded_file))
    saved_count = 0
    line_number = 1
    for line_number, row in enumerate(reader, start=2):
        off_value = csv_value(row, "off", "day_off")
        if off_value.lower() in ("1", "yes", "true", "off", "o"):
            continue

        site = get_roster_site(row, selected_site)
        if selected_area and site.region_id != selected_area.pk:
            raise ValueError(f"{site} is not in the selected deployment area.")
        guard = get_roster_guard(row)
        shift_date = parse_roster_date(csv_value(row, "shift_date", "date", "duty_date", "start_date"))
        end_date_value = csv_value(row, "end_date", "deployment_end_date")
        end_date = parse_roster_date(end_date_value) if end_date_value else shift_date
        shift_type = csv_value(row, "shift_type").lower()
        if shift_type in ("d", "day"):
            shift_type = "day"
        elif shift_type in ("n", "night"):
            shift_type = "night"
        else:
            shift_type = "day"

        default_start = time(7, 0) if shift_type == "day" else time(18, 0)
        default_end = time(18, 0) if shift_type == "day" else time(7, 0)
        start_time = parse_roster_time(csv_value(row, "start_time"), default_start)
        end_time = parse_roster_time(csv_value(row, "end_time"), default_end)
        shift, _ = Shift.objects.get_or_create(
            start_time=start_time,
            end_time=end_time,
            defaults={"hours_per_shift": 0},
        )
        create_roster_deployment(
            site,
            guard,
            shift_date,
            shift_type,
            shift=shift,
            end_date=end_date,
        )
        saved_count += 1
    return saved_count, line_number


def roster_period_dates(period_start, period_end):
    dates = []
    cursor = period_start
    while cursor <= period_end:
        dates.append(cursor)
        cursor += timezone.timedelta(days=1)
    return dates


def roster_day_label(work_date):
    day_labels = ["Mo", "Tu", "We", "Th", "Fr", "Sa", "Su"]
    return f"{day_labels[work_date.weekday()]}/{work_date.day:02d}"


def export_roster_staff(site, period_start, period_end):
    return list(
        site.guards.filter(
            role="guard",
            status="active",
        ).order_by("employee_number", "first_name", "last_name")
    )

def employee_roster_name(employee):
    return f"{employee.first_name} {employee.last_name}".strip()


def monthly_roster_assignments(site, period_start, period_end):
    first_week = period_start - timedelta(days=period_start.weekday())
    last_week = period_end + timedelta(days=6 - period_end.weekday())
    schedule_dates = roster_period_dates(first_week, last_week)
    sites = list(
        Site.objects.filter(status="active")
        .prefetch_related("guards")
        .order_by("site_id")
    )
    if site.pk not in {roster_site.pk for roster_site in sites}:
        sites.append(Site.objects.prefetch_related("guards").get(pk=site.pk))

    site_guards = {
        roster_site.pk: [
            guard
            for guard in roster_site.guards.all()
            if guard.role == "guard" and guard.status == "active" and not guard.is_reliever
        ]
        for roster_site in sites
    }
    site_offsets = {roster_site.pk: index for index, roster_site in enumerate(sites)}
    relievers = list(
        Employee.objects.filter(role="guard", status="active", is_reliever=True)
        .order_by("employee_number", "first_name", "last_name")
    )
    assignments = defaultdict(lambda: defaultdict(list))
    weekly_reliever_days = defaultdict(int)
    eligibility_cache = {}

    for work_date in schedule_dates:
        week_start = work_date - timedelta(days=work_date.weekday())
        week_index = (week_start - date(2024, 1, 1)).days // 7
        scheduled_guard_ids = set()
        vacancies = []

        for roster_site in sites:
            shifts = ["D"] * roster_site.day_shift_guards + ["N"] * roster_site.night_shift_guards
            guards = site_guards[roster_site.pk]
            site_vacancies = []
            extra_guards = guards[len(shifts) :]

            for slot_index, marker in enumerate(shifts):
                guard = guards[slot_index] if slot_index < len(guards) else None
                rest_day = (site_offsets[roster_site.pk] + slot_index + week_index) % 7 if guard else None
                if guard and rest_day != work_date.weekday() and guard.pk not in scheduled_guard_ids:
                    assignments[roster_site.pk][work_date].append((guard, marker))
                    scheduled_guard_ids.add(guard.pk)
                else:
                    site_vacancies.append(marker)

            remaining_vacancies = []
            for marker in site_vacancies:
                substitute = next((
                    guard
                    for guard in extra_guards
                    if (
                        site_offsets[roster_site.pk]
                        + guards.index(guard)
                        + week_index
                    ) % 7 != work_date.weekday()
                    and guard.pk not in scheduled_guard_ids
                ), None)
                if substitute:
                    assignments[roster_site.pk][work_date].append((substitute, marker))
                    scheduled_guard_ids.add(substitute.pk)
                    extra_guards.remove(substitute)
                else:
                    remaining_vacancies.append(marker)
            vacancies.extend((roster_site, marker) for marker in remaining_vacancies)

        for roster_site, marker in vacancies:
            for reliever in relievers:
                eligibility_key = (reliever.pk, roster_site.pk, work_date)
                if eligibility_key not in eligibility_cache:
                    eligibility_cache[eligibility_key] = Attendance.employee_has_deployment_area(
                        reliever, roster_site, work_date
                    )
                if (
                    not eligibility_cache[eligibility_key]
                    or reliever.pk in scheduled_guard_ids
                    or weekly_reliever_days[(reliever.pk, week_start)] >= 6
                ):
                    continue
                assignments[roster_site.pk][work_date].append((reliever, marker))
                scheduled_guard_ids.add(reliever.pk)
                weekly_reliever_days[(reliever.pk, week_start)] += 1
                break
            else:
                assignments[roster_site.pk][work_date].append((None, marker))

    return assignments


def _build_monthly_roster_matrix(site, period_start, period_end, assignments):
    dates = roster_period_dates(period_start, period_end)
    guards = export_roster_staff(site, period_start, period_end)
    row_by_guard_id = {}

    def create_guard_row(guard):
        return {
            "employee": guard,
            "pers_no": guard.employee_number or guard.pk,
            "grade": "",
            "name": employee_roster_name(guard),
            "contact": guard.phone_number or "",
            "markers": {work_date: "O" for work_date in dates},
            "worked_days": 0,
        }

    for guard in guards:
        if not guard.is_reliever:
            row_by_guard_id[guard.pk] = create_guard_row(guard)

    shortage_rows = []
    for work_date in dates:
        shortage_index = 0
        for guard, marker in assignments[site.pk][work_date]:
            if guard:
                if guard.pk not in row_by_guard_id:
                    row_by_guard_id[guard.pk] = create_guard_row(guard)
                row_by_guard_id[guard.pk]["markers"][work_date] = marker
                continue

            shortage_index += 1
            while len(shortage_rows) < shortage_index:
                shortage_rows.append(
                    {
                        "employee": None,
                        "pers_no": "zz",
                        "grade": "",
                        "name": "Shortage Guard",
                        "contact": "",
                        "markers": {date_value: "O" for date_value in dates},
                        "worked_days": "",
                    }
                )
            shortage_rows[shortage_index - 1]["markers"][work_date] = marker

    for row in row_by_guard_id.values():
        row["worked_days"] = sum(
            marker in ("D", "N") for marker in row["markers"].values()
        )

    rows = sorted(
        row_by_guard_id.values(),
        key=lambda row: (
            row["employee"].employee_number or "",
            row["employee"].first_name,
            row["employee"].last_name,
        ),
    )
    return dates, rows + shortage_rows


def build_monthly_roster_matrix(site, period_start, period_end):
    assignments = monthly_roster_assignments(site, period_start, period_end)
    return _build_monthly_roster_matrix(site, period_start, period_end, assignments)


def next_roster_period(period_start, period_end):
    next_start = period_end + timezone.timedelta(days=1)
    if period_start.day == 1 and next_start.day == 1:
        following_month = (next_start.replace(day=28) + timezone.timedelta(days=4)).replace(day=1)
        next_end = following_month - timezone.timedelta(days=1)
        return next_start, next_end
    return next_start, next_start + (period_end - period_start)


def roster_site_reference(site):
    if site.contract_id and site.contract.contract_number:
        return f"{site.contract.contract_number}:{site.site_name}"
    return site.site_name


def _write_monthly_roster_csv(response, site, period_start, period_end, assignments):
    company_name = getattr(settings, "COMPANY_NAME", "NewCompany")
    dates, rows = _build_monthly_roster_matrix(site, period_start, period_end, assignments)
    writer = csv.writer(response)
    trailing_blanks = [""] * len(dates)
    generated_at = timezone.localtime().strftime("%Y-%m-%d %H:%M")
    deployment_area = site.region.region_name if site.region_id else "-"
    next_start, next_end = next_roster_period(period_start, period_end)

    writer.writerow([f"{generated_at} {company_name} Site Roster for {roster_site_reference(site)}", "", "", "", "", *trailing_blanks])
    writer.writerow([])
    writer.writerow([f"Deployment Area: {deployment_area}", "", "", "", "", *trailing_blanks])
    writer.writerow([])
    writer.writerow([
        f"Scheduled Period: {period_start:%Y-%m-%d} to {period_end:%Y-%m-%d}",
        "",
        f"{next_start:%Y.%m.%d} to",
        f"{next_end:%Y.%m.%d}",
        "",
        *trailing_blanks,
    ])
    writer.writerow([])
    writer.writerow(["Pers No", "Grade", "Name", "Contact", "Worked days", *[roster_day_label(work_date) for work_date in dates]])
    for row in rows:
        writer.writerow([
            row["pers_no"],
            row["grade"],
            row["name"],
            row["contact"],
            row["worked_days"],
            *[row["markers"][work_date] for work_date in dates],
        ])


def write_monthly_roster_csv(response, site, period_start, period_end):
    assignments = monthly_roster_assignments(site, period_start, period_end)
    _write_monthly_roster_csv(response, site, period_start, period_end, assignments)


def excel_column_name(column_number):
    letters = ""
    while column_number:
        column_number, remainder = divmod(column_number - 1, 26)
        letters = chr(65 + remainder) + letters
    return letters


def write_monthly_roster_xlsx(response, sites, period_start, period_end):
    if not sites:
        raise ValueError("The selected deployment area has no sites to export.")

    assignments = monthly_roster_assignments(sites[0], period_start, period_end)
    rows = []
    for index, site in enumerate(sites):
        csv_buffer = io.StringIO(newline="")
        _write_monthly_roster_csv(csv_buffer, site, period_start, period_end, assignments)
        site_rows = list(csv.reader(io.StringIO(csv_buffer.getvalue(), newline="")))
        if site_rows:
            heading_prefix, _separator, _old_reference = site_rows[0][0].partition(" Site Roster for ")
            site_rows[0][0] = f"{heading_prefix} Site Roster for {site.site_code or site.site_name}"
        if index:
            rows.extend([[] for _ in range(5)])
        rows.extend(site_rows)

    spreadsheet_namespace = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    office_relationship_namespace = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    package_relationship_namespace = "http://schemas.openxmlformats.org/package/2006/relationships"
    content_types_namespace = "http://schemas.openxmlformats.org/package/2006/content-types"
    xml_namespace = "http://www.w3.org/XML/1998/namespace"

    workbook = ET.Element(f"{{{spreadsheet_namespace}}}workbook")
    sheets = ET.SubElement(workbook, f"{{{spreadsheet_namespace}}}sheets")
    ET.SubElement(
        sheets,
        f"{{{spreadsheet_namespace}}}sheet",
        {
            "name": "Roster",
            "sheetId": "1",
            f"{{{office_relationship_namespace}}}id": "rId1",
        },
    )

    worksheet = ET.Element(f"{{{spreadsheet_namespace}}}worksheet")
    sheet_data = ET.SubElement(worksheet, f"{{{spreadsheet_namespace}}}sheetData")
    for row_number, values in enumerate(rows, start=1):
        row_element = ET.SubElement(
            sheet_data,
            f"{{{spreadsheet_namespace}}}row",
            {"r": str(row_number)},
        )
        for column_number, value in enumerate(values, start=1):
            cell_reference = f"{excel_column_name(column_number)}{row_number}"
            cell = ET.SubElement(
                row_element,
                f"{{{spreadsheet_namespace}}}c",
                {"r": cell_reference, "t": "inlineStr"},
            )
            inline_string = ET.SubElement(cell, f"{{{spreadsheet_namespace}}}is")
            text = ET.SubElement(
                inline_string,
                f"{{{spreadsheet_namespace}}}t",
                {f"{{{xml_namespace}}}space": "preserve"},
            )
            text.text = str(value or "")

    relationships = ET.Element(f"{{{package_relationship_namespace}}}Relationships")
    ET.SubElement(
        relationships,
        f"{{{package_relationship_namespace}}}Relationship",
        {
            "Id": "rId1",
            "Type": f"{office_relationship_namespace}/officeDocument",
            "Target": "xl/workbook.xml",
        },
    )

    workbook_relationships = ET.Element(f"{{{package_relationship_namespace}}}Relationships")
    ET.SubElement(
        workbook_relationships,
        f"{{{package_relationship_namespace}}}Relationship",
        {
            "Id": "rId1",
            "Type": f"{office_relationship_namespace}/worksheet",
            "Target": "worksheets/sheet1.xml",
        },
    )

    content_types = ET.Element(f"{{{content_types_namespace}}}Types")
    ET.SubElement(
        content_types,
        f"{{{content_types_namespace}}}Default",
        {
            "Extension": "rels",
            "ContentType": "application/vnd.openxmlformats-package.relationships+xml",
        },
    )
    ET.SubElement(
        content_types,
        f"{{{content_types_namespace}}}Default",
        {"Extension": "xml", "ContentType": "application/xml"},
    )
    ET.SubElement(
        content_types,
        f"{{{content_types_namespace}}}Override",
        {
            "PartName": "/xl/workbook.xml",
            "ContentType": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml",
        },
    )
    ET.SubElement(
        content_types,
        f"{{{content_types_namespace}}}Override",
        {
            "PartName": "/xl/worksheets/sheet1.xml",
            "ContentType": "application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml",
        },
    )

    workbook_buffer = io.BytesIO()
    with zipfile.ZipFile(workbook_buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", ET.tostring(content_types, encoding="utf-8", xml_declaration=True))
        archive.writestr("_rels/.rels", ET.tostring(relationships, encoding="utf-8", xml_declaration=True))
        archive.writestr("xl/workbook.xml", ET.tostring(workbook, encoding="utf-8", xml_declaration=True))
        archive.writestr("xl/_rels/workbook.xml.rels", ET.tostring(workbook_relationships, encoding="utf-8", xml_declaration=True))
        archive.writestr("xl/worksheets/sheet1.xml", ET.tostring(worksheet, encoding="utf-8", xml_declaration=True))
    response.write(workbook_buffer.getvalue())


def is_matrix_roster(rows):
    for row in rows:
        normalized = [normalize_header(cell) for cell in row]
        if "pers no" in normalized and "name" in normalized:
            return True
    return False


def default_monthly_roster_period(reference_date=None):
    reference_date = reference_date or timezone.localdate()
    period_start = reference_date.replace(day=1)
    next_month = (period_start.replace(day=28) + timezone.timedelta(days=4)).replace(day=1)
    period_end = next_month - timezone.timedelta(days=1)
    return period_start, period_end


def duty_roster_export(request):
    require_view_access(request, "duty_roster_export")
    period_start, period_end = default_monthly_roster_period()
    form = DutyRosterExportForm(
        request.POST or None,
        initial={"period_start": period_start, "period_end": period_end},
    )

    if request.method == "POST" and form.is_valid():
        site = form.cleaned_data["site"]
        deployment_area = form.cleaned_data["deployment_area"]
        period_start = form.cleaned_data["period_start"]
        period_end = form.cleaned_data["period_end"]
        if deployment_area:
            sites = list(
                Site.objects.filter(region=deployment_area, status="active")
                .order_by("site_code", "site_name")
            )
            if not sites:
                form.add_error("deployment_area", "There are no active sites in this deployment area.")
            else:
                filename = f"duty-roster-{deployment_area.region_name}-{period_start:%Y%m%d}-{period_end:%Y%m%d}.xlsx"
                filename = re.sub(r"[^A-Za-z0-9_.-]+", "-", filename).strip("-")
                response = HttpResponse(
                    content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
                )
                response["Content-Disposition"] = f'attachment; filename="{filename}"'
                write_monthly_roster_xlsx(response, sites, period_start, period_end)
                return response
        else:
            filename = f"duty-roster-{site.site_name}-{period_start:%Y%m%d}-{period_end:%Y%m%d}.csv"
            filename = re.sub(r"[^A-Za-z0-9_.-]+", "-", filename).strip("-")
            response = HttpResponse(content_type="text/csv")
            response["Content-Disposition"] = f'attachment; filename="{filename}"'
            write_monthly_roster_csv(response, site, period_start, period_end)
            return response

    context = {
        "title": "Export Duty Roster",
        "form": form,
    }
    return render_page(request, "webroaster/duty_roster_export.html", context, "deployments")


def duty_roster_upload(request):
    require_view_access(request, "duty_roster_upload")
    form = DutyRosterUploadForm(request.POST or None, request.FILES or None)
    saved_count = 0
    errors = []

    if request.method == "POST" and form.is_valid():
        selected_area = form.cleaned_data.get("deployment_area")
        selected_site = form.cleaned_data.get("site")
        uploaded_file = form.cleaned_data["roster_file"]
        raw_data = uploaded_file.read()
        decoded_file = ""
        if is_xlsx_upload(uploaded_file):
            rows = read_xlsx_rows(raw_data)
        else:
            decoded_file = decode_roster_file(raw_data)
            dialect = detect_roster_dialect(decoded_file)
            rows = list(csv.reader(io.StringIO(decoded_file, newline=""), dialect=dialect))

        try:
            with transaction.atomic():
                if is_matrix_roster(rows):
                    if selected_area:
                        saved_count = import_area_matrix_roster(rows, selected_area)
                    else:
                        saved_count = import_matrix_roster(rows, selected_site)
                else:
                    if is_xlsx_upload(uploaded_file):
                        raise ValueError("Excel uploads must use the monthly roster format with Pers No, Name, and date columns.")
                    saved_count, line_number = import_flat_roster(decoded_file, selected_site, selected_area)
        except Exception as exc:
            errors.append(str(exc))
            saved_count = 0

        if saved_count:
            messages.success(request, f"{saved_count} duty roster deployment(s) uploaded successfully.")
            return redirect("webroaster:list", model_name="deployments")

    context = {
        "title": "Upload Duty Roster",
        "form": form,
        "errors": errors,
    }
    return render_page(request, "webroaster/duty_roster_upload.html", context, "deployments")


def checklist_deployments(deployment_area, shift_type, work_date):
    deployments = (
        Deployment.objects.select_related("client", "site", "site__region", "shift")
        .filter(site__region=deployment_area, status="active", start_date__lte=work_date)
        .filter(Q(end_date__isnull=True) | Q(end_date__gte=work_date))
        .order_by("site__site_name", "start_date", "deployment_id")
    )
    return [deployment for deployment in deployments if shift_type in deployment.covered_shift_types]


def checklist_area_guards(deployment_area, work_date):
    return list(
        Employee.objects.filter(
            role="guard",
            status="active",
            deployment_areas__region=deployment_area,
            deployment_areas__status="active",
            deployment_areas__start_date__lte=work_date,
        )
        .filter(Q(deployment_areas__end_date__isnull=True) | Q(deployment_areas__end_date__gte=work_date))
        .distinct()
        .order_by("employee_number", "first_name", "last_name")
    )


def build_supervisor_checklist_rows(deployment_area, shift_type, work_date):
    deployments = checklist_deployments(deployment_area, shift_type, work_date)
    area_guard_ids = {guard.pk for guard in checklist_area_guards(deployment_area, work_date)}
    scheduled_guard_ids = set()
    rows = []
    shortage_rows = []
    shortage_sequence = 1
    attendance_by_deployment = {}
    if deployments:
        attendance_records = (
            Attendance.objects.select_related("scheduled_guard", "attended_guard", "shift")
            .filter(
                deployment__in=deployments,
                date=work_date,
                shift__shift_type__in=("day", "night"),
                scheduled_guard__role="guard",
                scheduled_guard__status="active",
                scheduled_guard_id__in=area_guard_ids,
            )
            .order_by("shift__shift_type", "scheduled_guard__employee_number", "scheduled_guard__first_name", "scheduled_guard__last_name")
        )
        for attendance in attendance_records:
            record_shift_type = attendance.shift.shift_type if attendance.shift_id else ""
            attendance_by_deployment.setdefault(attendance.deployment_id, {}).setdefault(record_shift_type, []).append(attendance.scheduled_guard)

    for deployment in deployments:
        shift_allocations = {}
        site_guards = [
            guard
            for guard in site_roster_staff(deployment.site, work_date)
            if guard.pk in area_guard_ids and guard.role == "guard"
        ]
        deployment_attendance = attendance_by_deployment.get(deployment.pk, {})

        for covered_shift_type in deployment.covered_shift_types:
            required_count = deployment.site.day_shift_guards if covered_shift_type == "day" else deployment.site.night_shift_guards
            if required_count <= 0:
                shift_allocations[covered_shift_type] = []
                continue

            saved_shift_guards = []
            for guard in deployment_attendance.get(covered_shift_type, []):
                if guard.pk not in scheduled_guard_ids or covered_shift_type == shift_type:
                    saved_shift_guards.append(guard)

            if saved_shift_guards:
                allocated_guards = saved_shift_guards if covered_shift_type == shift_type else saved_shift_guards[:required_count]
            else:
                allocated_guards = rotating_available_guards(
                    site_guards,
                    required_count,
                    work_date,
                    deployment.start_date,
                    scheduled_guard_ids,
                )

            for guard in allocated_guards:
                scheduled_guard_ids.add(guard.pk)
            shift_allocations[covered_shift_type] = allocated_guards

        scheduled_guards = shift_allocations.get(shift_type, [])
        required_count = deployment.site.day_shift_guards if shift_type == "day" else deployment.site.night_shift_guards
        if required_count <= 0:
            continue
        for guard in scheduled_guards:
            rows.append(
                {
                    "deployment": deployment,
                    "site": deployment.site,
                    "client": deployment.client or deployment.site.client,
                    "shift_type": shift_type,
                    "shift_label": dict(Deployment.SHIFT_COVERAGE_CHOICES).get(shift_type, shift_type.title()),
                    "guard": guard,
                    "employee_number": guard.employee_number or guard.pk,
                    "phone_number": guard.phone_number,
                }
            )
        shortage_count = max(required_count - len(scheduled_guards), 0)
        if shortage_count:
            shortage_rows.append(
                {
                    "site": deployment.site,
                    "required_count": required_count,
                    "available_count": len(scheduled_guards),
                    "shortage_count": shortage_count,
                }
            )
            for _index in range(shortage_count):
                rows.append(
                    {
                        "deployment": deployment,
                        "site": deployment.site,
                        "client": deployment.client or deployment.site.client,
                        "shift_type": shift_type,
                        "shift_label": dict(Deployment.SHIFT_COVERAGE_CHOICES).get(shift_type, shift_type.title()),
                        "guard": None,
                        "guard_name": "Shortage Guard",
                        "employee_number": f"zz{shortage_sequence:03d}",
                        "phone_number": "-",
                        "is_shortage": True,
                    }
                )
                shortage_sequence += 1

    return rows, shortage_rows, deployments


def write_supervisor_checklist_csv(response, checklist_rows, shortage_rows, selected):
    writer = csv.writer(response)
    writer.writerow(["Supervisor Duty Checklist"])
    writer.writerow(["Deployment Area", selected["deployment_area"]])
    writer.writerow(["Shift Type", selected["shift_label"]])
    writer.writerow(["Duty Date", selected["checklist_date"]])
    writer.writerow([])
    writer.writerow([
        "No.",
        "Site",
        "Client",
        "Shift Type",
        "Pers No",
        "Guard Name",
        "Phone",
        "Time In",
        "Signature In",
        "Time Out",
        "Signature Out",
        "Condition",
        "Remarks",
    ])
    for index, row in enumerate(checklist_rows, start=1):
        writer.writerow([
            index,
            row["site"],
            row["client"] or "-",
            row["shift_label"],
            row["employee_number"],
            row.get("guard_name") or f"{row['guard'].first_name} {row['guard'].last_name}".strip(),
            row["phone_number"] or "-",
            "",
            "",
            "",
            "",
            "",
            "",
        ])
    if shortage_rows:
        writer.writerow([])
        writer.writerow(["Shortages"])
        writer.writerow(["Site", "Required", "Available", "Shortage"])
        for row in shortage_rows:
            writer.writerow([row["site"], row["required_count"], row["available_count"], row["shortage_count"]])


def supervisor_checklist(request):
    require_view_access(request, "supervisor_checklist")
    form = SupervisorDutyChecklistForm(
        request.GET or None,
        initial={"checklist_date": timezone.localdate()},
    )
    checklist_rows = []
    shortage_rows = []
    deployments = []
    selected = {}

    if form.is_valid():
        deployment_area = form.cleaned_data["deployment_area"]
        shift_type = form.cleaned_data["shift_type"]
        checklist_date = form.cleaned_data["checklist_date"]
        checklist_rows, shortage_rows, deployments = build_supervisor_checklist_rows(
            deployment_area,
            shift_type,
            checklist_date,
        )
        selected = {
            "deployment_area": deployment_area,
            "shift_type": shift_type,
            "shift_label": dict(Deployment.SHIFT_COVERAGE_CHOICES).get(shift_type, shift_type.title()),
            "checklist_date": checklist_date,
        }
        if request.GET.get("export") == "excel":
            filename_area = re.sub(r"[^A-Za-z0-9_.-]+", "-", str(deployment_area)).strip("-")
            filename = f"supervisor-checklist-{filename_area}-{shift_type}-{checklist_date:%Y%m%d}.csv"
            response = HttpResponse(content_type="text/csv")
            response["Content-Disposition"] = f'attachment; filename="{filename}"'
            write_supervisor_checklist_csv(response, checklist_rows, shortage_rows, selected)
            return response

    context = {
        "title": "Supervisor Duty Checklist",
        "form": form,
        "checklist_rows": checklist_rows,
        "shortage_rows": shortage_rows,
        "deployments": deployments,
        "selected": selected,
        "company_name": getattr(settings, "COMPANY_NAME", "NewCompany"),
        "prepared_at": timezone.localtime(),
    }
    return render_page(request, "webroaster/supervisor_checklist.html", context, "deployments")


@login_required(login_url="webroaster:client_portal_login")
def client_service_report(request):
    if request.user.is_staff or request.user.is_superuser:
        raise PermissionDenied("Sign in with a separate client portal account.")

    access_rows = list(
        ClientUserAccess.objects.filter(
            user=request.user,
            is_active=True,
        )
        .filter(
            Q(contract__isnull=True, can_view_all_contracts=True)
            | Q(contract__client_id=F("client_id"))
        )
        .filter(Q(can_view_service_reports=True) | Q(can_view_invoices=True))
        .values_list(
            "client_id", "contract_id", "can_view_all_contracts",
            "can_view_service_reports", "can_view_invoices",
        )
    )
    if not access_rows:
        raise PermissionDenied("Your account is not authorized to view this client portal.")

    service_access = [
        (client_id, contract_id)
        for client_id, contract_id, _all_contracts, can_view_service, _can_view_invoices in access_rows
        if can_view_service
    ]
    invoice_access = [
        (client_id, contract_id)
        for client_id, contract_id, _all_contracts, _can_view_service, can_view_invoices in access_rows
        if can_view_invoices
    ]
    show_service_reports = bool(service_access)
    show_invoices = bool(invoice_access)
    site_access_filter = Q(pk__in=[])
    for client_id, contract_id in service_access:
        if contract_id is None:
            site_access_filter |= Q(client_id=client_id)
        else:
            site_access_filter |= Q(client_id=client_id, contract_id=contract_id)
    authorized_sites = Site.objects.filter(site_access_filter).select_related("client").order_by(
        "client__client_name", "site_name"
    )

    invoice_access_filter = Q(pk__in=[])
    for client_id, contract_id in invoice_access:
        if contract_id is None:
            invoice_access_filter |= Q(client_id=client_id)
        else:
            invoice_access_filter |= Q(client_id=client_id, contract_id=contract_id)
    invoices = list(
        Invoice.objects.filter(invoice_access_filter, status__in=("sent", "paid", "overdue"))
        .select_related("client", "contract")
        .prefetch_related("payments")
        .order_by("-invoice_date", "-invoice_id")
    )
    invoice_rows = []
    total_invoiced = Decimal("0.00")
    total_paid = Decimal("0.00")
    total_outstanding = Decimal("0.00")
    for invoice in invoices:
        paid = sum((payment.amount for payment in invoice.payments.all()), Decimal("0.00"))
        balance = max(invoice.total_amount - paid, Decimal("0.00"))
        invoice_rows.append({"invoice": invoice, "paid": paid, "balance": balance})
        total_invoiced += invoice.total_amount
        total_paid += paid
        total_outstanding += balance
    receipts = (
        Payment.objects.filter(invoice_id__in=[invoice.pk for invoice in invoices])
        .select_related("invoice", "invoice__client", "invoice__contract")
        .order_by("-payment_date", "-payment_id")
    )

    today = timezone.localdate()
    period_value = request.GET.get("reporting_period", "").strip()
    period_errors = []
    try:
        period_start = date.fromisoformat(f"{period_value}-01") if period_value else today.replace(day=1)
    except ValueError:
        period_start = today.replace(day=1)
        period_errors.append("Choose a valid reporting month.")
    if period_start.month == 12:
        next_month = period_start.replace(year=period_start.year + 1, month=1, day=1)
    else:
        next_month = period_start.replace(month=period_start.month + 1, day=1)
    period_end = next_month - timedelta(days=1)
    now = timezone.now()

    sites = authorized_sites
    selected_site_id = request.GET.get("site", "").strip()
    if selected_site_id:
        try:
            selected_site_pk = int(selected_site_id)
        except ValueError:
            raise Http404("Site not found.")
        sites = sites.filter(pk=selected_site_pk)
        if not sites.exists():
            raise Http404("Site not found.")
    report_sites = list(sites)

    routes_by_site = {site.pk: [] for site in report_sites}
    for route in PatrolRoute.objects.filter(site__in=report_sites, is_active=True).prefetch_related("checkpoints"):
        routes_by_site[route.site_id].append({
            "route": route,
            "checkpoint_count": sum(1 for checkpoint in route.checkpoints.all() if checkpoint.is_active),
        })

    site_rows = {
        site.pk: {
            "site": site,
            "routes": routes_by_site[site.pk],
            "required_patrols": 0,
            "completed_patrols": 0,
            "missed_patrols": 0,
            "pending_patrols": 0,
            "missed_checkpoints": 0,
            "required_supervisor_visits": site.required_supervisor_visits_per_month,
            "scheduled_supervisor_visit_records": 0,
            "completed_supervisor_visits": 0,
            "missed_supervisor_visits": 0,
            "pending_supervisor_visits": 0,
            "recorded_missed_supervisor_visits": 0,
            "verified_guard_checks": 0,
            "unverified_guard_checks": 0,
        }
        for site in report_sites
    }

    follow_up_rows = []
    checkpoint_visit_rows = []
    patrol_sessions = (
        PatrolSession.objects.filter(
            site__in=report_sites,
            started_at__date__range=(period_start, period_end),
        )
        .exclude(status="cancelled")
        .select_related("site", "route")
        .prefetch_related("route__checkpoints", "checkpoint_visits__checkpoint")
        .order_by("site__site_name", "started_at")
    )
    for session in patrol_sessions:
        row = site_rows[session.site_id]
        row["required_patrols"] += 1
        checkpoints = [checkpoint for checkpoint in session.route.checkpoints.all() if checkpoint.is_active]
        checkpoint_ids = {checkpoint.pk for checkpoint in checkpoints}
        visited_ids = {
            visit.checkpoint_id
            for visit in session.checkpoint_visits.all()
            if visit.checkpoint_id in checkpoint_ids
        }
        missing_checkpoints = [checkpoint for checkpoint in checkpoints if checkpoint.pk not in visited_ids]
        is_past_due = session.due_at < now
        has_patrol_gap = session.status == "missed" or (
            bool(missing_checkpoints)
            and (session.status == "completed" or is_past_due)
        )

        if session.status == "completed" and not missing_checkpoints:
            row["completed_patrols"] += 1
        elif has_patrol_gap:
            row["missed_patrols"] += 1
        else:
            row["pending_patrols"] += 1
        row["missed_checkpoints"] += len(missing_checkpoints) if has_patrol_gap else 0
        checkpoint_visit_rows.extend({
            "site": session.site,
            "route": session.route,
            "checkpoint": visit.checkpoint,
            "visited_at": visit.visited_at,
            "verification_method": visit.get_verification_method_display(),
        } for visit in session.checkpoint_visits.all())

        if has_patrol_gap:
            missing_names = ", ".join(checkpoint.checkpoint_name for checkpoint in missing_checkpoints)
            follow_up_rows.append({
                "site": session.site,
                "occurred_at": session.started_at,
                "requirement": f"Patrol: {session.route.route_name}",
                "gap": f"Not recorded at checkpoints: {missing_names}" if missing_names else "Patrol was marked missed.",
                "follow_up": session.remarks.strip() or "Follow-up required; no action note recorded.",
            })

    supervisor_visits = (
        SupervisorVisit.objects.filter(
            site__in=report_sites,
            visit_started_at__date__range=(period_start, period_end),
        )
        .exclude(status="cancelled")
        .select_related("site", "supervisor")
        .prefetch_related("guard_verifications")
        .order_by("site__site_name", "visit_started_at")
    )
    supervisor_visit_rows = []
    for visit in supervisor_visits:
        row = site_rows[visit.site_id]
        row["scheduled_supervisor_visit_records"] += 1
        verifications = list(visit.guard_verifications.all())
        row["verified_guard_checks"] += sum(1 for item in verifications if item.status != "unverified")
        row["unverified_guard_checks"] += sum(1 for item in verifications if item.status == "unverified")
        verification_counts = {}
        for verification in verifications:
            status_label = verification.get_status_display()
            verification_counts[status_label] = verification_counts.get(status_label, 0) + 1
        is_overdue = visit.visit_started_at < now
        if visit.status == "completed" and visit.visit_completed_at:
            row["completed_supervisor_visits"] += 1
        elif visit.status in ("missed", "completed") or (
            visit.status in ("scheduled", "in_progress") and is_overdue
        ):
            row["recorded_missed_supervisor_visits"] += 1
            gap = (
                "Visit is marked completed but has no completion time recorded."
                if visit.status == "completed"
                else "Visit was missed or remains incomplete."
            )
            follow_up_rows.append({
                "site": visit.site,
                "occurred_at": visit.visit_started_at,
                "requirement": "Supervisor visit",
                "gap": gap,
                "follow_up": visit.remarks.strip() or "Follow-up required; no action note recorded.",
            })
        else:
            row["pending_supervisor_visits"] += 1
        supervisor_visit_rows.append({
            "site": visit.site,
            "visit": visit,
            "verification_count": len(verifications),
            "verification_summary": "; ".join(
                f"{status}: {count}" for status, count in verification_counts.items()
            ) or "No guard checks recorded",
        })

    for row in site_rows.values():
        if row["required_supervisor_visits"] == 0:
            row["required_supervisor_visits"] = row["scheduled_supervisor_visit_records"]
        unfulfilled_visits = max(
            row["required_supervisor_visits"] - row["completed_supervisor_visits"],
            0,
        )
        if period_end < today:
            row["missed_supervisor_visits"] = max(
                row["recorded_missed_supervisor_visits"],
                unfulfilled_visits,
            )
            row["pending_supervisor_visits"] = 0
            unrecorded_missed_visits = max(
                unfulfilled_visits - row["recorded_missed_supervisor_visits"],
                0,
            )
            if unrecorded_missed_visits:
                follow_up_rows.append({
                    "site": row["site"],
                    "occurred_at": timezone.make_aware(datetime.combine(period_end, time.min)),
                    "requirement": "Supervisor visit target",
                    "gap": (
                        f"{unrecorded_missed_visits} of "
                        f"{row['required_supervisor_visits']} required visits were not completed."
                    ),
                    "follow_up": "Follow-up required; no visit or action note was recorded.",
                })
        else:
            row["missed_supervisor_visits"] = row["recorded_missed_supervisor_visits"]
            row["pending_supervisor_visits"] = max(
                unfulfilled_visits - row["recorded_missed_supervisor_visits"],
                0,
            )

    site_rows = list(site_rows.values())
    follow_up_rows.sort(key=lambda item: (item["occurred_at"], item["site"].site_name))
    report_totals = {
        "sites": len(site_rows),
        "required_patrols": sum(row["required_patrols"] for row in site_rows),
        "completed_patrols": sum(row["completed_patrols"] for row in site_rows),
        "required_supervisor_visits": sum(row["required_supervisor_visits"] for row in site_rows),
        "completed_supervisor_visits": sum(row["completed_supervisor_visits"] for row in site_rows),
        "open_follow_ups": len(follow_up_rows),
    }
    report_context = {
        "title": "Client Account Portal",
        "show_service_reports": show_service_reports,
        "show_invoices": show_invoices,
        "reporting_period": period_start.strftime("%Y-%m"),
        "period_start": period_start,
        "period_errors": period_errors,
        "sites": authorized_sites,
        "selected_site_id": selected_site_id,
        "site_rows": site_rows,
        "follow_up_rows": follow_up_rows,
        "checkpoint_visit_rows": checkpoint_visit_rows,
        "supervisor_visit_rows": supervisor_visit_rows,
        "invoice_rows": invoice_rows,
        "receipts": receipts,
        "total_invoiced": total_invoiced,
        "total_paid": total_paid,
        "total_outstanding": total_outstanding,
        "report_totals": report_totals,
        "client_accounts": Client.objects.filter(
            pk__in={access[0] for access in access_rows},
        ).order_by("client_name"),
    }

    export_format = request.GET.get("export")
    if export_format == "csv":
        if not show_service_reports:
            raise PermissionDenied("Your account is not authorized to export service reports.")
        response = HttpResponse(content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = (
            f'attachment; filename="client-service-report-{period_start:%Y-%m}.csv"'
        )
        writer = csv.writer(response)
        writer.writerow([
            "Client", "Site", "Reporting period", "Requirement",
            "Required", "Completed", "Missed", "Pending", "Follow-up",
        ])
        for row in site_rows:
            site = row["site"]
            writer.writerow([
                site.client.client_name,
                site.site_name,
                period_start.strftime("%Y-%m"),
                "Patrols",
                row["required_patrols"],
                row["completed_patrols"],
                row["missed_patrols"],
                row["pending_patrols"],
                "; ".join(
                    f'{item["requirement"]}: {item["gap"]} ({item["follow_up"]})'
                    for item in follow_up_rows if item["site"].pk == site.pk and item["requirement"].startswith("Patrol:")
                ),
            ])
            writer.writerow([
                site.client.client_name,
                site.site_name,
                period_start.strftime("%Y-%m"),
                "Supervisor visits",
                row["required_supervisor_visits"],
                row["completed_supervisor_visits"],
                row["missed_supervisor_visits"],
                row["pending_supervisor_visits"],
                "; ".join(
                    f'{item["gap"]} ({item["follow_up"]})'
                    for item in follow_up_rows
                    if item["site"].pk == site.pk and item["requirement"].startswith("Supervisor visit")
                ),
            ])
            writer.writerow([
                site.client.client_name,
                site.site_name,
                period_start.strftime("%Y-%m"),
                "Guard verifications",
                row["verified_guard_checks"] + row["unverified_guard_checks"],
                row["verified_guard_checks"],
                row["unverified_guard_checks"],
                0,
                "",
            ])
        return response

    if export_format in {"xlsx", "pdf"}:
        if not (show_service_reports or show_invoices):
            raise PermissionDenied("Your account is not authorized to export client reports.")
        from .client_reports import client_service_excel_response, client_service_pdf_response

        if export_format == "xlsx":
            return client_service_excel_response(report_context)
        return client_service_pdf_response(report_context)

    return render(request, "webroaster/client_service_report.html", report_context)


@login_required(login_url="webroaster:client_portal_login")
def client_payment_receipt(request, pk):
    if request.user.is_staff or request.user.is_superuser:
        raise PermissionDenied("Sign in with a separate client portal account.")

    allowed_contracts = list(
        ClientUserAccess.objects.filter(
            user=request.user,
            is_active=True,
            can_view_invoices=True,
        ).filter(
            Q(contract__isnull=True, can_view_all_contracts=True)
            | Q(contract__client_id=F("client_id")),
        ).values_list("client_id", "contract_id")
    )
    if not allowed_contracts:
        raise PermissionDenied("Your account is not authorized to view client receipts.")

    receipt_scope = Q(pk__in=[])
    for client_id, contract_id in allowed_contracts:
        if contract_id is None:
            receipt_scope |= Q(invoice__client_id=client_id)
        else:
            receipt_scope |= Q(invoice__client_id=client_id, invoice__contract_id=contract_id)
    payment = get_object_or_404(
        Payment.objects.filter(
            receipt_scope,
            invoice__status__in=("sent", "paid", "overdue"),
        ).select_related("invoice", "invoice__client", "invoice__contract"),
        pk=pk,
    )
    prior_payments = Payment.objects.filter(invoice=payment.invoice).filter(
        Q(payment_date__lt=payment.payment_date)
        | Q(payment_date=payment.payment_date, payment_id__lt=payment.payment_id)
    )
    prior_paid = sum((item.amount for item in prior_payments), Decimal("0.00"))
    total_paid_to_date = prior_paid + payment.amount
    payment_record = Paymee.objects.filter(invoice=payment.invoice).first()
    context = {
        "company_name": getattr(settings, "COMPANY_NAME", "NewCompany"),
        "payment": payment,
        "invoice": payment.invoice,
        "client": payment.invoice.client,
        "contract": payment.invoice.contract,
        "currency": payment_record.currency if payment_record else "UGX",
        "receipt_number": f"RCT-{payment.payment_id:06d}",
        "prior_paid": prior_paid,
        "balance_before": max(payment.invoice.total_amount - prior_paid, Decimal("0.00")),
        "total_paid_to_date": total_paid_to_date,
        "balance_after": max(payment.invoice.total_amount - total_paid_to_date, Decimal("0.00")),
    }
    return render(request, "webroaster/client_payment_receipt.html", context)


def asset_store_report(request):
    require_view_access(request, "asset_store_report")
    assets = Asset.objects.prefetch_related("assignments").order_by("asset_type", "asset_number")
    report_rows = []
    for asset in asset_stock_groups(assets):
        report_rows.append(
            {
                "asset": asset,
                "store_quantity": asset.quantity,
                "assets_issued_out": asset.assets_issued_out,
                "stock_balance": asset.stock_balance,
                "low_stock_message": asset.low_stock_message,
                "notes": "-",
            }
        )

    context = {
        "title": "Asset Store Report",
        "report_rows": report_rows,
    }
    return render_page(request, "webroaster/asset_store_report.html", context, "assets")


def asset_group_detail(request):
    require_model_access(request, "assets")
    asset_type = request.GET.get("asset_type", "")
    asset_name_key = request.GET.get("asset_name", "")
    assets = [
        asset
        for asset in Asset.objects.filter(asset_type=asset_type).prefetch_related("assignments").order_by("asset_number", "asset_id")
        if AssetStockGroup.normalized_asset_name(asset.asset_name) == asset_name_key
    ]
    if not assets:
        messages.warning(request, "Asset group was not found.")
        return redirect("webroaster:list", model_name="assets")

    group = AssetStockGroup(assets)
    individual_rows = []
    for asset in assets:
        individual_rows.append(
            {
                "asset": asset,
                "store_quantity": asset.quantity,
                "assets_issued_out": asset.assets_issued_out,
                "stock_balance": asset.stock_balance,
                "low_stock_message": asset.low_stock_message,
            }
        )

    context = {
        "title": f"{group.get_asset_type_display()} - {group.asset_name or 'Unnamed Asset'}",
        "group": group,
        "individual_rows": individual_rows,
    }
    return render_page(request, "webroaster/asset_group_detail.html", context, "assets")


def matching_asset_group_from_request(request):
    asset_id = request.GET.get("asset_id", "")
    if asset_id:
        asset = get_object_or_404(Asset.objects.prefetch_related("assignments"), pk=asset_id)
        assets = [asset]
    else:
        asset_type = request.GET.get("asset_type", "")
        asset_name_key = request.GET.get("asset_name", "")
        assets = [
            asset
            for asset in Asset.objects.filter(asset_type=asset_type).prefetch_related("assignments").order_by("asset_number", "asset_id")
            if AssetStockGroup.normalized_asset_name(asset.asset_name) == asset_name_key
        ]
    if not assets:
        return None, []
    return AssetStockGroup(assets), assets


def asset_issued_out_detail(request):
    require_model_access(request, "assets")
    group, assets = matching_asset_group_from_request(request)
    if group is None:
        messages.warning(request, "Issued-out asset group was not found.")
        return redirect("webroaster:list", model_name="assets")

    assignments = (
        AssetAssignment.objects.filter(asset__in=assets, status="assigned")
        .select_related("asset", "guard", "driver", "site", "deployment", "issued_by", "received_by")
        .order_by("asset__asset_number", "-assigned_date", "-assignment_id")
    )
    issue_rows = []
    for assignment in assignments:
        issue_rows.append(
            {
                "assignment": assignment,
                "asset": assignment.asset,
                "quantity": assignment.quantity,
                "received_by": assignment.received_by or assignment.assigned_to,
                "issued_by": assignment.issued_by or "-",
                "assigned_to": assignment.assigned_to,
                "stock_balance": assignment.asset.stock_balance,
            }
        )

    context = {
        "title": f"Issued Out - {group.get_asset_type_display()} {group.asset_name or ''}".strip(),
        "group": group,
        "issue_rows": issue_rows,
    }
    return render_page(request, "webroaster/asset_issued_out_detail.html", context, "assets")

def asset_assignment_report(request):
    require_view_access(request, "asset_assignment_report")
    assets = Asset.objects.prefetch_related(
        "assignments__guard",
        "assignments__driver",
        "assignments__site",
        "assignments__deployment",
    ).order_by("asset_type", "asset_number")
    report_rows = []

    for asset in assets:
        assigned_total = sum(assignment.quantity for assignment in asset.assignments.filter(status="assigned"))
        assignment_rows = asset.assignments.all().order_by("assigned_date", "pk")
        for assignment in assignment_rows:
            report_rows.append(
                {
                    "asset": asset,
                    "quantity": assignment.quantity,
                    "status": assignment.get_status_display(),
                    "accountability_status": assignment.get_accountability_status_display(),
                    "assigned_to": assignment.assigned_to,
                    "issued_by": assignment.issued_by or "-",
                    "received_by": assignment.received_by or "-",
                    "site": assignment.site or "-",
                    "deployment": assignment.deployment or "-",
                    "assigned_date": assignment.assigned_date,
                    "return_date": assignment.return_date or "-",
                    "condition_issued": assignment.get_condition_issued_display(),
                    "condition_returned": assignment.get_condition_returned_display() if assignment.condition_returned else "-",
                }
            )

        unassigned_quantity = asset.quantity - assigned_total
        if unassigned_quantity > 0:
            report_rows.append(
                {
                    "asset": asset,
                    "quantity": unassigned_quantity,
                    "status": "Unassigned",
                    "accountability_status": "-",
                    "assigned_to": "-",
                    "issued_by": "-",
                    "received_by": "-",
                    "site": "-",
                    "deployment": "-",
                    "assigned_date": "-",
                    "return_date": "-",
                    "condition_issued": "-",
                    "condition_returned": "-",
                }
            )

    context = {
        "title": "Asset Assignment Report",
        "report_rows": report_rows,
    }
    return render_page(request, "webroaster/asset_assignment_report.html", context, "asset-assignments")

def contract_management_report(request):
    require_view_access(request, "contract_report")
    today = timezone.localdate()
    notification_failures = notify_expiring_contracts(request, today)
    for failure in notification_failures:
        messages.warning(request, failure)
    expiry_cutoff = today + timedelta(days=Contract.EXPIRY_NOTICE_DAYS)
    reporting_period = request.GET.get("reporting_period", "").strip()
    try:
        if reporting_period:
            period_start = date.fromisoformat(reporting_period + "-01")
        else:
            period_start = today.replace(day=1)
    except ValueError:
        period_start = today.replace(day=1)
    if period_start.month == 12:
        period_end = period_start.replace(year=period_start.year + 1, month=1, day=1)
    else:
        period_end = period_start.replace(month=period_start.month + 1, day=1)
    period_end = period_end - timedelta(days=1)

    client_id = request.GET.get("client", "").strip()
    site_id = request.GET.get("site", "").strip()
    status_filter = request.GET.get("status", "").strip()
    section = request.GET.get("section", "summary").strip() or "summary"

    contracts = Contract.objects.select_related("client", "responsible_officer").prefetch_related("sites", "invoices", "expenses")
    if client_id:
        contracts = contracts.filter(client_id=client_id)
    if status_filter == "active":
        contracts = contracts.filter(
            contract_start_date__lte=today,
            contract_end_date__gt=expiry_cutoff,
        ).exclude(contract_status="terminated")
    elif status_filter == "pending":
        contracts = contracts.filter(contract_start_date__gt=today).exclude(contract_status="terminated")
    elif status_filter == "expired":
        contracts = contracts.filter(contract_end_date__lt=today).exclude(contract_status="terminated")
    elif status_filter == "expiring":
        contracts = contracts.filter(
            contract_start_date__lte=today,
            contract_end_date__range=(today, expiry_cutoff),
        ).exclude(contract_status="terminated")
    elif status_filter == "terminated":
        contracts = contracts.filter(contract_status=status_filter)
    if site_id:
        contracts = contracts.filter(sites__pk=site_id)
    contracts = contracts.distinct().order_by("contract_end_date", "contract_number")

    rows = []
    for contract in contracts:
        sites = list(contract.sites.all())
        invoices = Invoice.objects.filter(contract=contract).exclude(status="cancelled")
        period_invoices = invoices.filter(invoice_date__range=(period_start, period_end))
        revenue = sum((invoice.total_amount for invoice in period_invoices), Decimal("0.00"))
        expense_records = Expense.objects.filter(contract=contract, expense_date__range=(period_start, period_end), approval_status="approved")
        expenses = sum((expense.amount for expense in expense_records), Decimal("0.00"))

        attendance_rows = Attendance.objects.select_related("attended_guard", "employee", "site").filter(
            site__contract=contract,
            date__range=(period_start, period_end),
            present=True,
        )
        wages = Decimal("0.00")
        for attendance in attendance_rows:
            guard = attendance.attended_guard or attendance.employee
            if guard:
                wages += guard.daily_rate
        service_costs = expenses + wages
        profit = revenue - service_costs
        margin = (profit / revenue * Decimal("100")).quantize(Decimal("0.01")) if revenue else Decimal("0.00")

        outstanding = Decimal("0.00")
        for invoice in invoices.exclude(status__in=("paid", "cancelled")):
            payments = sum((payment.amount for payment in invoice.payments.all()), Decimal("0.00"))
            outstanding += max(invoice.total_amount - payments, Decimal("0.00"))

        days_remaining = (contract.contract_end_date - today).days
        notice_deadline = contract.contract_end_date - timedelta(days=contract.notice_days)
        renewal_status = contract.get_renewal_status_display()
        if contract.contract_status == "terminated":
            status = "Terminated"
        elif contract.contract_end_date < today:
            status = "Expired"
        elif contract.contract_start_date > today:
            status = "Pending"
        elif days_remaining <= Contract.EXPIRY_NOTICE_DAYS:
            status = "Expiring in 30 days"
        elif days_remaining <= 60:
            status = "Expiring in 60 days"
        elif days_remaining <= 90:
            status = "Expiring in 90 days"
        else:
            status = "Active"

        detail_url = {
            "summary": f"/contracts/reports/?section=summary&contract={contract.pk}",
            "profitability": f"/contracts/reports/?section=profitability&contract={contract.pk}&reporting_period={period_start:%Y-%m}",
            "staffing": f"/contracts/reports/?section=staffing&contract={contract.pk}&reporting_period={period_start:%Y-%m}",
            "billing": f"/contracts/reports/?section=billing&contract={contract.pk}",
        }
        rows.append({
            "contract": contract,
            "client": contract.client,
            "sites": ", ".join(site.site_name for site in sites) or "-",
            "start_date": contract.contract_start_date,
            "expiry_date": contract.contract_end_date,
            "days_remaining": days_remaining,
            "notice_deadline": notice_deadline,
            "status": status,
            "renewal_status": renewal_status,
            "responsible_officer": contract.responsible_officer,
            "next_action": contract.next_action or "-",
            "next_action_date": contract.next_action_date,
            "revenue": revenue,
            "service_costs": service_costs,
            "wages": wages,
            "expenses": expenses,
            "profit": profit,
            "margin": margin,
            "outstanding": outstanding,
            "detail_urls": detail_url,
        })

    selected_contract_id = request.GET.get("contract", "").strip()
    selected_contract = Contract.objects.filter(pk=selected_contract_id).first() if selected_contract_id else None
    detail_rows = []
    if section == "expiry" or section == "summary":
        detail_rows = rows
    if section == "profitability":
        source_contracts = [selected_contract] if selected_contract else [row["contract"] for row in rows]
        for contract in source_contracts:
            if not contract:
                continue
            for site in contract.sites.all():
                revenue = sum((invoice.total_amount for invoice in Invoice.objects.filter(contract=contract, billing_start_date__lte=period_end, billing_end_date__gte=period_start) if site in invoice.sites.all()), Decimal("0.00")) if contract.invoices.exists() else Decimal("0.00")
                expenses = Expense.objects.filter(contract=contract, site=site, expense_date__range=(period_start, period_end), approval_status="approved")
                expense_total = sum((expense.amount for expense in expenses), Decimal("0.00"))
                attendance = Attendance.objects.filter(site=site, date__range=(period_start, period_end), present=True)
                wage_total = Decimal("0.00")
                for attendance_record in attendance:
                    attended_guard = attendance_record.attended_guard or attendance_record.employee
                    if attended_guard:
                        wage_total += attended_guard.daily_rate
                profit = revenue - expense_total - wage_total
                detail_rows.append({"contract": contract, "site": site, "revenue": revenue, "expense": expense_total, "wages": wage_total, "profit": profit, "margin": (profit / revenue * 100).quantize(Decimal("0.01")) if revenue else Decimal("0.00")})
    elif section == "staffing":
        source_contracts = [selected_contract] if selected_contract else [row["contract"] for row in rows]
        for contract in source_contracts:
            if not contract:
                continue
            for site in contract.sites.all():
                days = (period_end - period_start).days + 1
                contracted = (site.day_shift_guards + site.night_shift_guards) * days
                scheduled = RosterAssignment.objects.filter(site=site, date__range=(period_start, period_end)).exclude(status="cancelled").count()
                attendance = Attendance.objects.filter(site=site, date__range=(period_start, period_end), present=True)
                worked = attendance.count()
                replacement = sum(1 for record in attendance if record.attended_guard_id and record.scheduled_guard_id and record.attended_guard_id != record.scheduled_guard_id)
                uncovered = max(contracted - worked, 0)
                detail_rows.append({"contract": contract, "site": site, "contracted": contracted, "scheduled": scheduled, "worked": worked, "replacement": replacement, "uncovered": uncovered})
    elif section == "billing":
        source_contracts = [selected_contract] if selected_contract else [row["contract"] for row in rows]
        for contract in source_contracts:
            if not contract:
                continue
            for invoice in Invoice.objects.filter(contract=contract).exclude(status="cancelled").order_by("due_date", "invoice_number"):
                paid = sum((payment.amount for payment in invoice.payments.all()), Decimal("0.00"))
                outstanding = max(invoice.total_amount - paid, Decimal("0.00"))
                days_overdue = max((today - invoice.due_date).days, 0) if outstanding > 0 else 0
                if days_overdue == 0:
                    aging = "Not overdue"
                elif days_overdue <= 30:
                    aging = "1-30"
                elif days_overdue <= 60:
                    aging = "31-60"
                elif days_overdue <= 90:
                    aging = "61-90"
                else:
                    aging = "Over 90"
                detail_rows.append({"contract": contract, "invoice": invoice, "billing_period": f"{invoice.billing_start_date or invoice.invoice_date} - {invoice.billing_end_date or invoice.due_date}", "credit_notes": invoice.amendment_amount if invoice.amendment_amount < 0 else Decimal("0.00"), "paid": paid, "outstanding": outstanding, "days_overdue": days_overdue, "aging": aging})
    elif section == "performance":
        source_contracts = [selected_contract] if selected_contract else [row["contract"] for row in rows]
        for contract in source_contracts:
            if not contract:
                continue
            for site in contract.sites.all():
                sessions = PatrolSession.objects.filter(site=site, started_at__date__range=(period_start, period_end))
                required = sum(session.route.checkpoints.filter(is_active=True).count() for session in sessions)
                completed = sum(session.checkpoint_visits.count() for session in sessions)
                incident_count = Incident.objects.filter(site=site, date_time__date__range=(period_start, period_end)).count()
                unresolved = Incident.objects.filter(site=site, date_time__date__range=(period_start, period_end)).exclude(status__in=("resolved", "closed")).count()
                detail_rows.append({"contract": contract, "site": site, "required_patrols": required, "completed_patrols": completed, "incidents": incident_count, "response_times": "-", "complaints": 0, "unresolved_actions": unresolved})
    elif section == "variations":
        source_contracts = [selected_contract] if selected_contract else [row["contract"] for row in rows]
        for contract in source_contracts:
            if not contract:
                continue
            for variation in contract.variations.select_related("approved_by").all():
                detail_rows.append({"contract": contract, "variation": variation})

    if request.GET.get("export") == "csv":
        response = HttpResponse(content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = f'attachment; filename="contract-{section}-report.csv"'
        writer = csv.writer(response)
        if section == "summary":
            writer.writerow(["Contract No.", "Client", "Sites", "Status", "Expiry Date", "Days Remaining", "Renewal Status", "Revenue (UGX)", "Service Costs (UGX)", "Profit (UGX)", "Margin (%)", "Outstanding (UGX)"])
            for row in rows:
                writer.writerow([row["contract"].contract_number, row["client"].client_name, row["sites"], row["status"], row["expiry_date"], row["days_remaining"], row["renewal_status"], row["revenue"], row["service_costs"], row["profit"], row["margin"], row["outstanding"]])
        elif section == "billing":
            writer.writerow(["Client", "Contract", "Invoice Number", "Billing Period", "Invoice Amount", "Credit Notes", "Payments Received", "Outstanding Balance", "Due Date", "Days Overdue", "Aging"])
            for row in detail_rows:
                invoice = row["invoice"]
                writer.writerow([row["contract"].client.client_name, row["contract"].contract_number, invoice.invoice_number, row["billing_period"], invoice.total_amount, row["credit_notes"], row["paid"], row["outstanding"], invoice.due_date, row["days_overdue"], row["aging"]])
        elif section == "staffing":
            writer.writerow(["Client", "Contract", "Site", "Reporting Period", "Contracted Shifts", "Scheduled Shifts", "Worked Shifts", "Replacement Shifts", "Uncovered Shifts"])
            for row in detail_rows:
                writer.writerow([row["contract"].client.client_name, row["contract"].contract_number, row["site"].site_name, period_start.strftime("%Y-%m"), row["contracted"], row["scheduled"], row["worked"], row["replacement"], row["uncovered"]])
        elif section == "profitability":
            writer.writerow(["Client", "Contract", "Site", "Reporting Period", "Revenue", "Expenses", "Guard Wages", "Profit", "Margin (%)"])
            for row in detail_rows:
                writer.writerow([row["contract"].client.client_name, row["contract"].contract_number, row["site"].site_name, period_start.strftime("%Y-%m"), row["revenue"], row["expense"], row["wages"], row["profit"], row["margin"]])
        elif section == "performance":
            writer.writerow(["Client", "Contract", "Site", "Reporting Period", "Required Patrols", "Completed Patrols", "Incidents", "Unresolved Actions"])
            for row in detail_rows:
                writer.writerow([row["contract"].client.client_name, row["contract"].contract_number, row["site"].site_name, period_start.strftime("%Y-%m"), row["required_patrols"], row["completed_patrols"], row["incidents"], row["unresolved_actions"]])
        elif section == "expiry":
            writer.writerow(["Client", "Contract", "Expiry Date", "Days Remaining", "Notice Deadline", "Renewal Status", "Responsible Officer", "Next Action", "Next Action Date"])
            for row in rows:
                writer.writerow([row["client"].client_name, row["contract"].contract_number, row["expiry_date"], row["days_remaining"], row["notice_deadline"], row["renewal_status"], row["responsible_officer"] or "-", row["next_action"], row["next_action_date"] or "-"])
        return response

    context = {
        "title": "Contract Management Summary" if section == "summary" else f"Contract {section.title()} Report",
        "rows": rows,
        "detail_rows": detail_rows,
        "section": section,
        "reporting_period": period_start.strftime("%Y-%m"),
        "clients": Client.objects.all().order_by("client_name"),
        "sites": Site.objects.select_related("client").all().order_by("client__client_name", "site_name"),
        "selected_contract": selected_contract,
        "today": today,
        "expiry_summary": {
            "expired": sum(row["status"] == "Expired" for row in rows),
            "expiring": sum(row["status"] == "Expiring in 30 days" for row in rows),
            "active": sum(row["status"] == "Active" for row in rows),
        },
    }
    return render_page(request, "webroaster/contract_management_report.html", context, "contracts")


def contract_report(request, pk):
    require_view_access(request, "contract_report")
    contract = get_object_or_404(
        Contract.objects.select_related("client").prefetch_related("sites", "deliverables"),
        pk=pk,
    )
    sites = list(contract.sites.prefetch_related("guards").all().order_by("site_name"))
    deliverables = contract.deliverables.all().order_by("item_name")

    coverage_by_site = {site.pk: {"day": False, "night": False} for site in sites}
    deployments = (
        Deployment.objects.select_related("shift", "site")
        .filter(site__in=sites, status="active", start_date__lte=contract.contract_end_date)
        .filter(Q(end_date__isnull=True) | Q(end_date__gte=contract.contract_start_date))
        .order_by("site__site_name", "shift__start_time")
    )
    for deployment in deployments:
        site_coverage = coverage_by_site.get(deployment.site_id)
        if site_coverage is not None:
            for shift_type in deployment.covered_shift_types:
                site_coverage[shift_type] = True

    site_rows = []
    total_scheduled_day_guards = 0
    total_scheduled_night_guards = 0
    for site in sites:
        assigned_guards = list(site.guards.all())
        assigned_guard_count = len(assigned_guards)
        coverage = coverage_by_site[site.pk]
        scheduled_day_guards = min(assigned_guard_count, site.day_shift_guards) if coverage["day"] else 0
        scheduled_night_guards = min(assigned_guard_count, site.night_shift_guards) if coverage["night"] else 0
        total_scheduled_day_guards += scheduled_day_guards
        total_scheduled_night_guards += scheduled_night_guards
        site_rows.append(
            {
                "site": site,
                "scheduled_day_guards": scheduled_day_guards,
                "scheduled_night_guards": scheduled_night_guards,
                "scheduled_guard_names": ", ".join(str(guard) for guard in assigned_guards) or "-",
                "scheduled_total_price": (scheduled_day_guards + scheduled_night_guards) * contract.rate_per_guard,
            }
        )

    context = {
        "contract": contract,
        "client": contract.client,
        "sites": sites,
        "site_rows": site_rows,
        "total_scheduled_day_guards": total_scheduled_day_guards,
        "total_scheduled_night_guards": total_scheduled_night_guards,
        "total_scheduled_guards": total_scheduled_day_guards + total_scheduled_night_guards,
        "scheduled_guard_contract_value": (total_scheduled_day_guards + total_scheduled_night_guards) * contract.rate_per_guard,
        "deliverables": deliverables,
        "title": f"Contract Report - {contract.client.client_name}",
    }
    return render_page(request, "webroaster/contract_report.html", context, "contracts")

def incident_notify(request, pk):
    require_view_access(request, "incident_notify")
    incident = get_object_or_404(Incident, pk=pk)
    delivery = send_incident_notifications(incident)
    if delivery["total_recipients"] == 0:
        messages.warning(request, "No active supervisors, managers, or human resource staff were found.")
        return redirect("webroaster:list", model_name="incidents")

    messages.success(
        request,
        f"Incident notification prepared for {delivery['total_recipients']} authority contact(s); {delivery['sent_count']} email(s) sent.",
    )
    return redirect("webroaster:incident_notifications")


def incident_notify_api(request, pk):
    require_view_access(request, "incident_notify")
    if request.method != "POST":
        return JsonResponse(
            {"error": {"code": "method_not_allowed", "message": "Only POST is supported by this API endpoint."}},
            status=405,
        )

    incident = get_object_or_404(Incident.objects.select_related("site"), pk=pk)
    delivery = send_incident_notifications(incident)
    status_code = 200 if delivery["total_recipients"] else 404
    return JsonResponse(
        {
            "incident": {
                "id": incident.pk,
                "type": incident.get_incident_type_display(),
                "site": str(incident.site),
                "severity": incident.get_severity_level_display(),
                "status": incident.get_status_display(),
            },
            "email": {
                "live_smtp_configured": bool(getattr(settings, "EMAIL_HOST", "")),
                "backend": getattr(settings, "EMAIL_BACKEND", ""),
                "from_email": getattr(settings, "DEFAULT_FROM_EMAIL", ""),
            },
            "delivery": delivery,
        },
        status=status_code,
    )


def site_deployment_area_guards_api(request, pk):
    if not (can_access_model(request.user, "incidents") or can_access_model(request.user, "deployments")):
        raise PermissionDenied("You do not have permission to open this module.")
    if request.method != "GET":
        return JsonResponse(
            {"error": {"code": "method_not_allowed", "message": "Only GET is supported by this API endpoint."}},
            status=405,
        )
    site = get_object_or_404(Site.objects.select_related("region"), pk=pk)
    regions = site.deployment_area_regions()
    guards = Employee.objects.none()
    if regions.exists():
        guards = (
            Employee.objects.filter(
                role="guard",
                status="active",
                deployment_areas__region__in=regions,
                deployment_areas__status="active",
                deployment_areas__start_date__lte=timezone.localdate(),
            )
            .filter(Q(deployment_areas__end_date__isnull=True) | Q(deployment_areas__end_date__gte=timezone.localdate()))
            .distinct()
            .order_by("employee_number", "first_name", "last_name")
        )
    return JsonResponse(
        {
            "site": {
                "id": site.pk,
                "name": site.site_name,
                "deployment_area": str(site.region) if site.region_id else "",
                "day_shift_guards": site.day_shift_guards,
                "night_shift_guards": site.night_shift_guards,
            },
            "deployment_areas": list(regions.values_list("region_name", flat=True)),
            "guards": [{"value": str(guard.pk), "label": str(guard)} for guard in guards],
        }
    )


def deployment_area_employee_guards_api(request, pk):
    if not (can_access_model(request.user, "sites") or can_access_model(request.user, "deployments")):
        raise PermissionDenied("You do not have permission to open this module.")
    if request.method != "GET":
        return JsonResponse(
            {"error": {"code": "method_not_allowed", "message": "Only GET is supported by this API endpoint."}},
            status=405,
        )
    region = get_object_or_404(Region, pk=pk)
    today = timezone.localdate()
    guards = (
        Employee.objects.filter(
            role="guard",
            status="active",
            deployment_areas__region=region,
            deployment_areas__status="active",
            deployment_areas__start_date__lte=today,
        )
        .filter(Q(deployment_areas__end_date__isnull=True) | Q(deployment_areas__end_date__gte=today))
        .distinct()
        .order_by("employee_number", "first_name", "last_name")
    )
    return JsonResponse(
        {
            "deployment_area": {"id": region.pk, "name": region.region_name},
            "guards": [{"value": str(guard.pk), "label": str(guard)} for guard in guards],
        }
    )


def incident_manage(request, pk):
    require_view_access(request, "incident_manage")
    incident = get_object_or_404(
        Incident.objects.select_related("site", "investigation_assigned_to").prefetch_related("notifications__recipient"),
        pk=pk,
    )
    action = request.POST.get("incident_action", "save_updates") if request.method == "POST" else ""
    form = IncidentManagementForm(request.POST or None, instance=incident, action=action, user=request.user)
    if request.method == "POST" and form.is_valid():
        incident = form.save()
        messages.success(request, f"Incident updated. Current status: {incident.get_status_display()}.")
        return redirect("webroaster:incident_manage", pk=incident.pk)

    status_steps = [
        ("reported", "Reported"),
        ("notified", "Authorities Notified"),
        ("investigating", "Under Investigation"),
        ("action_taken", "Action Taken"),
        ("resolved", "Resolved"),
        ("closed", "Closed"),
    ]
    status_order = [key for key, _label in status_steps]
    current_index = status_order.index(incident.status) if incident.status in status_order else 0
    context = {
        "title": f"Manage Incident - {incident}",
        "incident": incident,
        "form": form,
        "notifications": incident.notifications.select_related("recipient").order_by("-notified_at", "-notification_id"),
        "status_steps": [
            {"key": key, "label": label, "complete": index <= current_index}
            for index, (key, label) in enumerate(status_steps)
        ],
    }
    return render_page(request, "webroaster/incident_manage.html", context, "incidents")


def incident_affected_item_rows(incident):
    rows = []
    for line in (incident.affected_items_details or "").splitlines():
        parts = [part.strip() for part in line.split("|")]
        if not any(parts):
            continue
        rows.append(
            {
                "item": parts[0] if len(parts) > 0 else "",
                "serial_number": parts[1] if len(parts) > 1 else "",
                "engraved_number": parts[2] if len(parts) > 2 else "",
            }
        )
    if not rows and (incident.alleged_stolen_items or incident.description):
        rows.append(
            {
                "item": incident.alleged_stolen_items or incident.description,
                "serial_number": "",
                "engraved_number": "",
            }
        )
    return rows


def incident_investigation_report(request, pk):
    require_view_access(request, "incident_report")
    incident = get_object_or_404(
        Incident.objects.select_related(
            "site",
            "site__client",
            "site__contract",
            "site__region",
            "investigation_assigned_to",
        ).prefetch_related("notifications__recipient"),
        pk=pk,
    )
    notifications = incident.notifications.select_related("recipient").order_by("notified_at", "notification_id")
    site_guards = incident.site.guards.order_by("first_name", "last_name", "employee_number")
    context = {
        "title": f"Investigation Report - Incident {incident.pk}",
        "company_name": getattr(settings, "COMPANY_NAME", "NewCompany"),
        "incident": incident,
        "site": incident.site,
        "client": incident.site.client,
        "contract": incident.site.contract,
        "notifications": notifications,
        "site_guards": site_guards,
        "affected_item_rows": incident_affected_item_rows(incident),
        "prepared_at": timezone.localtime(),
    }
    return render_page(request, "webroaster/incident_investigation_report.html", context, "incidents")


def incident_notifications(request):
    require_view_access(request, "incident_notifications")
    notifications = IncidentNotification.objects.select_related(
        "incident",
        "incident__site",
        "recipient",
        
    ).order_by("-notified_at", "-notification_id")
    context = {
        "title": "Incident Notifications",
        "notifications": notifications,
    }
    return render_page(request, "webroaster/incident_notifications.html", context, "incidents")

def incident_report(request):
    require_view_access(request, "incident_report")
    incidents = Incident.objects.select_related(
        "site",
        "investigation_assigned_to",
    ).prefetch_related(
        "notifications__recipient",
    ).order_by("-date_time", "-incident_id")

    report_rows = []
    status_counts = {key: 0 for key, _label in Incident.STATUS_CHOICES}
    severity_counts = {key: 0 for key, _label in Incident.SEVERITY_LEVEL_CHOICES}

    for incident in incidents:
        status_counts[incident.status] = status_counts.get(incident.status, 0) + 1
        severity_counts[incident.severity_level] = severity_counts.get(incident.severity_level, 0) + 1
        notifications = list(incident.notifications.all())
        report_rows.append(
            {
                "incident": incident,
                "notifications_count": len(notifications),
                "notified_to": ", ".join(str(notification.recipient) for notification in notifications) or "-",
            }
        )

    context = {
        "title": "Incident Report",
        "report_rows": report_rows,
        "total_incidents": len(report_rows),
        "status_counts": [(dict(Incident.STATUS_CHOICES).get(key, key), count) for key, count in status_counts.items()],
        "severity_counts": [(dict(Incident.SEVERITY_LEVEL_CHOICES).get(key, key), count) for key, count in severity_counts.items()],
    }
    return render_page(request, "webroaster/incident_report.html", context, "incidents")
