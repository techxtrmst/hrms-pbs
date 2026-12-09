"""
Shared service helpers for transferring employees between entities/companies
while preserving all historical records (attendance, leaves, payslips, documents, etc.).
"""

from pathlib import Path

from django.conf import settings
from django.core.files import File
from django.db import transaction

from companies.models import (
    Company,
    Department,
    Designation,
    EmailDomain,
    Holiday,
    Location,
    LocationWeekOff,
    ShiftSchedule,
)
from employees.models import Employee

AIRONAUTS_DOMAINS = [
    "aironauts.com",
    "softstandard.com",
    "bluebixinc.com",
    "oppora.ai",
    "rmindstech.com",
    "trainingforce.tech",
    "contrivainc.com",
    "getfulltimejob.com",
]


def ensure_aironauts_company():
    """Ensure the Aironauts company, logo, and allowed email domains exist."""
    aironauts, created = Company.objects.get_or_create(
        slug="aironauts",
        defaults={
            "name": "Aironauts",
            "primary_domain": "aironauts.com",
            "allowed_domains": ",".join(["aironauts.com", "www.aironauts.com"] + AIRONAUTS_DOMAINS[1:]),
            "email_domain": "aironauts.com",
            "location": "BOTH",
            "contact_email": "admin@aironauts.com",
            "city": "Dhaka",
            "state": "Dhaka",
            "country": "Bangladesh",
            "currency": "BDT",
        },
    )
    logo_path = Path(settings.BASE_DIR) / "static" / "img" / "aironauts_logo.png"
    if logo_path.exists() and not aironauts.logo:
        with logo_path.open("rb") as f:
            aironauts.logo.save("aironauts_logo.png", File(f), save=True)

    for idx, domain in enumerate(AIRONAUTS_DOMAINS):
        EmailDomain.objects.get_or_create(
            company=aironauts,
            domain=domain,
            defaults={"is_primary": idx == 0, "is_active": True},
        )
    return aironauts, created


def _next_badge_number(prefix):
    """Return the next available integer suffix for a badge_id prefix."""
    last_emp = Employee.objects.filter(badge_id__startswith=prefix).order_by("-badge_id").first()
    if last_emp and last_emp.badge_id:
        try:
            return int(last_emp.badge_id[len(prefix) :]) + 1
        except (ValueError, IndexError):
            pass
    return 1


def _company_code(company):
    """Return the 3-letter company prefix used in Employee badge IDs."""
    comp_upper = (company.name or "").upper()
    if comp_upper in ["PETABYTZ", "PETABYTES"] or "PETABYTZ" in comp_upper:
        return "PBT"
    if comp_upper in ["SOFTSTANDARD", "SOFT STANDARD"] or "SOFTSTANDARD" in comp_upper:
        return "SSS"
    if "BLUEBIX" in comp_upper:
        return "BBS"
    return comp_upper[:3] if comp_upper else "EMP"


def _badge_prefix(target_company, location_name):
    """Compute the Employee badge_id prefix matching Employee.save() conventions."""
    loc_upper = (location_name or "").upper()
    comp_code = _company_code(target_company)
    if "HYDERABAD" in loc_upper or "HYD" in loc_upper or "INDIA" in loc_upper:
        return f"{comp_code}HYD"
    if "DHAKA" in loc_upper or "BANGLADESH" in loc_upper:
        return f"{comp_code}DHAKA"
    loc_code = loc_upper[:3] if loc_upper else "EMP"
    return f"{comp_code}{loc_code}"


def get_transfer_queryset(source_company, location_filter="", employee_ids=None):
    """Return employees in source_company matching the optional location filter and ID list."""
    qs = Employee.objects.select_related("user", "location", "assigned_shift").filter(company=source_company)
    if location_filter:
        qs = qs.filter(location__name__icontains=location_filter.strip())
    if employee_ids is not None:
        qs = qs.filter(id__in=employee_ids)
    return qs.order_by("id")


def preview_entity_transfer(
    source_company,
    target_company,
    location_filter="",
    generate_new_ids=True,
    employee_ids=None,
):
    """Build a non-destructive preview of employee transfers and their new badge IDs."""
    employees = list(get_transfer_queryset(source_company, location_filter, employee_ids))
    prefix_counters = {}
    used_badges = set()
    rows = []
    target_code = _company_code(target_company)
    for emp in employees:
        loc_name = emp.location.name if emp.location else ""
        if generate_new_ids:
            new_badge = None
            if emp.badge_id and len(emp.badge_id) > 3:
                candidate = f"{target_code}{emp.badge_id[3:]}"
                if (
                    candidate not in used_badges
                    and not Employee.objects.filter(badge_id=candidate).exclude(pk=emp.pk).exists()
                ):
                    new_badge = candidate
            if new_badge is None:
                prefix = _badge_prefix(target_company, loc_name)
                if prefix not in prefix_counters:
                    prefix_counters[prefix] = _next_badge_number(prefix)
                while True:
                    candidate = f"{prefix}{prefix_counters[prefix]:03d}"
                    prefix_counters[prefix] += 1
                    if (
                        candidate not in used_badges
                        and not Employee.objects.filter(badge_id=candidate).exclude(pk=emp.pk).exists()
                    ):
                        new_badge = candidate
                        break
            used_badges.add(new_badge)
        else:
            new_badge = emp.badge_id
        rows.append(
            {
                "employee": emp,
                "id": emp.id,
                "full_name": emp.user.get_full_name() or emp.user.email,
                "email": emp.user.email,
                "location_name": loc_name or "None",
                "old_badge_id": emp.badge_id or "(none)",
                "new_badge_id": new_badge,
            }
        )
    return rows


def _ensure_target_location(source_company, target_company, source_loc):
    """Get or create an equivalent Location (plus week-offs and holidays) under target_company."""
    if not source_loc:
        return None
    target_loc, _ = Location.objects.get_or_create(
        company=target_company,
        name=source_loc.name,
        defaults={
            "country_code": source_loc.country_code,
            "timezone": source_loc.timezone,
            "currency": source_loc.currency,
            "city": source_loc.city,
            "state": source_loc.state,
            "is_active": True,
        },
    )
    for wo in LocationWeekOff.objects.filter(company=source_company, location=source_loc):
        LocationWeekOff.objects.get_or_create(
            company=target_company,
            location=target_loc,
            defaults={
                "monday": wo.monday,
                "tuesday": wo.tuesday,
                "wednesday": wo.wednesday,
                "thursday": wo.thursday,
                "friday": wo.friday,
                "saturday": wo.saturday,
                "sunday": wo.sunday,
                "week_off_rules": wo.week_off_rules,
            },
        )
    for hol in Holiday.objects.filter(company=source_company, location=source_loc):
        Holiday.objects.get_or_create(
            company=target_company,
            location=target_loc,
            name=hol.name,
            date=hol.date,
            defaults={
                "holiday_type": hol.holiday_type,
                "description": hol.description,
                "is_active": hol.is_active,
                "year": hol.year,
            },
        )
    return target_loc


def _clone_shift(shift, target_company):
    """Return an equivalent ShiftSchedule under target_company, creating it if needed."""
    if not shift:
        return None
    target_shift, _ = ShiftSchedule.objects.get_or_create(
        company=target_company,
        name=shift.name,
        defaults={
            "shift_type": shift.shift_type,
            "start_time": shift.start_time,
            "end_time": shift.end_time,
            "grace_period_minutes": shift.grace_period_minutes,
            "is_active": shift.is_active,
        },
    )
    return target_shift


def execute_entity_transfer(
    source_company,
    target_company,
    location_filter="",
    generate_new_ids=True,
    employee_ids=None,
):
    """
    Atomically move matching employees from source_company to target_company,
    preserving all attendance, leave, payslip, and document history.
    """
    rows = preview_entity_transfer(
        source_company,
        target_company,
        location_filter=location_filter,
        generate_new_ids=generate_new_ids,
        employee_ids=employee_ids,
    )
    if not rows:
        return 0, []

    with transaction.atomic():
        for dept in Department.objects.filter(company=source_company):
            Department.objects.get_or_create(
                company=target_company,
                name=dept.name,
                defaults={"is_active": dept.is_active},
            )
        for desig in Designation.objects.filter(company=source_company):
            target_dept = None
            if desig.department:
                target_dept = Department.objects.filter(company=target_company, name=desig.department.name).first()
            Designation.objects.get_or_create(
                company=target_company,
                name=desig.name,
                defaults={"department": target_dept, "is_active": desig.is_active},
            )

        loc_cache = {}
        shift_cache = {}
        for row in rows:
            emp = row["employee"]
            loc_id = emp.location_id
            if loc_id not in loc_cache:
                loc_cache[loc_id] = _ensure_target_location(source_company, target_company, emp.location)
            target_loc = loc_cache[loc_id]

            shift_id = emp.assigned_shift_id
            if shift_id not in shift_cache:
                shift_cache[shift_id] = _clone_shift(emp.assigned_shift, target_company)
            target_shift = shift_cache[shift_id]

            emp.user.company = target_company
            emp.user.save(update_fields=["company"])

            emp.company = target_company
            emp.location = target_loc
            emp.badge_id = row["new_badge_id"]
            if target_shift is not None:
                emp.assigned_shift = target_shift
            emp.save(update_fields=["company", "location", "badge_id", "assigned_shift"])

    return len(rows), rows
