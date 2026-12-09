"""
Safely move Dhaka-location employees from Softstandard to Aironauts
without losing any employee history (attendance, leaves, payslips, documents, etc.).

Usage:
    python manage.py move_dhaka_to_aironauts            # Dry-run preview (default)
    python manage.py move_dhaka_to_aironauts --dry-run  # Dry-run preview
    python manage.py move_dhaka_to_aironauts --execute  # Perform the actual move
"""

from django.core.management.base import BaseCommand, CommandError

from companies.models import Company
from employees.entity_transfer import (
    ensure_aironauts_company,
    execute_entity_transfer,
    preview_entity_transfer,
)


class Command(BaseCommand):
    help = "Move Dhaka-location employees from Softstandard to Aironauts without data loss."

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Preview changes without modifying the database (default unless --execute is passed).",
        )
        parser.add_argument(
            "--execute",
            action="store_true",
            help="Actually perform the migration in the database.",
        )

    def handle(self, *args, **options):
        execute = options["execute"] and not options["dry_run"]

        softstandard = (
            Company.objects.filter(slug="softstandard").first()
            or Company.objects.filter(name__iexact="Softstandard").first()
        )
        if not softstandard:
            raise CommandError("Softstandard company not found in database.")

        target_company = Company.objects.filter(slug="aironauts").first()
        if target_company is None and execute:
            target_company, _ = ensure_aironauts_company()

        # Use a lightweight placeholder name when Aironauts does not exist yet in dry-run
        preview_target = target_company or Company(name="Aironauts", slug="aironauts")
        rows = preview_entity_transfer(softstandard, preview_target, location_filter="dhaka", generate_new_ids=True)

        self.stdout.write(f"Found {len(rows)} Softstandard employee(s) in Dhaka location.")
        if not rows:
            self.stdout.write(self.style.WARNING("Nothing to move."))
            return

        self.stdout.write("\nPreview of employees to move:")
        self.stdout.write("-" * 80)
        for row in rows:
            self.stdout.write(
                f"  {row['old_badge_id']} -> {row['new_badge_id']} | {row['full_name']} "
                f"({row['email']}) | Loc: {row['location_name']}"
            )
        self.stdout.write("-" * 80)

        if not execute:
            self.stdout.write(
                self.style.WARNING("\n[DRY-RUN] No changes were made. Run with --execute to perform the move.")
            )
            return

        moved, _ = execute_entity_transfer(
            softstandard,
            target_company,
            location_filter="dhaka",
            generate_new_ids=True,
        )
        self.stdout.write(
            self.style.SUCCESS(
                f"\n[SUCCESS] Moved {moved} Dhaka employee(s) to {target_company.name} with all history preserved."
            )
        )
