import csv



import io



from collections import defaultdict



from datetime import datetime, timedelta







from django.contrib import messages



from django.core.exceptions import FieldDoesNotExist, ValidationError



from django.db import transaction



from django.db.models import Q



from django.forms import modelformset_factory



from django.http import HttpResponse



from django.shortcuts import get_object_or_404, redirect



from django.utils import timezone







from .access import employee_for_user, require_model_access



from .client_notifications import notify_invoice_issued



from .finance import (



    create_split_site_invoices,



    invoice_item_formset_has_rows,



    invoice_item_post_data,



    invoice_item_price_payload,



    invoice_update_fields,



    payroll_salary_queryset,



    payroll_dashboard,



    procurement_dashboard,



    proforma_item_formset_has_rows,



    proforma_item_price_payload,



    refresh_budget_audit_notifications,



    refresh_expense_accountability_notifications,



    sync_receivables_from_payments,



    sync_salary_table,



    validate_proforma_total_against_requisition,



)



from .forms_base import get_default_shift



from .forms_finance import InvoiceBillableItemFormSet, SupplierProformaInvoiceItemFormSet



from .forms_hr import DocumentForm



from .forms_operations import ContractDeliverableFormSet



from .hr import document_register_context, notify_disciplinary_employee



from .models import Asset, Attendance, Contract, Deployment, Document, Employee, Invoice, ProcurementRequisition, Site, SupplierProformaInvoice



from .operations import deployment_shift_guards, load_site_scheduled_guards, rotating_available_guards, site_roster_staff



from .views import (



    asset_stock_groups,



    build_create_formset,



    build_rows,



    csv_import_fields,



    get_config,



    get_field_label,



    get_field_value,



    managed_table_message,



    prepare_csv_form_data,



    render_page,



)











def asset_assignment_type_map():



    return {



        str(asset.pk): asset.asset_type



        for asset in Asset.objects.only("pk", "asset_type")



    }











def asset_assignment_stock_map(current_assignment=None):



    assets = Asset.objects.prefetch_related("assignments")



    stock_map = {}



    for asset in assets:



        in_store = asset.stock_balance



        available = in_store



        if (



            current_assignment



            and current_assignment.asset_id == asset.pk



            and current_assignment.status



            in Asset.STOCK_CONSUMING_ASSIGNMENT_STATUSES



        ):



            available += current_assignment.quantity



        stock_map[str(asset.pk)] = {



            "available": available,



            "in_store": in_store,



            "name": asset.asset_name or asset.get_asset_type_display(),



        }



    return stock_map











def optimized_model_queryset(config, fields=None):



    model = config["model"]



    queryset = model.objects.all()



    select_fields = []



    prefetch_fields = []



    for field_name in fields or []:



        if model.__name__ == "Employee" and field_name == "current_deployment_area":



            prefetch_fields.append("deployment_areas__region")



            continue



        try:



            model_field = model._meta.get_field(field_name)



        except FieldDoesNotExist:



            continue



        if model_field.is_relation and (model_field.many_to_one or model_field.one_to_one):



            select_fields.append(field_name)



        elif model_field.many_to_many:



            prefetch_fields.append(field_name)



    if select_fields:



        queryset = queryset.select_related(*select_fields)



    if prefetch_fields:



        queryset = queryset.prefetch_related(*prefetch_fields)



    return queryset











def show_save_warnings(request, objects):



    if not isinstance(objects, (list, tuple)):



        objects = [objects]



    for obj in objects:



        for warning in getattr(obj, "save_warnings", []):



            messages.warning(request, warning)











def asset_stock_snapshot(asset_ids):



    asset_ids = set(asset_ids)



    if not asset_ids:



        return {}







    asset_types = Asset.objects.filter(pk__in=asset_ids).values_list(



        "asset_type", flat=True



    )



    assets = list(



        Asset.objects.filter(asset_type__in=asset_types).prefetch_related(



            "assignments"



        )



    )



    return {



        (group.asset_type, group.asset_name_key): group



        for group in asset_stock_groups(assets)



        if any(asset.pk in asset_ids for asset in group.assets)



    }











def notify_asset_stock_threshold(request, before, after):



    for key, group in after.items():



        previous_group = before.get(key)



        if (



            previous_group



            and previous_group.stock_balance > Asset.LOW_STOCK_THRESHOLD



            and group.stock_balance <= Asset.LOW_STOCK_THRESHOLD



        ):



            asset_name = group.asset_name or group.get_asset_type_display()



            messages.warning(



                request,



                f"Low stock alert: {asset_name} has {group.stock_balance} "



                f"unit(s) remaining (reorder threshold: {Asset.LOW_STOCK_THRESHOLD}).",



            )











def procurement_request_post_data(request):



    if request.method != "POST":



        return None



    data = request.POST.copy()



    requester = employee_for_user(request.user)



    total_forms = int(data.get("records-TOTAL_FORMS") or 0)



    for index in range(total_forms):



        prefix = f"records-{index}"



        row_has_data = any(



            (data.get(f"{prefix}-{field_name}") or "").strip()



            for field_name in ("title", "description", "required_date", "estimated_amount", "justification")



        )



        if not row_has_data:



            continue



        if requester and not data.get(f"{prefix}-requested_by"):



            data[f"{prefix}-requested_by"] = str(requester.pk)



        if not data.get(f"{prefix}-status"):



            data[f"{prefix}-status"] = "submitted"



    return data











def incident_guard_choices_by_site():



    choices_by_site = {}



    sites = Site.objects.select_related("region").filter(region__isnull=False).order_by("site_name")



    for site in sites:



        regions = site.deployment_area_regions()



        guards = (



            Employee.objects.filter(



                role__in=("guard", "supervisor"),



                status__in=("active", "on_leave"),



                deployment_areas__region__in=regions,



                deployment_areas__status="active",



            )



            .distinct()



            .order_by("employee_number", "first_name", "last_name")



        )



        choices_by_site[str(site.pk)] = [



            {"value": str(guard.pk), "label": str(guard)}



            for guard in guards



        ]



    return choices_by_site











def site_contract_dashboard(request):



    require_model_access(request, "sites")







    today = timezone.localdate()



    expiry_cutoff = today + timedelta(days=Contract.EXPIRY_NOTICE_DAYS)



    active_contracts = Contract.objects.select_related("client").exclude(



        contract_status="terminated",



    ).filter(



        contract_start_date__lte=today,



        contract_end_date__gte=today,



    ).order_by("contract_end_date", "client__client_name")



    expiring_contracts = active_contracts.filter(contract_end_date__lte=expiry_cutoff)



    closed_contracts = Contract.objects.select_related("client").filter(



        Q(contract_status="terminated") | Q(contract_end_date__lt=today)



    ).distinct().order_by("-contract_end_date", "client__client_name")



    closed_sites = Site.objects.select_related("client", "contract").filter(



        status__in=("closed", "terminated")



    ).order_by("status", "client__client_name", "site_name")







    context = {



        "title": "Site & Contract Dashboard",



        "today": today,



        "expiry_cutoff": expiry_cutoff,



        "active_contracts": active_contracts,



        "expiring_contracts": expiring_contracts,



        "closed_contracts": closed_contracts,



        "closed_sites": closed_sites,



        "active_contract_count": active_contracts.count(),



        "expiring_contract_count": expiring_contracts.count(),



        "closed_contract_count": closed_contracts.count(),



        "closed_site_count": closed_sites.count(),



    }



    return render_page(request, "webroaster/site_contract_dashboard.html", context, "sites")











def model_list(request, model_name):



    from enterprise.tenant_queries import SUPPORTED_MODELS


    from .tenant_records import dispatch as tenant_dispatch


    if model_name in {"assets", "clients", "positions", "suppliers"}:


        tenant_config = get_config(model_name)


        tenant_model = tenant_config["model"]


        if tenant_model._meta.label_lower not in SUPPORTED_MODELS:


            from django.core.exceptions import PermissionDenied


            raise PermissionDenied("Unexpected protected model.")


        from enterprise.tenant_application import authorized_organizations

        from django.core.exceptions import PermissionDenied

        if not request.user.is_authenticated or not request.user.is_active:

            raise PermissionDenied("Active authentication required.")

        if not authorized_organizations(

            user=request.user,

            model=tenant_model,

            action="view",

        ).exists():

            raise PermissionDenied("Enterprise scope authorization required.")

        return tenant_dispatch(


            request, model_name, tenant_model,


            "list"


        )





    if model_name == "payroll":



        require_model_access(request, model_name)



        return payroll_dashboard(request)



    if model_name == "procurement":



        require_model_access(request, model_name)



        return procurement_dashboard(request)







    config = get_config(model_name)



    require_model_access(request, model_name)











    if model_name == "documents":



        return render_page(request, "webroaster/document_list.html", document_register_context(), model_name)



    if model_name == "attendance":



        selected_site_id = request.POST.get("site") or request.GET.get("site")



        mark_date = request.POST.get("mark_date") or request.GET.get("mark_date", "")



        selected_site = None



        roster_rows = []



        attendance_hint = ""



        mark_day = None







        sites = Site.objects.select_related("contract", "client").order_by("site_name")



        guard_choices = Employee.objects.none()



        absence_reasons = [



            ("", "-"),



            ("Sick", "Sick"),



            ("Leave", "Leave"),



            ("Off duty", "Off duty"),



            ("No show", "No show"),



            ("Suspended", "Suspended"),



            ("Replaced", "Replaced"),



            ("Other", "Other"),



        ]



        if selected_site_id:



            selected_site = get_object_or_404(sites, pk=selected_site_id)







        if mark_date:



            try:



                mark_day = datetime.strptime(mark_date, "%Y-%m-%d").date()



            except ValueError:



                messages.error(request, "Choose a valid attendance date.")







        if request.method == "POST":
            from django.core.exceptions import PermissionDenied as AttendanceDenied
            from webroaster.secure_attendance_services import (
                locked_recording_authority, require_delegated_record_editable,
            )
            from webroaster.local_single_admin_attendance import (
                LocalRecordingPolicy, SOURCE as LOCAL_RECORDING_SOURCE, payroll_snapshot,
                verify_payroll_unchanged, audit_recording, pending_local_recording,
            )
            if not selected_site or not mark_day or mark_day > timezone.localdate():
                raise AttendanceDenied("Valid site and non-future date required.")
            with transaction.atomic():
                selected_site, organization_id, actor, recording_delegation = locked_recording_authority(
                    user=request.user, site_id=selected_site.pk, work_date=mark_day, request=request,
                )
                local_policy = recording_delegation if isinstance(recording_delegation, LocalRecordingPolicy) else None
                payroll_before = payroll_snapshot() if local_policy is not None else None



                row_keys = request.POST.getlist("row_key")



                saved_count = 0



                present_counts = defaultdict(int)



                site_guard_ids = {employee.pk for employee in site_roster_staff(selected_site, mark_day) if employee.organization_id == organization_id}



                guard_choices = Employee.objects.filter(pk__in=site_guard_ids).order_by("first_name", "last_name")



                for row_key in row_keys:



                    deployment_id = request.POST.get(f"deployment_id_{row_key}")



                    scheduled_guard_id = request.POST.get(f"scheduled_guard_id_{row_key}")



                    shift_type = request.POST.get(f"shift_type_{row_key}")



                    if not scheduled_guard_id or not scheduled_guard_id.isdigit() or int(scheduled_guard_id) not in site_guard_ids:



                        continue



                    deployment = Deployment.objects.select_related("shift", "site").filter(



                        pk=deployment_id,



                        site=selected_site,



                        status="active",



                        start_date__lte=mark_day,



                    ).filter(Q(end_date__isnull=True) | Q(end_date__gte=mark_day)).first()



                    if not deployment or shift_type not in deployment.covered_shift_types:



                        continue



                    scheduled_guard = guard_choices.filter(pk=scheduled_guard_id).first()



                    if scheduled_guard is None:



                        continue



                    if recording_delegation is not None:
                        expected_client_id = (selected_site.contract.client_id
                                              if selected_site.contract_id else selected_site.client_id)
                        if not expected_client_id or deployment.client_id != expected_client_id:
                            raise AttendanceDenied("Deployment client ownership mismatch.")
                    attendance_queryset = Attendance.objects.select_for_update(of=("self",))
                    current_attendance = attendance_queryset.filter(



                        deployment=deployment,



                        date=mark_day,



                        shift__shift_type=shift_type,



                        scheduled_guard=scheduled_guard,



                    ).first()



                    if current_attendance is not None and (
                        current_attendance.verification_status != "pending"
                        or current_attendance.recorded_by_id not in (None, actor.pk)
                    ):
                        raise AttendanceDenied("Only your own pending or unrecorded attendance may be edited.")
                    if recording_delegation is not None:
                        if current_attendance is not None and current_attendance.site_id != selected_site.pk:
                            raise AttendanceDenied("Existing attendance site mismatch.")
                        require_delegated_record_editable(current_attendance, actor)
                    if current_attendance and any(
                        employee.organization_id != organization_id
                        for employee in current_attendance.impacted_salary_employees()
                    ):
                        raise AttendanceDenied("Existing attendance ownership mismatch.")
                    shift = (



                        current_attendance.shift



                        if current_attendance



                        else deployment.shift_for_type(shift_type) or get_default_shift(shift_type)



                    )



                    present = request.POST.get(f"present_{row_key}") == "on"



                    attended_guard_id = request.POST.get(f"attended_guard_{row_key}") or None



                    attended_guard = guard_choices.filter(pk=attended_guard_id).first() if attended_guard_id and attended_guard_id.isdigit() and int(attended_guard_id) in site_guard_ids else None



                    if attended_guard_id and attended_guard is None:
                        raise AttendanceDenied("Invalid or out-of-scope attended guard.")
                    if present and attended_guard is None:



                        attended_guard = scheduled_guard



                    if not present:
                        attended_guard = None
                    employee = attended_guard or scheduled_guard



                    if present:



                        required_guards = selected_site.day_shift_guards if shift_type == "day" else selected_site.night_shift_guards



                        present_attendance = Attendance.objects.filter(



                            site=selected_site,



                            date=mark_day,



                            present=True,



                            shift__shift_type=shift_type,



                        )



                        if current_attendance:



                            present_attendance = present_attendance.exclude(pk=current_attendance.pk)



                        if required_guards <= 0 or present_attendance.count() >= required_guards:



                            messages.error(



                                request,



                                f"{selected_site} cannot mark more than {required_guards} present guard(s) for the {shift_type} shift on {mark_day}.",



                            )



                            continue







                    try:



                        with pending_local_recording(local_policy, actor):
                            attendance_record, attendance_created = Attendance.objects.update_or_create(



                                deployment=deployment,



                                date=mark_day,



                                shift=shift,



                                scheduled_guard=scheduled_guard,



                                defaults={



                                    "site": selected_site,



                                    "attended_guard": attended_guard,



                                    "present": present,



                                    "reason": request.POST.get(f"reason_{row_key}", ""),



                                    "employee": employee,



                                    "recorded_by": actor,
                                    **({"attendance_source": LOCAL_RECORDING_SOURCE if local_policy is not None else "manual"} if recording_delegation is not None else {}),



                                    "time_in": shift.start_time,



                                    "time_out": shift.end_time,



                                    "remarks": "",



                                },



                            )



                    except ValidationError as exc:



                        messages.error(request, "; ".join(exc.messages))



                        continue



                    if present and not (current_attendance and current_attendance.present):



                        present_counts[shift_type] += 1



                    if local_policy is not None:
                        audit_recording(policy=local_policy, actor=actor, attendance=attendance_record,
                                        created=attendance_created)
                    saved_count += 1






                if local_policy is not None:
                    verify_payroll_unchanged(payroll_before)
                if saved_count:



                    messages.success(request, f"{saved_count} attendance record(s) submitted for verification. Payroll is unchanged.")



                return redirect(f"{request.path}?site={selected_site.pk}&mark_date={mark_date}")







        if selected_site and mark_day:



            deployments = (



                Deployment.objects.select_related("shift", "site")



                .filter(site=selected_site, status="active", start_date__lte=mark_day)



                .filter(Q(end_date__isnull=True) | Q(end_date__gte=mark_day))



                .order_by("shift__start_time", "shift__shift_type")



            )



            if deployments.exists():



                required_slots = 0



                for deployment in deployments:



                    for shift_type in deployment.covered_shift_types:



                        required_slots += selected_site.day_shift_guards if shift_type == "day" else selected_site.night_shift_guards



                added_count = load_site_scheduled_guards(selected_site, required_slots, mark_day)



                if added_count:



                    selected_site.refresh_from_db()



                    messages.info(request, f"{added_count} eligible guard(s) were assigned to this site roster automatically.")







            site_guards = site_roster_staff(selected_site, mark_day)



            guard_choices = Employee.objects.filter(pk__in=[employee.pk for employee in site_guards]).order_by("first_name", "last_name")



            if not deployments.exists():



                attendance_hint = "No active deployment covers this site on the selected date. Create a deployment for this site, shift, and date range."



            elif not site_guards:



                attendance_hint = "No eligible guards are available for this site/date. Add active guard deployment areas for this site's region or assign guards directly to the site."



            attendance_records = {



                (attendance.deployment_id, attendance.scheduled_guard_id, attendance.shift.shift_type if attendance.shift_id else None): attendance



                for attendance in Attendance.objects.select_related("attended_guard", "scheduled_guard", "shift")



                .filter(site=selected_site, date=mark_day, deployment__in=deployments)



            }







            shortage_messages = []



            scheduled_guard_ids = set()



            for deployment in deployments:



                shift_types = tuple(deployment.covered_shift_types)



                required_by_shift = {



                    shift_type: selected_site.day_shift_guards if shift_type == "day" else selected_site.night_shift_guards



                    for shift_type in shift_types



                }



                total_required = sum(required_by_shift.values())



                deployment_guards = rotating_available_guards(



                    site_guards,



                    total_required,



                    mark_day,



                    deployment.start_date,



                    scheduled_guard_ids,



                )



                if len(deployment_guards) < total_required:



                    shortage_messages.append(



                        f"{deployment.site} has {len(deployment_guards)} available unique guard(s) for {total_required} required shift slot(s) on {mark_day}. Assign more guards directly to this site."



                    )



                guard_offset = 0







                for shift_type in shift_types:



                    shift = get_default_shift(shift_type)



                    required_guards = required_by_shift[shift_type]



                    assigned_shift_guards = deployment_shift_guards(deployment, shift_type)



                    if assigned_shift_guards:



                        scheduled_guards = assigned_shift_guards[:required_guards]



                    else:



                        scheduled_guards = deployment_guards[guard_offset : guard_offset + required_guards]



                    guard_offset += required_guards



                    for scheduled_guard in scheduled_guards:



                        scheduled_guard_ids.add(scheduled_guard.pk)



                        attendance = attendance_records.get((deployment.pk, scheduled_guard.pk, shift_type))



                        if attendance and attendance.attended_guard_id:



                            attended_guard = attendance.attended_guard



                        elif attendance and not attendance.present:



                            attended_guard = None



                        else:



                            attended_guard = scheduled_guard



                        row_key = f"{deployment.pk}_{shift_type}_{scheduled_guard.pk}"



                        roster_rows.append(



                            {



                                "row_key": row_key,
                                "review_status": (
                                    attendance.get_verification_status_display()
                                    if attendance and (attendance.recorded_by_id or attendance.verification_status != "pending")
                                    else "Not recorded"
                                ),
                                "review_reason": attendance.review_reason if attendance else "",
                                "recordable": (
                                    not attendance or (
                                        attendance.verification_status == "pending"
                                        and attendance.recorded_by_id in (None, request.user.pk)
                                    )
                                ),



                                "deployment": deployment,



                                "scheduled_guard": scheduled_guard,



                                "scheduled_guard_id": scheduled_guard.pk,



                                "shift_date": mark_day,



                                "shift_type": shift.get_shift_type_display(),



                                "shift_type_value": shift_type,



                                "present": bool(attendance.present) if attendance else False,



                                "attended_guard_id": attended_guard.pk if attended_guard else "",



                                "reason": attendance.reason if attendance and attendance.reason else "",



                            }



                        )



            if shortage_messages:



                attendance_hint = " ".join([message for message in [attendance_hint, *shortage_messages] if message])



        context = {



            "model_name": model_name,



            "title": "Roster Attendances",



            "sites": sites,



            "guard_choices": guard_choices,



            "absence_reasons": absence_reasons,



            "selected_site": selected_site,



            "selected_site_id": selected_site_id,



            "mark_date": mark_date,



            "roster_rows": roster_rows,
            "has_recordable_rows": any(row["recordable"] for row in roster_rows),



            "attendance_hint": attendance_hint,



        }



        return render_page(request, "webroaster/attendance_roster.html", context, model_name)







    if model_name == "salaries":



        from webroaster.scoped_operational_views import scoped_salary_interface
        return scoped_salary_interface(request)







    if model_name == "budgets":



        refresh_budget_audit_notifications()







    if model_name == "expenses":



        refresh_expense_accountability_notifications()







    if model_name == "paymees":



        sync_receivables_from_payments()







    objects = optimized_model_queryset(config, config.get("fields", [])).order_by(config["model"]._meta.pk.name)



    if model_name == "salaries":



        objects = payroll_salary_queryset().order_by("employee__employee_number", "salary_id")



    if model_name == "assets":



        objects = asset_stock_groups(objects.prefetch_related("assignments"))



        for asset_group in objects:



            if asset_group.is_low_stock:



                messages.warning(request, asset_group.low_stock_message)



    context = {



        "model_name": model_name,



        "title": config["title"],



        "fields": config["fields"],



        "field_labels": [get_field_label(config["model"], field) for field in config["fields"]],



        "rows": build_rows(objects, config["fields"]),



        "managed_table": config.get("managed_table", False),



    }



    return render_page(request, "webroaster/model_list.html", context, model_name)











def model_export(request, model_name):



    from enterprise.tenant_queries import SUPPORTED_MODELS


    from .tenant_records import dispatch as tenant_dispatch


    if model_name in {"assets", "clients", "positions", "suppliers"}:


        tenant_config = get_config(model_name)


        tenant_model = tenant_config["model"]


        if tenant_model._meta.label_lower not in SUPPORTED_MODELS:


            from django.core.exceptions import PermissionDenied


            raise PermissionDenied("Unexpected protected model.")


        from enterprise.tenant_application import authorized_organizations

        from django.core.exceptions import PermissionDenied

        if not request.user.is_authenticated or not request.user.is_active:

            raise PermissionDenied("Active authentication required.")

        if not authorized_organizations(

            user=request.user,

            model=tenant_model,

            action="view",

        ).exists():

            raise PermissionDenied("Enterprise scope authorization required.")

        return tenant_dispatch(


            request, model_name, tenant_model,


            "export"


        )





    config = get_config(model_name)



    require_model_access(request, model_name)



    if model_name == "paymees":



        sync_receivables_from_payments()







    model = config["model"]



    fields = config.get("fields", [])



    timestamp = timezone.localtime().strftime("%Y%m%d-%H%M%S")



    response = HttpResponse(content_type="text/csv")



    response["Content-Disposition"] = f'attachment; filename="{model_name}-{timestamp}.csv"'







    writer = csv.writer(response)



    writer.writerow(fields)



    ordering = config.get("ordering") or [model._meta.pk.name]



    objects = optimized_model_queryset(config, fields).order_by(*ordering)



    if model_name == "assets":



        objects = asset_stock_groups(objects.prefetch_related("assignments"))



    for obj in objects:



        writer.writerow([get_field_value(obj, field) for field in fields])



    return response











def model_import(request, model_name):



    from enterprise.tenant_queries import SUPPORTED_MODELS


    from .tenant_records import dispatch as tenant_dispatch


    if model_name in {"assets", "clients", "positions", "suppliers"}:


        tenant_config = get_config(model_name)


        tenant_model = tenant_config["model"]


        if tenant_model._meta.label_lower not in SUPPORTED_MODELS:


            from django.core.exceptions import PermissionDenied


            raise PermissionDenied("Unexpected protected model.")


        from enterprise.tenant_application import authorized_organizations

        from django.core.exceptions import PermissionDenied

        if not request.user.is_authenticated or not request.user.is_active:

            raise PermissionDenied("Active authentication required.")

        if not authorized_organizations(

            user=request.user,

            model=tenant_model,

            action="add",

        ).exists():

            raise PermissionDenied("Enterprise scope authorization required.")

        return tenant_dispatch(


            request, model_name, tenant_model,


            "import"


        )





    config = get_config(model_name)



    require_model_access(request, model_name)



    if config.get("managed_table"):



        messages.info(request, f"{managed_table_message(config)} It cannot be imported.")



        return redirect("webroaster:list", model_name=model_name)







    import_fields = csv_import_fields(config)



    errors = []



    saved_count = 0







    if request.method == "POST":



        uploaded_file = request.FILES.get("import_file")



        if not uploaded_file:



            errors.append("Choose a CSV file to import.")



        elif not uploaded_file.name.lower().endswith(".csv"):



            errors.append("Import file must be a .csv file.")



        else:



            decoded_file = uploaded_file.read().decode("utf-8-sig")



            reader = csv.DictReader(io.StringIO(decoded_file, newline=""))



            missing_fields = [field for field in import_fields if field not in (reader.fieldnames or [])]



            if missing_fields:



                errors.append("Missing CSV column(s): " + ", ".join(missing_fields))



            else:



                with transaction.atomic():



                    for line_number, raw_row in enumerate(reader, start=2):



                        row = normalize_csv_row(raw_row)



                        if not any(row.get(field) for field in import_fields):



                            continue



                        form_data = prepare_csv_form_data(config["form"], config, row)



                        form = config["form"](form_data, required_only=config.get("required_only", True))



                        if form.is_valid():



                            form.save()



                            saved_count += 1



                        else:



                            for field_name, field_errors in form.errors.items():



                                label = field_name if field_name != "__all__" else "row"



                                errors.append(f"Line {line_number} {label}: {'; '.join(field_errors)}")



                    if errors:



                        transaction.set_rollback(True)



                if saved_count and not errors:



                    messages.success(request, f"{saved_count} {config['title']} record(s) imported successfully.")



                    return redirect("webroaster:list", model_name=model_name)







    context = {



        "model_name": model_name,



        "title": f"Import {config['title']}",



        "import_fields": import_fields,



        "errors": errors,



    }



    return render_page(request, "webroaster/model_import.html", context, model_name)











def model_detail(request, model_name, pk):



    from enterprise.tenant_queries import SUPPORTED_MODELS


    from .tenant_records import dispatch as tenant_dispatch


    if model_name in {"assets", "clients", "positions", "suppliers"}:


        tenant_config = get_config(model_name)


        tenant_model = tenant_config["model"]


        if tenant_model._meta.label_lower not in SUPPORTED_MODELS:


            from django.core.exceptions import PermissionDenied


            raise PermissionDenied("Unexpected protected model.")


        from enterprise.tenant_application import authorized_organizations

        from django.core.exceptions import PermissionDenied

        if not request.user.is_authenticated or not request.user.is_active:

            raise PermissionDenied("Active authentication required.")

        if not authorized_organizations(

            user=request.user,

            model=tenant_model,

            action="view",

        ).exists():

            raise PermissionDenied("Enterprise scope authorization required.")

        return tenant_dispatch(


            request, model_name, tenant_model,


            "detail", pk=pk


        )





    config = get_config(model_name)



    require_model_access(request, model_name)



    if model_name == "paymees":



        sync_receivables_from_payments()







    fields = config.get("detail_fields", [field.name for field in config["model"]._meta.fields])



    obj = get_object_or_404(optimized_model_queryset(config, fields), pk=pk)



    context = {



        "model_name": model_name,



        "title": config["title"],



        "object": obj,



        "pk": obj.pk,



        "details": [(get_field_label(config["model"], field), get_field_value(obj, field)) for field in fields],



        "managed_table": config.get("managed_table", False),



    }



    if model_name == "incidents":



        context["notifications"] = obj.notifications.select_related("recipient").order_by("-notified_at")



        return render_page(request, "webroaster/incident_detail.html", context, model_name)



    return render_page(request, "webroaster/model_detail.html", context, model_name)











def model_create(request, model_name):



    from enterprise.tenant_queries import SUPPORTED_MODELS


    from .tenant_records import dispatch as tenant_dispatch


    if model_name in {"assets", "clients", "positions", "suppliers"}:


        tenant_config = get_config(model_name)


        tenant_model = tenant_config["model"]


        if tenant_model._meta.label_lower not in SUPPORTED_MODELS:


            from django.core.exceptions import PermissionDenied


            raise PermissionDenied("Unexpected protected model.")


        from enterprise.tenant_application import authorized_organizations

        from django.core.exceptions import PermissionDenied

        if not request.user.is_authenticated or not request.user.is_active:

            raise PermissionDenied("Active authentication required.")

        if not authorized_organizations(

            user=request.user,

            model=tenant_model,

            action="add",

        ).exists():

            raise PermissionDenied("Enterprise scope authorization required.")

        return tenant_dispatch(


            request, model_name, tenant_model,


            "create"


        )





    config = get_config(model_name)



    require_model_access(request, model_name)



    if config.get("managed_table"):



        messages.info(request, managed_table_message(config))



        return redirect("webroaster:list", model_name=model_name)



    if model_name == "incidents":



        form = config["form"](request.POST or None, request.FILES or None, required_only=False)



        if request.method == "POST" and form.is_valid():



            incident = form.save()



            messages.success(request, "Incident record created successfully.")



            return redirect("webroaster:detail", model_name=model_name, pk=incident.pk)



        context = {



            "model_name": model_name,



            "title": "Add Incident",



            "form": form,



            "submit_label": "Save Incident",



            "incident_form_layout": True,



            "incident_guard_choices_by_site": incident_guard_choices_by_site(),



        }



        return render_page(request, "webroaster/model_form.html", context, model_name)



    if model_name == "leaves":



        form = config["form"](request.POST or None, request.FILES or None, required_only=False)



        if request.method == "POST" and form.is_valid():



            leave = form.save(commit=False)



            leave.application_status = "draft" if request.POST.get("action") == "draft" else "submitted"



            if leave.application_status == "draft":



                leave.operations_verification_status = "pending"



                leave.approval_status = "pending"



            leave.save()



            if leave.application_status == "submitted":



                leave.notify_submission()



            messages.success(request, "Leave request saved as draft." if leave.application_status == "draft" else "Leave request submitted successfully.")



            return redirect("webroaster:detail", model_name=model_name, pk=leave.pk)



        context = {



            "model_name": model_name,



            "title": "Apply for Leave",



            "form": form,



            "submit_label": "Submit",



        }



        return render_page(request, "webroaster/leave_form.html", context, model_name)



    if model_name == "assets":



        form = config["form"](request.POST or None, request.FILES or None, required_only=False)



        if request.method == "POST" and form.is_valid():



            asset = form.save()



            messages.success(request, "Asset record created successfully.")



            return redirect("webroaster:detail", model_name=model_name, pk=asset.pk)



        context = {



            "model_name": model_name,



            "title": "Add Asset",



            "form": form,



            "submit_label": "Save Asset",



        }



        return render_page(request, "webroaster/asset_form.html", context, model_name)



    if model_name == "invoices":



        invoice_instance = Invoice()



        form = config["form"](request.POST or None, request.FILES or None, instance=invoice_instance, required_only=config.get("required_only", True))



        form.fields.pop("status", None)



        item_post_data = invoice_item_post_data(request)



        has_invoice_items = request.method != "POST" or item_post_data is not None



        invoice_item_formset = InvoiceBillableItemFormSet(item_post_data if has_invoice_items else None, instance=invoice_instance, prefix="items")



        invoice_items_are_valid = not has_invoice_items or invoice_item_formset.is_valid()



        if request.method == "POST" and form.is_valid() and invoice_items_are_valid:



            invoice_mode = form.cleaned_data.get("invoice_mode", "consolidated")



            if invoice_mode == "split_sites":



                contract = form.cleaned_data["contract"]



                if not contract.sites.exists():



                    form.add_error("sites", "The selected contract has no sites to invoice separately.")



                else:



                    with transaction.atomic():



                        invoices = create_split_site_invoices(form)



                    if has_invoice_items and invoice_item_formset_has_rows(invoice_item_formset):



                        messages.info(request, "Provisional items are only added in the consolidated invoice option, so they were not duplicated across site invoices.")



                    notification_failures = [



                        result["error"]



                        for result in (notify_invoice_issued(invoice, request) for invoice in invoices)



                        if not result["sent"]



                    ]



                    messages.success(request, f"{len(invoices)} site invoice(s) issued with separate invoice numbers.")



                    for failure in notification_failures:



                        messages.warning(request, failure)



                    return redirect("webroaster:list", model_name=model_name)



            else:



                with transaction.atomic():



                    invoice = form.save(commit=False)



                    invoice.status = "sent"



                    invoice.save()



                    form.save_m2m()



                    if has_invoice_items:



                        invoice_item_formset.instance = invoice



                        invoice_item_formset.save()



                    invoice.save(update_fields=invoice_update_fields())



                notification = notify_invoice_issued(invoice, request)



                messages.success(request, "Invoice issued successfully. Guarding services and provisional items are included on one invoice.")



                if not notification["sent"]:



                    messages.warning(request, notification["error"])



                return redirect("webroaster:detail", model_name=model_name, pk=invoice.pk)



        context = {



            "model_name": model_name,



            "title": "Add Invoice",



            "form": form,



            "invoice_form_layout": True,



            "invoice_item_formset": invoice_item_formset,



            "invoice_item_prices_json": invoice_item_price_payload(),



            "submit_label": "Save Invoice",



            "invoice_issue_notice": "Saving this invoice issues it and emails the client contact.",



        }



        return render_page(request, "webroaster/model_form.html", context, model_name)







    if model_name == "supplier-proformas":



        proforma_instance = SupplierProformaInvoice()



        form = config["form"](request.POST or None, request.FILES or None, instance=proforma_instance, required_only=config.get("required_only", True))



        item_formset = SupplierProformaInvoiceItemFormSet(request.POST or None, instance=proforma_instance, prefix="proforma_items")



        if request.method == "POST":



            form_is_valid = form.is_valid()



            item_formset_is_valid = item_formset.is_valid()



            if form_is_valid and item_formset_is_valid and not proforma_item_formset_has_rows(item_formset):



                item_formset._non_form_errors = item_formset.error_class(["Add at least one proforma item line."])



                item_formset_is_valid = False



            if form_is_valid and item_formset_is_valid:



                form_is_valid = validate_proforma_total_against_requisition(form, item_formset)



            if form_is_valid and item_formset_is_valid:



                try:



                    with transaction.atomic():



                        proforma = form.save()



                        item_formset.instance = proforma



                        item_formset.save()



                        proforma.save(update_fields=["subtotal_amount", "tax_amount", "total_amount", "status", "purchase_order", "updated_at"])



                except ValidationError as exc:



                    form.add_error(None, exc)



                else:



                    messages.success(request, "Supplier proforma saved. Subtotal, tax, and total were calculated from item lines.")



                    return redirect("webroaster:detail", model_name=model_name, pk=proforma.pk)



        context = {



            "model_name": model_name,



            "title": "Add Supplier Proforma",



            "form": form,



            "proforma_item_formset": item_formset,



            "proforma_item_prices_json": proforma_item_price_payload(),



            "submit_label": "Save Proforma",



        }



        return render_page(request, "webroaster/model_form.html", context, model_name)



    if model_name == "deployments":



        form = config["form"](request.POST or None, request.FILES or None, required_only=False)



        if request.method == "POST" and form.is_valid():



            deployment = form.save()



            messages.success(request, "Deployment saved successfully.")



            return redirect("webroaster:detail", model_name=model_name, pk=deployment.pk)



        context = {



            "model_name": model_name,



            "title": "Add Deployment",



            "form": form,



            "deployment_form_layout": True,



            "submit_label": "Save Deployment",



        }



        return render_page(request, "webroaster/model_form.html", context, model_name)



    if model_name == "performance-evaluations":



        form = config["form"](request.POST or None, request.FILES or None, required_only=False)



        if request.method == "POST" and form.is_valid():



            evaluation = form.save()



            messages.success(request, "Performance evaluation saved successfully.")



            return redirect("webroaster:detail", model_name=model_name, pk=evaluation.pk)



        context = {



            "model_name": model_name,



            "title": "Add Performance Evaluation",



            "form": form,



            "performance_evaluation_layout": True,



            "submit_label": "Save Evaluation",



        }



        return render_page(request, "webroaster/model_form.html", context, model_name)



    if model_name == "documents":



        DocumentFormSet = modelformset_factory(



            Document,



            form=DocumentForm,



            fields=("doc_type", "file_path", "expiry_date"),



            extra=3,



            can_delete=False,



        )



        employee_id = request.POST.get("employee") or request.GET.get("employee", "")



        selected_employee = Employee.objects.filter(pk=employee_id).first() if employee_id else None



        entry_formset = DocumentFormSet(



            request.POST or None,



            request.FILES or None,



            queryset=Document.objects.none(),



            prefix="records",



        )



        if request.method == "POST":



            if not selected_employee:



                messages.error(request, "Choose the employee these documents belong to.")



            elif entry_formset.is_valid():



                documents = entry_formset.save(commit=False)



                documents = [document for document in documents if document.doc_type or document.file_path or document.expiry_date]



                if documents:



                    for document in documents:



                        document.employee = selected_employee



                        document.save()



                    messages.success(request, f"{len(documents)} document(s) saved for {selected_employee}.")



                    return redirect("webroaster:list", model_name=model_name)



                messages.warning(request, "Add at least one document before saving.")



        context = {



            "model_name": model_name,



            "title": "Add Employee Documents",



            "entry_formset": entry_formset,



            "employees": Employee.objects.order_by("first_name", "last_name", "employee_number"),



            "selected_employee": selected_employee,



            "submit_label": "Save Documents",



        }



        return render_page(request, "webroaster/document_upload.html", context, model_name)



    CreateFormSet = build_create_formset(config)



    initial_rows = []



    selected_approval_requisition = None



    if model_name == "procurement-approvals" and request.method == "GET":



        requisition_id = request.GET.get("requisition", "")



        if requisition_id:



            selected_approval_requisition = ProcurementRequisition.objects.filter(pk=requisition_id, status="submitted").select_related("requested_by", "preferred_supplier").first()



            if selected_approval_requisition:



                initial_rows = [{



                    "requisition": selected_approval_requisition,



                    "decision": "approved",



                    "approved_amount": selected_approval_requisition.estimated_amount,



                }]



    formset_post_data = procurement_request_post_data(request) if model_name == "procurement-requisitions" else request.POST or None



    entry_formset = CreateFormSet(



        formset_post_data,



        request.FILES or None,



        queryset=config["model"].objects.none(),



        prefix="records",



        initial=initial_rows,



    )



    if request.method == "POST" and entry_formset.is_valid():



        if model_name == "asset-assignments":



            asset_ids = {



                form.cleaned_data["asset"].pk



                for form in entry_formset.forms



                if form.cleaned_data.get("asset")



                and form.cleaned_data.get("status")



                in Asset.STOCK_CONSUMING_ASSIGNMENT_STATUSES



            }



            try:



                with transaction.atomic():



                    stock_before = asset_stock_snapshot(asset_ids)



                    objects = entry_formset.save()



                    stock_after = asset_stock_snapshot(asset_ids)



            except ValidationError as exc:



                entry_formset._non_form_errors = entry_formset.error_class(



                    exc.messages



                )



                objects = []



            else:



                notify_asset_stock_threshold(request, stock_before, stock_after)



        else:



            objects = entry_formset.save()



        show_save_warnings(request, objects)



        if model_name == "advances":



            for advance in objects:



                advance.notify_submission()



        if model_name == "disciplinary-actions":



            for obj in objects:



                notify_disciplinary_employee(obj)



        if objects:



            messages.success(request, f"{len(objects)} {config['title']} record(s) created successfully.")



            if len(objects) == 1:



                return redirect("webroaster:detail", model_name=model_name, pk=objects[0].pk)



            return redirect("webroaster:list", model_name=model_name)



        if not entry_formset.non_form_errors():



            messages.warning(request, "Enter at least one row before saving.")







    context = {



        "model_name": model_name,



        "title": f"Add {config['title']}",



        "entry_formset": entry_formset,



        "entry_field_labels": [field.label for field in entry_formset.empty_form.visible_fields()],



        "submit_label": "Save Records",



        "selected_approval_requisition": selected_approval_requisition,



        "incident_form_layout": model_name == "incidents",



    }



    if model_name == "asset-assignments":



        context["asset_assignment_asset_types"] = asset_assignment_type_map()



        context["asset_assignment_stock"] = asset_assignment_stock_map()



        context["low_stock_threshold"] = Asset.LOW_STOCK_THRESHOLD



    return render_page(request, "webroaster/model_form.html", context, model_name)



def model_update(request, model_name, pk):



    from enterprise.tenant_queries import SUPPORTED_MODELS


    from .tenant_records import dispatch as tenant_dispatch


    if model_name in {"assets", "clients", "positions", "suppliers"}:


        tenant_config = get_config(model_name)


        tenant_model = tenant_config["model"]


        if tenant_model._meta.label_lower not in SUPPORTED_MODELS:


            from django.core.exceptions import PermissionDenied


            raise PermissionDenied("Unexpected protected model.")


        from enterprise.tenant_application import authorized_organizations

        from django.core.exceptions import PermissionDenied

        if not request.user.is_authenticated or not request.user.is_active:

            raise PermissionDenied("Active authentication required.")

        if not authorized_organizations(

            user=request.user,

            model=tenant_model,

            action="change",

        ).exists():

            raise PermissionDenied("Enterprise scope authorization required.")

        return tenant_dispatch(


            request, model_name, tenant_model,


            "update", pk=pk


        )





    config = get_config(model_name)



    require_model_access(request, model_name)



    if config.get("managed_table"):



        messages.info(request, managed_table_message(config))



        return redirect("webroaster:list", model_name=model_name)



    obj = get_object_or_404(config["model"], pk=pk)



    if model_name == "assets":



        form = config["form"](request.POST or None, request.FILES or None, instance=obj, required_only=False)



        if request.method == "POST" and form.is_valid():



            asset = form.save()



            messages.success(request, "Asset record updated successfully.")



            return redirect("webroaster:detail", model_name=model_name, pk=asset.pk)



        context = {



            "model_name": model_name,



            "title": "Edit Asset",



            "form": form,



            "object": obj,



            "pk": obj.pk,



            "submit_label": "Save Asset",



        }



        return render_page(request, "webroaster/asset_form.html", context, model_name)



    if model_name == "leaves":



        form = config["form"](request.POST or None, request.FILES or None, instance=obj, required_only=False)



        if request.method == "POST" and form.is_valid():



            leave = form.save(commit=False)



            leave.application_status = "draft" if request.POST.get("action") == "draft" else "submitted"



            leave.save()



            if leave.application_status == "submitted":



                leave.notify_submission()



            messages.success(request, "Leave draft updated." if leave.application_status == "draft" else "Leave request submitted successfully.")



            return redirect("webroaster:detail", model_name=model_name, pk=leave.pk)



        context = {



            "model_name": model_name,



            "title": "Edit Leave Application",



            "form": form,



            "object": obj,



            "pk": obj.pk,



            "submit_label": "Submit",



        }



        return render_page(request, "webroaster/leave_form.html", context, model_name)



    form = config["form"](request.POST or None, request.FILES or None, instance=obj, required_only=config.get("required_only", True))



    deliverable_formset = None



    invoice_item_formset = None



    proforma_item_formset = None



    has_invoice_items = False







    if model_name == "contracts":



        deliverable_formset = ContractDeliverableFormSet(



            request.POST or None,



            instance=obj,



            prefix="deliverables",



        )







    if model_name == "invoices":



        item_post_data = invoice_item_post_data(request)



        has_invoice_items = request.method != "POST" or item_post_data is not None



        invoice_item_formset = InvoiceBillableItemFormSet(



            item_post_data if has_invoice_items else None,



            instance=obj,



            prefix="items",



        )







    if model_name == "supplier-proformas":



        proforma_item_formset = SupplierProformaInvoiceItemFormSet(



            request.POST or None,



            instance=obj,



            prefix="proforma_items",



        )







    if request.method == "POST":



        previous_invoice_status = obj.status if model_name == "invoices" else None



        form_is_valid = form.is_valid()



        formset_is_valid = deliverable_formset is None or deliverable_formset.is_valid()



        invoice_items_are_valid = invoice_item_formset is None or not has_invoice_items or invoice_item_formset.is_valid()



        proforma_items_are_valid = proforma_item_formset is None or proforma_item_formset.is_valid()



        if proforma_item_formset is not None and proforma_items_are_valid and not proforma_item_formset_has_rows(proforma_item_formset):



            proforma_item_formset._non_form_errors = proforma_item_formset.error_class(["Add at least one proforma item line."])



            proforma_items_are_valid = False



        if form_is_valid and formset_is_valid and invoice_items_are_valid and proforma_items_are_valid:



            asset_assignment_save_failed = False



            if model_name == "asset-assignments":



                asset_ids = {obj.asset_id, form.cleaned_data["asset"].pk}



                try:



                    with transaction.atomic():



                        stock_before = asset_stock_snapshot(asset_ids)



                        obj = form.save()



                        stock_after = asset_stock_snapshot(asset_ids)



                except ValidationError as exc:



                    for field_name, errors in exc.error_dict.items():



                        form.add_error(



                            field_name if field_name in form.fields else None,



                            errors,



                        )



                    obj.refresh_from_db()



                    asset_assignment_save_failed = True



                else:



                    notify_asset_stock_threshold(request, stock_before, stock_after)



            else:



                obj = form.save()



            if not asset_assignment_save_failed:



                show_save_warnings(request, obj)



                if model_name == "disciplinary-actions":



                    notify_disciplinary_employee(obj)



                if deliverable_formset is not None:



                    deliverable_formset.instance = obj



                    deliverable_formset.save()



                    obj.update_contract_value()



                if invoice_item_formset is not None and has_invoice_items:



                    invoice_item_formset.instance = obj



                    invoice_item_formset.save()



                    obj.save(update_fields=invoice_update_fields())



                if proforma_item_formset is not None:



                    proforma_item_formset.instance = obj



                    proforma_item_formset.save()



                    obj.save(update_fields=["subtotal_amount", "tax_amount", "total_amount", "status", "purchase_order", "updated_at"])



                if model_name == "invoices" and previous_invoice_status != "sent" and obj.status == "sent":



                    notification = notify_invoice_issued(obj, request)



                    if not notification["sent"]:



                        messages.warning(request, notification["error"])



                messages.success(request, f"{config['title']} record updated successfully.")



                return redirect("webroaster:detail", model_name=model_name, pk=obj.pk)







    context = {



        "model_name": model_name,



        "title": f"Edit {config['title']}",



        "form": form,



        "deliverable_formset": deliverable_formset,



        "invoice_item_formset": invoice_item_formset,



        "proforma_item_formset": proforma_item_formset,



        "proforma_item_prices_json": proforma_item_price_payload() if model_name == "supplier-proformas" else "{}",



        "invoice_item_prices_json": invoice_item_price_payload() if model_name == "invoices" else "{}",



        "object": obj,



        "pk": obj.pk,



        "submit_label": "Save",



        "performance_evaluation_layout": model_name == "performance-evaluations",



        "invoice_form_layout": model_name == "invoices",



        "incident_form_layout": model_name == "incidents",



        "deployment_form_layout": model_name == "deployments",



    }



    if model_name == "incidents":



        context["incident_guard_choices_by_site"] = incident_guard_choices_by_site()



    if model_name == "asset-assignments":



        context["asset_assignment_asset_types"] = asset_assignment_type_map()



        context["asset_assignment_stock"] = asset_assignment_stock_map(obj)



        context["low_stock_threshold"] = Asset.LOW_STOCK_THRESHOLD



    return render_page(request, "webroaster/model_form.html", context, model_name)







def model_delete(request, model_name, pk):



    from enterprise.tenant_queries import SUPPORTED_MODELS


    from .tenant_records import dispatch as tenant_dispatch


    if model_name in {"assets", "clients", "positions", "suppliers"}:


        tenant_config = get_config(model_name)


        tenant_model = tenant_config["model"]


        if tenant_model._meta.label_lower not in SUPPORTED_MODELS:


            from django.core.exceptions import PermissionDenied


            raise PermissionDenied("Unexpected protected model.")


        from enterprise.tenant_application import authorized_organizations

        from django.core.exceptions import PermissionDenied

        if not request.user.is_authenticated or not request.user.is_active:

            raise PermissionDenied("Active authentication required.")

        if not authorized_organizations(

            user=request.user,

            model=tenant_model,

            action="delete",

        ).exists():

            raise PermissionDenied("Enterprise scope authorization required.")

        return tenant_dispatch(


            request, model_name, tenant_model,


            "delete", pk=pk


        )





    config = get_config(model_name)



    require_model_access(request, model_name)



    if config.get("managed_table"):



        messages.info(request, managed_table_message(config))



        return redirect("webroaster:list", model_name=model_name)



    obj = get_object_or_404(config["model"], pk=pk)







    if request.method == "POST":



        obj.delete()



        messages.success(request, f"{config['title']} record deleted successfully.")



        return redirect("webroaster:list", model_name=model_name)







    context = {"model_name": model_name, "title": f"Delete {config['title']}", "object": obj}



    return render_page(request, "webroaster/model_confirm_delete.html", context, model_name)







