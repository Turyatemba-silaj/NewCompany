import smtplib
from datetime import timedelta

from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.core.mail import send_mail
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from .models import Contract, Invoice, Notification


def send_client_email_notification(
    *,
    content_object,
    category,
    title,
    message,
    action_url,
):
    recipient_email = content_object.client.email
    content_type = ContentType.objects.get_for_model(content_object)

    with transaction.atomic():
        content_object.__class__.objects.select_for_update().get(pk=content_object.pk)
        notification = Notification.objects.filter(
            category=category,
            content_type=content_type,
            object_id=content_object.pk,
            recipient_group="client_contact",
        ).first()
        if notification and notification.status == "sent":
            return {"sent": True, "error": ""}

        if notification is None:
            notification = Notification(
                category=category,
                content_type=content_type,
                object_id=content_object.pk,
                recipient_group="client_contact",
            )
        notification.title = title
        notification.message = message
        notification.action_url = action_url
        notification.status = "pending"

        if not recipient_email:
            notification.status = "failed"
            notification.save()
            return {"sent": False, "error": "The client contact email address is missing."}
        if not getattr(settings, "EMAIL_HOST", "") or "console.EmailBackend" in getattr(settings, "EMAIL_BACKEND", ""):
            notification.status = "failed"
            notification.save()
            return {"sent": False, "error": "SMTP email is not configured; no client email was sent."}

        try:
            sent_count = send_mail(
                subject=title,
                message=f"{message}\n\nView details: {action_url}",
                from_email=getattr(settings, "DEFAULT_FROM_EMAIL", None),
                recipient_list=[recipient_email],
                fail_silently=False,
            )
        except (OSError, smtplib.SMTPException) as exc:
            notification.status = "failed"
            notification.save()
            return {"sent": False, "error": f"Email to {recipient_email} failed: {exc}"}

        if sent_count != 1:
            notification.status = "failed"
            notification.save()
            return {"sent": False, "error": f"Email to {recipient_email} was not accepted by the email backend."}

        notification.status = "sent"
        notification.save()
        return {"sent": True, "error": ""}


def notify_expiring_contracts(request, today=None):
    today = today or timezone.localdate()
    expiry_cutoff = today + timedelta(days=Contract.EXPIRY_NOTICE_DAYS)
    contracts = Contract.objects.select_related("client").exclude(
        contract_status="terminated",
    ).filter(
        contract_start_date__lte=today,
        contract_end_date__range=(today, expiry_cutoff),
    ).order_by("contract_end_date", "contract_number")
    failures = []

    for contract in contracts:
        days_remaining = (contract.contract_end_date - today).days
        title = f"Contract expiry reminder: {contract.contract_number}"
        message = (
            f"The contract with {contract.client.client_name} expires on "
            f"{contract.contract_end_date} and has {days_remaining} days remaining. "
            "Please contact NewCompany to discuss renewal."
        )
        result = send_client_email_notification(
            content_object=contract,
            category=f"client_contract_expiry_{contract.contract_end_date:%Y%m%d}",
            title=title,
            message=message,
            action_url=request.build_absolute_uri(reverse("webroaster:client_service_report")),
        )
        if not result["sent"]:
            failures.append(result["error"])

    return failures


def notify_invoice_issued(invoice, request):
    title = f"Invoice {invoice.invoice_number} issued"
    message = (
        f"An invoice has been issued to {invoice.client.client_name}.\n"
        f"Invoice: {invoice.invoice_number}\n"
        f"Amount: UGX {invoice.total_amount:,.2f}\n"
        f"Invoice date: {invoice.invoice_date}\n"
        f"Due date: {invoice.due_date}"
    )
    return send_client_email_notification(
        content_object=invoice,
        category="client_invoice_issued",
        title=title,
        message=message,
        action_url=request.build_absolute_uri(reverse("webroaster:client_service_report")),
    )
