from django.core.management.base import BaseCommand, CommandError
from django.contrib.auth.models import Group
from django.db import connection, transaction


ENTERPRISE_ROLES = [
    "System Administrator",
    "CEO",
    "General Manager",
    "Regional Manager",
    "Branch Manager",
    "Head of Department",
    "Human Resources",
    "Operations Manager",
    "Operations Officer",
    "Head of Finance",
    "Finance Officer",
    "Cashier",
    "ICT Manager",
    "ICT Support Officer",
    "Legal Officer",
    "QHSE Manager",
    "QHSE Officer",
    "Internal Auditor",
    "Procurement Officer",
    "Logistics Officer",
    "Fleet Manager",
    "Marketing Manager",
    "Administration Officer",
    "Supervisor",
    "Client Services Officer",
    "Secretary",
    "Employee",
    "Guard",
    "Client",
]


class Command(BaseCommand):
    help = "Initialize SECURE360 enterprise roles."

    def add_arguments(self, parser):
        parser.add_argument(
            "--apply",
            action="store_true"
        )

    @transaction.atomic
    def handle(self, *args, **options):

        db = connection.settings_dict

        if (
            connection.vendor != "postgresql"
            or db["NAME"] != "NewCompany"
            or db["HOST"] not in (
                "localhost", "127.0.0.1", "::1"
            )
        ):
            raise CommandError(
                "Unexpected database. Operation stopped."
            )

        apply = options["apply"]

        created_count = 0
        existing_count = 0
        proposed_count = 0

        self.stdout.write(
            "===== SECURE360 ENTERPRISE ROLES ====="
        )

        for role in ENTERPRISE_ROLES:

            name = "SECURE360 | " + role

            group = Group.objects.filter(
                name=name
            ).first()

            if group:
                existing_count += 1
                self.stdout.write("EXISTS: " + name)

            elif apply:
                group, created = Group.objects.get_or_create(
                    name=name
                )

                if not created:
                    raise CommandError(
                        "Concurrent role creation detected."
                    )

                created_count += 1

                self.stdout.write(
                    self.style.SUCCESS("CREATED: " + name)
                )

            else:
                proposed_count += 1
                self.stdout.write("PROPOSED: " + name)

        self.stdout.write("")
        self.stdout.write(
            "Total enterprise roles: "
            + str(len(ENTERPRISE_ROLES))
        )
        self.stdout.write(
            "Created: " + str(created_count)
        )
        self.stdout.write(
            "Existing: " + str(existing_count)
        )
        self.stdout.write(
            "Proposed: " + str(proposed_count)
        )

        if apply:
            self.stdout.write(
                self.style.SUCCESS(
                    "ENTERPRISE ROLE INITIALIZATION COMPLETED"
                )
            )
        else:
            self.stdout.write(
                "PREVIEW ONLY - No database changes."
            )
