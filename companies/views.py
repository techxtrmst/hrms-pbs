import contextlib
import json

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render

from core.decorators import admin_required
from employees.models import Employee

from .models import Announcement, Company, Location, LocationWeekOff


@login_required
@admin_required
def announcement_configuration(request):
    """
    Announcement Configuration View - Admin can create and manage announcements
    """
    # Get Company
    company = None
    if hasattr(request.user, "company") and request.user.company:
        company = request.user.company
    elif (
        hasattr(request.user, "employee_profile")
        and request.user.employee_profile
        and request.user.employee_profile.company
    ):
        company = request.user.employee_profile.company

    if not company and request.user.is_superuser:
        company = Company.objects.first()

    if not company:
        messages.error(
            request, "No company associated. Please associate your account with a company or create one first."
        )
        return redirect("dashboard")

    # Get all locations for this company
    locations = Location.objects.filter(company=company, is_active=True)

    # Handle POST requests (Create/Update/Delete)
    if request.method == "POST":
        action = request.POST.get("action")

        if action == "create":
            title = request.POST.get("title")
            content = request.POST.get("content")
            location_id = request.POST.get("location")

            is_active = request.POST.get("is_active") == "on"
            send_email = request.POST.get("send_email") == "on"
            image = request.FILES.get("image")

            if image:
                pass  # Allow any ratio, display handled in template

            if title and content:
                location = None
                if location_id:
                    location = Location.objects.filter(id=location_id, company=company).first()

                Announcement.objects.create(
                    company=company,
                    location=location,
                    title=title,
                    content=content,
                    image=image,
                    is_active=is_active,
                )

                if send_email:
                    recipients = Employee.objects.filter(company=company, is_active=True)
                    if location:
                        recipients = recipients.filter(location=location)

                    recipient_emails = [emp.user.email for emp in recipients if emp.user.email]

                    if recipient_emails:
                        try:
                            from django.core.mail import EmailMultiAlternatives
                            from django.template.loader import render_to_string

                            # Prepare content
                            content_html_formatted = content.replace(chr(10), "<br>")

                            # Determine Logo URL
                            company_logo_url = None
                            if company.logo:
                                with contextlib.suppress(Exception):
                                    company_logo_url = request.build_absolute_uri(company.logo.url)

                            # Context for template
                            context = {
                                "title": title,
                                "content_html": content_html_formatted,
                                "company_name": company.name,
                                "has_image": bool(image),
                                "company_logo_url": company_logo_url,
                            }

                            # Render HTML content
                            html_content = render_to_string("companies/emails/new_announcement.html", context)

                            # Create plain text version
                            text_content = f"{title}\n\n{content}\n\n--\n{company.name} HR Team"

                            email_msg = EmailMultiAlternatives(
                                subject=f"New Announcement: {title}",
                                body=text_content,
                                from_email="hrms@petabytz.com",
                                to=[],
                                bcc=recipient_emails,
                            )
                            email_msg.attach_alternative(html_content, "text/html")

                            # Attach image if present
                            if image:
                                import mimetypes

                                # Get the image content
                                image.seek(0)
                                img_data = image.read()

                                # Determine MIME type
                                mime_type = mimetypes.guess_type(image.name)[0] or "image/jpeg"

                                # Attach as inline image
                                email_msg.attach(image.name, img_data, mime_type)

                                # Also add as inline for HTML display
                                from email.mime.image import MIMEImage

                                img = MIMEImage(img_data)
                                img.add_header("Content-ID", "<announcement_image>")
                                img.add_header("Content-Disposition", "inline", filename=image.name)
                                email_msg.attach(img)

                                # Reset file pointer
                                image.seek(0)

                            email_msg.send(fail_silently=True)
                            messages.success(
                                request,
                                f"Announcement '{title}' created and emailed to {len(recipient_emails)} employees.",
                            )
                        except Exception as e:
                            messages.warning(request, f"Announcement created but email sending failed: {str(e)}")
                    else:
                        messages.success(
                            request, f"Announcement '{title}' created successfully! (No employees found to email)"
                        )
                else:
                    messages.success(request, f"Announcement '{title}' created successfully!")
            else:
                messages.error(request, "Title and content are required.")

        elif action == "update":
            announcement_id = request.POST.get("announcement_id", "").strip()
            if not announcement_id:
                messages.error(request, "Error: Announcement ID is missing. Please try again.")
                return redirect("companies:announcement_configuration")

            # Fetch announcement with flexible permissions for superusers
            query = Announcement.objects.filter(id=announcement_id)
            if not request.user.is_superuser:
                query = query.filter(company=company)

            announcement = query.first()
            if not announcement:
                messages.error(request, f"Error: Announcement with ID {announcement_id} not found.")
                return redirect("companies:announcement_configuration")

            announcement.title = request.POST.get("title")
            announcement.content = request.POST.get("content")
            location_id = request.POST.get("location")
            announcement.location = (
                Location.objects.filter(id=location_id, company=company).first() if location_id else None
            )
            announcement.is_active = request.POST.get("is_active") == "on"

            if "image" in request.FILES:
                announcement.image = request.FILES["image"]

            announcement.save()

            messages.success(request, f"Announcement '{announcement.title}' updated successfully!")

        elif action == "delete":
            announcement_id = request.POST.get("announcement_id", "").strip()
            if not announcement_id:
                messages.error(request, "Error: Announcement ID is missing. Please try again.")
                return redirect("companies:announcement_configuration")

            # Fetch announcement with flexible permissions for superusers
            query = Announcement.objects.filter(id=announcement_id)
            if not request.user.is_superuser:
                query = query.filter(company=company)

            announcement = query.first()
            if not announcement:
                messages.error(request, f"Error: Announcement with ID {announcement_id} not found.")
                return redirect("companies:announcement_configuration")

            title = announcement.title
            announcement.delete()
            messages.success(request, f"Announcement '{title}' deleted successfully!")

        return redirect("companies:announcement_configuration")

    # Get all announcements for this company
    announcements = Announcement.objects.filter(company=company).order_by("-created_at")

    return render(
        request,
        "companies/announcement_configuration.html",
        {
            "announcements": announcements,
            "locations": locations,
            "company": company,
        },
    )


@login_required
def week_off_config(request):
    # Ensure admin/HR access
    # Assuming 'role' attribute exists on User model or we check checking group/permission
    if not (request.user.role in ["COMPANY_ADMIN", "SUPERADMIN", "HR", "MANAGER"] or request.user.is_superuser):
        messages.error(request, "Access denied.")
        return redirect("dashboard")

    # helper for company
    company = None
    if hasattr(request.user, "company"):
        company = request.user.company
    elif request.user.employee_profile and request.user.employee_profile.company:
        company = request.user.employee_profile.company

    if not company:
        # Handle superuser without company or error
        if request.user.is_superuser:
            # Just pick first company for demo or handle appropriately
            company = Company.objects.first()
        else:
            messages.error(request, "No company associated.")
            return redirect("dashboard")

    locations = Location.objects.filter(company=company)
    selected_location_id = request.GET.get("location")
    selected_employee_id = request.GET.get("employee")
    selected_location = None
    selected_employee = None
    employees = []
    config = None

    day_defs = [
        (0, "monday", "Monday"),
        (1, "tuesday", "Tuesday"),
        (2, "wednesday", "Wednesday"),
        (3, "thursday", "Thursday"),
        (4, "friday", "Friday"),
        (5, "saturday", "Saturday"),
        (6, "sunday", "Sunday"),
    ]

    if selected_location_id:
        selected_location = get_object_or_404(Location, id=selected_location_id, company=company)
        employees = (
            Employee.objects.filter(company=company, location=selected_location, is_active=True)
            .select_related("user", "assigned_shift")
            .order_by("user__first_name", "user__last_name")
        )

        if selected_employee_id:
            selected_employee = get_object_or_404(
                Employee, id=selected_employee_id, company=company, location=selected_location
            )
            config = {
                "monday": selected_employee.week_off_monday,
                "tuesday": selected_employee.week_off_tuesday,
                "wednesday": selected_employee.week_off_wednesday,
                "thursday": selected_employee.week_off_thursday,
                "friday": selected_employee.week_off_friday,
                "saturday": selected_employee.week_off_saturday,
                "sunday": selected_employee.week_off_sunday,
                "week_off_rules": selected_employee.week_off_rules or {},
            }
        else:
            loc_cfg, created = LocationWeekOff.objects.get_or_create(
                location=selected_location, defaults={"company": company}
            )
            config = {
                "monday": loc_cfg.monday,
                "tuesday": loc_cfg.tuesday,
                "wednesday": loc_cfg.wednesday,
                "thursday": loc_cfg.thursday,
                "friday": loc_cfg.friday,
                "saturday": loc_cfg.saturday,
                "sunday": loc_cfg.sunday,
                "week_off_rules": loc_cfg.week_off_rules or {},
            }

        if request.method == "POST":
            day_flags = {}
            week_off_rules = {}
            for idx, key, _label in day_defs:
                is_enabled = key in request.POST
                day_flags[key] = is_enabled
                if is_enabled:
                    raw_weeks = request.POST.getlist(f"weeks_{idx}")
                    selected_weeks = sorted({int(w) for w in raw_weeks if w.isdigit() and 1 <= int(w) <= 5})
                    # If specific weeks (1..4) are selected (not all 5), store as week-of-month rule
                    if selected_weeks and len(selected_weeks) < 5:
                        week_off_rules[str(idx)] = selected_weeks

            apply_scope = request.POST.get("apply_scope", "location")
            checked_emp_ids = [int(eid) for eid in request.POST.getlist("employee_ids") if eid.isdigit()]

            emp_update_fields = {
                "week_off_monday": day_flags["monday"],
                "week_off_tuesday": day_flags["tuesday"],
                "week_off_wednesday": day_flags["wednesday"],
                "week_off_thursday": day_flags["thursday"],
                "week_off_friday": day_flags["friday"],
                "week_off_saturday": day_flags["saturday"],
                "week_off_sunday": day_flags["sunday"],
                "week_off_rules": week_off_rules,
            }

            if selected_employee:
                Employee.objects.filter(id=selected_employee.id, company=company).update(**emp_update_fields)
                messages.success(
                    request,
                    f"Week-off configuration updated specifically for {selected_employee.user.get_full_name()}.",
                )
            elif apply_scope == "selected_employees" and checked_emp_ids:
                updated_count = Employee.objects.filter(
                    id__in=checked_emp_ids, company=company, location=selected_location
                ).update(**emp_update_fields)
                messages.success(
                    request,
                    f"Week-off configuration applied to {updated_count} selected employee(s).",
                )
            elif apply_scope == "company":
                for loc in locations:
                    LocationWeekOff.objects.update_or_create(
                        location=loc,
                        defaults={"company": company, "week_off_rules": week_off_rules, **day_flags},
                    )
                updated_count = Employee.objects.filter(company=company, is_active=True).update(**emp_update_fields)
                messages.success(
                    request,
                    f"Week-off configuration applied to entire company ({company.name}) across all locations ({updated_count} employees).",
                )
            else:
                LocationWeekOff.objects.update_or_create(
                    location=selected_location,
                    defaults={"company": company, "week_off_rules": week_off_rules, **day_flags},
                )
                updated_count = Employee.objects.filter(
                    company=company, location=selected_location, is_active=True
                ).update(**emp_update_fields)
                messages.success(
                    request,
                    f"Week-off configuration updated for {selected_location.name} and applied to {updated_count} employees.",
                )

            redirect_url = f"{request.path}?location={selected_location.id}"
            if selected_employee:
                redirect_url += f"&employee={selected_employee.id}"
            return redirect(redirect_url)

    day_configs = []
    if config is not None:
        rules_dict = config.get("week_off_rules") or {}
        for idx, key, label in day_defs:
            day_configs.append(
                {
                    "idx": idx,
                    "key": key,
                    "label": label,
                    "short": label[:3],
                    "enabled": bool(config.get(key, False)),
                    "weeks": rules_dict.get(str(idx), []),
                }
            )

    # Prepare locations list with selection state to avoid template logic issues
    locations_list = []
    for loc in locations:
        loc.is_selected = selected_location and loc.id == selected_location.id
        locations_list.append(loc)

    return render(
        request,
        "companies/week_off_config.html",
        {
            "locations": locations_list,
            "selected_location": selected_location,
            "selected_employee": selected_employee,
            "employees": employees,
            "config": config,
            "day_configs": day_configs,
            "week_numbers": [(1, "1st"), (2, "2nd"), (3, "3rd"), (4, "4th"), (5, "5th")],
        },
    )


@login_required
def role_configuration(request):
    # Access Check
    if not (request.user.role in ["COMPANY_ADMIN", "SUPERADMIN", "HR"] or request.user.is_superuser):
        messages.error(request, "Access denied.")
        return redirect("dashboard")

    # Get Company
    company = None
    if hasattr(request.user, "company") and request.user.company:
        company = request.user.company
    elif hasattr(request.user, "employee_profile") and request.user.employee_profile.company:
        company = request.user.employee_profile.company

    if not company and request.user.is_superuser:
        from .models import Company

        company = Company.objects.first()
        if company:
            messages.info(request, f"Viewing configuration for {company.name}")

    if not company:
        messages.error(request, "No company associated.")
        return redirect("dashboard")

    from .models import Department, Designation

    if request.method == "POST":
        action = request.POST.get("action")

        if action == "add_department":
            name = request.POST.get("name")
            if name:
                Department.objects.get_or_create(company=company, name=name)
                messages.success(request, f"Department '{name}' added.")

        elif action == "delete_department":
            dept_id = request.POST.get("id")
            Department.objects.filter(id=dept_id, company=company).delete()
            # Note: Cascade delete might delete designations if linked, or set null.
            messages.success(request, "Department deleted.")

        elif action == "edit_department":
            dept_id = request.POST.get("id")
            name = request.POST.get("name")
            if dept_id and name:
                Department.objects.filter(id=dept_id, company=company).update(name=name)
                messages.success(request, f"Department updated to '{name}'.")

        elif action == "add_designation":
            name = request.POST.get("name")
            dept_id = request.POST.get("department_id")
            if name:
                dept = None
                if dept_id:
                    dept = Department.objects.filter(id=dept_id, company=company).first()
                Designation.objects.get_or_create(company=company, name=name, defaults={"department": dept})
                messages.success(request, f"Designation '{name}' added.")

        elif action == "delete_designation":
            desig_id = request.POST.get("id")
            Designation.objects.filter(id=desig_id, company=company).delete()
            messages.success(request, "Designation deleted.")

        elif action == "edit_designation":
            desig_id = request.POST.get("id")
            name = request.POST.get("name")
            dept_id = request.POST.get("department_id")
            if desig_id and name:
                dept = None
                if dept_id:
                    dept = Department.objects.filter(id=dept_id, company=company).first()
                Designation.objects.filter(id=desig_id, company=company).update(name=name, department=dept)
                messages.success(request, f"Designation updated to '{name}'.")

        return redirect("companies:role_configuration")

    departments = Department.objects.filter(company=company)
    designations = Designation.objects.filter(company=company).select_related("department")

    return render(
        request,
        "companies/role_configuration.html",
        {"departments": departments, "designations": designations},
    )


@login_required
def quick_add_department(request):
    """API view to quickly add a department"""
    if request.method == "POST":
        try:
            data = json.loads(request.body)
            name = data.get("name")
            company_id = data.get("company_id")

            # Get Company
            company = None

            if company_id:
                from .models import Company

                try:
                    # Allow if superuser or if ID matches user's company
                    target_company = Company.objects.get(id=company_id)
                    if (
                        request.user.is_superuser
                        or (hasattr(request.user, "company") and request.user.company == target_company)
                        or (request.user.employee_profile and request.user.employee_profile.company == target_company)
                    ):
                        company = target_company
                except Company.DoesNotExist:
                    pass

            # Fallback if no ID or lookup failed
            if not company:
                if hasattr(request.user, "company") and request.user.company:
                    company = request.user.company
                elif request.user.employee_profile and request.user.employee_profile.company:
                    company = request.user.employee_profile.company

            if not company:
                return JsonResponse({"status": "error", "message": "Company not found"}, status=400)

            # Check for duplicates
            from .models import Department

            dept, created = Department.objects.get_or_create(
                company=company, name__iexact=name, defaults={"name": name}
            )

            if not created:
                # If likely duplicates with different casing, return the existing one
                return JsonResponse(
                    {
                        "status": "error",
                        "message": "Department already exists",
                        "id": dept.id,
                        "name": dept.name,
                    }
                )

            return JsonResponse({"status": "success", "name": dept.name, "id": dept.id})

        except Exception as e:
            return JsonResponse({"status": "error", "message": str(e)}, status=500)
    return JsonResponse({"status": "error", "message": "Invalid request method"}, status=405)


@login_required
def quick_add_designation(request):
    """API view to quickly add a designation"""
    if request.method == "POST":
        try:
            data = json.loads(request.body)
            name = data.get("name")
            company_id = data.get("company_id")

            # Get Company
            company = None

            if company_id:
                from .models import Company

                try:
                    target_company = Company.objects.get(id=company_id)
                    if (
                        request.user.is_superuser
                        or (hasattr(request.user, "company") and request.user.company == target_company)
                        or (request.user.employee_profile and request.user.employee_profile.company == target_company)
                    ):
                        company = target_company
                except Company.DoesNotExist:
                    pass

            if not company:
                if hasattr(request.user, "company") and request.user.company:
                    company = request.user.company
                elif request.user.employee_profile and request.user.employee_profile.company:
                    company = request.user.employee_profile.company

            if not company:
                return JsonResponse({"status": "error", "message": "Company not found"}, status=400)

            # Check for duplicates
            from .models import Designation

            desig, created = Designation.objects.get_or_create(
                company=company, name__iexact=name, defaults={"name": name}
            )

            if not created:
                return JsonResponse(
                    {
                        "status": "error",
                        "message": "Designation already exists",
                        "id": desig.id,
                        "name": desig.name,
                    }
                )

            return JsonResponse({"status": "success", "name": desig.name, "id": desig.id})

        except Exception as e:
            return JsonResponse({"status": "error", "message": str(e)}, status=500)
    return JsonResponse({"status": "error", "message": "Invalid request method"}, status=405)


@login_required
def quick_add_shift(request):
    """API view to quickly add a shift schedule"""
    if request.method == "POST":
        try:
            data = json.loads(request.body)
            name = data.get("name")
            start_time = data.get("start_time")
            end_time = data.get("end_time")

            if not (name and start_time and end_time):
                return JsonResponse(
                    {"status": "error", "message": "Missing required fields"},
                    status=400,
                )

            company_id = data.get("company_id")

            # Get Company
            company = None

            if company_id:
                from .models import Company

                try:
                    target_company = Company.objects.get(id=company_id)
                    if (
                        request.user.is_superuser
                        or (hasattr(request.user, "company") and request.user.company == target_company)
                        or (request.user.employee_profile and request.user.employee_profile.company == target_company)
                    ):
                        company = target_company
                except Company.DoesNotExist:
                    pass

            if not company:
                if hasattr(request.user, "company") and request.user.company:
                    company = request.user.company
                elif request.user.employee_profile and request.user.employee_profile.company:
                    company = request.user.employee_profile.company

            if not company:
                return JsonResponse({"status": "error", "message": "Company not found"}, status=400)

            from .models import ShiftSchedule

            # Check for existing shift with same name (case-insensitive)
            existing_shift = ShiftSchedule.objects.filter(company=company, name__iexact=name).first()

            if existing_shift:
                return JsonResponse(
                    {
                        "status": "error",
                        "message": f"Shift '{existing_shift.name}' already exists",
                        "id": existing_shift.id,
                        "name": str(existing_shift),
                        "display": str(existing_shift),
                    }
                )

            # Create Shift
            shift = ShiftSchedule.objects.create(
                company=company,
                name=name,
                start_time=start_time,
                end_time=end_time,
                shift_type="MORNING",  # Default, can be inferred or added to form
            )

            return JsonResponse(
                {
                    "status": "success",
                    "name": str(shift),
                    "id": shift.id,
                    "display": str(shift),
                }
            )

        except Exception as e:
            return JsonResponse({"status": "error", "message": str(e)}, status=500)
    return JsonResponse({"status": "error", "message": "Invalid request method"}, status=405)


@login_required
@admin_required
def domain_configuration(request):
    """
    Email Domain Configuration View - Admin can manage allowed email domains
    """
    # Get Company
    company = None
    if hasattr(request.user, "company") and request.user.company:
        company = request.user.company
    elif request.user.employee_profile and request.user.employee_profile.company:
        company = request.user.employee_profile.company

    if not company:
        messages.error(request, "No company associated.")
        return redirect("dashboard")

    from .models import EmailDomain

    # Handle POST requests (Create/Update/Delete)
    if request.method == "POST":
        action = request.POST.get("action")

        if action == "create":
            domain = request.POST.get("domain", "").strip().lower()
            description = request.POST.get("description", "").strip()
            is_primary = request.POST.get("is_primary") == "on"

            if not domain:
                messages.error(request, "Domain is required.")
            else:
                # Validate domain format
                import re

                domain_pattern = (
                    r"^[a-zA-Z0-9]([a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?(\.[a-zA-Z0-9]([a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?)*$"
                )

                if not re.match(domain_pattern, domain):
                    messages.error(request, "Invalid domain format. Please enter a valid domain (e.g., example.com)")
                else:
                    # Check if domain already exists
                    if EmailDomain.objects.filter(company=company, domain=domain).exists():
                        messages.error(request, f"Domain '{domain}' already exists.")
                    else:
                        EmailDomain.objects.create(
                            company=company,
                            domain=domain,
                            description=description,
                            is_primary=is_primary,
                            created_by=request.user.get_full_name(),
                        )
                        messages.success(request, f"Domain '{domain}' added successfully!")

        elif action == "update":
            domain_id = request.POST.get("domain_id")
            domain_obj = get_object_or_404(EmailDomain, id=domain_id, company=company)

            domain_obj.description = request.POST.get("description", "").strip()
            domain_obj.is_primary = request.POST.get("is_primary") == "on"
            domain_obj.is_active = request.POST.get("is_active") == "on"
            domain_obj.save()

            messages.success(request, f"Domain '{domain_obj.domain}' updated successfully!")

        elif action == "delete":
            domain_id = request.POST.get("domain_id")
            domain_obj = get_object_or_404(EmailDomain, id=domain_id, company=company)

            # Check if there are employees using this domain
            from employees.models import Employee

            employees_count = Employee.objects.filter(
                company=company, user__email__iendswith=f"@{domain_obj.domain}"
            ).count()

            if employees_count > 0:
                messages.warning(
                    request,
                    f"Cannot delete domain '{domain_obj.domain}'. {employees_count} employee(s) are using this domain.",
                )
            else:
                domain_name = domain_obj.domain
                domain_obj.delete()
                messages.success(request, f"Domain '{domain_name}' deleted successfully!")

        elif action == "toggle_status":
            domain_id = request.POST.get("domain_id")
            domain_obj = get_object_or_404(EmailDomain, id=domain_id, company=company)
            domain_obj.is_active = not domain_obj.is_active
            domain_obj.save()

            status = "activated" if domain_obj.is_active else "deactivated"
            messages.success(request, f"Domain '{domain_obj.domain}' {status} successfully!")

        return redirect("companies:domain_configuration")

    # Get all email domains for this company
    email_domains = EmailDomain.objects.filter(company=company).order_by("-is_primary", "domain")

    # Get legacy domains from the old email_domain field
    legacy_domains = []
    if company.email_domain:
        legacy_domain_list = [d.strip().lower() for d in company.email_domain.split(",")]
        for legacy_domain in legacy_domain_list:
            # Check if this legacy domain is already in EmailDomain model
            if not email_domains.filter(domain=legacy_domain).exists():
                legacy_domains.append(legacy_domain)

    # Get employee count per domain
    from employees.models import Employee

    domain_stats = []
    for domain in email_domains:
        employee_count = Employee.objects.filter(company=company, user__email__iendswith=f"@{domain.domain}").count()
        domain_stats.append({"domain": domain, "employee_count": employee_count, "is_legacy": False})

    # Add legacy domains to stats
    for legacy_domain in legacy_domains:
        employee_count = Employee.objects.filter(company=company, user__email__iendswith=f"@{legacy_domain}").count()
        domain_stats.append(
            {
                "domain": {
                    "domain": legacy_domain,
                    "description": "Legacy domain from old configuration",
                    "is_primary": False,
                    "is_active": True,
                    "id": None,
                },
                "employee_count": employee_count,
                "is_legacy": True,
            }
        )

    context = {
        "title": "Domain Configuration",
        "company": company,
        "domain_stats": domain_stats,
        "total_domains": email_domains.count() + len(legacy_domains),
        "legacy_domains_count": len(legacy_domains),
    }

    return render(request, "companies/domain_configuration.html", context)
