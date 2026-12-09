"""
Management command to set up multi-tenant companies
Creates Petabytz, Bluebix, and Softstandar with their respective configurations
"""

from pathlib import Path

from django.conf import settings
from django.core.files import File
from django.core.management.base import BaseCommand

from companies.models import Company, EmailDomain


class Command(BaseCommand):
    help = "Set up multi-tenant companies (Petabytz, Bluebix, Softstandard, Aironauts)"

    def handle(self, *args, **options):
        companies_data = [
            {
                "name": "Petabytz",
                "slug": "petabytz",
                "primary_domain": "petabytz.com",
                "allowed_domains": "petabytz.com,www.petabytz.com",
                "email_domain": "petabytz.com",
                "location": "INDIA",
                "contact_email": "admin@petabytz.com",
                "city": "Bangalore",
                "state": "Karnataka",
                "country": "India",
            },
            {
                "name": "Bluebix",
                "slug": "bluebix",
                "primary_domain": "bluebix.com",
                "allowed_domains": "bluebix.com,www.bluebix.com,bluebixhealth.com,bluebixinc.com",
                "email_domain": "bluebixhealth.com,bluebixinc.com",
                "location": "US",
                "contact_email": "admin@bluebix.com",
                "city": "New York",
                "state": "New York",
                "country": "United States",
            },
            {
                "name": "Softstandard",
                "slug": "softstandard",
                "primary_domain": "softstandard.com",
                "allowed_domains": "softstandard.com,www.softstandard.com,bluebixinc.com,rmindstech.com,oppora.ai,trainingforce.tech,contrivainc.com,getfulltimejob.com",
                "email_domain": "softstandard.com,bluebixinc.com,rmindstech.com,oppora.ai,trainingforce.tech,contrivainc.com,getfulltimejob.com",
                "location": "BOTH",
                "contact_email": "admin@softstandard.com",
                "city": "Multiple Locations",
                "state": "India & Dhaka",
                "country": "India & Bangladesh",
            },
            {
                "name": "Aironauts",
                "slug": "aironauts",
                "primary_domain": "aironauts.com",
                "allowed_domains": "aironauts.com,www.aironauts.com,softstandard.com,bluebixinc.com,rmindstech.com,oppora.ai,trainingforce.tech,contrivainc.com,getfulltimejob.com",
                "email_domain": "aironauts.com",
                "location": "BOTH",
                "contact_email": "admin@aironauts.com",
                "city": "Dhaka",
                "state": "Dhaka",
                "country": "Bangladesh",
                "currency": "BDT",
            },
        ]

        for company_data in companies_data:
            company, created = Company.objects.update_or_create(slug=company_data["slug"], defaults=company_data)

            if company.slug == "aironauts":
                logo_path = Path(settings.BASE_DIR) / "static" / "img" / "aironauts_logo.png"
                if logo_path.exists() and not company.logo:
                    with logo_path.open("rb") as f:
                        company.logo.save("aironauts_logo.png", File(f), save=True)
                for idx, domain in enumerate(
                    [
                        "aironauts.com",
                        "softstandard.com",
                        "bluebixinc.com",
                        "oppora.ai",
                        "rmindstech.com",
                        "trainingforce.tech",
                        "contrivainc.com",
                        "getfulltimejob.com",
                    ]
                ):
                    EmailDomain.objects.get_or_create(
                        company=company,
                        domain=domain,
                        defaults={"is_primary": idx == 0, "is_active": True},
                    )

            if created:
                self.stdout.write(self.style.SUCCESS(f"[CREATED] Company: {company.name} ({company.primary_domain})"))
            else:
                self.stdout.write(self.style.WARNING(f"[UPDATED] Company: {company.name} ({company.primary_domain})"))

        self.stdout.write(
            self.style.SUCCESS(
                "\n[SUCCESS] Multi-tenant setup complete!\n"
                "Companies created:\n"
                "  1. Petabytz (India) - petabytz.com\n"
                "  2. Bluebix (United States) - bluebix.com\n"
                "  3. Softstandard (India & Dhaka) - softstandard.com\n"
                "  4. Aironauts (Dhaka) - aironauts.com\n"
            )
        )
