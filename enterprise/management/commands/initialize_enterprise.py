from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from enterprise.models import Organization, Department


DEPARTMENTS = [
    ("MGT", "Executive Management"),
    ("HR", "Human Resources"),
    ("OPS", "Operations"),
    ("FIN", "Finance and Accounting"),
    ("ICT", "Information and Communication Technology"),
    ("LEG", "Legal and Compliance"),
    ("QHSE", "Quality, Health, Safety and Environment"),
    ("PROC", "Procurement and Logistics"),
    ("FLT", "Fleet and Transport"),
    ("MKT", "Marketing and Business Development"),
    ("AUD", "Internal Audit"),
    ("ADM", "Administration"),
    ("CS", "Client Services"),
]


class Command(BaseCommand):

    help = "Initialize the SECURE360 organizational structure"

    def add_arguments(self, parser):

        parser.add_argument("--name", required=True)
        parser.add_argument("--code", required=True)
        parser.add_argument("--apply", action="store_true")

    @transaction.atomic
    def handle(self, *args, **options):

        name = options["name"].strip()
        code = options["code"].strip().upper()

        if not name or not code:
            raise CommandError("Organization name and code are required.")

        if len(name) > 200 or len(code) > 30:
            raise CommandError("Organization name or code is too long.")

        if Organization.objects.exclude(code=code).exists():
            raise CommandError(
                "Another organization exists. "
                "Multiple organizations are not yet supported safely."
            )

        existing = Organization.objects.filter(code=code).first()

        if existing and existing.name != name:
            raise CommandError(
                "Organization code already belongs to another name."
            )

        self.stdout.write(f"Organization: {name}")
        self.stdout.write(f"Code: {code}")

        if not options["apply"]:

            self.stdout.write("\nPREVIEW ONLY")

            for dept_code, dept_name in DEPARTMENTS:
                self.stdout.write(f"{dept_code}: {dept_name}")

            self.stdout.write(
                "\nNo database changes made. Use --apply to save."
            )
            return

        organization, created = Organization.objects.get_or_create(
            code=code,
            defaults={
                "name": name,
                "is_active": True,
            }
        )

        count = 0

        for dept_code, dept_name in DEPARTMENTS:

            department, created = Department.objects.get_or_create(
                organization=organization,
                code=dept_code,
                defaults={
                    "name": dept_name,
                    "is_active": True,
                }
            )

            if created:
                count += 1

            status = "Created" if created else "Existing"

            self.stdout.write(
                f"{dept_code}: {department.name} - {status}"
            )

        self.stdout.write(
            self.style.SUCCESS(
                f"\nInitialization complete. "
                f"New departments: {count}"
            )
        )
