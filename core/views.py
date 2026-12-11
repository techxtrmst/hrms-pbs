import calendar
import json
import random
from datetime import date, datetime, timedelta

import openpyxl
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Q
from django.db.models.functions import Lower
from django.http import HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from loguru import logger
from openpyxl.styles import Alignment, Font, PatternFill

from accounts.models import User
from companies.models import Holiday, PayrollConfiguration
from employees.models import (
    Attendance,
    Employee,
    HandbookSection,
    LeaveBalance,
    LeaveRequest,
    Payslip,
    PolicySection,
)
from employees.payroll_utils import calculate_payslip_breakdown, num2words_flexible

from .decorators import admin_required, manager_required
from .error_handling import (
    safe_get_employee_profile,
)
from .forms import ForgotPasswordForm, OTPVerificationForm, ResetPasswordForm
from .models import Notification, PasswordResetOTP
from .utils import save_pdf_to_model


def get_wished_users_today(user, today):
    """
    Returns a tuple of sets: (wished_birthdays_recipient_user_ids, wished_anniversaries_recipient_user_ids)
    for wishes sent by `user` on `today`.
    """
    wished_birthdays = set()
    wished_anniversaries = set()
    if not user or not user.is_authenticated:
        return wished_birthdays, wished_anniversaries
    try:
        sender_employee = user.employee_profile
    except Exception:
        return wished_birthdays, wished_anniversaries

    from django.contrib.contenttypes.models import ContentType

    from core.models import Notification

    emp_ct = ContentType.objects.get_for_model(sender_employee)
    today_wishes = Notification.objects.filter(
        notification_type="BIRTHDAY_WISH",
        content_type=emp_ct,
        object_id=sender_employee.id,
        created_at__date=today,
    )
    for wish in today_wishes:
        parts = wish.message.split("|||")
        if len(parts) >= 3:
            wish_type = parts[2]
            if wish_type == "birthday":
                wished_birthdays.add(wish.recipient_id)
            elif wish_type == "anniversary":
                wished_anniversaries.add(wish.recipient_id)
    return wished_birthdays, wished_anniversaries


def service_worker(request):
    """Serve the service worker file with correct MIME type and root scope capability"""
    import os

    from django.conf import settings
    from django.http import HttpResponse

    sw_path = os.path.join(settings.BASE_DIR, "static", "js", "sw.js")

    try:
        with open(sw_path, encoding="utf-8") as f:
            content = f.read()
        return HttpResponse(content, content_type="application/javascript")
    except Exception as e:
        logger.error(f"Error serving sw.js: {str(e)}")
        return HttpResponse("Service Worker not found", status=404)


@login_required
def dashboard(request):
    """Role-based Dashboard - Different views for Admin, Manager, and Employee"""

    user = request.user

    if user.role == User.Role.SUPERADMIN:
        return redirect("superadmin:dashboard")

    # Finance managers (by role string or by explicit flag) go straight to the Centralized Payroll Portal
    if user.role == "FINANCE_MANAGER" or getattr(user, "is_finance_manager", False):
        return redirect(f"{reverse('finance_portal:dashboard')}?view=payroll")

    if user.role == User.Role.COMPANY_ADMIN:
        return admin_dashboard(request)

    # Tech Support goes to Finance Portal (read-only overview)
    if user.role == "TECH_SUPPORT":
        return redirect("finance_portal:dashboard")

    if user.role == User.Role.MANAGER:
        return manager_dashboard(request)

    # Default: employee dashboard
    return employee_dashboard(request)


@login_required
@manager_required
def manager_dashboard(request):
    """Manager Dashboard - Restricts view to own team"""
    from companies.models import Announcement

    if not hasattr(request.user, "employee_profile"):
        messages.error(request, "Manager profile not found.")

        return redirect("personal_home")

    manager_profile = request.user.employee_profile

    today = timezone.localtime().date()

    # Get direct reports (Team) — materialize once to avoid duplicate COUNT/SELECT/subquery
    # Filter out exited/resigned employees for active count
    team_members_list = list(
        Employee.objects.filter(manager=request.user)
        .filter(is_active=True, employment_status="ACTIVE")
        .select_related("user", "location", "assigned_shift")
    )

    team_ids = [m.id for m in team_members_list]

    # 1. Team Stats
    total_team_members = len(team_members_list)

    # Today's Attendance for Team
    team_attendance_list = (
        list(
            Attendance.objects.filter(employee_id__in=team_ids, date=today)
            .select_related("employee", "employee__user", "employee__location")
            .order_by("-clock_in")
        )
        if team_ids
        else []
    )

    present_count = 0
    wfh_count = 0
    leave_count = 0
    late_count = 0
    office_start = datetime.strptime("09:00", "%H:%M").time()

    for att in team_attendance_list:
        if att.status == "PRESENT":
            present_count += 1
        elif att.status in ["WFH", "ON_DUTY"]:
            wfh_count += 1
        elif att.status == "LEAVE":
            leave_count += 1

        if att.clock_in:
            local_clock_in = timezone.localtime(att.clock_in).time()
            if local_clock_in > office_start:
                late_count += 1

    # 2. Pending Team Leave Requests

    pending_leaves = (
        list(
            LeaveRequest.objects.filter(employee_id__in=team_ids, status="PENDING")
            .select_related("employee", "employee__user")
            .order_by("-created_at")
        )
        if team_ids
        else []
    )

    # 3. Team Recent Activity (e.g. recent clock-ins)

    recent_activity = [att for att in team_attendance_list if att.clock_in][:5]

    # 4. Announcements (Company-wide or Location-specific)
    announcements = (
        Announcement.objects.filter(company=manager_profile.company, is_active=True)
        .filter(Q(location__isnull=True) | Q(location=manager_profile.location))
        .exclude(title__startswith="Resignation Alert:")
        .order_by("-created_at")[:5]
    )

    company_employees = (
        Employee.objects.filter(company=manager_profile.company, is_active=True, employment_status="ACTIVE")
        .filter(Q(exit_date__isnull=True) | Q(exit_date__gt=today))
        .select_related("user")
    )

    # Birthdays
    birthdays = company_employees.filter(dob__month=today.month, dob__day=today.day)

    # Work Anniversaries
    work_anniversaries = company_employees.filter(
        date_of_joining__month=today.month,
        date_of_joining__day=today.day,
        date_of_joining__lt=today,
    )

    # 6. Upcoming Holidays (location-specific only)

    if manager_profile.location:
        # Only show holidays specific to the manager's location
        upcoming_holidays = Holiday.objects.filter(
            company=manager_profile.company,
            location=manager_profile.location,  # Only location-specific holidays
            date__gte=today,
            is_active=True,
        ).order_by("date")[:5]
    else:
        # If manager has no location, show no holidays
        upcoming_holidays = Holiday.objects.none()

    wished_b, wished_a = get_wished_users_today(request.user, today)
    birthdays_list = list(birthdays)
    for emp in birthdays_list:
        emp.has_wished = emp.user.id in wished_b

    work_anniversaries_list = list(work_anniversaries)
    for emp in work_anniversaries_list:
        emp.has_wished = emp.user.id in wished_a

    context = {
        "title": "Manager Dashboard",
        "manager": manager_profile,
        "today": today,
        "team_members": team_members_list,
        "total_team_members": total_team_members,
        "present_count": present_count,
        "wfh_count": wfh_count,
        "leave_count": leave_count,
        "late_count": late_count,
        "pending_leaves": pending_leaves,
        "recent_activity": recent_activity,
        "announcements": announcements,
        "birthdays": birthdays_list,
        "work_anniversaries": work_anniversaries_list,
        "upcoming_holidays": upcoming_holidays,
    }

    return render(request, "core/manager_dashboard.html", context)


def _resolve_admin_company(request):
    """Resolve the active company for an admin or spoofed superadmin."""
    if hasattr(request.user, "company") and request.user.company:
        return request.user.company
    if request.user.role == User.Role.SUPERADMIN and "active_company_id" in request.session:
        from companies.models import Company

        try:
            company = Company.objects.get(pk=request.session["active_company_id"])
            request.user.company = company
            return company
        except Company.DoesNotExist:
            return None
    return None


def _get_missed_clockin_employees(company, today, employees=None, today_attendance=None, location_id=None):
    """Return active employees who should be working today but have not clocked in."""
    from companies.models import Holiday

    if employees is None:
        employees = (
            Employee.objects.filter(company=company, is_active=True, employment_status="ACTIVE")
            .select_related("user", "location", "assigned_shift")
            .order_by(Lower("user__first_name"), Lower("user__last_name"))
        )
        if location_id:
            employees = employees.filter(location_id=location_id)

    if today_attendance is None:
        today_attendance = Attendance.objects.filter(employee__company=company, date=today)
        if location_id:
            today_attendance = today_attendance.filter(employee__location_id=location_id)

    if isinstance(today_attendance, list):
        clocked_in_employee_ids = {att.employee_id for att in today_attendance}
    else:
        clocked_in_employee_ids = set(today_attendance.values_list("employee_id", flat=True))

    # Bulk-fetch approved leaves and active holidays for today (2 queries total instead of 2 per employee)
    approved_leave_emp_ids = set(
        LeaveRequest.objects.filter(
            employee__company=company,
            status="APPROVED",
            start_date__lte=today,
            end_date__gte=today,
        ).values_list("employee_id", flat=True)
    )
    holiday_location_ids = set(
        Holiday.objects.filter(company=company, date=today, is_active=True).values_list("location_id", flat=True)
    )
    if None in holiday_location_ids:
        return []

    missed_clockin_list = []

    for emp in employees:
        if emp.id in clocked_in_employee_ids:
            continue
        if emp.is_week_off(today):
            continue
        if emp.id in approved_leave_emp_ids:
            continue
        if emp.location_id in holiday_location_ids:
            continue
        missed_clockin_list.append(emp)

    return missed_clockin_list


@login_required
@admin_required
def admin_dashboard(request):
    """Real-time Admin Dashboard - Track employees' attendance, leaves, WFH, overtime"""

    if not hasattr(request.user, "company") or not request.user.company:
        # Check if SuperAdmin is spoofing a company
        if request.user.role == User.Role.SUPERADMIN and "active_company_id" in request.session:
            from companies.models import Company

            try:
                company = Company.objects.get(pk=request.session["active_company_id"])
                # Temporarily attach company to user instance for this request
                request.user.company = company
            except Company.DoesNotExist:
                return redirect("superadmin:dashboard")
        else:
            return render(request, "core/dashboard.html", {"title": "Dashboard"})

    from datetime import timedelta

    from companies.models import Holiday, Location

    today = timezone.localtime().date()
    timezone.localtime()

    # Get all employees for the company
    company = request.user.company
    location_id = request.GET.get("location")
    employees = (
        Employee.objects.filter(company=company)
        .select_related("user", "location", "assigned_shift")
        .order_by(Lower("user__first_name"), Lower("user__last_name"))
    )

    if location_id:
        employees = employees.filter(location_id=location_id)

    # Filter out inactive/resigned employees and materialize once to avoid repeated COUNT/SELECT queries
    employees_list = list(employees.filter(is_active=True, employment_status="ACTIVE"))

    total_employees = len(employees_list)

    # Today's attendance records (materialize once)
    today_attendance_list = list(
        Attendance.objects.filter(employee__company=company, date=today).select_related(
            "employee", "employee__user", "employee__location"
        )
    )

    if location_id:
        loc_id_int = int(location_id) if str(location_id).isdigit() else location_id
        today_attendance_list = [att for att in today_attendance_list if att.employee.location_id == loc_id_int]

    # Calculate stats
    late_arrivals_list = []
    early_departures_list = []
    on_duty_list = []
    on_time = 0
    work_from_office = 0
    remote_clockins = 0

    import pytz

    from core.utils import get_user_timezone

    tz_cache = {}

    for att in today_attendance_list:
        # Determine employee timezone using central utility (cached per timezone name)
        tz_name = get_user_timezone(att.employee.user, company)
        emp_tz = tz_cache.get(tz_name)
        if emp_tz is None:
            emp_tz = pytz.timezone(tz_name)
            tz_cache[tz_name] = emp_tz

        if att.clock_in:
            # Attach local times to the object for template display
            local_in_dt = att.clock_in.astimezone(emp_tz)
            att.local_clock_in_time = local_in_dt.time()

            # Late arrivals
            if att.is_late:
                late_arrivals_list.append(att)
            else:
                on_time += 1

            # Work from Office (Present + Half Day)
            if att.status in ["PRESENT", "HALF_DAY"]:
                work_from_office += 1

            # Remote clock-ins
            if att.location_in and att.status == "WFH":
                remote_clockins += 1

        if att.clock_out:
            local_out_dt = att.clock_out.astimezone(emp_tz)
            att.local_clock_out_time = local_out_dt.time()

        # On Duty (Interpreted as Currently Clocked In / Active based on user request)
        if (att.clock_in and not att.clock_out) or att.status == "ON_DUTY":
            on_duty_list.append(att)

        # Early Departures
        if att.is_early_departure:
            early_departures_list.append(att)

    late_arrivals = len(late_arrivals_list)
    early_departures = len(early_departures_list)
    on_duty_count = len(on_duty_list)

    # --- Missed Clock-in Logic ---
    # Get employees who should be working today but haven't clocked in
    missed_clockin_list = _get_missed_clockin_employees(
        company,
        today,
        employees=employees_list,
        today_attendance=today_attendance_list,
        location_id=location_id,
    )
    missed_clockin = len(missed_clockin_list)

    # --- Department Performance Logic ---
    # Optimized Department Performance Calculation
    department_performance = []

    # Map employees to departments for total counts
    dept_total_counts = {}
    for emp in employees_list:
        dept_name = emp.department.strip() if emp.department else "N/A"
        dept_total_counts[dept_name] = dept_total_counts.get(dept_name, 0) + 1

    # Map attendance to departments for present counts
    dept_present_counts = {}
    for att in today_attendance_list:
        dept_name = att.employee.department.strip() if att.employee.department else "N/A"
        if att.status in ["PRESENT", "WFH", "ON_DUTY", "HALF_DAY"]:
            dept_present_counts[dept_name] = dept_present_counts.get(dept_name, 0) + 1

    # Combine results
    all_dept_names = sorted(set(list(dept_total_counts.keys()) + list(dept_present_counts.keys())))

    for dept_name in all_dept_names:
        dept_total = dept_total_counts.get(dept_name, 0)
        dept_present = dept_present_counts.get(dept_name, 0)

        percentage = 0
        if dept_total > 0:
            percentage = (dept_present / dept_total) * 100

        department_performance.append(
            {
                "name": dept_name,
                "present": dept_present,
                "total": dept_total,
                "percentage": round(percentage, 1),
            }
        )

    # Pending leave requests
    pending_leave_requests = (
        LeaveRequest.objects.filter(employee__company=request.user.company, status="PENDING")
        .select_related("employee", "employee__user")
        .order_by("-created_at")[:10]
    )

    # Recent overtime requests (using leave requests with specific types or create OvertimeRequest model)

    # Get current month's calendar data for employees
    import calendar as cal

    # Get month/year from params or default to current
    try:
        current_month = int(request.GET.get("month", today.month))
        current_year = int(request.GET.get("year", today.year))
    except ValueError:
        current_month = today.month
        current_year = today.year

    # Calculate Prev/Next Month
    first_day_curr = date(current_year, current_month, 1)

    # Prev Month
    prev_month_date = first_day_curr - timedelta(days=1)
    prev_month = prev_month_date.month
    prev_year = prev_month_date.year

    # Next Month
    if current_month == 12:
        next_month = 1
        next_year = current_year + 1
    else:
        next_month = current_month + 1
        next_year = current_year

    # Get number of days in selected month
    num_days = cal.monthrange(current_year, current_month)[1]

    # Start and End Date for Query
    month_start = date(current_year, current_month, 1)
    month_end = date(current_year, current_month, num_days)

    # Get employees for calendar view (show all active employees)
    calendar_employees = employees_list

    # --- Optimized Calendar Data Fetching ---
    month_attendance = Attendance.objects.filter(
        employee__company=company, date__range=[month_start, month_end]
    ).select_related("employee", "employee__user")

    if location_id:
        month_attendance = month_attendance.filter(employee__location_id=location_id)

    # Cache attendance by (employee_id, day)
    attendance_cache = {}
    for att in month_attendance:
        attendance_cache[(att.employee_id, att.date.day)] = att

    # Fetch all approved leaves for the company this month
    all_leaves = LeaveRequest.objects.filter(
        employee__company=company, status="APPROVED", start_date__lte=month_end, end_date__gte=month_start
    )
    if location_id:
        all_leaves = all_leaves.filter(employee__location_id=location_id)

    # Cache leaves by employee_id -> list of (start, end, type)
    leave_cache = {}
    for lreq in all_leaves:
        if lreq.employee_id not in leave_cache:
            leave_cache[lreq.employee_id] = []
        leave_cache[lreq.employee_id].append((lreq.start_date, lreq.end_date, lreq.leave_type))

    # Fetch all holidays for the company this month
    all_holidays = Holiday.objects.filter(company=company, date__range=[month_start, month_end], is_active=True)
    # Cache holidays by (location_id or None, date)
    holiday_cache = {}
    for h in all_holidays:
        loc_id = h.location_id
        if loc_id not in holiday_cache:
            holiday_cache[loc_id] = {}
        holiday_cache[loc_id][h.date] = h.name

    # Build calendar data for each employee
    employee_calendar_data = []

    # Pre-calculate timezones for all employees to avoid repeated calls
    from core.utils import get_user_timezone

    for emp in calendar_employees:
        emp_data = {"employee": emp, "days": []}

        # Determine employee timezone (cached)
        tz_name = get_user_timezone(emp.user, company)
        emp_tz = tz_cache.get(tz_name)
        if emp_tz is None:
            emp_tz = pytz.timezone(tz_name)
            tz_cache[tz_name] = emp_tz

        # Get leaves for this employee
        emp_leaves = leave_cache.get(emp.id, [])
        emp_sick_leave_days = set()
        for sdate, edate, ltype in emp_leaves:
            if ltype == "SL":
                s = max(sdate, month_start)
                e = min(edate, month_end)
                curr = s
                while curr <= e:
                    emp_sick_leave_days.add(curr.day)
                    curr += timedelta(days=1)

        for day in range(1, num_days + 1):
            day_date = date(current_year, current_month, day)
            att = attendance_cache.get((emp.id, day))

            status_class = ""
            if att:
                if att.clock_in:
                    att.display_clock_in = att.clock_in.astimezone(emp_tz)
                if att.clock_out:
                    att.display_clock_out = att.clock_out.astimezone(emp_tz)

                if att.status == "WFH":
                    status_class = "wfh"
                elif att.status == "WEEKLY_OFF":
                    status_class = "weekly-off"
                elif att.status == "LEAVE":
                    status_class = "sick-leave" if day in emp_sick_leave_days else "paid-leave"
                elif att.status == "ABSENT":
                    status_class = "no-attendance"
                elif att.status == "HOLIDAY":
                    status_class = "holiday"
                elif att.status in ["PRESENT", "ON_DUTY", "HALF_DAY"]:
                    status_class = "present"
                else:
                    status_class = "present"
            else:
                if day_date > today:
                    status_class = "future"
                else:
                    # Check holidays (Global or specific location)
                    is_holiday = False
                    if (
                        None in holiday_cache
                        and day_date in holiday_cache[None]
                        or emp.location_id in holiday_cache
                        and day_date in holiday_cache[emp.location_id]
                    ):
                        is_holiday = True

                    if is_holiday:
                        status_class = "holiday"
                    elif emp.is_week_off(day_date):
                        status_class = "weekly-off"
                    else:
                        status_class = "no-attendance"

            emp_data["days"].append({"day": day, "status": status_class, "date": day_date, "record": att})

        employee_calendar_data.append(emp_data)

    # Get departments and locations for filter (reuse already-fetched employees_list)
    departments = sorted({emp.department for emp in employees_list if emp.department})
    locations = list(Location.objects.filter(company=company, is_active=True))

    # --- Announcements Data (Next 30 Days) ---
    future_date = today + timedelta(days=30)

    # 1. Upcoming Birthdays & Anniversaries (reuse already-fetched employees_list)
    upcoming_birthdays = []
    upcoming_anniversaries = []

    for emp in employees_list:
        if emp.exit_date is not None and emp.exit_date <= today:
            continue
        # Birthday calculation
        if emp.dob:
            try:
                this_year_bday = emp.dob.replace(year=today.year)
            except ValueError:
                this_year_bday = emp.dob.replace(year=today.year, month=2, day=28)

            if this_year_bday < today:
                try:
                    next_birthday = emp.dob.replace(year=today.year + 1)
                except ValueError:
                    next_birthday = emp.dob.replace(year=today.year + 1, month=2, day=28)
            else:
                next_birthday = this_year_bday

            if today <= next_birthday <= future_date:
                days_left = (next_birthday - today).days
                upcoming_birthdays.append(
                    {
                        "employee": emp,
                        "date": next_birthday,
                        "display_date": next_birthday,
                        "is_today": days_left == 0,
                        "days_left": days_left,
                    }
                )

        # Anniversary calculation
        if emp.date_of_joining:
            years_completed = today.year - emp.date_of_joining.year
            try:
                this_year_anniv = emp.date_of_joining.replace(year=today.year)
            except ValueError:
                this_year_anniv = emp.date_of_joining.replace(year=today.year, month=2, day=28)

            if this_year_anniv < today:
                try:
                    next_anniv = emp.date_of_joining.replace(year=today.year + 1)
                    years_completed += 1
                except ValueError:
                    next_anniv = emp.date_of_joining.replace(year=today.year + 1, month=2, day=28)
                    years_completed += 1
            else:
                next_anniv = this_year_anniv

            if today <= next_anniv <= future_date and years_completed > 0:
                days_left = (next_anniv - today).days
                upcoming_anniversaries.append(
                    {
                        "employee": emp,
                        "date": next_anniv,
                        "years": years_completed,
                        "is_today": days_left == 0,
                        "days_left": days_left,
                    }
                )

    # Sort birthdays and anniversaries by days_left (ascending order)
    upcoming_birthdays.sort(key=lambda x: x["days_left"])
    upcoming_anniversaries.sort(key=lambda x: x["days_left"])

    wished_b, wished_a = get_wished_users_today(request.user, today)
    for item in upcoming_birthdays:
        emp = item["employee"]
        item["has_wished"] = emp.user.id in wished_b if item["is_today"] else False
        emp.has_wished = item["has_wished"]

    for item in upcoming_anniversaries:
        emp = item["employee"]
        item["has_wished"] = emp.user.id in wished_a if item["is_today"] else False
        emp.has_wished = item["has_wished"]

    # 3. Announcements
    from companies.models import Announcement

    announcements = (
        Announcement.objects.filter(company=request.user.company, is_active=True)
        .select_related("location")
        .exclude(title__startswith="Resignation Alert:")
        .order_by("-created_at")[:10]
    )

    # 4. Upcoming Holidays
    # Using the Holiday model directly
    upcoming_holidays_qs = (
        Holiday.objects.filter(
            company=request.user.company,
            date__gte=today,
            is_active=True,
        )
        .select_related("location")
        .order_by("date")[:5]
    )

    # Context updates

    context = {
        "title": "Admin Dashboard",
        "today": today,
        "total_employees": total_employees,
        "late_arrivals": late_arrivals,
        "early_departures": early_departures,
        "on_duty_count": on_duty_count,
        "missed_clockin": missed_clockin,
        "late_arrivals_list": late_arrivals_list,
        "early_departures_list": early_departures_list,
        "on_duty_list": on_duty_list,
        "missed_clockin_list": missed_clockin_list,
        "department_performance": department_performance,
        "on_time": on_time,
        "work_from_office": work_from_office,
        "remote_clockins": remote_clockins,
        "pending_leave_requests": pending_leave_requests,
        "announcements": announcements,
        "upcoming_birthdays": upcoming_birthdays,
        "upcoming_anniversaries": upcoming_anniversaries,
        "upcoming_holidays": upcoming_holidays_qs,
        "employee_calendar_data": employee_calendar_data,
        "current_month": cal.month_name[current_month],
        "current_year": current_year,
        "prev_month": prev_month,
        "prev_year": prev_year,
        "next_month": next_month,
        "next_year": next_year,
        "num_days": num_days,
        "departments": departments,
        "locations": locations,
        "location_filter": int(location_id) if location_id and location_id.isdigit() else None,
    }

    # Check for Admin's own celebration
    try:
        admin_emp = request.user.employee_profile
        celebration_type = None

        # Birthday Check
        if admin_emp.dob:
            try:
                # Handle leap years
                bday_this_year = admin_emp.dob.replace(year=today.year)
            except ValueError:
                bday_this_year = admin_emp.dob.replace(year=today.year, day=28)

            if bday_this_year == today:
                celebration_type = "birthday"

        # Anniversary Check
        if admin_emp.date_of_joining:
            try:
                anniv_this_year = admin_emp.date_of_joining.replace(year=today.year)
            except ValueError:
                anniv_this_year = admin_emp.date_of_joining.replace(year=today.year, day=28)

            if anniv_this_year == today and today.year > admin_emp.date_of_joining.year:
                celebration_type = "anniversary" if not celebration_type else "both"

        if celebration_type:
            context["celebration_type"] = celebration_type
            context["years_service"] = today.year - admin_emp.date_of_joining.year if admin_emp.date_of_joining else 0

    except Exception as e:
        logger.debug("Error checking celebration dates for admin dashboard", error=str(e))

    return render(request, "core/admin_dashboard.html", context)


@login_required
@admin_required
def search_employees_api(request):
    """API endpoint for searching employees by name"""
    import logging

    from django.http import JsonResponse

    logger = logging.getLogger(__name__)

    try:
        query = request.GET.get("q", "").strip()
        logger.info(f"Search query received: '{query}' from user: {request.user.email}")

        # Search with just 1 character (like autocomplete)
        if not query or len(query) < 1:
            logger.info("Query too short, returning empty results")
            return JsonResponse({"employees": [], "debug": "Query too short"})

        # Get company
        company = _resolve_admin_company(request)
        if not company:
            logger.error("User has no company assigned")
            return JsonResponse({"employees": [], "error": "No company assigned"})

        # Search employees by name (first, last, or full name) or badge ID - Include ex-employees for payroll history
        name_filter = Q()
        for term in query.split():
            name_filter &= (
                Q(user__first_name__icontains=term) | Q(user__last_name__icontains=term) | Q(badge_id__icontains=term)
            )

        employees = list(
            Employee.objects.filter(company=company)
            .filter(name_filter)
            .select_related("user", "location", "manager")[:15]
        )

        logger.info(f"Found {len(employees)} employees matching query")

        results = []
        for emp in employees:
            result = {
                "id": emp.id,
                "name": emp.user.get_full_name() or "No Name",
                "employee_id": emp.badge_id or f"EMP-{emp.id}",
                "department": emp.department or "N/A",
                "location": emp.location.name if emp.location else "N/A",
                "designation": emp.designation or "N/A",
                "email": emp.user.email,
                "phone": emp.mobile_number or "N/A",
                "profile_url": f"/employees/{emp.id}/detail/",
                "status": emp.employment_status,
                "exit_date": emp.exit_date.strftime("%Y-%m-%d") if emp.exit_date else None,
                # Payroll specific fields
                "annual_ctc": float(emp.annual_ctc) if emp.annual_ctc else 0,
                "pf_enabled": emp.pf_enabled,
                "currency": emp.location.currency
                if emp.location and hasattr(emp.location, "currency")
                else emp.company.currency
                if hasattr(emp.company, "currency")
                else "INR",
                "country_code": emp.location.country_code.upper()
                if emp.location and hasattr(emp.location, "country_code")
                else "IN",
            }
            results.append(result)
            logger.info(f"Added employee: {result['name']}")

        logger.info(f"Returning {len(results)} results")
        return JsonResponse({"employees": results, "count": len(results)})

    except Exception as e:
        logger.error(f"Error in search_employees_api: {str(e)}")
        return JsonResponse({"employees": [], "error": str(e)}, status=500)


@login_required
def employee_dashboard(request):
    """Employee Personal Dashboard - Their own attendance, leaves, stats"""
    employee = safe_get_employee_profile(request.user)
    if not employee:
        messages.error(request, "Employee profile not found.")
        return redirect("personal_home")

    today = timezone.localdate()

    # Resolve correct timezone using central utility
    from core.utils import get_user_timezone

    user_timezone = get_user_timezone(request.user, getattr(request, "company", None))

    try:
        import pytz

        tz = pytz.timezone(user_timezone)
        # Use now() to get accurate current moment, then convert to user timezone
        today = timezone.now().astimezone(tz).date()
        # Ensure the view uses the correct active timezone for rendering
        timezone.activate(tz)
    except Exception:
        pass

    # Prioritize active clock-in session (e.g., Night Shift or Stale Session)
    attendance = Attendance.objects.filter(employee=employee, is_currently_clocked_in=True).first()

    # If no active session, fetch today's record
    if not attendance:
        attendance = Attendance.objects.filter(employee=employee, date=today).first()

    # --- Comprehensive Attendance History (Last 30 Days) ---
    end_date = today
    start_date = today - timedelta(days=30)

    # Fetch existing records
    attendance_records = {
        att.date: att for att in Attendance.objects.filter(employee=employee, date__range=[start_date, end_date])
    }

    # Fetch leaves
    leaves = LeaveRequest.objects.filter(
        employee=employee, status="APPROVED", start_date__lte=end_date, end_date__gte=start_date
    )
    leave_dates = {}
    for leave in leaves:
        curr = max(leave.start_date, start_date)
        while curr <= min(leave.end_date, end_date):
            leave_dates[curr] = "LEAVE"
            curr += timedelta(days=1)

    # Fetch Holidays (location-specific only)
    from companies.models import Holiday

    if employee.location:
        # Only holidays specific to the employee's location
        holidays = Holiday.objects.filter(
            company=employee.company,
            location=employee.location,  # Only location-specific holidays
            date__range=[start_date, end_date],
            is_active=True,
        )
    else:
        # If employee has no location, no holidays
        holidays = Holiday.objects.none()

    holiday_dates = {h.date: h.name for h in holidays}

    history = []
    curr_date = end_date
    while curr_date >= start_date:
        if curr_date in attendance_records:
            history.append(attendance_records[curr_date])
        else:
            if employee.is_week_off(curr_date):
                status = "WEEKLY_OFF"
            elif curr_date in holiday_dates:
                status = "HOLIDAY"
            elif curr_date in leave_dates:
                status = "LEAVE"
            elif curr_date == today:
                status = "NOT_LOGGED_IN"
            else:
                status = "MISSED"

            history.append(
                {
                    "date": curr_date,
                    "status": status,
                    "status_display": status.replace("_", " ").title(),
                    "clock_in": None,
                    "clock_out": None,
                    "effective_hours": "-",
                    "id": None,
                }
            )
        curr_date -= timedelta(days=1)

    # Calculate stats from history
    total_days = len(history)
    present_days = 0
    wfh_days = 0
    leave_days = 0
    absent_days = 0
    total_seconds = 0
    sessions_with_time = 0

    for item in history:
        if isinstance(item, Attendance):
            status = item.status
            if item.clock_in and item.clock_out:
                total_seconds += (item.clock_out - item.clock_in).total_seconds()
                sessions_with_time += 1
        else:
            status = item.get("status")

        if status == "PRESENT":
            present_days += 1
        elif status == "WFH":
            wfh_days += 1
        elif status == "LEAVE":
            leave_days += 1
        elif status in ["ABSENT", "MISSED"]:
            absent_days += 1

    avg_hours = "00:00"
    if sessions_with_time > 0:
        avg_sec = total_seconds / sessions_with_time
        h = int(avg_sec // 3600)
        m = int((avg_sec % 3600) // 60)
        avg_hours = f"{h:02d}:{m:02d}"

    # Weekly stats (current week - Monday to Sunday)
    week_start = today - timedelta(days=today.weekday())  # Monday
    week_end = week_start + timedelta(days=6)  # Sunday

    # Filter history for this week
    week_history = [
        item
        for item in history
        if week_start <= (item.date if isinstance(item, Attendance) else item["date"]) <= week_end
    ]

    week_present = 0
    week_wfh = 0
    week_leave = 0
    week_absent = 0
    week_total = 0  # Expected work days

    for item in week_history:
        status = item.status if isinstance(item, Attendance) else item["status"]

        if status == "PRESENT":
            week_present += 1
            week_total += 1
        elif status == "WFH":
            week_wfh += 1
            week_total += 1
        elif status == "LEAVE":
            week_leave += 1
            week_total += 1
        elif status in ["ABSENT", "MISSED"]:
            week_absent += 1
            week_total += 1
        elif status in ["WEEKLY_OFF", "HOLIDAY"]:
            pass  # Don't count in total expected work days

    week_attendance_rate = 0
    if week_total > 0:
        week_attendance_rate = round(((week_present + week_wfh) / week_total) * 100)

    # Yearly stats - Single SQL aggregate instead of 4 separate COUNT queries
    from django.db.models import Count

    year_start = today.replace(month=1, day=1)
    year_stats = Attendance.objects.filter(employee=employee, date__gte=year_start, date__lte=today).aggregate(
        year_present=Count("id", filter=Q(status="PRESENT")),
        year_wfh=Count("id", filter=Q(status="WFH")),
        year_leave=Count("id", filter=Q(status="LEAVE")),
        year_total=Count("id", filter=~Q(status__in=["WEEKLY_OFF", "HOLIDAY"])),
    )
    year_present = year_stats["year_present"] or 0
    year_wfh = year_stats["year_wfh"] or 0
    year_leave = year_stats["year_leave"] or 0
    year_total = year_stats["year_total"] or 0

    # If year_total is less than historical records, it's definitely undercounting missed days
    # But without full history for year, we can't be precise.
    # Let's at least use what we have.

    year_attendance_rate = 0
    if year_total > 0:
        year_attendance_rate = round(((year_present + year_wfh) / year_total) * 100)

    # Leave balance
    leave_balance = getattr(employee, "leave_balance", None)
    if leave_balance:
        # Force refresh from database to get latest data
        leave_balance.refresh_from_db()

    # Recent leave requests
    recent_leave_requests = LeaveRequest.objects.filter(employee=employee).order_by("-created_at")[:5]

    # --- Announcements & Celebrations Data ---

    from companies.models import Announcement, Holiday

    # Get all company employees for celebrations
    company_employees = (
        Employee.objects.filter(company=employee.company, is_active=True, employment_status="ACTIVE")
        .filter(Q(exit_date__isnull=True) | Q(exit_date__gt=today))
        .select_related("user")
    )

    # 1. Announcements
    announcements = (
        Announcement.objects.filter(company=employee.company, is_active=True)
        .exclude(title__startswith="Resignation Alert:")
        .order_by("-created_at")[:5]
    )

    # 2. Upcoming Birthdays & Anniversaries
    # Optimized Anniversary/Birthday Calculation for Employees
    future_date = today + timedelta(days=90)
    upcoming_birthdays = []
    upcoming_anniversaries = []

    for emp in company_employees:
        # Birthday calculation
        if emp.dob:
            try:
                this_year_bday = emp.dob.replace(year=today.year)
            except ValueError:
                this_year_bday = emp.dob.replace(year=today.year, month=2, day=28)

            if this_year_bday < today:
                try:
                    next_birthday = emp.dob.replace(year=today.year + 1)
                except ValueError:
                    next_birthday = emp.dob.replace(year=today.year + 1, month=2, day=28)
            else:
                next_birthday = this_year_bday

            if today <= next_birthday <= future_date:
                days_left = (next_birthday - today).days
                upcoming_birthdays.append(
                    {
                        "employee": emp,
                        "date": next_birthday,
                        "display_date": next_birthday,
                        "is_today": days_left == 0,
                        "days_left": days_left,
                    }
                )

        # Anniversary calculation
        if emp.date_of_joining:
            years_completed = today.year - emp.date_of_joining.year
            try:
                this_year_anniv = emp.date_of_joining.replace(year=today.year)
            except ValueError:
                this_year_anniv = emp.date_of_joining.replace(year=today.year, month=2, day=28)

            if this_year_anniv < today:
                try:
                    next_anniv = emp.date_of_joining.replace(year=today.year + 1)
                    years_completed += 1
                except ValueError:
                    next_anniv = emp.date_of_joining.replace(year=today.year + 1, month=2, day=28)
                    years_completed += 1
            else:
                next_anniv = this_year_anniv

            if today <= next_anniv <= future_date and years_completed > 0:
                days_left = (next_anniv - today).days
                upcoming_anniversaries.append(
                    {
                        "employee": emp,
                        "date": next_anniv,
                        "years": years_completed,
                        "is_today": days_left == 0,
                        "days_left": days_left,
                    }
                )

    upcoming_birthdays.sort(key=lambda x: x["days_left"])
    upcoming_anniversaries.sort(key=lambda x: x["days_left"])

    wished_b, wished_a = get_wished_users_today(request.user, today)
    for item in upcoming_birthdays:
        emp = item["employee"]
        item["has_wished"] = emp.user.id in wished_b if item["is_today"] else False
        emp.has_wished = item["has_wished"]

    for item in upcoming_anniversaries:
        emp = item["employee"]
        item["has_wished"] = emp.user.id in wished_a if item["is_today"] else False
        emp.has_wished = item["has_wished"]

    # 3. Upcoming Holidays (filtered by employee's location ONLY - no company-wide)
    if employee.location:
        # Only show holidays specific to the employee's location
        upcoming_holidays = (
            Holiday.objects.filter(
                company=employee.company,
                location=employee.location,  # Only location-specific holidays
                date__gte=today,
                is_active=True,
            )
            .select_related("location")
            .order_by("date")[:5]
        )
    else:
        # If employee has no location, show no holidays
        upcoming_holidays = Holiday.objects.none()

    # --- Team Attendance Today (Strictly Same Reporting Manager) ---
    team_members_list = []
    dept_name = (
        employee.department.upper()
        if employee.department and employee.department.lower() == "it"
        else (employee.department.title() if employee.department else "My")
    )

    if employee.manager:
        # Only show teammates reporting to the EXACT SAME manager
        colleagues = (
            Employee.objects.filter(
                company=employee.company,
                manager=employee.manager,
                is_active=True,
                employment_status="ACTIVE",
            )
            .select_related("user", "manager")
            .exclude(id=employee.id)
        )
    else:
        # If employee has no manager, check if they are a manager with direct reports
        direct_reports = Employee.objects.filter(
            company=employee.company,
            manager=request.user,
            is_active=True,
            employment_status="ACTIVE",
        ).select_related("user", "manager")

        if direct_reports.exists():
            colleagues = direct_reports
        elif employee.department:
            # Fallback for unassigned hierarchy in same department with no manager
            colleagues = (
                Employee.objects.filter(
                    company=employee.company,
                    department=employee.department,
                    manager__isnull=True,
                    is_active=True,
                    employment_status="ACTIVE",
                )
                .select_related("user", "manager")
                .exclude(id=employee.id)
            )
        else:
            colleagues = Employee.objects.none()

    colleague_ids = [c.id for c in colleagues]
    colleague_attendance = {
        att.employee_id: att for att in Attendance.objects.filter(employee_id__in=colleague_ids, date=today)
    }
    colleague_leaves = {
        lreq.employee_id: lreq
        for lreq in LeaveRequest.objects.filter(
            employee_id__in=colleague_ids, status="APPROVED", start_date__lte=today, end_date__gte=today
        )
    }

    for col in colleagues:
        status = "ABSENT"
        clock_in_time = None
        clock_out_time = None

        if col.id in colleague_attendance:
            status = colleague_attendance[col.id].status
            if colleague_attendance[col.id].clock_in:
                # Convert UTC clock-in to the user's active local timezone
                clock_in_time = colleague_attendance[col.id].clock_in.astimezone(tz)
            if colleague_attendance[col.id].clock_out:
                # Convert UTC clock-out to local timezone
                clock_out_time = colleague_attendance[col.id].clock_out.astimezone(tz)
        elif col.id in colleague_leaves:
            status = "LEAVE"

        # Generate custom initials for fallback avatar
        first_initial = col.user.first_name[0].upper() if col.user.first_name else ""
        last_initial = col.user.last_name[0].upper() if col.user.last_name else ""
        initials = first_initial + last_initial
        if not initials:
            initials = col.user.username[:2].upper()

        team_members_list.append(
            {
                "id": col.id,
                "name": col.user.get_full_name(),
                "avatar": col.profile_picture.url if col.profile_picture else None,
                "initials": initials,
                "status": status,
                "designation": col.designation or "Team Member",
                "clock_in": clock_in_time.strftime("%I:%M %p") if clock_in_time else None,
                "clock_out": clock_out_time.strftime("%I:%M %p") if clock_out_time else None,
                "email": col.user.email or "No Email",
                "manager_name": col.manager.get_full_name() if col.manager else "No Manager",
                "work_type": col.get_work_type_display() if hasattr(col, "get_work_type_display") else "Office",
            }
        )

    # --- Birthday & Anniversary Wishes Received Today ---
    today_wishes = Notification.objects.filter(
        recipient=request.user, notification_type="BIRTHDAY_WISH", created_at__date=today
    )
    wishes_received = []
    for wish in today_wishes:
        parts = wish.message.split("|||")
        if len(parts) >= 3:
            wishes_received.append(
                {
                    "sender_name": parts[0],
                    "sender_avatar": parts[1],
                    "wish_type": parts[2],
                    "created_at": wish.created_at,
                }
            )

    context = {
        "title": "My Dashboard",
        "employee": employee,
        "attendance": attendance,
        "today": today,
        "team_members_list": team_members_list,
        "department_name": dept_name,
        "wishes_received": wishes_received,
        "avg_hours": avg_hours,
        "total_days": total_days,
        "present_days": present_days,
        "wfh_days": wfh_days,
        "leave_days": leave_days,
        # Weekly stats
        "week_present": week_present,
        "week_wfh": week_wfh,
        "week_leave": week_leave,
        "week_absent": week_absent,
        "week_total": week_total,
        "week_attendance_rate": week_attendance_rate,
        "week_start_date": week_start,
        "week_end_date": week_end,
        # Yearly stats
        "year_present": year_present,
        "year_wfh": year_wfh,
        "year_leave": year_leave,
        "year_total": year_total,
        "year_attendance_rate": year_attendance_rate,
        "year_start_date": year_start,
        # Other data
        "leave_balance": leave_balance,
        "recent_leave_requests": recent_leave_requests,
        "attendance_history": history,
        "announcements": announcements,
        "upcoming_birthdays": upcoming_birthdays,
        "upcoming_anniversaries": upcoming_anniversaries,
        "upcoming_holidays": upcoming_holidays,
    }

    # Check for celebrations
    celebration_type = None
    if employee.dob:
        try:
            # Handle leap years
            bday_this_year = employee.dob.replace(year=today.year)
        except ValueError:
            bday_this_year = employee.dob.replace(year=today.year, day=28)

        if bday_this_year == today:
            celebration_type = "birthday"

    if employee.date_of_joining:
        try:
            anniv_this_year = employee.date_of_joining.replace(year=today.year)
        except ValueError:
            anniv_this_year = employee.date_of_joining.replace(year=today.year, day=28)

        if anniv_this_year == today and today.year > employee.date_of_joining.year:
            celebration_type = "anniversary" if not celebration_type else "both"

    context["celebration_type"] = celebration_type
    context["years_service"] = today.year - employee.date_of_joining.year if employee.date_of_joining else 0

    return render(request, "core/employee_dashboard.html", context)


@login_required
def personal_home(request):
    from companies.models import Announcement

    context = {}
    if hasattr(request.user, "employee_profile"):
        employee = request.user.employee_profile
        context["employee"] = employee
        today = timezone.localdate()

        # Resolve correct timezone using central utility
        from core.utils import get_user_timezone

        user_timezone = get_user_timezone(request.user, getattr(request, "company", None))

        try:
            import pytz

            tz = pytz.timezone(user_timezone)
            today = timezone.now().astimezone(tz).date()
            timezone.activate(tz)
        except Exception:
            pass

        context["user_timezone"] = user_timezone

        # Prioritize active clock-in session (e.g., Night Shift or Stale Session)
        attendance = Attendance.objects.filter(employee=employee, is_currently_clocked_in=True).first()

        # If no active session, fetch today's record
        if not attendance:
            attendance = Attendance.objects.filter(employee=employee, date=today).first()

        context["attendance"] = attendance

        # --- Month/Year filter from query params (for Jun/May buttons) ---
        import calendar

        filter_month = request.GET.get("month")
        filter_year = request.GET.get("year")

        if filter_month and filter_year:
            try:
                filter_month = int(filter_month)
                filter_year = int(filter_year)
                _, last_day = calendar.monthrange(filter_year, filter_month)
                end_date = today.__class__(filter_year, filter_month, last_day)
                start_date = today.__class__(filter_year, filter_month, 1)
                # Don't show future dates
                if end_date > today:
                    end_date = today
                context["active_filter"] = f"{filter_year}-{filter_month:02d}"
                context["active_filter_label"] = calendar.month_abbr[filter_month]
            except (ValueError, TypeError):
                end_date = today
                start_date = today - timedelta(days=30)
                context["active_filter"] = "30days"
                context["active_filter_label"] = "30 Days"
        else:
            end_date = today
            start_date = today - timedelta(days=30)
            context["active_filter"] = "30days"
            context["active_filter_label"] = "30 Days"

        context["filter_end_date"] = end_date
        context["filter_start_date"] = start_date

        # Build dynamic month filter buttons (current month + 3 previous months)
        month_filters = []
        for i in range(4):
            import datetime

            d = today.replace(day=1) - datetime.timedelta(days=i * 28)
            d = d.replace(day=1)
            month_filters.append(
                {
                    "label": calendar.month_abbr[d.month],
                    "month": d.month,
                    "year": d.year,
                    "key": f"{d.year}-{d.month:02d}",
                }
            )
        context["month_filters"] = month_filters

        # --- Comprehensive Attendance History ---
        # Fetch existing records
        attendance_records = {
            att.date: att for att in Attendance.objects.filter(employee=employee, date__range=[start_date, end_date])
        }

        # Fetch leaves (approved and pending)
        leaves = LeaveRequest.objects.filter(
            employee=employee, status="APPROVED", start_date__lte=end_date, end_date__gte=start_date
        )
        leave_dates = {}
        for leave in leaves:
            curr = max(leave.start_date, start_date)
            while curr <= min(leave.end_date, end_date):
                leave_dates[curr] = "LEAVE"
                curr += timedelta(days=1)

        pending_leaves = LeaveRequest.objects.filter(
            employee=employee, status="PENDING", start_date__lte=end_date, end_date__gte=start_date
        )
        pending_leave_dates = {}
        for pl in pending_leaves:
            curr = max(pl.start_date, start_date)
            while curr <= min(pl.end_date, end_date):
                pending_leave_dates[curr] = pl
                curr += timedelta(days=1)

        # Fetch Holidays (location-specific only)
        if employee.location:
            # Only holidays specific to the employee's location
            holidays = Holiday.objects.filter(
                company=employee.company,
                location=employee.location,  # Only location-specific holidays
                date__range=[start_date, end_date],
                is_active=True,
            )
        else:
            # If employee has no location, no holidays
            holidays = Holiday.objects.none()

        holiday_dates = {h.date: h.name for h in holidays}

        history = []
        curr_date = end_date
        while curr_date >= start_date:
            if curr_date in attendance_records:
                history.append(attendance_records[curr_date])
            else:
                if employee.is_week_off(curr_date):
                    status = "WEEKLY_OFF"
                elif curr_date in holiday_dates:
                    status = "HOLIDAY"
                elif curr_date in leave_dates:
                    status = "LEAVE"
                elif curr_date == today:
                    status = "NOT_LOGGED_IN"
                else:
                    status = "MISSED"

                history.append(
                    {
                        "date": curr_date,
                        "status": status,
                        "status_display": status.replace("_", " ").title(),
                        "clock_in": None,
                        "clock_out": None,
                        "effective_hours": "-",
                        "id": None,
                    }
                )
            curr_date -= timedelta(days=1)

        # Calculate REAL stats from history
        total_seconds = 0
        sessions_with_time = 0
        on_time_count = 0
        late_count = 0

        for att in [item for item in history if isinstance(item, Attendance)]:
            # Only count sessions where the employee actually clocked in
            if att.clock_in:
                if att.clock_out:
                    total_seconds += (att.clock_out - att.clock_in).total_seconds()
                    sessions_with_time += 1
                # Only track on-time/late for records with an actual clock-in
                if att.is_late:
                    late_count += 1
                else:
                    on_time_count += 1

        avg_hours = "00:00"
        if sessions_with_time > 0:
            avg_sec = total_seconds / sessions_with_time
            h = int(avg_sec // 3600)
            m = int((avg_sec % 3600) // 60)
            avg_hours = f"{h:02d}:{m:02d}"

        total_tracked = on_time_count + late_count
        on_time_pct = round((on_time_count / total_tracked) * 100) if total_tracked > 0 else 0

        context["avg_hours"] = avg_hours
        context["on_time_percentage"] = f"{on_time_pct}%"

        # --- Team Attendance Stats (real data) ---
        team_total_seconds = 0
        team_sessions = 0
        team_on_time = 0
        team_late = 0

        # Real-time Reporting Structure Team Filtering:
        # 1. If the logged-in user is a reporting manager (direct reports exist)
        direct_reports = Employee.objects.filter(
            company=employee.company, is_active=True, employment_status="ACTIVE", manager=request.user
        ).select_related("user", "location")

        if direct_reports.exists():
            team_qs = direct_reports[:20]
        else:
            # 2. If the logged-in user is an employee who reports to a manager
            if employee.manager:
                team_qs = (
                    Employee.objects.filter(
                        company=employee.company, is_active=True, employment_status="ACTIVE", manager=employee.manager
                    )
                    .exclude(id=employee.id)
                    .select_related("user", "location")[:20]
                )
            else:
                # 3. Fallback to same department or company
                if employee.department:
                    team_qs = (
                        Employee.objects.filter(
                            company=employee.company,
                            is_active=True,
                            employment_status="ACTIVE",
                            department=employee.department,
                        )
                        .exclude(id=employee.id)
                        .select_related("user", "location")[:20]
                    )
                else:
                    team_qs = (
                        Employee.objects.filter(company=employee.company, is_active=True, employment_status="ACTIVE")
                        .exclude(id=employee.id)
                        .select_related("user", "location")[:20]
                    )

        team_members = list(team_qs)

        # Build per-member enriched data for template
        team_members_data = []
        today_atts = {
            att.employee_id: att
            for att in Attendance.objects.filter(employee__in=team_members, date=today).select_related("employee")
        }
        # Also check currently clocked-in sessions
        active_atts = {
            att.employee_id: att
            for att in Attendance.objects.filter(employee__in=team_members, is_currently_clocked_in=True)
        }

        # Batch-fetch all team members' attendance records in a single query
        all_team_atts = Attendance.objects.filter(
            employee__in=team_members,
            date__range=[start_date, end_date],
            clock_in__isnull=False,
            clock_out__isnull=False,
        ).values("employee_id", "clock_in", "clock_out", "is_late")
        team_atts_by_employee = {}
        for att in all_team_atts:
            team_atts_by_employee.setdefault(att["employee_id"], []).append(att)

        for member in team_members:
            member_atts = team_atts_by_employee.get(member.id, [])
            m_total_sec = 0
            m_sessions = 0
            m_on_time = 0
            m_late = 0
            for att in member_atts:
                sec = (att["clock_out"] - att["clock_in"]).total_seconds()
                m_total_sec += sec
                m_sessions += 1
                team_total_seconds += sec
                team_sessions += 1
                if not att["is_late"]:
                    m_on_time += 1
                    team_on_time += 1
                else:
                    m_late += 1
                    team_late += 1

            m_avg = "00:00"
            if m_sessions > 0:
                s = m_total_sec / m_sessions
                m_avg = f"{int(s // 3600):02d}:{int((s % 3600) // 60):02d}"

            m_total_tracked = m_on_time + m_late
            m_on_time_pct = round((m_on_time / m_total_tracked) * 100) if m_total_tracked > 0 else 0

            # Today's status
            today_att = active_atts.get(member.id) or today_atts.get(member.id)
            clock_in_time_str = ""
            if today_att:
                if today_att.clock_in:
                    try:
                        from django.utils.timezone import localtime

                        local_time = localtime(today_att.clock_in)
                        clock_in_time_str = local_time.strftime("%I:%M %p")
                    except Exception:
                        clock_in_time_str = today_att.clock_in.strftime("%I:%M %p")

                if today_att.is_currently_clocked_in:
                    today_status = "ACTIVE"
                    today_status_label = f"Clocked In at {clock_in_time_str}" if clock_in_time_str else "Clocked In"
                    today_status_color = "#10b981"
                elif today_att.status == "WFH":
                    today_status = "WFH"
                    today_status_label = f"WFH at {clock_in_time_str}" if clock_in_time_str else "WFH"
                    today_status_color = "#8b5cf6"
                elif today_att.status == "LEAVE":
                    today_status = "LEAVE"
                    today_status_label = "On Leave"
                    today_status_color = "#f97316"
                else:
                    today_status = "PRESENT"
                    today_status_label = f"Present at {clock_in_time_str}" if clock_in_time_str else "Present"
                    today_status_color = "#10b981"
            else:
                if member.is_week_off(today):
                    today_status = "WEEKOFF"
                    today_status_label = "Week Off"
                    today_status_color = "#94a3b8"
                else:
                    today_status = "ABSENT"
                    today_status_label = "Absent"
                    today_status_color = "#ef4444"

            initials = (
                (member.user.first_name[:1] if member.user.first_name else "")
                + (member.user.last_name[:1] if member.user.last_name else "")
            ).upper() or "?"

            team_members_data.append(
                {
                    "name": member.user.get_full_name() or member.user.username,
                    "designation": str(member.designation) if member.designation else "Employee",
                    "initials": initials,
                    "avg_hours": m_avg,
                    "on_time_pct": f"{m_on_time_pct}%",
                    "today_status": today_status,
                    "today_status_label": today_status_label,
                    "today_status_color": today_status_color,
                    "profile_picture": member.profile_picture.url if member.profile_picture else None,
                }
            )

        team_avg_hours = "00:00"
        if team_sessions > 0:
            tavg = team_total_seconds / team_sessions
            th = int(tavg // 3600)
            tm = int((tavg % 3600) // 60)
            team_avg_hours = f"{th:02d}:{tm:02d}"

        total_team = team_on_time + team_late
        team_on_time_pct = round((team_on_time / total_team) * 100) if total_team > 0 else 0

        context["team_avg_hours"] = team_avg_hours
        context["team_on_time_percentage"] = f"{team_on_time_pct}%"
        context["team_members_data"] = team_members_data

        # --- Enrich history with GPS location data for map display ---
        # Batch-fetch all sessions, location logs, and regularization requests across the date range
        from employees.models import AttendanceSession, LocationLog, RegularizationRequest

        reg_requests_by_date = {}
        for req in RegularizationRequest.objects.filter(
            employee=employee,
            date__range=[start_date, end_date],
        ).order_by("-created_at"):
            reg_requests_by_date.setdefault(req.date, req)

        all_sessions = AttendanceSession.objects.filter(
            employee=employee,
            date__range=[start_date, end_date],
        ).order_by("session_number")
        sessions_by_date = {}
        for s in all_sessions:
            sessions_by_date.setdefault(s.date, []).append(s)

        all_loc_logs = (
            LocationLog.objects.filter(
                employee=employee,
                attendance_session__date__range=[start_date, end_date],
                is_valid=True,
            )
            .select_related("attendance_session")
            .order_by("timestamp")
        )
        loc_logs_by_date = {}
        for log in all_loc_logs:
            if log.attendance_session and log.attendance_session.date:
                key = (log.attendance_session.date, log.log_type)
                if key not in loc_logs_by_date:
                    loc_logs_by_date[key] = log

        enriched_history = []
        for record in history:
            if isinstance(record, Attendance):
                # 1. Try Attendance.location_in (format "lat,lng" or "N/A")
                clock_in_lat = None
                clock_in_lng = None
                clock_out_lat = None
                clock_out_lng = None

                def _parse_latlong(s):
                    """Parse 'lat,lng' string. Returns (lat, lng) or (None, None)."""
                    if not s or s.strip().upper() in ("N/A", "NONE", "NULL", ""):
                        return None, None
                    try:
                        parts = s.split(",")
                        if len(parts) == 2:
                            return float(parts[0].strip()), float(parts[1].strip())
                    except (ValueError, AttributeError):
                        pass
                    return None, None

                clock_in_lat, clock_in_lng = _parse_latlong(record.location_in)
                clock_out_lat, clock_out_lng = _parse_latlong(record.location_out)

                day_sessions_list = sessions_by_date.get(record.date, [])

                # 2. Fallback: AttendanceSession (from pre-fetched dict)
                if not clock_in_lat and day_sessions_list:
                    first_session = day_sessions_list[0]
                    if first_session.clock_in_latitude:
                        clock_in_lat = float(first_session.clock_in_latitude)
                        clock_in_lng = (
                            float(first_session.clock_in_longitude) if first_session.clock_in_longitude else None
                        )
                    if first_session.clock_out_latitude:
                        clock_out_lat = float(first_session.clock_out_latitude)
                        clock_out_lng = (
                            float(first_session.clock_out_longitude) if first_session.clock_out_longitude else None
                        )

                # 3. Fallback: LocationLog (from pre-fetched dict)
                if not clock_in_lat:
                    loc_in = loc_logs_by_date.get((record.date, "CLOCK_IN"))
                    if loc_in and loc_in.latitude:
                        clock_in_lat = float(loc_in.latitude)
                        clock_in_lng = float(loc_in.longitude) if loc_in.longitude else None

                if not clock_out_lat:
                    loc_out = loc_logs_by_date.get((record.date, "CLOCK_OUT"))
                    if loc_out and loc_out.latitude:
                        clock_out_lat = float(loc_out.latitude)
                        clock_out_lng = float(loc_out.longitude) if loc_out.longitude else None

                # Calculate effective hours string — use model property for live accuracy
                eff_hours_str = "-"
                eff_hours_num = 0.0
                try:
                    # Use the model's effective_hours property (handles active sessions too)
                    model_eff = record.effective_hours  # e.g. "9:11" or "9:11+"
                    if model_eff and model_eff not in ("0:00", "0:00+", "-"):
                        eff_hours_str = model_eff.rstrip("+")  # strip trailing '+' for display
                        # Parse to numeric for the visual bar
                        parts = eff_hours_str.split(":")
                        if len(parts) == 2:
                            eff_hours_num = int(parts[0]) + int(parts[1]) / 60.0
                    elif record.total_working_hours:
                        tw = float(record.total_working_hours)
                        if tw > 0:
                            eh = int(tw)
                            em = int((tw - eh) * 60)
                            eff_hours_str = f"{eh}:{em:02d}"
                            eff_hours_num = tw
                except Exception:
                    eff_hours_str = "-"
                    eff_hours_num = 0.0

                # Calculate worked duration segment inside shift for the visual timeline
                timeline_left = 0
                timeline_width = 0
                if employee.assigned_shift and record.clock_in:
                    try:
                        shift = employee.assigned_shift
                        current_tz = timezone.get_current_timezone()
                        shift_start_dt = timezone.make_aware(
                            datetime.combine(record.date, shift.start_time), current_tz
                        )
                        shift_end_dt = timezone.make_aware(datetime.combine(record.date, shift.end_time), current_tz)
                        if shift_end_dt <= shift_start_dt:
                            shift_end_dt += timedelta(days=1)

                        shift_total_sec = (shift_end_dt - shift_start_dt).total_seconds()
                        if shift_total_sec > 0:
                            local_in = record.local_clock_in
                            local_out = record.local_clock_out
                            if not local_out and record.is_currently_clocked_in:
                                local_out = timezone.localtime(timezone.now())

                            if local_in and local_out:
                                start_diff = (local_in - shift_start_dt).total_seconds()
                                worked_diff = (local_out - local_in).total_seconds()

                                left_pct = (start_diff / shift_total_sec) * 100
                                width_pct = (worked_diff / shift_total_sec) * 100

                                timeline_left = max(0, min(95, left_pct))
                                timeline_width = max(1, min(100 - timeline_left, width_pct))
                    except Exception:
                        pass

                # Query daily sessions for the current record date from pre-fetched memory dict
                day_sessions = []
                try:
                    for s in day_sessions_list:
                        s_in = timezone.localtime(s.clock_in) if s.clock_in else None
                        s_out = timezone.localtime(s.clock_out) if s.clock_out else None

                        s_duration_str = "-"
                        if s_in:
                            if s_out:
                                diff_sec = (s_out - s_in).total_seconds()
                                dh = int(diff_sec // 3600)
                                dm = int((diff_sec % 3600) // 60)
                                s_duration_str = f"{dh}h {dm}m"
                            elif record.is_currently_clocked_in:
                                diff_sec = (timezone.now() - s.clock_in).total_seconds()
                                dh = int(diff_sec // 3600)
                                dm = int((diff_sec % 3600) // 60)
                                s_duration_str = f"{dh}h {dm}m"

                        day_sessions.append(
                            {
                                "number": s.session_number,
                                "clock_in": s_in.strftime("%I:%M %p").lstrip("0") if s_in else None,
                                "clock_out": s_out.strftime("%I:%M %p").lstrip("0") if s_out else None,
                                "in_time": s_in.strftime("%H:%M") if s_in else None,
                                "out_time": s_out.strftime("%H:%M") if s_out else None,
                                "duration": s_duration_str,
                                "is_active": s_in and not s_out and record.is_currently_clocked_in,
                                "type": s.session_type or "WEB",
                            }
                        )
                except Exception:
                    pass

                reg_req = reg_requests_by_date.get(record.date)
                pending_leave = pending_leave_dates.get(record.date)
                enriched_history.append(
                    {
                        "obj": record,
                        "date": record.date,
                        "status": record.status,
                        "clock_in": record.local_clock_in,
                        "clock_out": record.local_clock_out,
                        "effective_hours": eff_hours_str,
                        "effective_hours_num": eff_hours_num,
                        "timeline_left": timeline_left,
                        "timeline_width": timeline_width,
                        "day_sessions": day_sessions,
                        "is_late": record.is_late,
                        "late_minutes": record.late_by_minutes,
                        "clock_in_lat": clock_in_lat,
                        "clock_in_lng": clock_in_lng,
                        "clock_out_lat": clock_out_lat,
                        "clock_out_lng": clock_out_lng,
                        "session_type": record.current_session_type or "WEB",
                        "is_currently_clocked_in": record.is_currently_clocked_in,
                        "regularization_status": reg_req.status if reg_req else None,
                        "leave_status": "PENDING"
                        if pending_leave
                        else ("APPROVED" if record.date in leave_dates else None),
                        "pending_leave_type": pending_leave.get_leave_type_display() if pending_leave else None,
                    }
                )
            else:
                # dict record (weekly off, holiday, etc.)
                reg_req = reg_requests_by_date.get(record["date"])
                pending_leave = pending_leave_dates.get(record["date"])
                enriched_history.append(
                    {
                        "obj": None,
                        "date": record["date"],
                        "status": record["status"],
                        "clock_in": None,
                        "clock_out": None,
                        "effective_hours": "-",
                        "effective_hours_num": 0.0,
                        "timeline_left": 0,
                        "timeline_width": 0,
                        "day_sessions": [],
                        "is_late": False,
                        "late_minutes": 0,
                        "clock_in_lat": None,
                        "clock_in_lng": None,
                        "clock_out_lat": None,
                        "clock_out_lng": None,
                        "session_type": None,
                        "is_currently_clocked_in": False,
                        "regularization_status": reg_req.status if reg_req else None,
                        "leave_status": "PENDING"
                        if pending_leave
                        else ("APPROVED" if record["date"] in leave_dates else None),
                        "pending_leave_type": pending_leave.get_leave_type_display() if pending_leave else None,
                    }
                )

        context["attendance_history"] = enriched_history

        # --- Today's worked hours formatted for Timings card ---
        today_worked_hours_raw = 0.0
        if attendance:
            try:
                today_worked_hours_raw = float(attendance.get_cumulative_working_hours_including_current())
            except Exception:
                if attendance.total_working_hours:
                    today_worked_hours_raw = float(attendance.total_working_hours)

        tw_h = int(today_worked_hours_raw)
        tw_m = int((today_worked_hours_raw - tw_h) * 60)
        context["today_worked_display"] = f"{tw_h}:{tw_m:02d}"
        context["today_worked_hours_raw"] = today_worked_hours_raw
        # Percentage of shift goal — compute from shift start/end times
        if employee.assigned_shift:
            from datetime import datetime as _dt

            _s = employee.assigned_shift.start_time
            _e = employee.assigned_shift.end_time
            _start_dt = _dt.combine(today, _s)
            _end_dt = _dt.combine(today, _e)
            if _end_dt <= _start_dt:
                from datetime import timedelta as _td

                _end_dt += _td(days=1)
            shift_goal_hours = (_end_dt - _start_dt).total_seconds() / 3600
        else:
            shift_goal_hours = 9.0
        context["today_worked_pct"] = (
            min(int((today_worked_hours_raw / shift_goal_hours) * 100), 100) if shift_goal_hours > 0 else 0
        )
        context["shift_goal_hours"] = round(shift_goal_hours, 1)

        # Announcements - current month

        announcements = (
            Announcement.objects.filter(company=employee.company, is_active=True)
            .filter(Q(location__isnull=True) | Q(location=employee.location))
            .order_by("-created_at")[:5]
        )
        context["announcements"] = announcements

        # Current month start and end dates
        current_month = today.month
        current_year = today.year
        from calendar import monthrange

        _, last_day = monthrange(current_year, current_month)
        today.replace(day=1)
        today.replace(day=last_day)

        # Celebrations - Only Active Employees (single query evaluated in memory for max speed)
        active_company_employees = list(
            Employee.objects.filter(company=employee.company, is_active=True, employment_status="ACTIVE")
            .filter(Q(exit_date__isnull=True) | Q(exit_date__gt=today))
            .select_related("user")
        )
        birthdays = [e for e in active_company_employees if e.dob and e.dob.month == current_month]
        birthdays.sort(key=lambda e: e.dob.day if e.dob else 0)
        context["birthdays"] = birthdays

        # Today's specific celebrations
        context["today"] = today
        context["todays_birthdays"] = [
            e for e in active_company_employees if e.dob and e.dob.month == today.month and e.dob.day == today.day
        ]
        context["todays_anniversaries"] = [
            e
            for e in active_company_employees
            if e.date_of_joining
            and e.date_of_joining.month == today.month
            and e.date_of_joining.day == today.day
            and e.date_of_joining.year != today.year
        ]

        # Work Anniversaries this month (all dates in current month)
        work_anniversaries = [
            e
            for e in active_company_employees
            if e.date_of_joining and e.date_of_joining.month == current_month and e.date_of_joining.year != current_year
        ]
        work_anniversaries.sort(key=lambda e: e.date_of_joining.day if e.date_of_joining else 0)
        context["work_anniversaries"] = work_anniversaries

        # Holidays - Only location-specific holidays (no company-wide)

        if employee.location:
            # Only show holidays specific to the employee's location
            upcoming_holidays = Holiday.objects.filter(
                company=employee.company,
                location=employee.location,  # Only location-specific holidays
                date__gte=today,
                is_active=True,
            ).order_by("date")[:5]
        else:
            # If employee has no location, show no holidays
            upcoming_holidays = Holiday.objects.none()

        context["upcoming_holidays"] = upcoming_holidays

        # Shift Timings & Timeline Data
        if employee.assigned_shift:
            context["assigned_shift"] = employee.assigned_shift
            shift = employee.assigned_shift

            # Calculate dynamic visual timeline ticks
            try:
                start_dt = datetime.combine(date.today(), shift.start_time)
                end_dt = datetime.combine(date.today(), shift.end_time)
                if end_dt <= start_dt:
                    end_dt += timedelta(days=1)

                total_sec = (end_dt - start_dt).total_seconds()
                tick1_dt = start_dt + timedelta(seconds=total_sec * 0.33)
                tick2_dt = start_dt + timedelta(seconds=total_sec * 0.66)

                context["timeline_ticks"] = [
                    shift.start_time.strftime("%I %p").lstrip("0"),
                    tick1_dt.time().strftime("%I %p").lstrip("0"),
                    tick2_dt.time().strftime("%I %p").lstrip("0"),
                    shift.end_time.strftime("%I %p").lstrip("0"),
                ]
            except Exception:
                context["timeline_ticks"] = ["9 AM", "12 PM", "3 PM", "6 PM"]

            # Shift breaks (Tea, Lunch, Dinner etc.) from ShiftBreak model
            from companies.models import ShiftBreak

            context["shift_breaks"] = list(ShiftBreak.objects.filter(shift=shift).order_by("start_time"))

            # Grace Usage Stats
            grace_used_count = Attendance.objects.filter(
                employee=employee,
                date__month=today.month,
                date__year=today.year,
                is_grace_used=True,
            ).count()
            context["grace_used_count"] = grace_used_count
            context["late_logins_remaining"] = max(
                0, (employee.assigned_shift.allowed_late_logins or 5) - grace_used_count
            )

            # Timeline Calculations
            # Define Start and End (in minutes from midnight)
            def to_minutes(t):
                return t.hour * 60 + t.minute

            shift_start_min = to_minutes(shift.start_time)
            shift_end_min = to_minutes(shift.end_time)
            total_duration = shift_end_min - shift_start_min
            if total_duration <= 0:
                total_duration += 24 * 60  # Overnight shift

            timeline_items = []

            sessions = AttendanceSession.objects.filter(employee=employee, date=today).order_by("session_number")

            if sessions.exists():
                session_list = list(sessions)
                for i, session in enumerate(session_list):
                    is_first = i == 0
                    is_last_recorded = i == len(session_list) - 1

                    # Clock In Node
                    if session.clock_in:
                        login_time = timezone.localtime(session.clock_in).time()
                        login_min = to_minutes(login_time)
                        offset = login_min - shift_start_min
                        if offset < 0:
                            offset += 24 * 60
                        percent = (offset / total_duration) * 100
                        percent = max(0, min(percent, 100))

                        # Dot class logic: 1st clock-in shows time and session type
                        if is_first:
                            dot_class = "web" if session.session_type == "WEB" else "remote"
                            show_time = True
                        else:
                            dot_class = "clock-in-dot"
                            show_time = False

                        timeline_items.append(
                            {
                                "type": "login",
                                "time": login_time,
                                "label": f"Login {session.session_number}",
                                "percent": percent,
                                "dot_class": dot_class,
                                "show_time": show_time,
                                "is_late": (attendance.is_late if attendance else False) if is_first else False,
                            }
                        )

                    # Clock Out Node
                    if session.clock_out:
                        logout_time = timezone.localtime(session.clock_out).time()
                        logout_min = to_minutes(logout_time)
                        offset = logout_min - shift_start_min
                        if offset < 0:
                            offset += 24 * 60
                        percent = (offset / total_duration) * 100
                        percent = max(0, min(percent, 100))

                        # Dot class logic: Last clock-out shows time
                        # Special Case: Only show time for the VERY LAST clockout of the day if session_count == max_sessions
                        # or if it's the last one recorded and they are not clocked in.
                        is_clocked_in = attendance.is_currently_clocked_in if attendance else False

                        if is_last_recorded and not is_clocked_in:
                            dot_class = "logout"
                            show_time = True
                        else:
                            dot_class = "clock-out-dot"
                            show_time = False

                        timeline_items.append(
                            {
                                "type": "logout",
                                "time": logout_time,
                                "label": f"Logout {session.session_number}",
                                "percent": percent,
                                "dot_class": dot_class,
                                "show_time": show_time,
                                "is_early": (attendance.is_early_departure if attendance else False)
                                if is_last_recorded
                                else False,
                            }
                        )

                # If currently clocked in, or not reached max sessions,
                # we don't necessarily need to add the hollow End node if we have recorded sessions,
                # but it helps to fill the bar.
                if not sessions.filter(
                    clock_out__isnull=False,
                    session_number=attendance.max_daily_sessions if attendance else 3,
                ).exists() and (not timeline_items or timeline_items[-1]["percent"] < 100):
                    timeline_items.append(
                        {
                            "type": "logout",
                            "time": shift.end_time,
                            "label": "End",
                            "percent": 100,
                            "dot_class": "hollow",
                            "show_time": True,
                        }
                    )

            else:
                # No sessions yet
                timeline_items.append(
                    {
                        "type": "login",
                        "time": shift.start_time,
                        "label": "Start",
                        "percent": 0,
                        "dot_class": "hollow",
                        "show_time": True,
                    }
                )
                timeline_items.append(
                    {
                        "type": "logout",
                        "time": shift.end_time,
                        "label": "End",
                        "percent": 100,
                        "dot_class": "hollow",
                        "show_time": True,
                    }
                )

            context["timeline_items"] = timeline_items

        else:
            # Fallback
            try:
                from companies.models import ShiftTiming

                shift_timing, _ = ShiftTiming.objects.get_or_create(company=employee.company)
                context["shift_timing"] = shift_timing
            except Exception:
                context["shift_timing"] = None
            context["timeline_items"] = []  # Empty for default
            context["timeline_ticks"] = ["9 AM", "12 PM", "3 PM", "6 PM"]

        # Add leave balance to context
        try:
            leave_balance = employee.leave_balance
            leave_balance.refresh_from_db()  # Force refresh to get latest data
            context["leave_balance"] = leave_balance
        except Exception:
            # Create leave balance if it doesn't exist (use get_or_create to avoid race condition)
            try:
                from employees.models import LeaveBalance

                leave_balance, _ = LeaveBalance.objects.get_or_create(
                    employee=employee,
                    defaults={"casual_leave_allocated": 0.0, "sick_leave_allocated": 0.0},
                )
                context["leave_balance"] = leave_balance
            except Exception:
                context["leave_balance"] = None

    return render(request, "core/personal_home.html", context)


@login_required
def my_attendance_logs(request):
    """Personal Attendance Logs - Shows employee's own attendance for current month"""
    if not hasattr(request.user, "employee_profile"):
        messages.error(request, "Employee profile not found.")
        return redirect("personal_home")

    employee = request.user.employee_profile

    # Resolve correct timezone
    from core.utils import get_user_timezone

    user_timezone = get_user_timezone(request.user, getattr(request, "company", None))

    try:
        import pytz

        tz = pytz.timezone(user_timezone)
        today = timezone.now().astimezone(tz).date()
        timezone.activate(tz)
    except Exception:
        today = timezone.localdate()

    # Get month and year from query params or use current
    month = int(request.GET.get("month", today.month))
    year = int(request.GET.get("year", today.year))

    # Calculate month start and end dates
    from calendar import monthrange

    _, last_day = monthrange(year, month)
    start_date = date(year, month, 1)
    end_date = date(year, month, last_day)

    # Fetch existing attendance records
    attendance_records = {
        att.date: att
        for att in Attendance.objects.filter(employee=employee, date__range=[start_date, end_date]).order_by("-date")
    }

    # Fetch leaves
    leaves = LeaveRequest.objects.filter(
        employee=employee, status="APPROVED", start_date__lte=end_date, end_date__gte=start_date
    )
    leave_dates = {}
    for leave in leaves:
        curr = max(leave.start_date, start_date)
        while curr <= min(leave.end_date, end_date):
            leave_dates[curr] = "LEAVE"
            curr += timedelta(days=1)

    # Fetch Holidays (location-specific only)
    if employee.location:
        # Only holidays specific to the employee's location
        holidays = Holiday.objects.filter(
            company=employee.company,
            location=employee.location,  # Only location-specific holidays
            date__range=[start_date, end_date],
            is_active=True,
        )
    else:
        # If employee has no location, no holidays
        holidays = Holiday.objects.none()

    holiday_dates = {h.date: h.name for h in holidays}

    # Build complete attendance history for the month
    attendance_history = []
    curr_date = end_date
    while curr_date >= start_date:
        if curr_date in attendance_records:
            attendance_history.append(attendance_records[curr_date])
        else:
            # Determine status for missing records
            if employee.is_week_off(curr_date):
                status = "WEEKLY_OFF"
            elif curr_date in holiday_dates:
                status = "HOLIDAY"
            elif curr_date in leave_dates:
                status = "LEAVE"
            elif curr_date == today:
                status = "NOT_LOGGED_IN"
            elif curr_date > today:
                status = "FUTURE"
            else:
                status = "MISSED"

            attendance_history.append(
                {
                    "date": curr_date,
                    "status": status,
                    "status_display": status.replace("_", " ").title(),
                    "clock_in": None,
                    "clock_out": None,
                    "effective_hours": "-",
                    "id": None,
                }
            )
        curr_date -= timedelta(days=1)

    # Calculate monthly statistics
    total_present = sum(1 for att in attendance_history if isinstance(att, Attendance) and att.status == "PRESENT")
    total_wfh = sum(1 for att in attendance_history if isinstance(att, Attendance) and att.status == "WFH")
    total_leaves = len([d for d in leave_dates if start_date <= d <= end_date])
    total_working_days = sum(
        1
        for att in attendance_history
        if not (isinstance(att, dict) and att["status"] in ["WEEKLY_OFF", "HOLIDAY", "FUTURE"])
    )

    # Calculate total hours worked
    total_seconds = 0
    for att in attendance_history:
        if isinstance(att, Attendance) and att.clock_in and att.clock_out:
            total_seconds += (att.clock_out - att.clock_in).total_seconds()

    total_hours = int(total_seconds // 3600)
    total_minutes = int((total_seconds % 3600) // 60)
    total_hours_formatted = f"{total_hours}h {total_minutes}m"

    # Month navigation
    prev_month = month - 1 if month > 1 else 12
    prev_year = year if month > 1 else year - 1
    next_month = month + 1 if month < 12 else 1
    next_year = year if month < 12 else year + 1

    # Don't allow future months
    current_date = today
    can_go_next = (next_year < current_date.year) or (
        next_year == current_date.year and next_month <= current_date.month
    )

    context = {
        "attendance_history": attendance_history,
        "month": month,
        "year": year,
        "month_name": calendar.month_name[month],
        "total_present": total_present,
        "total_wfh": total_wfh,
        "total_leaves": total_leaves,
        "total_working_days": total_working_days,
        "total_hours_formatted": total_hours_formatted,
        "prev_month": prev_month,
        "prev_year": prev_year,
        "next_month": next_month,
        "next_year": next_year,
        "can_go_next": can_go_next,
        "user_timezone": user_timezone,
    }

    return render(request, "core/my_attendance_logs.html", context)


# --- Me Section Stubs ---


@login_required
def my_profile(request):
    return redirect("employee_profile")


@login_required
def my_leaves(request):
    try:
        employee = request.user.employee_profile
        # Force refresh from database to get latest data
        employee.refresh_from_db()

    except Exception:
        # Graceful fallback or auto-create (reusing logic from profile view might be better)
        messages.error(request, "Employee profile not found.")
        return redirect("personal_home")

    # Get or create balance (accrual handled by command, but ensure existence)
    balance, created = LeaveBalance.objects.get_or_create(employee=employee)

    # Force refresh balance from database to get latest data after bulk upload
    balance.refresh_from_db()

    if request.method == "POST":
        leave_type = request.POST.get("leave_type")
        start_date = request.POST.get("start_date")
        end_date = request.POST.get("end_date")
        reason = request.POST.get("reason")
        duration = request.POST.get("duration", "FULL")  # Get duration from form, default to FULL

        # Basic Validation
        if not (leave_type and start_date and end_date):
            messages.error(request, "All fields are required.")
            return redirect("my_leaves")

        try:
            # Parse dates to ensure validity
            try:
                # Handle potentially different date formats if needed, but YYYY-MM-DD is standard for input type=date
                s_dt = datetime.strptime(start_date, "%Y-%m-%d").date()
                e_dt = datetime.strptime(end_date, "%Y-%m-%d").date()
            except ValueError:
                messages.error(request, "Invalid date format used.")
                return redirect("my_leaves")

            if e_dt < s_dt:
                messages.error(request, "End date cannot be before start date.")
                return redirect("my_leaves")

            # Validate duration for single-day leaves
            is_single_day = s_dt == e_dt
            if not is_single_day and duration in ["FIRST_HALF", "SECOND_HALF"]:
                messages.error(request, "Half-day options are only available for single-day leaves.")
                return redirect("my_leaves")

            # Create Leave Request (remains PENDING for up to 60 days)
            leave_request = LeaveRequest.objects.create(
                employee=employee,
                leave_type=leave_type,
                start_date=s_dt,
                end_date=e_dt,
                reason=reason,
                duration=duration,
                status="PENDING",
            )

            # Send Email Notifications to Manager/HR via Celery task
            try:
                from core.tasks import safe_delay, send_leave_request_notification_task

                safe_delay(send_leave_request_notification_task, leave_request.id)
            except Exception as mail_err:
                import logging

                logger = logging.getLogger(__name__)
                logger.error(f"Error sending leave request notification email: {mail_err}")

            messages.success(
                request,
                "Your leave request has been submitted and is pending review by your manager/admin. If no action is taken within 60 days, it will be automatically approved.",
            )

        except Exception as e:
            messages.error(request, f"Error submitting request: {str(e)}")
            # Log the error for admin debug
            logger.error(f"Leave Application Error: {e}")

        return redirect("my_leaves")

    recent_requests = LeaveRequest.objects.filter(employee=employee).order_by("-created_at")[:5]

    return render(
        request,
        "employees/leave_dashboard.html",
        {"title": "My Leaves", "balance": balance, "recent_requests": recent_requests},
    )


@login_required
def my_leave_history(request):
    """Employee view to see their own full leave history with filters."""
    try:
        employee = request.user.employee_profile
    except Exception:
        messages.error(request, "Employee profile not found.")
        return redirect("personal_home")

    leave_type_filter = request.GET.get("leave_type", "")
    status_filter = request.GET.get("status", "")
    year_filter = request.GET.get("year", "")

    qs = LeaveRequest.objects.filter(employee=employee).order_by("-created_at")

    if leave_type_filter:
        qs = qs.filter(leave_type=leave_type_filter)
    if status_filter:
        qs = qs.filter(status=status_filter)
    if year_filter:
        qs = qs.filter(start_date__year=int(year_filter))

    years = LeaveRequest.objects.filter(employee=employee).dates("start_date", "year").distinct()

    balance, _ = LeaveBalance.objects.get_or_create(employee=employee)

    return render(
        request,
        "core/my_leave_history.html",
        {
            "title": "My Leave History",
            "leave_requests": qs,
            "years": years,
            "balance": balance,
            "leave_type_filter": leave_type_filter,
            "status_filter": status_filter,
            "year_filter": year_filter,
        },
    )


@login_required
def cancel_leave_request(request, pk):
    from django.shortcuts import get_object_or_404

    leave_request = get_object_or_404(LeaveRequest, pk=pk)

    # Ensure the user owns this request
    if leave_request.employee.user != request.user:
        messages.error(request, "You are not authorized to cancel this request.")
        return redirect("my_leaves")

    if leave_request.has_passed:
        messages.error(request, "Cannot cancel a leave request whose end date has passed.")
        return redirect("my_leaves")

    if leave_request.status in ["PENDING", "APPROVED"]:
        if leave_request.status == "APPROVED":
            leave_request.reverse_leave_deduction()
            # Clean up attendance records for leave dates
            from datetime import timedelta

            from employees.models import Attendance

            curr = leave_request.start_date
            while curr <= leave_request.end_date:
                Attendance.objects.filter(
                    employee=leave_request.employee,
                    date=curr,
                    status__in=["LEAVE", "HALF_DAY"],
                ).delete()
                curr += timedelta(days=1)
        leave_request.delete()
        messages.success(request, "Leave request cancelled successfully.")
    else:
        messages.error(request, "This leave request cannot be cancelled.")

    return redirect("my_leaves")


@login_required
def my_finance(request):
    try:
        employee = request.user.employee_profile

    except Exception:
        messages.error(request, "Employee profile not found.")

        return redirect("personal_home")

    payslips = Payslip.objects.filter(employee=employee).order_by("-month")

    return render(
        request,
        "employees/finance_dashboard.html",
        {"title": "My Finance", "employee": employee, "payslips": payslips},
    )


@login_required
def employee_holidays(request):
    """Employee view to see company holidays filtered by their location"""

    if not hasattr(request.user, "company") or not request.user.company:
        messages.error(request, "Company information not found.")

        return redirect("personal_home")

    # Get employee profile to access location
    employee = safe_get_employee_profile(request.user)
    if not employee:
        messages.error(request, "Employee profile not found.")

        return redirect("personal_home")

    # Get current year or selected year

    current_year = timezone.now().year

    year_filter = int(request.GET.get("year", current_year))

    # Get holidays for the company and year
    # Filter by employee's location ONLY (no global/company-wide holidays)

    if employee.location:
        # Only show holidays specific to the employee's location
        holidays = Holiday.objects.filter(
            company=request.user.company,
            location=employee.location,  # Only location-specific holidays
            year=year_filter,
            is_active=True,
        ).order_by("date")
    else:
        # If employee has no location, show no holidays
        holidays = Holiday.objects.none()

    # Get available years

    years = (
        Holiday.objects.filter(company=request.user.company).values_list("year", flat=True).distinct().order_by("-year")
    )

    # Group holidays by month

    holidays_by_month = {}

    for holiday in holidays:
        month_name = holiday.date.strftime("%B %Y")

        if month_name not in holidays_by_month:
            holidays_by_month[month_name] = []

        holidays_by_month[month_name].append(holiday)

    # Statistics

    total_holidays = holidays.count()

    mandatory_count = holidays.filter(holiday_type="MANDATORY").count()

    optional_count = holidays.filter(holiday_type="OPTIONAL").count()

    # Upcoming holidays

    today = timezone.now().date()

    upcoming_holidays = holidays.filter(date__gte=today)[:5]

    return render(
        request,
        "core/employee_holidays.html",
        {
            "title": "Holiday Calendar",
            "holidays": holidays,
            "holidays_by_month": holidays_by_month,
            "years": years,
            "year_filter": year_filter,
            "total_holidays": total_holidays,
            "mandatory_count": mandatory_count,
            "optional_count": optional_count,
            "upcoming_holidays": upcoming_holidays,
            "employee_location": employee.location.name if employee.location else "Not Assigned",
        },
    )


@login_required
def handbook(request):
    try:
        # Auto-initialize default sections if empty (for demo)

        if not HandbookSection.objects.exists():
            HandbookSection.objects.create(
                title="Company Rules",
                order=1,
                content="<h4>Working Hours</h4><p>Standard working hours are 9:00 AM to 6:00 PM.</p>",
            )

            HandbookSection.objects.create(
                title="Conduct",
                order=2,
                content="<h4>Code of Conduct</h4><p>Employees are expected to maintain professionalism.</p>",
            )

        sections = HandbookSection.objects.filter(is_active=True)

        return render(
            request,
            "core/handbook.html",
            {"title": "Employee Handbook", "sections": sections},
        )

    except Exception as e:
        messages.error(request, f"Error loading handbook: {e}")

        return redirect("personal_home")


@login_required
def policy(request):
    try:
        # Auto-initialize default sections if empty

        if not PolicySection.objects.exists():
            PolicySection.objects.create(
                title="Leave Policy",
                order=1,
                content="<h4>Annual Leave</h4><p>Employees are entitled to 25 days of annual leave.</p>",
            )

            PolicySection.objects.create(
                title="HR Policy",
                order=2,
                content="<h4>Recruitment</h4><p>We are an equal opportunity employer.</p>",
            )

        sections = PolicySection.objects.filter(is_active=True)

        return render(
            request,
            "core/policy.html",
            {"title": "Company Policy", "sections": sections},
        )

    except Exception as e:
        messages.error(request, f"Error loading policy: {e}")

        return redirect("personal_home")


# --- Employees Section Stubs ---


@login_required
def org_chart(request):
    # Ensure user has a company
    if not hasattr(request.user, "company") or not request.user.company:
        messages.error(request, "You are not linked to any company.")
        return redirect("dashboard")

    # Fetch only ACTIVE employees for this company
    employees = Employee.objects.filter(
        company=request.user.company, employment_status="ACTIVE", is_active=True
    ).select_related("user", "manager")

    # Helper to detect cycles
    def creates_cycle(parent_node, child_node):
        """Check if adding child_node to parent_node would create a cycle"""
        queue = [child_node]
        visited = {child_node["id"]}
        while queue:
            curr = queue.pop(0)
            if curr["id"] == parent_node["id"]:
                return True
            for grandchild in curr["direct_reports"]:
                if grandchild["id"] not in visited:
                    visited.add(grandchild["id"])
                    queue.append(grandchild)
        return False

    try:
        # Build dictionary Key=USER_ID (not Employee ID)
        nodes = {}
        for emp in employees:
            if emp.user:
                nodes[emp.user.id] = {
                    "id": emp.user.id,
                    "employee": emp,
                    "user": emp.user,
                    "direct_reports": [],
                    "is_superadmin": False,
                }

        roots = []
        for emp in employees:
            if not emp.user:
                continue

            current_node = nodes[emp.user.id]
            manager_user = emp.manager  # User object

            if manager_user and manager_user.id != emp.user.id:
                # Case A: Manager is in the company (exists in nodes)
                if manager_user.id in nodes:
                    manager_node = nodes[manager_user.id]
                    if not creates_cycle(manager_node, current_node):
                        if current_node not in manager_node["direct_reports"]:
                            manager_node["direct_reports"].append(current_node)
                    else:
                        if current_node not in roots:
                            roots.append(current_node)
                else:
                    # Case B: Manager is External (SuperAdmin)
                    if manager_user.role == User.Role.SUPERADMIN:
                        if manager_user.id not in nodes:
                            nodes[manager_user.id] = {
                                "id": manager_user.id,
                                "employee": None,
                                "user": manager_user,
                                "direct_reports": [],
                                "is_superadmin": True,
                            }
                            roots.append(nodes[manager_user.id])

                        manager_node = nodes[manager_user.id]
                        if (
                            not creates_cycle(manager_node, current_node)
                            and current_node not in manager_node["direct_reports"]
                        ):
                            manager_node["direct_reports"].append(current_node)
                    else:
                        if current_node not in roots:
                            roots.append(current_node)
            else:
                if current_node not in roots:
                    roots.append(current_node)

        # Filter roots to ensure no children
        child_ids = set()
        for _uid, node in nodes.items():
            for child in node["direct_reports"]:
                child_ids.add(child["id"])

        final_roots = [node for uid, node in nodes.items() if uid not in child_ids]

        return render(
            request,
            "core/org_chart.html",
            {
                "title": "Organisation Chart",
                "roots": final_roots,
                "company": request.user.company,
            },
        )
    except Exception as e:
        import traceback

        logger.error(f"Admin Org Chart Error: {str(e)}\n{traceback.format_exc()}")
        return render(
            request,
            "core/org_chart.html",
            {
                "title": "Organisation Chart",
                "roots": [],
                "company": request.user.company,
                "error": "Could not generate hierarchical view. Please check reporting structures.",
            },
        )


@login_required
def employee_org_chart(request):
    """Employee-facing org chart view - same as org_chart but accessible to all employees"""
    # Ensure user has a company
    if not hasattr(request.user, "company") or not request.user.company:
        messages.error(request, "You are not linked to any company.")
        return redirect("dashboard")

    # Fetch only ACTIVE employees for this company
    all_employees = Employee.objects.filter(
        company=request.user.company, employment_status="ACTIVE", is_active=True
    ).select_related("user", "manager")

    # Filter employees based on Role
    final_employees = []

    # Helper structure for subtree logic
    emp_map = {e.user.id: e for e in all_employees}
    subordinates_map = {}
    for emp in all_employees:
        if emp.manager_id:
            if emp.manager_id not in subordinates_map:
                subordinates_map[emp.manager_id] = []
            subordinates_map[emp.manager_id].append(emp)

    def get_subtree(user_id, visited=None):
        """Recursively get all subordinates with cycle protection"""
        if visited is None:
            visited = set()

        if user_id in visited:
            return []
        visited.add(user_id)

        result = []
        if user_id in subordinates_map:
            for sub in subordinates_map[user_id]:
                result.append(sub)
                result.extend(get_subtree(sub.user.id, visited))
        return result

    # Determine context
    current_emp = getattr(request.user, "employee_profile", None)
    role = getattr(request.user, "role", None)

    if current_emp:
        if role == User.Role.EMPLOYEE:
            # Employee View: Reporting Manager and teammates who share the same manager
            manager_id = current_emp.manager_id
            added_ids = set()

            # 1. Add Reporting Manager and chain up to top/CEO
            curr_mgr_id = manager_id
            while curr_mgr_id and curr_mgr_id in emp_map and curr_mgr_id not in added_ids:
                mgr = emp_map[curr_mgr_id]
                final_employees.append(mgr)
                added_ids.add(mgr.id)
                curr_mgr_id = mgr.manager_id

            # 2. Add current employee
            if current_emp.id not in added_ids:
                final_employees.append(current_emp)
                added_ids.add(current_emp.id)

            # 3. Add teammates who report to the EXACT same reporting manager
            if manager_id:
                for emp in all_employees:
                    if emp.manager_id == manager_id and emp.id not in added_ids:
                        final_employees.append(emp)
                        added_ids.add(emp.id)

        elif role in [User.Role.MANAGER, User.Role.COMPANY_ADMIN]:
            # Manager/Admin View
            # Rule: his team and his reporting manager
            if current_emp.manager_id:
                added_ids = set()

                # 1. Reporting Manager chain up to top
                curr_mgr_id = current_emp.manager_id
                while curr_mgr_id and curr_mgr_id in emp_map and curr_mgr_id not in added_ids:
                    mgr = emp_map[curr_mgr_id]
                    final_employees.append(mgr)
                    added_ids.add(mgr.id)
                    curr_mgr_id = mgr.manager_id

                # 2. Self
                if current_emp.id not in added_ids:
                    final_employees.append(current_emp)
                    added_ids.add(current_emp.id)

                # 3. Team (Subtree)
                team = get_subtree(request.user.id)
                for member in team:
                    if member.id not in added_ids:
                        final_employees.append(member)
                        added_ids.add(member.id)
            else:
                # Top Level / CEO / No Manager -> Show All
                final_employees = list(all_employees)
        else:
            # Unknown role -> Show All
            final_employees = list(all_employees)
    else:
        # No profile (e.g. SuperAdmin or Error) -> Show All
        final_employees = list(all_employees)

    # Helper to detect cycles
    def creates_cycle(parent_node, child_node):
        """Check if adding child_node to parent_node would create a cycle"""
        # BFS to see if parent is reachable from child (meaning child is already an ancestor of parent)
        queue = [child_node]
        visited = {child_node["id"]}
        while queue:
            curr = queue.pop(0)
            if curr["id"] == parent_node["id"]:
                return True
            for grandchild in curr["direct_reports"]:
                if grandchild["id"] not in visited:
                    visited.add(grandchild["id"])
                    queue.append(grandchild)
        return False

    try:
        # Use the filtered list for node building
        employees = final_employees

        # Build dictionary Key=USER_ID (not Employee ID)
        nodes = {}
        for emp in employees:
            if emp.user:
                nodes[emp.user.id] = {
                    "id": emp.user.id,
                    "employee": emp,
                    "user": emp.user,
                    "direct_reports": [],
                    "is_superadmin": False,
                }

        roots = []
        for emp in employees:
            if not emp.user:
                continue

            current_node = nodes[emp.user.id]
            manager_user = emp.manager  # User object

            if manager_user and manager_user.id != emp.user.id:
                # Case A: Manager is in the company (exists in nodes)
                if manager_user.id in nodes:
                    manager_node = nodes[manager_user.id]
                    # Check for cycle before adding
                    if not creates_cycle(manager_node, current_node):
                        if current_node not in manager_node["direct_reports"]:
                            manager_node["direct_reports"].append(current_node)
                    else:
                        # Cycle detected - do not link, treat as root to safely display
                        if current_node not in roots:
                            roots.append(current_node)

                else:
                    # Case B: Manager is External (SuperAdmin) or not in the filtered set
                    if manager_user.role == User.Role.SUPERADMIN:
                        # Create external manager node if needed
                        if manager_user.id not in nodes:
                            nodes[manager_user.id] = {
                                "id": manager_user.id,
                                "employee": None,
                                "user": manager_user,
                                "direct_reports": [],
                                "is_superadmin": True,
                            }
                            roots.append(nodes[manager_user.id])

                        manager_node = nodes[manager_user.id]
                        if (
                            not creates_cycle(manager_node, current_node)
                            and current_node not in manager_node["direct_reports"]
                        ):
                            manager_node["direct_reports"].append(current_node)
                    else:
                        # Manager not in current view, add as root to prevent orphan
                        if current_node not in roots:
                            roots.append(current_node)
            else:
                # No manager or self-managed (shouldn't happen)
                if current_node not in roots:
                    roots.append(current_node)

        # Filter roots to ensure no children - building from child_ids set is safer
        child_ids = set()
        for _uid, node in nodes.items():
            for child in node["direct_reports"]:
                child_ids.add(child["id"])

        final_roots = [node for uid, node in nodes.items() if uid not in child_ids]

        return render(
            request,
            "core/org_chart.html",
            {
                "title": "Organisation Chart",
                "roots": final_roots,
                "company": request.user.company,
            },
        )
    except Exception as e:
        import traceback

        logger.error(f"Org Chart Error: {str(e)}\n{traceback.format_exc()}")
        # Fallback to simple list if tree fails
        return render(
            request,
            "core/org_chart.html",
            {
                "title": "Organisation Chart",
                "roots": [],
                "company": request.user.company,
                "error": "Could not generate hierarchical view. Please check reporting structures.",
            },
        )


@login_required
@manager_required
def attendance_analytics(request):
    company = None
    if hasattr(request.user, "company") and request.user.company:
        company = request.user.company
    elif request.user.role == User.Role.SUPERADMIN:
        selected_company_id = request.session.get("selected_company_id")
        if selected_company_id:
            from companies.models import Company

            company = Company.objects.filter(id=selected_company_id).first()

    if not company:
        if request.user.role == User.Role.SUPERADMIN:
            messages.warning(request, "Please select a company to view analytics.")
            return redirect("superadmin:dashboard")
        messages.error(request, "Restricted access.")
        return redirect("dashboard")

    today = timezone.localtime().date()

    # Calculate date ranges
    week_start = today - timedelta(days=today.weekday())
    month_start = today.replace(day=1)
    # Handle beginning of year for last month calculation
    if month_start.month == 1:
        last_month_start = date(month_start.year - 1, 12, 1)
        last_month_end = date(month_start.year - 1, 12, 31)
    else:
        last_month_start = (month_start - timedelta(days=1)).replace(day=1)
        last_month_end = month_start - timedelta(days=1)

    # Filter for Manager vs Admin
    if request.user.role == User.Role.MANAGER:
        # Get direct reports
        manager_profile = safe_get_employee_profile(request.user)
        employees = Employee.objects.filter(manager=request.user) if manager_profile else Employee.objects.none()
    else:
        # Admin gets all company employees
        employees = Employee.objects.filter(company=company)

    # Filter out employees who left before the current month
    # Show active employees OR employees who exited this month (or later)
    employees = employees.filter(Q(is_active=True) | Q(exit_date__gte=month_start))

    total_employees = employees.count()
    employee_ids = employees.values_list("id", flat=True)

    # Today's stats filtered by accessible employees
    attendance_today = Attendance.objects.filter(employee__in=employee_ids, date=today)

    present_today = attendance_today.filter(status="PRESENT").count()
    absent_today = attendance_today.filter(status="ABSENT").count()
    leave_today = attendance_today.filter(status="LEAVE").count()
    wfh_today = attendance_today.filter(status="WFH").count()
    on_duty_today = attendance_today.filter(status="ON_DUTY").count()

    # Optimized Attendance Stats (Avoid multiple DB hits)
    today_attendance = list(attendance_today)

    late_arrivals_list = [att for att in today_attendance if att.is_late]
    late_arrivals_today = len(late_arrivals_list)

    early_departures_list = [att for att in today_attendance if att.is_early_departure]
    early_departures_today = len(early_departures_list)

    # Calculate percentages
    present_pct = (present_today / total_employees * 100) if total_employees > 0 else 0

    # This week's stats
    week_attendance = Attendance.objects.filter(employee__in=employee_ids, date__gte=week_start, date__lte=today)

    week_present = week_attendance.filter(status="PRESENT").count()
    week_absent = week_attendance.filter(status="ABSENT").count()
    week_wfh = week_attendance.filter(status="WFH").count()

    # This month's stats
    month_attendance = Attendance.objects.filter(employee__in=employee_ids, date__gte=month_start, date__lte=today)

    month_present = month_attendance.filter(status="PRESENT").count()
    month_absent = month_attendance.filter(status="ABSENT").count()
    month_wfh = month_attendance.filter(status="WFH").count()

    # Calculate working days in the month so far (excluding weekends and holidays)
    from companies.models import Holiday

    # Get holidays for the company
    holidays = Holiday.objects.filter(
        company=company, date__gte=month_start, date__lte=today, is_active=True
    ).values_list("date", flat=True)

    # Calculate total working days
    working_days = 0
    current_date = month_start
    while current_date <= today:
        # Check if it's not a weekend (assuming Saturday=5, Sunday=6)
        if current_date.weekday() < 5 and current_date not in holidays:
            working_days += 1
        current_date += timedelta(days=1)

    # Calculate daily average percentages
    total_possible_attendance = total_employees * working_days if working_days > 0 else 1

    month_present_pct = (month_present / total_possible_attendance * 100) if total_possible_attendance > 0 else 0
    month_wfh_pct = (month_wfh / total_possible_attendance * 100) if total_possible_attendance > 0 else 0
    month_absent_pct = (month_absent / total_possible_attendance * 100) if total_possible_attendance > 0 else 0

    # Last month's stats for comparison
    last_month_attendance = Attendance.objects.filter(
        employee__in=employee_ids, date__gte=last_month_start, date__lte=last_month_end
    )

    last_month_present = last_month_attendance.filter(status="PRESENT").count()

    # Calculate month-over-month change
    mom_change = (month_present - last_month_present) / last_month_present * 100 if last_month_present > 0 else 0

    # Department-wise breakdown
    departments = employees.values_list("department", flat=True).distinct()
    dept_stats = []

    for dept in departments:
        if dept:
            dept_emps = employees.filter(department=dept).values_list("id", flat=True)
            dept_att = attendance_today.filter(employee__in=dept_emps)
            dept_present = dept_att.filter(status="PRESENT").count()
            dept_total = len(dept_emps)
            dept_pct = (dept_present / dept_total * 100) if dept_total > 0 else 0

            dept_stats.append(
                {
                    "name": dept,
                    "present": dept_present,
                    "total": dept_total,
                    "percentage": round(dept_pct, 1),
                }
            )

    # Sort by percentage
    dept_stats.sort(key=lambda x: x["percentage"], reverse=True)

    return render(
        request,
        "core/attendance_analytics.html",
        {
            "title": "Attendance Analytics",
            "total_employees": total_employees,
            "present_today": present_today,
            "absent_today": absent_today,
            "leave_today": leave_today,
            "wfh_today": wfh_today,
            "on_duty_today": on_duty_today,
            "present_pct": round(present_pct, 1),
            "late_arrivals_today": late_arrivals_today,
            "early_departures_today": early_departures_today,
            # Weekly stats
            "week_present": week_present,
            "week_absent": week_absent,
            "week_wfh": week_wfh,
            # Monthly stats
            "month_present": month_present,
            "month_absent": month_absent,
            "month_wfh": month_wfh,
            "month_present_pct": round(month_present_pct, 1),
            "month_wfh_pct": round(month_wfh_pct, 1),
            "month_absent_pct": round(month_absent_pct, 1),
            "working_days": working_days,
            "mom_change": round(mom_change, 1),
            # Department stats
            "dept_stats": dept_stats,
            "today": today,
        },
    )


@login_required
@manager_required
def attendance_report(request):
    company = None
    if hasattr(request.user, "company") and request.user.company:
        company = request.user.company
    elif request.user.role == User.Role.SUPERADMIN:
        selected_company_id = request.session.get("selected_company_id")
        if selected_company_id:
            from companies.models import Company

            company = Company.objects.filter(id=selected_company_id).first()

    if not company:
        if request.user.role == User.Role.SUPERADMIN:
            messages.warning(request, "Please select a company to view reports.")
            return redirect("superadmin:dashboard")
        messages.error(request, "Restricted access.")
        return redirect("dashboard")

    today = timezone.localtime().date()
    year = int(request.GET.get("year", today.year))
    month = int(request.GET.get("month", today.month))
    location_id = request.GET.get("location")

    from companies.models import Location

    # Calculate payroll cycle dates (28th to 27th)
    if month == 1:
        # January: Dec 28 to Jan 27
        start_date = date(year - 1, 12, 28)
        end_date = date(year, 1, 27)
    else:
        # Other months: Previous month 28th to current month 27th
        start_date = date(year, month - 1, 28)
        end_date = date(year, month, 27)

    # Only show data up to current date
    if end_date > today:
        end_date = today

    # Generate date range for payroll cycle (only up to current date)
    date_range = []
    current_date = start_date
    while current_date <= end_date:
        date_range.append(current_date)
        current_date += timedelta(days=1)

    # Filter Employees based on Role
    if request.user.role == User.Role.MANAGER:
        manager_profile = safe_get_employee_profile(request.user)
        if manager_profile:
            employees = Employee.objects.filter(manager=request.user).select_related("user", "manager", "location")
        else:
            employees = Employee.objects.none()
    else:
        employees = Employee.objects.filter(company=company).select_related("user", "manager", "location")

    if location_id:
        employees = employees.filter(location_id=location_id)

    # Filter out employees who left before the report period
    # Show active employees OR employees who exited on or after the start date
    employees = employees.filter(Q(is_active=True) | Q(exit_date__gte=start_date))

    locations = Location.objects.filter(company=company, is_active=True)
    employee_ids = employees.values_list("id", flat=True)

    # Get all attendance records for the period
    attendances = Attendance.objects.filter(employee__in=employee_ids, date__gte=start_date, date__lte=end_date)

    # Get all holidays for the period and company
    holidays = Holiday.objects.filter(
        company=company,
        date__gte=start_date,
        date__lte=end_date,
        is_active=True,
    ).select_related("location")

    # Create holiday map by location and date
    holiday_map = {}
    for holiday in holidays:
        if holiday.location_id not in holiday_map:
            holiday_map[holiday.location_id] = {}
        holiday_map[holiday.location_id][holiday.date] = holiday

    # Map attendance by employee and date
    att_map = {}
    for att in attendances:
        if att.employee_id not in att_map:
            att_map[att.employee_id] = {}
        att_map[att.employee_id][att.date] = att

    # Fetch all approved leaves for the period to determine leave types (SL, PL, LOP)
    leaves = LeaveRequest.objects.filter(
        employee__in=employees, status="APPROVED", start_date__lte=end_date, end_date__gte=start_date
    ).values("id", "employee_id", "start_date", "end_date", "leave_type", "approval_type")

    # For WITH_LOP leaves, look up how many paid days were deducted via LeaveTransaction
    from employees.models import LeaveTransaction

    lop_paid_days_map = {}  # {leave_request_id: paid_days_count}
    with_lop_ids = [leave["id"] for leave in leaves if leave["approval_type"] == "WITH_LOP"]
    if with_lop_ids:
        for lt in LeaveTransaction.objects.filter(
            employee_id__in=[leave["employee_id"] for leave in leaves if leave["approval_type"] == "WITH_LOP"],
            reason__contains="(Paid Portion)",
        ).values("employee_id", "amount", "reason"):
            # Extract request id from reason string e.g. "... for Request #42: ..."
            import re

            m = re.search(r"Request #(\d+)", lt["reason"])
            if m:
                req_id = int(m.group(1))
                if req_id in with_lop_ids:
                    lop_paid_days_map[req_id] = lt["amount"]

    leave_type_detail_map = {}
    for leave in leaves:
        emp_id = leave["employee_id"]
        leave_start = max(leave["start_date"], start_date)
        leave_end = min(leave["end_date"], end_date)

        if leave["approval_type"] == "WITH_LOP":
            # Split days: first paid_days as the original leave type, rest as UL (LOP)
            paid_days = int(lop_paid_days_map.get(leave["id"], 0))
            curr = leave_start
            day_index = 0
            while curr <= leave_end:
                if emp_id not in leave_type_detail_map:
                    leave_type_detail_map[emp_id] = {}
                leave_type_detail_map[emp_id][curr] = leave["leave_type"] if day_index < paid_days else "UL"
                curr += timedelta(days=1)
                day_index += 1
        else:
            curr = leave_start
            while curr <= leave_end:
                if emp_id not in leave_type_detail_map:
                    leave_type_detail_map[emp_id] = {}
                leave_type_detail_map[emp_id][curr] = leave["leave_type"]
                curr += timedelta(days=1)

    reports = []
    total_stats = {
        "present": 0,
        "absent": 0,
        "leave": 0,
        "sick_leave": 0,
        "paid_leave": 0,
        "lop": 0,
        "half_day": 0,
        "weekly_off": 0,
        "holiday": 0,
        "late_count": 0,
        "early_count": 0,
        "payable_days": 0,
    }

    for emp in employees:
        emp_data = {
            "employee": emp,
            "days": [],
            "stats": {
                "present": 0,
                "absent": 0,
                "leave": 0,
                "sick_leave": 0,
                "paid_leave": 0,
                "lop": 0,
                "half_day": 0,
                "weekly_off": 0,
                "holiday": 0,
                "late_count": 0,
                "early_count": 0,
            },
            "late_details": [],
            "early_details": [],
        }

        for dt in date_range:
            att = att_map.get(emp.id, {}).get(dt)

            # Determine status based on actual attendance records and clock-in data
            if att:
                # Attendance record exists - check if employee actually clocked in
                if att.clock_in:
                    # Check late login
                    if att.is_late or (att.late_by_minutes and att.late_by_minutes > 0):
                        emp_data["stats"]["late_count"] += 1
                        total_stats["late_count"] += 1
                        time_str = timezone.localtime(att.clock_in).strftime("%I:%M %p")
                        late_m = f" ({att.late_by_minutes}m late)" if att.late_by_minutes else ""
                        emp_data["late_details"].append(f"{dt.strftime('%d-%b')}: {time_str}{late_m}")

                    # Check early logout
                    if att.is_early_departure or (att.early_departure_minutes and att.early_departure_minutes > 0):
                        emp_data["stats"]["early_count"] += 1
                        total_stats["early_count"] += 1
                        out_str = timezone.localtime(att.clock_out).strftime("%I:%M %p") if att.clock_out else "—"
                        early_m = f" ({att.early_departure_minutes}m early)" if att.early_departure_minutes else ""
                        emp_data["early_details"].append(f"{dt.strftime('%d-%b')}: {out_str}{early_m}")

                    # Employee clocked in - determine status
                    if emp.is_week_off(dt):
                        status_code = "WEEK_OFF_WORK"
                    elif att.status == "WFH":
                        status_code = "WFH"  # Will be counted as Present
                    elif att.status == "PRESENT":
                        status_code = "PRESENT"
                    elif att.status == "HYBRID":
                        status_code = "PRESENT"  # Hybrid counted as present
                    elif att.status == "HALF_DAY":
                        status_code = "HALF_DAY"
                    else:
                        status_code = "PRESENT"
                else:
                    # Attendance record exists but no clock_in - check the status
                    if att.status == "LEAVE":
                        status_code = "LEAVE"
                    elif att.status == "WEEKLY_OFF":
                        status_code = "WEEKLY_OFF"
                    elif att.status == "HOLIDAY":
                        status_code = "HOLIDAY"
                    elif att.status == "HALF_DAY":
                        status_code = "HALF_DAY"
                    else:
                        status_code = "ABSENT"
            else:
                # No attendance record - determine what it should be
                if emp.location_id and emp.location_id in holiday_map and dt in holiday_map[emp.location_id]:
                    status_code = "HOLIDAY"
                elif emp.is_week_off(dt):
                    status_code = "WEEKLY_OFF"
                else:
                    status_code = "ABSENT"

            # Map status to display value and count
            display_val = "-"

            if status_code == "WEEK_OFF_WORK":
                display_val = "WOW"
                emp_data["stats"]["present"] += 1
                total_stats["present"] += 1
            elif status_code == "PRESENT" or status_code == "WFH":
                display_val = "P"
                emp_data["stats"]["present"] += 1
                total_stats["present"] += 1
            elif status_code == "ABSENT":
                display_val = "A"
                emp_data["stats"]["absent"] += 1
                total_stats["absent"] += 1
            elif status_code == "LEAVE":
                leave_type = leave_type_detail_map.get(emp.id, {}).get(dt)
                if leave_type == "SL":
                    display_val = "SL"
                    emp_data["stats"]["sick_leave"] += 1
                    total_stats["sick_leave"] += 1
                elif leave_type == "CL":
                    display_val = "PL"
                    emp_data["stats"]["paid_leave"] += 1
                    total_stats["paid_leave"] += 1
                elif leave_type == "UL":
                    display_val = "LOP"
                    emp_data["stats"]["lop"] += 1
                    total_stats["lop"] += 1
                else:
                    display_val = "L"
                emp_data["stats"]["leave"] += 1
                total_stats["leave"] += 1
            elif status_code == "HALF_DAY":
                display_val = "HD"
                emp_data["stats"]["half_day"] += 1
                total_stats["half_day"] += 1
            elif status_code == "WEEKLY_OFF":
                display_val = "WO"
                emp_data["stats"]["weekly_off"] += 1
                total_stats["weekly_off"] += 1
            elif status_code == "HOLIDAY":
                display_val = "H"
                emp_data["stats"]["holiday"] += 1
                total_stats["holiday"] += 1

            emp_data["days"].append(display_val)

        # Calculate working days and attendance percentage
        working_days = len(date_range) - emp_data["stats"]["weekly_off"] - emp_data["stats"]["holiday"]
        present_days = emp_data["stats"]["present"]  # WFH is already counted as present

        emp_data["working_days"] = working_days
        emp_data["present_days"] = present_days
        emp_data["attendance_percentage"] = round((present_days / working_days * 100) if working_days > 0 else 0, 1)
        raw_payable_days = (
            emp_data["stats"]["present"]
            + (emp_data["stats"]["leave"] - emp_data["stats"]["lop"])
            + emp_data["stats"]["weekly_off"]
            + emp_data["stats"]["holiday"]
            + (0.5 * emp_data["stats"]["half_day"])
        )
        emp_data["payable_days"] = (
            int(raw_payable_days) if raw_payable_days == int(raw_payable_days) else round(raw_payable_days, 1)
        )
        total_stats["payable_days"] += emp_data["payable_days"]
        emp_data["late_details_str"] = " | ".join(emp_data["late_details"]) if emp_data["late_details"] else "None"
        emp_data["early_details_str"] = " | ".join(emp_data["early_details"]) if emp_data["early_details"] else "None"

        reports.append(emp_data)

    # Create days display (show date with day number)
    days_display = []
    for dt in date_range:
        days_display.append({"day": dt.day, "month_short": dt.strftime("%b"), "date": dt})

    return render(
        request,
        "core/attendance_report.html",
        {
            "title": "Attendance Detailed Report",
            "reports": reports,
            "year": year,
            "month": month,
            "month_name": calendar.month_name[month],
            "days_display": days_display,
            "num_days": len(date_range),
            "start_date": start_date,
            "end_date": end_date,
            "cycle_label": f"{start_date.strftime('%d %b %Y')} to {end_date.strftime('%d %b %Y')}",
            "locations": locations,
            "location_filter": int(location_id) if location_id else None,
            "total_stats": total_stats,
            "total_employees": len(reports),
        },
    )


@login_required
def download_attendance(request):
    if not hasattr(request.user, "company") or not request.user.company:
        return HttpResponse("Unauthorized", status=403)

    today = timezone.localtime().date()
    year = int(request.GET.get("year", today.year))
    month = int(request.GET.get("month", today.month))
    location_id = request.GET.get("location")

    # Calculate payroll cycle dates (28th to 27th)
    if month == 1:
        start_date = date(year - 1, 12, 28)
        end_date = date(year, 1, 27)
    else:
        start_date = date(year, month - 1, 28)
        end_date = date(year, month, 27)

    # Only show data up to current date
    if end_date > today:
        end_date = today

    # File name
    filename = f"Attendance_Payroll_Cycle_{start_date.strftime('%d%b')}_to_{end_date.strftime('%d%b%Y')}.xlsx"

    # Create Workbook
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = f"Payroll {calendar.month_name[month]} {year}"

    # Styles
    header_font = Font(bold=True, color="FFFFFF")
    header_fill = PatternFill(start_color="2c5282", end_color="2c5282", fill_type="solid")
    summary_fill = PatternFill(start_color="1e3a8a", end_color="1e3a8a", fill_type="solid")

    # 1. Define Headers
    headers = [
        "Employee Number",
        "Employee Name",
        "Job Title",
        "Department",
        "Location",
        "Reporting Manager",
    ]

    # Dynamic Date Headers for payroll cycle (only up to current date)
    date_cols = []
    current_date = start_date
    while current_date <= end_date:
        col_name = current_date.strftime("%d-%b")
        headers.append(col_name)
        date_cols.append(current_date)
        current_date += timedelta(days=1)

    # Summary Headers at the end of export
    summary_headers = [
        "Total Days",
        "Total Present",
        "Total Absent",
        "Sick Leave (SL)",
        "Casual/Paid Leave (PL)",
        "Loss of Pay (LOP)",
        "Half Days (HD)",
        "Weekly Offs (WO)",
        "Holidays (H)",
        "Working Days (WD)",
        "Attendance %",
        "Total Late Logins",
        "Late Login Details",
        "Total Early Logouts",
        "Early Logout Details",
        "Total Payable Days",
    ]
    headers.extend(summary_headers)

    # Write Headers
    for col_num, header_title in enumerate(headers, 1):
        cell = ws.cell(row=1, column=col_num, value=header_title)
        cell.font = header_font
        cell.fill = summary_fill if header_title in summary_headers else header_fill
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    # 2. Fetch Data
    employees = Employee.objects.filter(company=request.user.company).select_related("user", "manager", "location")

    # Filter out employees who left before the report period
    employees = employees.filter(Q(is_active=True) | Q(exit_date__gte=start_date))

    if location_id:
        employees = employees.filter(location_id=location_id)

    attendances = Attendance.objects.filter(
        employee__company=request.user.company, date__gte=start_date, date__lte=end_date
    )

    # Get holidays for the period
    holidays = Holiday.objects.filter(
        company=request.user.company,
        date__gte=start_date,
        date__lte=end_date,
        is_active=True,
    ).select_related("location")

    # Create holiday map by location and date
    holiday_map = {}
    for holiday in holidays:
        if holiday.location_id not in holiday_map:
            holiday_map[holiday.location_id] = {}
        holiday_map[holiday.location_id][holiday.date] = holiday

    # Map attendance by employee and date
    att_map = {}
    for att in attendances:
        if att.employee_id not in att_map:
            att_map[att.employee_id] = {}
        att_map[att.employee_id][att.date] = att

    # Fetch all approved leaves for the period to determine leave types (SL, PL, LOP)
    leaves = LeaveRequest.objects.filter(
        employee__in=employees, status="APPROVED", start_date__lte=end_date, end_date__gte=start_date
    ).values("id", "employee_id", "start_date", "end_date", "leave_type", "approval_type")

    # For WITH_LOP leaves, look up how many paid days were deducted via LeaveTransaction
    import re as _re

    from employees.models import LeaveTransaction as LT2

    lop_paid_days_map2 = {}
    with_lop_ids2 = [leave["id"] for leave in leaves if leave["approval_type"] == "WITH_LOP"]
    if with_lop_ids2:
        for lt in LT2.objects.filter(
            employee_id__in=[leave["employee_id"] for leave in leaves if leave["approval_type"] == "WITH_LOP"],
            reason__contains="(Paid Portion)",
        ).values("employee_id", "amount", "reason"):
            m = _re.search(r"Request #(\d+)", lt["reason"])
            if m:
                req_id = int(m.group(1))
                if req_id in with_lop_ids2:
                    lop_paid_days_map2[req_id] = lt["amount"]

    leave_type_detail_map = {}
    for leave in leaves:
        emp_id = leave["employee_id"]
        leave_start = max(leave["start_date"], start_date)
        leave_end = min(leave["end_date"], end_date)

        if leave["approval_type"] == "WITH_LOP":
            paid_days = int(lop_paid_days_map2.get(leave["id"], 0))
            curr = leave_start
            day_index = 0
            while curr <= leave_end:
                if emp_id not in leave_type_detail_map:
                    leave_type_detail_map[emp_id] = {}
                leave_type_detail_map[emp_id][curr] = leave["leave_type"] if day_index < paid_days else "UL"
                curr += timedelta(days=1)
                day_index += 1
        else:
            curr = leave_start
            while curr <= leave_end:
                if emp_id not in leave_type_detail_map:
                    leave_type_detail_map[emp_id] = {}
                leave_type_detail_map[emp_id][curr] = leave["leave_type"]
                curr += timedelta(days=1)

    # 3. Write Rows
    row_num = 2

    for emp in employees:
        # Basic Info
        ws.cell(row=row_num, column=1, value=emp.badge_id)
        ws.cell(row=row_num, column=2, value=emp.user.get_full_name())
        ws.cell(row=row_num, column=3, value=emp.designation)
        ws.cell(row=row_num, column=4, value=emp.department)
        ws.cell(row=row_num, column=5, value=emp.location.name if emp.location else "N/A")
        ws.cell(
            row=row_num,
            column=6,
            value=emp.manager.get_full_name() if emp.manager else "-",
        )

        # Stats Counters
        stats = {
            "present": 0,
            "absent": 0,
            "leave": 0,
            "sick_leave": 0,
            "paid_leave": 0,
            "lop": 0,
            "half_day": 0,
            "weekly_off": 0,
            "holiday": 0,
            "late_count": 0,
            "early_count": 0,
        }
        late_details_list = []
        early_details_list = []

        # Date Columns
        col_idx = 7
        for dt in date_cols:
            att = att_map.get(emp.id, {}).get(dt)

            if att:
                if att.clock_in:
                    # Check late login
                    if att.is_late or (att.late_by_minutes and att.late_by_minutes > 0):
                        stats["late_count"] += 1
                        time_str = timezone.localtime(att.clock_in).strftime("%I:%M %p")
                        late_m = f" ({att.late_by_minutes}m late)" if att.late_by_minutes else ""
                        late_details_list.append(f"{dt.strftime('%d-%b')}: {time_str}{late_m}")

                    # Check early logout
                    if att.is_early_departure or (att.early_departure_minutes and att.early_departure_minutes > 0):
                        stats["early_count"] += 1
                        out_str = timezone.localtime(att.clock_out).strftime("%I:%M %p") if att.clock_out else "—"
                        early_m = f" ({att.early_departure_minutes}m early)" if att.early_departure_minutes else ""
                        early_details_list.append(f"{dt.strftime('%d-%b')}: {out_str}{early_m}")

                    if emp.is_week_off(dt):
                        status_code = "WEEK_OFF_WORK"
                    elif att.status == "WFH":
                        status_code = "WFH"
                    elif att.status == "PRESENT" or att.status == "HYBRID":
                        status_code = "PRESENT"
                    elif att.status == "HALF_DAY":
                        status_code = "HALF_DAY"
                    else:
                        status_code = "PRESENT"
                else:
                    if att.status == "LEAVE":
                        status_code = "LEAVE"
                    elif att.status == "WEEKLY_OFF":
                        status_code = "WEEKLY_OFF"
                    elif att.status == "HOLIDAY":
                        status_code = "HOLIDAY"
                    elif att.status == "HALF_DAY":
                        status_code = "HALF_DAY"
                    else:
                        status_code = "ABSENT"
            else:
                if emp.location_id and emp.location_id in holiday_map and dt in holiday_map[emp.location_id]:
                    status_code = "HOLIDAY"
                elif emp.is_week_off(dt):
                    status_code = "WEEKLY_OFF"
                else:
                    status_code = "ABSENT"

            # Map status to display value and count
            display_val = "-"
            if status_code == "WEEK_OFF_WORK":
                display_val = "WOW"
                stats["present"] += 1
            elif status_code == "PRESENT" or status_code == "WFH":
                display_val = "P"
                stats["present"] += 1
            elif status_code == "ABSENT":
                display_val = "A"
                stats["absent"] += 1
            elif status_code == "LEAVE":
                leave_type = leave_type_detail_map.get(emp.id, {}).get(dt)
                if leave_type == "SL":
                    display_val = "SL"
                    stats["sick_leave"] += 1
                elif leave_type == "CL":
                    display_val = "PL"
                    stats["paid_leave"] += 1
                elif leave_type == "UL":
                    display_val = "LOP"
                    stats["lop"] += 1
                else:
                    display_val = "L"
                stats["leave"] += 1
            elif status_code == "HALF_DAY":
                display_val = "HD"
                stats["half_day"] += 1
            elif status_code == "WEEKLY_OFF":
                display_val = "WO"
                stats["weekly_off"] += 1
            elif status_code == "HOLIDAY":
                display_val = "H"
                stats["holiday"] += 1

            cell = ws.cell(row=row_num, column=col_idx, value=display_val)
            cell.alignment = Alignment(horizontal="center")
            col_idx += 1

        # Comprehensive Summary Columns at the end
        total_days = len(date_cols)
        working_days = total_days - stats["weekly_off"] - stats["holiday"]
        present_days = stats["present"]
        attendance_percentage = round((present_days / working_days * 100) if working_days > 0 else 0, 1)

        ws.cell(row=row_num, column=col_idx, value=total_days)
        col_idx += 1
        ws.cell(row=row_num, column=col_idx, value=stats["present"])
        col_idx += 1
        ws.cell(row=row_num, column=col_idx, value=stats["absent"])
        col_idx += 1
        ws.cell(row=row_num, column=col_idx, value=stats["sick_leave"])
        col_idx += 1
        ws.cell(row=row_num, column=col_idx, value=stats["paid_leave"])
        col_idx += 1
        ws.cell(row=row_num, column=col_idx, value=stats["lop"])
        col_idx += 1
        ws.cell(row=row_num, column=col_idx, value=stats["half_day"])
        col_idx += 1
        ws.cell(row=row_num, column=col_idx, value=stats["weekly_off"])
        col_idx += 1
        ws.cell(row=row_num, column=col_idx, value=stats["holiday"])
        col_idx += 1
        ws.cell(row=row_num, column=col_idx, value=working_days)
        col_idx += 1
        ws.cell(row=row_num, column=col_idx, value=f"{attendance_percentage}%")
        col_idx += 1
        ws.cell(row=row_num, column=col_idx, value=stats["late_count"])
        col_idx += 1
        ws.cell(row=row_num, column=col_idx, value=" | ".join(late_details_list) if late_details_list else "None")
        col_idx += 1
        ws.cell(row=row_num, column=col_idx, value=stats["early_count"])
        col_idx += 1
        ws.cell(row=row_num, column=col_idx, value=" | ".join(early_details_list) if early_details_list else "None")
        col_idx += 1
        raw_payable_days = (
            stats["present"]
            + (stats["leave"] - stats["lop"])
            + stats["weekly_off"]
            + stats["holiday"]
            + (0.5 * stats["half_day"])
        )
        payable_days = (
            int(raw_payable_days) if raw_payable_days == int(raw_payable_days) else round(raw_payable_days, 1)
        )
        ws.cell(row=row_num, column=col_idx, value=payable_days)
        col_idx += 1

        row_num += 1

    # Auto-adjust column widths for summary columns
    for col in ws.columns:
        max_len = max(len(str(cell.value or "")) for cell in col)
        col_letter = openpyxl.utils.get_column_letter(col[0].column)
        ws.column_dimensions[col_letter].width = min(max(max_len + 3, 10), 45)

    # Return Excel File
    import io

    buffer = io.BytesIO()
    wb.save(buffer)
    buffer.seek(0)

    response = HttpResponse(
        buffer.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response


# --- Leaves Section ---


@login_required
@manager_required
@login_required
@manager_required
def leave_requests(request):
    """Admin/Manager view for managing leave requests with filtering and bulk actions"""

    if not hasattr(request.user, "company") or not request.user.company:
        messages.error(request, "Restricted access.")
        return redirect("dashboard")

    # Handle approve/reject/bulk actions
    if request.method == "POST":
        action = request.POST.get("action")
        leave_id = request.POST.get("leave_id")
        leave_ids = request.POST.getlist("leave_ids")
        admin_comment = request.POST.get("admin_comment", "")
        approval_type = request.POST.get("approval_type", "FULL")

        from django.db import transaction

        from core.tasks import safe_delay, send_leave_approval_notification_task, send_leave_rejection_notification_task

        # Bulk Actions
        if action == "bulk_approve":
            if not leave_ids:
                messages.error(request, "No leave requests selected.")
                return redirect("leave_requests")

            approved_count = 0
            with transaction.atomic():
                for lid in leave_ids:
                    try:
                        if request.user.role == User.Role.MANAGER and not request.user.is_superuser:
                            lreq = LeaveRequest.objects.get(id=lid, employee__manager=request.user)
                        else:
                            lreq = LeaveRequest.objects.get(id=lid, employee__company=request.user.company)

                        if lreq.status != "APPROVED":
                            if lreq.approve_leave(request.user, approval_type=approval_type):
                                if admin_comment:
                                    lreq.admin_comment = admin_comment
                                lreq.save()

                            safe_delay(send_leave_approval_notification_task, lreq.id)
                            approved_count += 1
                    except LeaveRequest.DoesNotExist:
                        continue
                    except Exception as e:
                        import logging

                        logging.getLogger(__name__).error(f"Error in bulk approve leave {lid}: {e}")

            messages.success(request, f"Successfully approved {approved_count} leave request(s).")
            return redirect("leave_requests")

        elif action == "bulk_reject":
            if not leave_ids:
                messages.error(request, "No leave requests selected.")
                return redirect("leave_requests")

            rejected_count = 0
            reason_text = admin_comment or "Bulk rejected by manager"
            with transaction.atomic():
                for lid in leave_ids:
                    try:
                        if request.user.role == User.Role.MANAGER and not request.user.is_superuser:
                            lreq = LeaveRequest.objects.get(id=lid, employee__manager=request.user)
                        else:
                            lreq = LeaveRequest.objects.get(id=lid, employee__company=request.user.company)

                        if lreq.status == "PENDING":
                            lreq.status = "REJECTED"
                            lreq.approved_by = request.user
                            lreq.approved_at = timezone.now()
                            lreq.rejection_reason = reason_text
                            lreq.admin_comment = reason_text
                            lreq.save()

                            safe_delay(send_leave_rejection_notification_task, lreq.id)
                            rejected_count += 1
                    except LeaveRequest.DoesNotExist:
                        continue
                    except Exception as e:
                        import logging

                        logging.getLogger(__name__).error(f"Error in bulk reject leave {lid}: {e}")

            messages.success(request, f"Successfully rejected {rejected_count} leave request(s).")
            return redirect("leave_requests")

        elif action == "bulk_delete":
            if not leave_ids:
                messages.error(request, "No leave requests selected.")
                return redirect("leave_requests")

            deleted_count = 0
            reason_text = admin_comment or "Marked as LOP"

            with transaction.atomic():
                for lid in leave_ids:
                    try:
                        if request.user.role == User.Role.MANAGER and not request.user.is_superuser:
                            lreq = LeaveRequest.objects.get(id=lid, employee__manager=request.user)
                        else:
                            lreq = LeaveRequest.objects.get(id=lid, employee__company=request.user.company)

                        emp = lreq.employee
                        s_date = lreq.start_date
                        e_date = lreq.end_date

                        if lreq.status == "APPROVED":
                            lreq.reverse_leave_deduction()

                        if "lop" in reason_text.lower():
                            from datetime import timedelta

                            from employees.models import Attendance, LeaveTransaction

                            curr = s_date
                            while curr <= e_date:
                                if not emp.is_week_off(curr):
                                    Attendance.objects.update_or_create(
                                        employee=emp,
                                        date=curr,
                                        defaults={
                                            "status": "LEAVE",
                                            "clock_in": None,
                                            "clock_out": None,
                                        },
                                    )
                                curr += timedelta(days=1)

                            total_days = lreq.total_days
                            if hasattr(emp, "leave_balance") and emp.leave_balance:
                                emp.leave_balance.unpaid_leave = (emp.leave_balance.unpaid_leave or 0.0) + total_days
                                emp.leave_balance.save()

                            LeaveTransaction.log(
                                employee=emp,
                                transaction_type="DEBIT",
                                leave_type="UL",
                                amount=total_days,
                                reason=f"Marked as LOP via Bulk Delete ({s_date} to {e_date})",
                                created_by=request.user,
                            )

                            LeaveRequest.objects.create(
                                employee=emp,
                                leave_type="UL",
                                start_date=s_date,
                                end_date=e_date,
                                duration=lreq.duration,
                                reason=f"Marked as LOP: {lreq.reason or ''}",
                                status="APPROVED",
                                approved_by=request.user,
                                approved_at=timezone.now(),
                                admin_comment=reason_text,
                                approval_type="WITH_LOP",
                            )

                        lreq.delete()
                        deleted_count += 1
                    except LeaveRequest.DoesNotExist:
                        continue
                    except Exception as e:
                        import logging

                        logging.getLogger(__name__).error(f"Error bulk deleting leave request {lid}: {e}")

            messages.success(request, f"Successfully deleted {deleted_count} leave request(s) ({reason_text}).")
            return redirect("leave_requests")

        # Single Request Actions
        try:
            if request.user.role == User.Role.MANAGER and not request.user.is_superuser:
                leave_request = LeaveRequest.objects.get(id=leave_id, employee__manager=request.user)
            else:
                leave_request = LeaveRequest.objects.get(id=leave_id, employee__company=request.user.company)

            if action == "approve":
                prev_status = leave_request.status

                if prev_status != "APPROVED":
                    if leave_request.approve_leave(request.user, approval_type=approval_type):
                        leave_request.admin_comment = admin_comment
                        leave_request.save()

                    messages.success(
                        request,
                        f"Leave request approved for {leave_request.employee.user.get_full_name()}",
                    )
                else:
                    messages.info(request, "Leave request was already approved earlier.")

                safe_delay(send_leave_approval_notification_task, leave_request.id)

            elif action == "reject":
                if not admin_comment:
                    messages.error(request, "Admin comment is mandatory for rejection.")
                    return redirect("leave_requests")

                leave_request.status = "REJECTED"
                leave_request.approved_by = request.user
                leave_request.approved_at = timezone.now()
                leave_request.rejection_reason = admin_comment
                leave_request.admin_comment = admin_comment
                leave_request.save()

                messages.success(
                    request,
                    f"Leave request rejected for {leave_request.employee.user.get_full_name()}",
                )

                safe_delay(send_leave_rejection_notification_task, leave_request.id)

            elif action == "delete":
                reason_text = admin_comment or "Marked as LOP"
                emp = leave_request.employee
                s_date = leave_request.start_date
                e_date = leave_request.end_date

                if leave_request.status == "APPROVED":
                    leave_request.reverse_leave_deduction()

                if "lop" in reason_text.lower():
                    from datetime import timedelta

                    from employees.models import Attendance, LeaveTransaction

                    curr = s_date
                    while curr <= e_date:
                        if not emp.is_week_off(curr):
                            Attendance.objects.update_or_create(
                                employee=emp,
                                date=curr,
                                defaults={
                                    "status": "LEAVE",
                                    "clock_in": None,
                                    "clock_out": None,
                                },
                            )
                        curr += timedelta(days=1)

                    total_days = leave_request.total_days
                    if hasattr(emp, "leave_balance") and emp.leave_balance:
                        emp.leave_balance.unpaid_leave = (emp.leave_balance.unpaid_leave or 0.0) + total_days
                        emp.leave_balance.save()

                    LeaveTransaction.log(
                        employee=emp,
                        transaction_type="DEBIT",
                        leave_type="UL",
                        amount=total_days,
                        reason=f"Marked as LOP via Delete action ({s_date} to {e_date})",
                        created_by=request.user,
                    )

                    LeaveRequest.objects.create(
                        employee=emp,
                        leave_type="UL",
                        start_date=s_date,
                        end_date=e_date,
                        duration=leave_request.duration,
                        reason=f"Marked as LOP: {leave_request.reason or ''}",
                        status="APPROVED",
                        approved_by=request.user,
                        approved_at=timezone.now(),
                        admin_comment=reason_text,
                        approval_type="WITH_LOP",
                    )

                leave_request.delete()
                messages.success(request, f"Leave request deleted ({reason_text}).")

        except LeaveRequest.DoesNotExist:
            messages.error(request, "Leave request not found.")
        except Exception as e:
            messages.error(request, f"Error processing request: {e}")

        return redirect("leave_requests")

    # Filter parameters
    status_filter = request.GET.get("status", "PENDING")
    employee_filter = request.GET.get("employee", "")
    department_filter = request.GET.get("department", "")
    leave_type_filter = request.GET.get("leave_type", "")
    start_date_filter = request.GET.get("start_date", "")
    end_date_filter = request.GET.get("end_date", "")

    # Base query
    if request.user.role == User.Role.MANAGER and not request.user.is_superuser:
        leave_requests = LeaveRequest.objects.filter(employee__manager=request.user).select_related(
            "employee__user", "employee__manager", "approved_by"
        )
    else:
        leave_requests = LeaveRequest.objects.filter(employee__company=request.user.company).select_related(
            "employee__user", "employee__manager", "approved_by"
        )

    # Apply filters
    if status_filter and status_filter != "ALL":
        leave_requests = leave_requests.filter(status=status_filter)

    if employee_filter:
        for term in employee_filter.split():
            leave_requests = leave_requests.filter(
                Q(employee__user__first_name__icontains=term)
                | Q(employee__user__last_name__icontains=term)
                | Q(employee__badge_id__icontains=term)
            )

    if department_filter:
        leave_requests = leave_requests.filter(employee__department__icontains=department_filter)

    if leave_type_filter:
        leave_requests = leave_requests.filter(leave_type=leave_type_filter)

    if start_date_filter:
        leave_requests = leave_requests.filter(end_date__gte=start_date_filter)

    if end_date_filter:
        leave_requests = leave_requests.filter(start_date__lte=end_date_filter)

    leave_requests = leave_requests.order_by("-created_at")

    # Get unique departments for filter dropdown
    if request.user.role == User.Role.MANAGER and not request.user.is_superuser:
        departments = Employee.objects.filter(manager=request.user).values_list("department", flat=True).distinct()
    else:
        departments = (
            Employee.objects.filter(company=request.user.company).values_list("department", flat=True).distinct()
        )

    return render(
        request,
        "core/leave_requests.html",
        {
            "title": "Leave Requests",
            "leave_requests": leave_requests,
            "departments": departments,
            "status_filter": status_filter,
            "employee_filter": employee_filter,
            "department_filter": department_filter,
            "leave_type_filter": leave_type_filter,
            "start_date_filter": start_date_filter,
            "end_date_filter": end_date_filter,
        },
    )


@login_required
@manager_required
def leave_history(request):
    """View for leave history with filtering and export"""

    if not hasattr(request.user, "company") or not request.user.company:
        messages.error(request, "Restricted access.")

        return redirect("dashboard")

    # Filter parameters

    employee_filter = request.GET.get("employee", "")

    department_filter = request.GET.get("department", "")

    leave_type_filter = request.GET.get("leave_type", "")

    status_filter = request.GET.get("status", "")

    year_filter = request.GET.get("year", "")

    month_filter = request.GET.get("month", "")

    # Base query based on Role

    if request.user.role == User.Role.MANAGER:
        manager_profile = safe_get_employee_profile(request.user)
        employees = Employee.objects.filter(manager=request.user) if manager_profile else Employee.objects.none()

        leave_history = LeaveRequest.objects.filter(employee__in=employees).select_related(
            "employee__user",
            "employee__manager",
            "employee__leave_balance",
            "approved_by",
        )

    else:
        # Admin gets all

        leave_history = LeaveRequest.objects.filter(employee__company=request.user.company).select_related(
            "employee__user",
            "employee__manager",
            "employee__leave_balance",
            "approved_by",
        )

    # Apply filters

    if employee_filter:
        for term in employee_filter.split():
            leave_history = leave_history.filter(
                Q(employee__user__first_name__icontains=term)
                | Q(employee__user__last_name__icontains=term)
                | Q(employee__badge_id__icontains=term)
            )

    if department_filter:
        leave_history = leave_history.filter(employee__department__icontains=department_filter)

    if leave_type_filter:
        leave_history = leave_history.filter(leave_type=leave_type_filter)

    if status_filter:
        leave_history = leave_history.filter(status=status_filter)

    if year_filter:
        leave_history = leave_history.filter(start_date__year=int(year_filter))

    if month_filter:
        leave_history = leave_history.filter(start_date__month=int(month_filter))

    # Get unique departments and years for filters

    if request.user.role == User.Role.MANAGER:
        manager_profile = safe_get_employee_profile(request.user)
        employees = Employee.objects.filter(manager=request.user) if manager_profile else Employee.objects.none()
        departments = employees.values_list("department", flat=True).distinct()
        years = LeaveRequest.objects.filter(employee__in=employees).dates("start_date", "year").distinct()
    else:
        departments = (
            Employee.objects.filter(company=request.user.company).values_list("department", flat=True).distinct()
        )
        years = (
            LeaveRequest.objects.filter(employee__company=request.user.company).dates("start_date", "year").distinct()
        )

    return render(
        request,
        "core/leave_history.html",
        {
            "title": "Leave History",
            "leave_history": leave_history,
            "departments": departments,
            "years": [y.year for y in years],
            "employee_filter": employee_filter,
            "department_filter": department_filter,
            "leave_type_filter": leave_type_filter,
            "status_filter": status_filter,
            "year_filter": year_filter,
            "month_filter": month_filter,
        },
    )


@login_required
@manager_required
def edit_leave_history(request, pk):
    from datetime import datetime

    from django.shortcuts import get_object_or_404
    from django.utils import timezone

    from employees.models import LeaveRequest

    leave_request = get_object_or_404(LeaveRequest, pk=pk)

    # Ensure manager/admin has access to this employee
    if request.user.role == User.Role.MANAGER and not request.user.is_superuser:
        if leave_request.employee.manager != request.user:
            messages.error(request, "You are not authorized to edit this request.")
            return redirect("leave_history")
    else:
        if leave_request.employee.company != request.user.company:
            messages.error(request, "You are not authorized to edit this request.")
            return redirect("leave_history")

    if request.method == "POST":
        start_date_str = request.POST.get("start_date")
        end_date_str = request.POST.get("end_date")
        leave_type = request.POST.get("leave_type")
        duration = request.POST.get("duration", "FULL")
        status = request.POST.get("status")
        admin_comment = request.POST.get("admin_comment", "")
        rejection_reason = request.POST.get("rejection_reason", "")
        approval_type = request.POST.get("approval_type", "FULL")

        try:
            # Parse dates
            start_date = datetime.strptime(start_date_str, "%Y-%m-%d").date()
            end_date = datetime.strptime(end_date_str, "%Y-%m-%d").date()

            # 1. Revert previous balance changes if it was approved
            if leave_request.status == "APPROVED":
                leave_request.reverse_leave_deduction()

            # 2. Update the fields
            leave_request.start_date = start_date
            leave_request.end_date = end_date
            leave_request.leave_type = leave_type
            leave_request.duration = duration
            leave_request.admin_comment = admin_comment
            leave_request.rejection_reason = rejection_reason

            # Save basic fields first
            leave_request.save()

            # 3. Apply new status logic
            if status == "APPROVED":
                # Temporarily set status to PENDING so approve_leave will execute
                leave_request.status = "PENDING"
                leave_request.save()

                success = leave_request.approve_leave(request.user, approval_type=approval_type)
                if not success:
                    messages.error(request, "Failed to approve leave request (check leave balance).")
                    # Revert to pending
                    leave_request.status = "PENDING"
                    leave_request.save()
                else:
                    messages.success(request, "Leave request updated and approved successfully.")
            else:
                leave_request.status = status
                if status == "REJECTED":
                    leave_request.rejection_reason = rejection_reason or admin_comment
                    leave_request.approved_by = request.user
                    leave_request.approved_at = timezone.now()
                elif status == "CANCELLED":
                    leave_request.approved_by = request.user
                    leave_request.approved_at = timezone.now()
                leave_request.save()
                messages.success(request, "Leave request updated successfully.")

        except ValueError:
            messages.error(request, "Invalid date format.")
        except Exception as e:
            messages.error(request, f"Error updating leave request: {e}")

    return redirect("leave_history")


# --- Payroll Section Stubs ---


@login_required
@admin_required
def payroll_dashboard(request):
    """Admin Payroll Dashboard - Manage employee payslips"""
    company = None
    if hasattr(request.user, "company") and request.user.company:
        company = request.user.company
    elif request.user.role == User.Role.SUPERADMIN:
        selected_company_id = request.session.get("selected_company_id")
        if selected_company_id:
            from companies.models import Company

            company = Company.objects.filter(id=selected_company_id).first()

    if not company:
        if request.user.role == User.Role.SUPERADMIN:
            messages.warning(request, "Please select a company to manage payroll.")
            return redirect("superadmin:dashboard")
        messages.error(request, "Restricted access.")
        return redirect("dashboard")
    today = timezone.localtime().date()

    # Month/Year selection
    selected_month = int(request.GET.get("month", today.month))
    selected_year = int(request.GET.get("year", today.year))

    import calendar
    from datetime import date

    # Calculate month range
    num_days = calendar.monthrange(selected_year, selected_month)[1]
    month_start = date(selected_year, selected_month, 1)
    month_end = date(selected_year, selected_month, num_days)

    # Get all employees who were employed during the selected month
    # 1. Joined before or during the month
    # 2. Still ACTIVE OR (Resigned/Exited but their last working day is within or after this month)
    employees = (
        Employee.objects.filter(company=company)
        .filter(Q(date_of_joining__isnull=True) | Q(date_of_joining__lte=month_end))
        .filter(
            Q(is_active=True)
            | Q(employment_status="ACTIVE")
            | (Q(exit_date__isnull=False) & Q(exit_date__gte=month_start))
        )
        .select_related("user")
        .order_by(Lower("user__first_name"), Lower("user__last_name"))
    )

    # Get payslips for the selected month/year
    existing_payslips = Payslip.objects.filter(
        employee__company=company, month__month=selected_month, month__year=selected_year
    )

    # Create a map for easy lookup
    payslip_map = {slip.employee_id: slip for slip in existing_payslips}

    # Enhance employee list with payslip info
    employee_data = []
    for emp in employees:
        employee_data.append({"employee": emp, "payslip": payslip_map.get(emp.id)})

    months = []
    for i in range(1, 13):
        months.append({"value": i, "name": calendar.month_name[i]})

    years = range(today.year - 2, today.year + 2)

    # Add days in month to context for default worked days
    days_in_month = calendar.monthrange(selected_year, selected_month)[1]

    # Payroll cycle: previous month's day count is used for calculation denominator
    if selected_month == 1:
        prev_month_days = calendar.monthrange(selected_year - 1, 12)[1]
    else:
        prev_month_days = calendar.monthrange(selected_year, selected_month - 1)[1]

    context = {
        "title": "Payroll Dashboard",
        "employee_data": employee_data,
        "selected_month": selected_month,
        "selected_year": selected_year,
        "months": months,
        "years": years,
        "days_in_month": days_in_month,
        "prev_month_days": prev_month_days,
    }

    return render(request, "core/payroll_dashboard.html", context)


@login_required
@admin_required
def payroll_settings(request):
    """View to manage company payroll configuration"""
    company = None
    if hasattr(request.user, "company") and request.user.company:
        company = request.user.company
    elif request.user.role == User.Role.SUPERADMIN:
        selected_company_id = request.session.get("selected_company_id")
        if selected_company_id:
            from companies.models import Company

            company = Company.objects.filter(id=selected_company_id).first()

    if not company:
        if request.user.role == User.Role.SUPERADMIN:
            messages.warning(request, "Please select a company to configure payroll.")
            return redirect("superadmin:dashboard")
        messages.error(request, "Restricted access.")
        return redirect("dashboard")

    from companies.models import LocationProfessionalTax

    config, created = PayrollConfiguration.objects.get_or_create(company=company)

    # Fetch all active locations for this company
    locations = company.locations.filter(is_active=True).order_by("name")

    # Ensure every location has a PT config row (auto-create with defaults)
    for loc in locations:
        LocationProfessionalTax.objects.get_or_create(location=loc)

    # Reload with PT configs attached
    location_pt_configs = (
        LocationProfessionalTax.objects.filter(location__company=company, location__is_active=True)
        .select_related("location")
        .order_by("location__name")
    )

    if request.method == "POST":
        # Extract decimal values safely
        def get_decimal(key, default):
            val = request.POST.get(key)
            if val is None or val == "":
                return default
            try:
                return float(val)
            except ValueError:
                return default

        # India Rates
        config.pf_employer_rate = get_decimal("pf_employer_rate", config.pf_employer_rate)
        config.pf_employee_rate = get_decimal("pf_employee_rate", config.pf_employee_rate)
        config.pf_ceiling = get_decimal("pf_ceiling", config.pf_ceiling)
        config.esi_employer_rate = get_decimal("esi_employer_rate", config.esi_employer_rate)
        config.esi_employee_rate = get_decimal("esi_employee_rate", config.esi_employee_rate)
        config.esi_ceiling = get_decimal("esi_ceiling", config.esi_ceiling)
        config.pt_threshold = get_decimal("pt_threshold", config.pt_threshold)
        config.pt_amount_below = get_decimal("pt_amount_below", config.pt_amount_below)
        config.pt_amount_above = get_decimal("pt_amount_above", config.pt_amount_above)

        # Salary Components
        config.basic_percentage = get_decimal("basic_percentage", config.basic_percentage)
        config.hra_percentage = get_decimal("hra_percentage", config.hra_percentage)
        config.lta_percentage = get_decimal("lta_percentage", config.lta_percentage)
        config.special_allowance_percentage = get_decimal(
            "special_allowance_percentage", config.special_allowance_percentage
        )

        # BD Rates
        config.bd_basic_percentage = get_decimal("bd_basic_percentage", config.bd_basic_percentage)
        config.bd_hra_percentage = get_decimal("bd_hra_percentage", config.bd_hra_percentage)
        config.bd_medical_percentage = get_decimal("bd_medical_percentage", config.bd_medical_percentage)
        config.bd_conveyance_percentage = get_decimal("bd_conveyance_percentage", config.bd_conveyance_percentage)

        # US Rates
        config.us_basic_percentage = get_decimal("us_basic_percentage", config.us_basic_percentage)
        config.us_tax_percentage = get_decimal("us_tax_percentage", config.us_tax_percentage)

        config.save()

        # Save per-location PT configs
        for lpt in location_pt_configs:
            loc_id = lpt.location.id
            lpt.pt_threshold = get_decimal(f"loc_pt_threshold_{loc_id}", lpt.pt_threshold)
            lpt.pt_amount_below = get_decimal(f"loc_pt_below_{loc_id}", lpt.pt_amount_below)
            lpt.pt_amount_above = get_decimal(f"loc_pt_above_{loc_id}", lpt.pt_amount_above)
            lpt.is_active = request.POST.get(f"loc_pt_active_{loc_id}") == "on"
            lpt.save()

        messages.success(request, f"Payroll configuration for {company.name} updated successfully.")
        return redirect("payroll_settings")

    return render(
        request,
        "core/payroll_settings.html",
        {
            "config": config,
            "company": company,
            "location_pt_configs": location_pt_configs,
        },
    )


@login_required
@admin_required
def upload_payslip(request):
    """API or View to upload/generate a payslip for an employee"""
    if request.method == "POST":
        employee_id = request.POST.get("employee_id")
        month = int(request.POST.get("month"))
        year = int(request.POST.get("year"))
        net_salary = request.POST.get("net_salary") or 0
        annual_ctc = request.POST.get("annual_ctc")
        uan = request.POST.get("uan")
        pdf_file = request.FILES.get("pdf_file")

        try:
            employee = Employee.objects.get(id=employee_id, company=request.user.company)

            # Reflect changes to employee finance profile
            if annual_ctc:
                employee.annual_ctc = float(annual_ctc)
            if uan is not None:
                employee.uan = uan
            employee.save()

            month_date = date(year, month, 1)

            payslip, created = Payslip.objects.get_or_create(
                employee=employee, month=month_date, defaults={"net_salary": net_salary}
            )

            if not created:
                payslip.net_salary = net_salary

            if pdf_file:
                payslip.pdf_file = pdf_file

            payslip.save()

            messages.success(request, f"Payslip for {employee.user.get_full_name()} saved successfully.")
        except Exception as e:
            messages.error(request, f"Error saving payslip: {str(e)}")

    return redirect(f"{reverse('payroll_dashboard')}?month={request.POST.get('month')}&year={request.POST.get('year')}")


@login_required
@admin_required
def calculate_generated_payslip(request):
    """API to calculate payslip breakdown without saving"""
    if request.method == "POST":
        try:
            data = json.loads(request.body)
            employee_id = data.get("employee_id")
            annual_ctc = data.get("annual_ctc")
            worked_days = data.get("worked_days")
            month = int(data.get("month"))
            year = int(data.get("year"))

            # Prioritize the pf_enabled flag from request if provided
            pf_enabled = data.get("pf_enabled")
            if pf_enabled is None:
                if employee_id:
                    employee = Employee.objects.get(id=employee_id, company=request.user.company)
                    pf_enabled = employee.pf_enabled
                else:
                    pf_enabled = True

            # Days in month
            total_days = calendar.monthrange(year, month)[1]

            # Get employee's location if available
            location = None
            if employee_id:
                try:
                    employee = Employee.objects.get(id=employee_id, company=request.user.company)
                    location = employee.location
                except Employee.DoesNotExist:
                    pass

            breakdown = calculate_payslip_breakdown(
                annual_ctc,
                worked_days,
                total_days,
                pf_enabled,
                location=location,
                company=employee.company,
                month=month,
                year=year,
            )
            return JsonResponse({"status": "success", "breakdown": breakdown})
        except Exception as e:
            return JsonResponse({"status": "error", "message": str(e)}, status=400)
    return JsonResponse({"status": "error", "message": "Invalid method"}, status=405)


@login_required
@admin_required
def process_payslip_generation(request):
    """View to calculate, save and generate PDF payslip"""
    if request.method == "POST":
        employee_id = request.POST.get("employee_id")
        annual_ctc = request.POST.get("annual_ctc")
        worked_days = float(request.POST.get("worked_days") or 0)
        month = int(request.POST.get("month"))
        year = int(request.POST.get("year"))

        try:
            employee = Employee.objects.get(id=employee_id, company=request.user.company)

            # Update employee's annual CTC if changed in the calculator
            if annual_ctc:
                new_ctc = float(str(annual_ctc).replace(",", ""))
                if float(employee.annual_ctc or 0) != new_ctc:
                    employee.annual_ctc = new_ctc
                    employee.save()

            total_days = calendar.monthrange(year, month)[1]
            month_date = date(year, month, 1)

            # Pass employee's PF status and location
            breakdown = calculate_payslip_breakdown(
                annual_ctc,
                worked_days,
                total_days,
                employee.pf_enabled,
                location=employee.location,
                company=employee.company,
                month=month,
                year=year,
            )

            payslip, created = Payslip.objects.get_or_create(employee=employee, month=month_date)

            # Update fields
            payslip.basic = breakdown["basic"]
            payslip.hra = breakdown["hra"]
            payslip.lta = breakdown["lta"]
            payslip.other_allowance = breakdown["other_allowance"]
            # Map allowances
            payslip.conveyance_allowance = breakdown.get(
                "conveyance_allowance", breakdown.get("conveyance", breakdown.get("lta", 0.0))
            )
            payslip.special_allowance = breakdown.get("special_allowance", breakdown.get("other_allowance", 0.0))
            payslip.monthly_gross = breakdown["full_monthly_gross"]
            payslip.gross_salary = breakdown["gross_monthly"]
            payslip.employee_pf = breakdown["employee_pf"]
            payslip.employer_pf = breakdown["employer_pf"]
            payslip.professional_tax = breakdown["professional_tax"]
            payslip.net_salary = breakdown["net_salary"]
            payslip.worked_days = worked_days
            # Store display_days (current month days) for PDF "payable units"
            payslip.total_days = breakdown.get("display_days", total_days)
            payslip.save()

            # Generate PDF
            # Determine currency name for words
            currency = "INR"  # Default currency
            currency_name = "Rupees"
            if employee.location:
                currency = employee.location.currency or "INR"
                # For India, use "Rupees" instead of "INR" for words to avoid redundancy
                if employee.location.country_code == "IN" or currency == "INR":
                    currency_name = "Rupees"
                elif employee.location.country_code == "BD" or currency == "BDT":
                    currency_name = "Taka"
                elif employee.location.country_code == "US" or currency == "USD":
                    currency_name = "Dollars"
                else:
                    currency_name = currency

            # Prepare branding info
            cname_upper = employee.company.name.upper()
            branding = {
                "name": "PETABYTZ TECHNOLOGY SERVICES PVT LTD",
                "address": "PLOT NO 201 & 202, 1ST FLOOR, DMR CORPORATE, KAVURI HILLS RD, HYDERABAD, TELANGANA 500081.",
            }
            if "SOFTSTANDARD" in cname_upper or "RMINDS" in cname_upper:
                branding["name"] = "SOFTSTANDARD SOLUTIONS"

            # Use location address if available
            if employee.location and employee.location.address_line1:
                loc = employee.location
                addr = f"{loc.address_line1}"
                if loc.address_line2:
                    addr += f", {loc.address_line2}"
                addr += f", {loc.city}"
                if loc.state:
                    addr += f", {loc.state}"
                if loc.postal_code:
                    addr += f" {loc.postal_code}"
                branding["address"] = addr

            arrears_val = float(payslip.arrears or 0.0)
            arrears_rounded = round(arrears_val) if arrears_val > 0 else 0
            arrears_negative_rounded = round(abs(arrears_val)) if arrears_val < 0 else 0
            pt_rounded = round(payslip.professional_tax or 0)
            tds_rounded = round(getattr(payslip, "tds_deduction", 0) or 0)
            total_taxes_deductions_rounded = pt_rounded + tds_rounded + arrears_negative_rounded

            # Ensure all values in context are rounded as per user request
            context = {
                "payslip": payslip,
                "company": employee.company,
                "branding": branding,
                "net_salary_words": num2words_flexible(round(payslip.net_salary or 0), currency_name),
                "currency": currency,
                # Explicitly pass rounded values for display
                "basic_rounded": round(payslip.basic or 0),
                "hra_rounded": round(payslip.hra or 0),
                "conveyance_rounded": round(payslip.conveyance_allowance or 0),
                "special_rounded": round(payslip.special_allowance or 0),
                "employer_pf_rounded": round(payslip.employer_pf or 0),
                "employee_pf_rounded": round(payslip.employee_pf or 0),
                "professional_tax_rounded": pt_rounded,
                "tds_deduction_rounded": tds_rounded,
                "arrears_rounded": arrears_rounded,
                "arrears_negative_rounded": arrears_negative_rounded,
                "total_earnings_ctc": round(payslip.gross_salary or 0),
                "total_contributions": round((payslip.employee_pf or 0) + (payslip.employer_pf or 0)),
                "total_taxes_deductions_rounded": total_taxes_deductions_rounded,
                "net_salary_rounded": round(payslip.net_salary or 0),
                # PDF shows current-month days (display_days), not cycle days
                "payable_units": f"{breakdown.get('display_days', total_days)} Days",
            }

            # Generate PDF using template-based approach (no WeasyPrint)
            filename = f"payslip_{employee.badge_id}_{month_date.strftime('%b_%Y')}.pdf"
            save_pdf_to_model(payslip, "employees/payslip_pdf.html", context, filename)
            messages.success(request, f"Payslip for {employee.user.get_full_name()} generated successfully.")
        except Exception as e:
            messages.error(request, f"Error generating payslip: {str(e)}")

    return redirect(f"{reverse('payroll_dashboard')}?month={request.POST.get('month')}&year={request.POST.get('year')}")


@login_required
@admin_required
def download_payslip_template(request):
    """Download Excel template for bulk payslip upload"""
    # Get current month and year or from request parameters
    current_date = datetime.now()
    month = request.GET.get("month", current_date.month)
    year = request.GET.get("year", current_date.year)

    try:
        # Format month-year header (e.g., "Jul-2025")
        month_year_header = datetime(int(year), int(month), 1).strftime("%b-%Y")
    except (ValueError, TypeError):
        month_year_header = current_date.strftime("%b-%Y")

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Payslip Template"

    # Fonts
    bold_font = Font(bold=True)
    red_font = Font(color="FF0000", bold=True)

    # Fills
    blue_fill = PatternFill(start_color="B6DDE8", end_color="B6DDE8", fill_type="solid")
    grey_fill = PatternFill(start_color="D9D9D9", end_color="D9D9D9", fill_type="solid")

    # Define all column headers as per user requirement
    headers = [
        "Employee Number",
        "Employee Name",
        "Job Title",
        "Department",
        "Location",
        "Monthly Earned Gross",
        "Net Pay",
        "No Of Payable Units (Days / Hours / Units)",
        "Medical Allowance",
        "PF Employee",
        "Professional Allowance",
        "Travel Reimbursement (LTA)",
        "Food Coupons",
        "Voluntary Provident Fund",
        "Professional Tax",
        "Arrears",
        "City Compensatory Allowance",
        "Daily Allowance",
        "Employee Gratuity",
        "Employee Gratuity contribution",
        "Dearness Allowance",
        "Leave Encashment",
        "Final Settlement",
        "NPS Employer",
        "Over Time (OT)",
        "Notice Period Buyout",
        "LWF",
        "Shift Allowance (SA)",
        "Loan EMI",
        "Loan Disbursement",
        "Cash Advance",
        "Cash Advance Settlement",
        "PF Employee (ABRY)",
        "PF Employer (ABRY)",
        "Commission",
        "LWF Employer",
        "Incentives",
        "Reimbursement",
        "Joining Bonus",
        "Asset Damage Recovery (ADR)",
        "IncomeTax",
        "Cess",
        "Surcharge",
        "Cash",
        "General expenses",
    ]

    # Apply blue fill to row 1
    ws.row_dimensions[1].height = 25
    for col_num in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=col_num)
        cell.fill = blue_fill
        if col_num == 1:
            cell.value = month_year_header
            cell.font = bold_font
            cell.alignment = Alignment(horizontal="left", vertical="center")

    # Add headers in row 2 with grey background
    ws.row_dimensions[2].height = 20
    for col_num, header in enumerate(headers, 1):
        cell = ws.cell(row=2, column=col_num, value=header)
        cell.fill = grey_fill
        # Apply red font to "Employee Number" (column 1) and "Monthly Earned Gross" (column 6)
        if col_num == 1 or col_num == 6:
            cell.font = red_font
        else:
            cell.font = bold_font
        cell.alignment = Alignment(horizontal="center", vertical="center")

    # Add auto-filter for headers
    from openpyxl.utils import get_column_letter

    ws.auto_filter.ref = f"A2:{get_column_letter(len(headers))}2"

    # Add all active employees with their complete details
    employees = (
        Employee.objects.filter(company=request.user.company, is_active=True)
        .select_related("user", "location")
        .order_by("badge_id")
    )
    for row_num, emp in enumerate(employees, 3):
        # Employee Number - with red font (Col 1)
        cell = ws.cell(row=row_num, column=1, value=emp.badge_id)
        cell.font = red_font

        # Employee Name (Col 2)
        ws.cell(row=row_num, column=2, value=emp.user.get_full_name())

        # Job Title (Designation) (Col 3)
        ws.cell(row=row_num, column=3, value=emp.designation or "")

        # Department (Col 4)
        ws.cell(row=row_num, column=4, value=emp.department or "")

        # Location (Col 5)
        ws.cell(row=row_num, column=5, value=emp.location.name if emp.location else "")

        # Monthly Earned Gross - with red font (Col 6)
        monthly_gross = float(emp.annual_ctc or 0) / 12
        cell = ws.cell(row=row_num, column=6, value=monthly_gross)
        cell.font = red_font

        # No Of Payable Units (default to 30 days) (Col 8)
        ws.cell(row=row_num, column=8, value=30)

    # Adjust column widths for better readability
    col_widths = {"A": 18, "B": 25, "C": 20, "D": 20, "E": 20, "F": 22, "G": 15, "H": 35}
    for col, width in col_widths.items():
        ws.column_dimensions[col].width = width

    response = HttpResponse(content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    response["Content-Disposition"] = f'attachment; filename="Bulk_Payslip_Template_{month_year_header}.xlsx"'
    wb.save(response)
    return response


@login_required
@admin_required
def bulk_upload_payslips(request):
    """Refined bulk upload from Excel based on the new template"""
    if request.method == "POST" and request.FILES.get("excel_file"):
        from datetime import date

        excel_file = request.FILES["excel_file"]
        month = int(request.POST.get("month"))
        year = int(request.POST.get("year"))
        month_date = date(year, month, 1)

        try:
            wb = openpyxl.load_workbook(excel_file)
            ws = wb.active

            # Map headers to column indices from Row 2 (since Row 1 is the month-year header)
            header_map = {}
            header_row = list(ws.iter_rows(min_row=2, max_row=2, values_only=True))[0]
            for idx, value in enumerate(header_row):
                if value:
                    header_map[value.strip().lower()] = idx

            # Required columns (now matching new template names)
            badge_key = "employee number"
            gross_key = "monthly earned gross"
            days_key = "no of payable units (days / hours / units)"

            needed = [badge_key, gross_key, days_key]
            for col in needed:
                if col not in header_map:
                    messages.error(request, f"Required column missing in template: {col}")
                    return redirect(f"{reverse('payroll_dashboard')}?month={month}&year={year}")

            def _parse_optional_float(row_data, col_name):
                idx = header_map.get(col_name)
                if idx is None or idx >= len(row_data):
                    return None
                val = row_data[idx]
                if val is None or str(val).strip() == "":
                    return None
                return float(str(val).replace(",", "").strip())

            success_count = 0
            error_count = 0

            # Iterate through data starting from Row 3
            for row in ws.iter_rows(min_row=3, values_only=True):
                badge_id = str(row[header_map[badge_key]]) if row[header_map[badge_key]] is not None else None
                monthly_gross = row[header_map[gross_key]]
                payable_days = row[header_map[days_key]]

                if not badge_id or monthly_gross is None or payable_days is None:
                    continue

                try:
                    employee = Employee.objects.get(badge_id=badge_id, company=request.user.company)
                    monthly_gross_val = float(str(monthly_gross).replace(",", "").strip())
                    annual_ctc = monthly_gross_val * 12
                    worked_days = float(payable_days)
                    total_days = calendar.monthrange(year, month)[1]

                    excel_net_pay = _parse_optional_float(row, "net pay")
                    excel_pf = _parse_optional_float(row, "pf employee")
                    excel_pt = _parse_optional_float(row, "professional tax")
                    incentives_val = _parse_optional_float(row, "incentives") or 0.0
                    reimbursement_val = _parse_optional_float(row, "reimbursement") or 0.0
                    arrears_val = _parse_optional_float(row, "arrears") or 0.0
                    excel_tds = _parse_optional_float(row, "incometax")

                    if "pf employee" in header_map:
                        pf_enabled_for_row = bool(excel_pf and excel_pf > 0)
                    else:
                        pf_enabled_for_row = employee.pf_enabled

                    # Calculate earnings breakdown directly from Monthly Earned Gross without re-prorating
                    breakdown = calculate_payslip_breakdown(
                        annual_ctc,
                        total_days,
                        total_days,
                        pf_enabled_for_row,
                        location=employee.location,
                        company=employee.company,
                        incentives=incentives_val,
                        reimbursement=reimbursement_val,
                        arrears=arrears_val,
                        tds_deduction=excel_tds or 0.0,
                    )

                    payslip, created = Payslip.objects.get_or_create(employee=employee, month=month_date)

                    # Update earnings breakdown
                    payslip.basic = breakdown["basic"]
                    payslip.hra = breakdown["hra"]
                    payslip.lta = breakdown["lta"]
                    payslip.other_allowance = breakdown["other_allowance"]
                    payslip.conveyance_allowance = breakdown.get(
                        "conveyance_allowance", breakdown.get("conveyance", breakdown.get("lta", 0.0))
                    )
                    payslip.special_allowance = breakdown.get(
                        "special_allowance", breakdown.get("other_allowance", 0.0)
                    )
                    payslip.incentives = incentives_val
                    payslip.reimbursement = reimbursement_val
                    payslip.arrears = arrears_val
                    payslip.monthly_gross = breakdown["full_monthly_gross"]
                    payslip.gross_salary = breakdown["gross_monthly"]

                    # PF: 0 in Excel -> no PF; non-zero in Excel -> single Provident Fund amount
                    if "pf employee" in header_map:
                        if excel_pf is not None and excel_pf > 0:
                            payslip.employee_pf = excel_pf
                            payslip.employer_pf = 0.0
                        else:
                            payslip.employee_pf = 0.0
                            payslip.employer_pf = 0.0
                    else:
                        payslip.employee_pf = breakdown["employee_pf"]
                        payslip.employer_pf = breakdown["employer_pf"]

                    payslip.professional_tax = excel_pt if excel_pt is not None else breakdown["professional_tax"]
                    if excel_tds is not None:
                        payslip.tds_deduction = excel_tds

                    # Preserve exact Net Pay from Excel when provided
                    if excel_net_pay is not None:
                        payslip.net_salary = excel_net_pay
                    else:
                        negative_arrears = arrears_val if arrears_val < 0 else 0.0
                        payslip.net_salary = round(
                            float(payslip.gross_salary)
                            - float(payslip.employee_pf)
                            - float(payslip.employer_pf)
                            - float(payslip.professional_tax)
                            - float(payslip.tds_deduction or 0)
                            + negative_arrears
                        )

                    payslip.worked_days = worked_days
                    payslip.total_days = total_days
                    payslip.save()

                    # Generate PDF
                    currency = "INR"  # Default currency
                    currency_name = "Rupees"
                    if employee.location:
                        currency = employee.location.currency or "INR"
                        # For India, use "Rupees" instead of "INR" for words to avoid redundancy
                        if employee.location.country_code == "IN" or currency == "INR":
                            currency_name = "Rupees"
                        elif employee.location.country_code == "BD" or currency == "BDT":
                            currency_name = "Taka"
                        elif employee.location.country_code == "US" or currency == "USD":
                            currency_name = "Dollars"
                        else:
                            currency_name = currency

                    cname_upper = employee.company.name.upper()
                    branding = {
                        "name": "PETABYTZ TECHNOLOGY SERVICES PVT LTD",
                        "address": "PLOT NO 201 & 202, 1ST FLOOR, DMR CORPORATE, KAVURI HILLS RD, HYDERABAD, TELANGANA 500081.",
                    }
                    if "SOFTSTANDARD" in cname_upper or "RMINDS" in cname_upper:
                        branding["name"] = "SOFTSTANDARD SOLUTIONS"

                    if employee.location and employee.location.address_line1:
                        loc = employee.location
                        addr = f"{loc.address_line1}"
                        if loc.address_line2:
                            addr += f", {loc.address_line2}"
                        addr += f", {loc.city}"
                        if loc.state:
                            addr += f", {loc.state}"
                        if loc.postal_code:
                            addr += f" {loc.postal_code}"
                        branding["address"] = addr

                    arrears_val = float(payslip.arrears or 0.0)
                    arrears_rounded = round(arrears_val) if arrears_val > 0 else 0
                    arrears_negative_rounded = round(abs(arrears_val)) if arrears_val < 0 else 0
                    pt_rounded = round(payslip.professional_tax or 0)
                    tds_rounded = round(getattr(payslip, "tds_deduction", 0) or 0)
                    total_taxes_deductions_rounded = pt_rounded + tds_rounded + arrears_negative_rounded

                    # Ensure all values in context are rounded as per user request
                    context = {
                        "payslip": payslip,
                        "company": employee.company,
                        "branding": branding,
                        "net_salary_words": num2words_flexible(round(payslip.net_salary or 0), currency_name),
                        "currency": currency,
                        # Explicitly pass rounded values for display
                        "basic_rounded": round(payslip.basic or 0),
                        "hra_rounded": round(payslip.hra or 0),
                        "conveyance_rounded": round(payslip.conveyance_allowance or 0),
                        "special_rounded": round(payslip.special_allowance or 0),
                        "employer_pf_rounded": round(payslip.employer_pf or 0),
                        "employee_pf_rounded": round(payslip.employee_pf or 0),
                        "professional_tax_rounded": pt_rounded,
                        "tds_deduction_rounded": tds_rounded,
                        "arrears_rounded": arrears_rounded,
                        "arrears_negative_rounded": arrears_negative_rounded,
                        "total_earnings_ctc": round(payslip.gross_salary or 0),
                        "total_contributions": round((payslip.employee_pf or 0) + (payslip.employer_pf or 0)),
                        "total_taxes_deductions_rounded": total_taxes_deductions_rounded,
                        "net_salary_rounded": round(payslip.net_salary or 0),
                    }

                    # Generate PDF using template-based approach (no WeasyPrint)
                    filename = f"payslip_{employee.badge_id}_{month_date.strftime('%b_%Y')}.pdf"
                    save_pdf_to_model(payslip, "employees/payslip_pdf.html", context, filename)

                    success_count += 1
                except Employee.DoesNotExist:
                    error_count += 1
                except Exception:
                    error_count += 1

            messages.success(request, f"Successfully processed {success_count} payslips. {error_count} errors.")
        except Exception as e:
            messages.error(request, f"Error processing file: {str(e)}")

    return redirect(
        f"{reverse('payroll_dashboard')}?month={request.POST.get('month', date.today().month)}&year={request.POST.get('year', date.today().year)}"
    )


# --- Configuration Section ---


@login_required
@admin_required
def holidays(request):
    """Holiday Configuration - Manage company holidays with location support"""

    if not hasattr(request.user, "company") or not request.user.company:
        messages.error(request, "Restricted access.")

        return redirect("dashboard")

    from datetime import datetime

    from companies.models import Location

    # Handle POST requests (Add/Edit/Delete/Import)

    if request.method == "POST":
        action = request.POST.get("action")

        if action == "add":
            try:
                Holiday.objects.create(
                    company=request.user.company,
                    name=request.POST.get("name"),
                    date=datetime.strptime(request.POST.get("date"), "%Y-%m-%d").date(),
                    location=Location.objects.get(id=request.POST.get("location")),
                    holiday_type=request.POST.get("holiday_type", "MANDATORY"),
                    description=request.POST.get("description", ""),
                    created_by=request.user.get_full_name(),
                )

                messages.success(request, f"Holiday '{request.POST.get('name')}' added successfully!")

            except Exception as e:
                messages.error(request, f"Error adding holiday: {e}")

        elif action == "edit":
            try:
                holiday_id = request.POST.get("holiday_id")

                holiday = Holiday.objects.get(id=holiday_id, company=request.user.company)

                holiday.name = request.POST.get("name")

                holiday.date = datetime.strptime(request.POST.get("date"), "%Y-%m-%d").date()

                holiday.location = Location.objects.get(id=request.POST.get("location"))

                holiday.holiday_type = request.POST.get("holiday_type")

                holiday.description = request.POST.get("description", "")

                holiday.save()

                messages.success(request, f"Holiday '{holiday.name}' updated successfully!")

            except Holiday.DoesNotExist:
                messages.error(request, "Holiday not found.")

            except Exception as e:
                messages.error(request, f"Error updating holiday: {e}")

        elif action == "delete":
            try:
                holiday_id = request.POST.get("holiday_id")

                holiday = Holiday.objects.get(id=holiday_id, company=request.user.company)

                holiday_name = holiday.name

                holiday.delete()

                messages.success(request, f"Holiday '{holiday_name}' deleted successfully!")

            except Holiday.DoesNotExist:
                messages.error(request, "Holiday not found.")

            except Exception as e:
                messages.error(request, f"Error deleting holiday: {e}")

        elif action == "import_excel":
            # Handle Excel import

            if "excel_file" in request.FILES:
                try:
                    from datetime import datetime

                    import openpyxl

                    file = request.FILES["excel_file"]

                    wb = openpyxl.load_workbook(file)

                    ws = wb.active

                    imported_count = 0

                    for row in ws.iter_rows(min_row=2, values_only=True):  # Skip header
                        if row[0]:  # Check if name exists
                            try:
                                # Expected columns: Name, Date, Location, Type, Description

                                holiday_date = (
                                    row[1]
                                    if isinstance(row[1], date)
                                    else datetime.strptime(str(row[1]), "%Y-%m-%d").date()
                                )

                                Holiday.objects.create(
                                    company=request.user.company,
                                    name=row[0],
                                    date=holiday_date,
                                    location=Location.objects.get(name__iexact=row[2])
                                    if row[2]
                                    else Location.objects.get(name="Global"),
                                    holiday_type=row[3] if row[3] else "MANDATORY",
                                    description=row[4] if len(row) > 4 and row[4] else "",
                                    created_by=request.user.get_full_name(),
                                )

                                imported_count += 1

                            except Exception:
                                continue

                    messages.success(request, f"Successfully imported {imported_count} holidays!")

                except Exception as e:
                    messages.error(request, f"Error importing Excel file: {e}")

            else:
                messages.error(request, "No file uploaded.")

        return redirect("holidays")

    # Filter parameters

    year_filter = request.GET.get("year", timezone.now().year)

    location_filter = request.GET.get("location", "")

    type_filter = request.GET.get("type", "")

    # Base query

    holidays_list = Holiday.objects.filter(company=request.user.company)

    # Apply filters

    if year_filter:
        holidays_list = holidays_list.filter(year=int(year_filter))

    if location_filter:
        holidays_list = holidays_list.filter(location_id=location_filter)

    if type_filter:
        holidays_list = holidays_list.filter(holiday_type=type_filter)

    # Get unique years for filter

    years = (
        Holiday.objects.filter(company=request.user.company).values_list("year", flat=True).distinct().order_by("-year")
    )

    # Statistics

    total_holidays = holidays_list.count()

    mandatory_count = holidays_list.filter(holiday_type="MANDATORY").count()

    optional_count = holidays_list.filter(holiday_type="OPTIONAL").count()

    locations = Location.objects.filter(company=request.user.company, is_active=True)
    location_groups = {}
    for loc in locations:
        location_holidays = holidays_list.filter(location=loc)
        if location_holidays.exists():
            location_groups[loc.name] = location_holidays

    return render(
        request,
        "core/holidays.html",
        {
            "title": "Holiday Configuration",
            "holidays": holidays_list,
            "location_groups": location_groups,
            "years": years,
            "year_filter": int(year_filter) if year_filter else timezone.now().year,
            "location_filter": location_filter,
            "type_filter": type_filter,
            "total_holidays": total_holidays,
            "mandatory_count": mandatory_count,
            "optional_count": optional_count,
            "locations": locations,
            "type_choices": Holiday.HOLIDAY_TYPE_CHOICES,
        },
    )


@login_required
@admin_required
def download_holiday_template(request):
    """Download Excel template for holiday import"""

    import openpyxl
    from openpyxl.styles import Alignment, Font, PatternFill

    wb = openpyxl.Workbook()

    ws = wb.active

    ws.title = "Holiday Template"

    # Headers

    headers = ["Name", "Date (YYYY-MM-DD)", "Location", "Type", "Description"]

    header_fill = PatternFill(start_color="4472C4", end_color="4472C4", fill_type="solid")

    header_font = Font(bold=True, color="FFFFFF")

    for col_num, header in enumerate(headers, 1):
        cell = ws.cell(row=1, column=col_num, value=header)

        cell.fill = header_fill

        cell.font = header_font

        cell.alignment = Alignment(horizontal="center")

    # Sample data
    ws.append(["Republic Day", "2025-01-26", "India", "MANDATORY", "National Holiday"])
    ws.append(["Independence Day", "2025-07-04", "US", "MANDATORY", "National Holiday"])
    ws.append(["Diwali", "2025-10-20", "India", "MANDATORY", "Festival of Lights"])

    # Adjust column widths

    ws.column_dimensions["A"].width = 25

    ws.column_dimensions["B"].width = 20

    ws.column_dimensions["C"].width = 15

    ws.column_dimensions["D"].width = 15

    ws.column_dimensions["E"].width = 40

    response = HttpResponse(content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

    response["Content-Disposition"] = 'attachment; filename="Holiday_Import_Template.xlsx"'

    wb.save(response)

    return response


@login_required
@admin_required
def export_holidays(request):
    """Export holidays to Excel"""

    if not hasattr(request.user, "company") or not request.user.company:
        return HttpResponse("Unauthorized", status=403)

    import openpyxl
    from openpyxl.styles import Alignment, Font, PatternFill

    year = request.GET.get("year", timezone.now().year)

    wb = openpyxl.Workbook()

    ws = wb.active

    ws.title = f"Holidays {year}"

    # Headers

    headers = ["Holiday Name", "Date", "Day", "Location", "Type", "Description"]

    header_fill = PatternFill(start_color="2c5282", end_color="2c5282", fill_type="solid")

    header_font = Font(bold=True, color="FFFFFF")

    for col_num, header in enumerate(headers, 1):
        cell = ws.cell(row=1, column=col_num, value=header)

        cell.fill = header_fill

        cell.font = header_font

        cell.alignment = Alignment(horizontal="center")

    # Data

    holidays = Holiday.objects.filter(company=request.user.company, year=year).order_by("date")

    for row_num, holiday in enumerate(holidays, 2):
        ws.cell(row=row_num, column=1, value=holiday.name)

        ws.cell(row=row_num, column=2, value=holiday.date.strftime("%d-%b-%Y"))

        ws.cell(row=row_num, column=3, value=holiday.date.strftime("%A"))

        ws.cell(row=row_num, column=4, value=holiday.location.name)

        ws.cell(row=row_num, column=5, value=holiday.get_holiday_type_display())

        ws.cell(row=row_num, column=6, value=holiday.description or "")

    # Adjust column widths

    ws.column_dimensions["A"].width = 30

    ws.column_dimensions["B"].width = 15

    ws.column_dimensions["C"].width = 12

    ws.column_dimensions["D"].width = 20

    ws.column_dimensions["E"].width = 20

    ws.column_dimensions["F"].width = 40

    filename = f"Holidays_{request.user.company.name}_{year}.xlsx"

    response = HttpResponse(content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

    response["Content-Disposition"] = f'attachment; filename="{filename}"'

    wb.save(response)

    return response


@login_required
@admin_required
def company_leaves(request):
    return render(request, "core/stub.html", {"title": "Company Leave Configuration"})


# -------------------------------------------------------------------------
# Forgot Password / OTP Flow
# -------------------------------------------------------------------------


def forgot_password_view(request):
    if request.method == "POST":
        form = ForgotPasswordForm(request.POST)
        if form.is_valid():
            email = form.cleaned_data["email"]
            user = User.objects.get(email=email)

            # Generate 6-digit OTP
            otp = str(random.randint(100000, 999999))

            # Save OTP
            # Save OTP
            PasswordResetOTP.objects.create(user=user, otp=otp)

            # ALWAYS PRINT OTP FOR DEBUGGING/DEV
            # print("==========================================")
            # print(f"Generated OTP for {email}: {otp}")
            # print("==========================================")

            # Send Email
            try:
                from django.core.mail import EmailMultiAlternatives
                from django.template.loader import render_to_string
                from django.utils.html import strip_tags

                subject = "Password Reset OTP - Petabytz HRMS"
                context = {"otp": otp}
                html_content = render_to_string("accounts/emails/password_reset_otp_email.html", context)
                text_content = strip_tags(html_content)

                # Use EMAIL_HOST_USER as from_email for Microsoft 365 compatibility
                from_email = settings.EMAIL_HOST_USER or settings.DEFAULT_FROM_EMAIL

                email_msg = EmailMultiAlternatives(subject, text_content, from_email, [email])
                email_msg.attach_alternative(html_content, "text/html")
                email_msg.send(fail_silently=False)

                messages.success(request, f"OTP sent to {email}. Please check your inbox.")
            except Exception as e:
                import traceback

                logger.error(f"Error sending email: {e}")
                logger.error(traceback.format_exc())
                messages.error(request, f"Failed to send OTP email. Error: {str(e)}")

            request.session["reset_email"] = email
            return redirect("verify_otp")
    else:
        form = ForgotPasswordForm()

    return render(request, "core/forgot_password.html", {"form": form})


def verify_otp_view(request):
    email = request.session.get("reset_email")
    if not email:
        messages.error(request, "Session expired. Please try again.")
        return redirect("forgot_password")

    if request.method == "POST":
        form = OTPVerificationForm(request.POST)
        if form.is_valid():
            otp_input = form.cleaned_data["otp"]
            user = User.objects.get(email=email)

            # Verify OTP (check latest for user)
            otp_record = PasswordResetOTP.objects.filter(user=user).last()

            if otp_record and otp_record.otp == otp_input:
                otp_record.is_verified = True
                otp_record.save()

                request.session["otp_verified"] = True
                messages.success(request, "OTP Verified Successfully.")
                return redirect("reset_password")
            else:
                messages.error(request, "Invalid OTP.")
    else:
        form = OTPVerificationForm()

    return render(request, "core/verify_otp.html", {"form": form, "email": email})


def reset_password_view(request):
    email = request.session.get("reset_email")
    is_verified = request.session.get("otp_verified")

    if not email or not is_verified:
        messages.error(request, "Unauthorized access. Please verify OTP first.")
        return redirect("forgot_password")

    if request.method == "POST":
        form = ResetPasswordForm(request.POST)
        if form.is_valid():
            new_password = form.cleaned_data["new_password"]
            user = User.objects.get(email=email)

            user.set_password(new_password)
            user.save()

            # Clear session
            del request.session["reset_email"]
            del request.session["otp_verified"]

            messages.success(request, "Password reset successfully. You can now login.")
            return redirect("login")  # Assuming 'login' is the name of your login url
    else:
        form = ResetPasswordForm()

    return render(request, "core/reset_password.html", {"form": form})


# ==================== Notification Views ====================


@login_required
def get_notifications(request):
    """
    API endpoint to get notifications for the current user
    """
    from django.http import JsonResponse

    from accounts.models import User

    from .models import Notification

    # Only allow managers, admins, and HR department users to see notifications
    emp = getattr(request.user, "employee_profile", None)
    is_hr = emp and str(getattr(emp, "department", "")).upper() == "HR"

    if request.user.role not in [User.Role.COMPANY_ADMIN, User.Role.MANAGER] and not is_hr:
        return JsonResponse({"notifications": [], "count": 0})

    notifications = Notification.objects.filter(recipient=request.user).order_by("-created_at")[:20]

    notifications_data = []
    for notif in notifications:
        notifications_data.append(
            {
                "id": notif.id,
                "type": notif.notification_type,
                "message": notif.message,
                "is_read": notif.is_read,
                "created_at": notif.created_at.isoformat(),
                "url": get_notification_url(notif),
            }
        )

    unread_count = Notification.objects.filter(recipient=request.user, is_read=False).count()

    return JsonResponse({"notifications": notifications_data, "count": unread_count})


@login_required
def mark_notification_read(request, notification_id):
    """
    Mark a notification as read
    """
    from django.http import JsonResponse
    from django.utils import timezone

    from .models import Notification

    try:
        notification = Notification.objects.get(id=notification_id, recipient=request.user)
        notification.is_read = True
        notification.read_at = timezone.now()
        notification.save()

        unread_count = Notification.objects.filter(recipient=request.user, is_read=False).count()

        return JsonResponse({"success": True, "unread_count": unread_count})
    except Notification.DoesNotExist:
        return JsonResponse({"success": False, "error": "Notification not found"}, status=404)


@login_required
def mark_all_notifications_read(request):
    """
    Mark all notifications as read for the current user
    """
    from django.http import JsonResponse
    from django.utils import timezone

    from .models import Notification

    if request.method == "POST":
        Notification.objects.filter(recipient=request.user, is_read=False).update(is_read=True, read_at=timezone.now())

        return JsonResponse({"success": True, "unread_count": 0})

    return JsonResponse({"success": False, "error": "Invalid request method"}, status=400)


@login_required
@admin_required
def send_missed_clockin_reminders(request):
    """Send automated reminder emails to all employees who missed clock-in today."""
    import json

    from .tasks import safe_delay, send_missed_clockin_reminders_task

    if request.method != "POST":
        return JsonResponse({"status": "error", "message": "Only POST method allowed"}, status=405)

    company = _resolve_admin_company(request)
    if not company:
        return JsonResponse({"status": "error", "message": "No company associated with user"}, status=400)

    location_id = None
    employee_id = None
    if request.body:
        try:
            payload = json.loads(request.body.decode("utf-8"))
            location_id = payload.get("location_id") or None
            employee_id = payload.get("employee_id") or None
        except (ValueError, UnicodeDecodeError):
            location_id = None
            employee_id = None
    if not location_id:
        location_id = request.POST.get("location_id") or None
    if not employee_id:
        employee_id = request.POST.get("employee_id") or None

    today = timezone.localtime().date()

    if employee_id is not None:
        # Fast path: only inspect the single requested employee
        emp_qs = Employee.objects.filter(
            id=employee_id, company=company, is_active=True, employment_status="ACTIVE"
        ).select_related("user", "location", "assigned_shift")
        if location_id:
            emp_qs = emp_qs.filter(location_id=location_id)
        att_qs = Attendance.objects.filter(employee_id=employee_id, date=today)
        missed_employees = _get_missed_clockin_employees(
            company, today, employees=list(emp_qs), today_attendance=att_qs, location_id=location_id
        )
        if not missed_employees:
            return JsonResponse(
                {
                    "status": "error",
                    "sent": 0,
                    "skipped": 0,
                    "failed": 0,
                    "total": 0,
                    "message": "Employee not found in today's missed clock-in list.",
                },
                status=404,
            )
    else:
        missed_employees = _get_missed_clockin_employees(company, today, location_id=location_id)

    if not missed_employees:
        return JsonResponse(
            {
                "status": "success",
                "sent": 0,
                "skipped": 0,
                "failed": 0,
                "total": 0,
                "message": "No employees with missed clock-in found for today.",
            }
        )

    target_ids = [emp.id for emp in missed_employees if emp.user and emp.user.email]
    skipped = len(missed_employees) - len(target_ids)

    if target_ids:
        safe_delay(send_missed_clockin_reminders_task, target_ids, today.isoformat())

    queued = len(target_ids)
    parts = [f"Sending {queued} reminder email{'s' if queued != 1 else ''} in the background"]
    if skipped:
        parts.append(f"{skipped} skipped (no email)")

    return JsonResponse(
        {
            "status": "success" if queued > 0 or skipped > 0 else "error",
            "queued": queued,
            "sent": queued,
            "skipped": skipped,
            "failed": 0,
            "total": len(missed_employees),
            "message": ", ".join(parts) + ".",
        },
        status=200,
    )


def get_notification_url(notification):
    """
    Helper function to get the URL for a notification based on its type
    """
    from django.urls import reverse

    if notification.notification_type == "LEAVE_REQUEST":
        return reverse("leave_requests")
    elif notification.notification_type == "REGULARIZATION_REQUEST":
        return reverse("regularization_list")

    return "#"


@csrf_exempt
def biometric_sync_api(request):
    """
    Real-time API endpoint for Biometric Door/Attendance Devices
    Supported devices: ZKTeco, Hikvision, etc. (Generic format)
    """
    import json
    from datetime import datetime

    from django.http import JsonResponse
    from django.utils import timezone

    from companies.models import BiometricDevice
    from employees.models import Attendance, Employee

    if request.method != "POST":
        return JsonResponse({"status": "error", "message": "Only POST allowed"}, status=405)

    try:
        # Most devices send JSON or Form Data
        data = json.loads(request.body) if request.content_type == "application/json" else request.POST

        # Required fields: serial_number (of device), biometric_id (of employee), timestamp
        device_sn = data.get("serial_number")
        bio_id = data.get("biometric_id")
        event_time_str = data.get("timestamp")  # Format: YYYY-MM-DD HH:MM:SS
        event_type = data.get("event_type", "CHECK")  # CHECK, DOOR_OPEN

        if not device_sn or not bio_id:
            return JsonResponse({"status": "error", "message": "Missing device or employee ID"}, status=400)

        # 1. Verify Device
        device = BiometricDevice.objects.filter(serial_number=device_sn, is_active=True).first()
        if not device:
            return JsonResponse({"status": "error", "message": "Unregistered or inactive device"}, status=403)

        # 2. Identify Employee
        employee = Employee.objects.filter(biometric_id=bio_id, company=device.company).first()
        if not employee:
            return JsonResponse({"status": "error", "message": "Employee not found for this biometric ID"}, status=404)

        # 3. Parse Timestamp
        try:
            event_time = timezone.make_aware(datetime.strptime(event_time_str, "%Y-%m-%d %H:%M:%S"))
        except (ValueError, TypeError):
            event_time = timezone.now()

        # 4. Record Attendance or Access
        date = event_time.date()
        attendance, created = Attendance.objects.get_or_create(
            employee=employee, date=date, defaults={"status": "PRESENT" if event_type == "CHECK" else "DOOR_OPEN"}
        )

        attendance.current_session_type = "BIOMETRIC"

        if event_type == "CHECK":
            # Logic for first-in/last-out
            if not attendance.clock_in or event_time < attendance.clock_in:
                attendance.clock_in = event_time
                attendance.calculate_late_arrival()

            if not attendance.clock_out or event_time > attendance.clock_out:
                attendance.clock_out = event_time
                attendance.calculate_early_departure()

            attendance.status = "PRESENT"
        else:
            # Simple door access logs
            if attendance.status == "ABSENT":
                attendance.status = "DOOR_OPEN"

        attendance.save()

        # Update device last sync
        device.last_sync = timezone.now()
        device.save()

        return JsonResponse(
            {
                "status": "success",
                "message": f"Recorded {event_type} for {employee.user.get_full_name()} at {event_time}",
                "employee": employee.user.get_full_name(),
            }
        )

    except Exception as e:
        logger.error(f"Biometric Sync Error: {str(e)}")
        return JsonResponse({"status": "error", "message": str(e)}, status=500)


# ─────────────────────────────────────────────────────────────────────────────
# View All: Birthdays, Anniversaries, Announcements
# ─────────────────────────────────────────────────────────────────────────────


@login_required
def all_birthdays(request):
    """View All Birthdays – shows upcoming birthdays for the next 365 days (real data)."""

    today = timezone.localtime().date()
    future_date = today + timedelta(days=365)

    # Resolve company
    if hasattr(request.user, "employee_profile"):
        company = request.user.employee_profile.company
    elif hasattr(request.user, "company"):
        company = request.user.company
    else:
        company = None

    if not company:
        return render(request, "core/all_birthdays.html", {"birthdays": [], "today": today})

    employees_qs = (
        Employee.objects.filter(company=company, is_active=True, employment_status="ACTIVE")
        .filter(Q(exit_date__isnull=True) | Q(exit_date__gt=today))
        .select_related("user")
    )

    upcoming_birthdays = []
    for emp in employees_qs:
        if not emp.dob:
            continue
        try:
            this_year_bday = emp.dob.replace(year=today.year)
        except ValueError:
            this_year_bday = emp.dob.replace(year=today.year, month=2, day=28)

        if this_year_bday < today:
            try:
                next_birthday = emp.dob.replace(year=today.year + 1)
            except ValueError:
                next_birthday = emp.dob.replace(year=today.year + 1, month=2, day=28)
        else:
            next_birthday = this_year_bday

        if today <= next_birthday <= future_date:
            days_left = (next_birthday - today).days
            upcoming_birthdays.append(
                {
                    "employee": emp,
                    "date": next_birthday,
                    "is_today": days_left == 0,
                    "days_left": days_left,
                }
            )

    upcoming_birthdays.sort(key=lambda x: x["days_left"])

    wished_b, wished_a = get_wished_users_today(request.user, today)
    for item in upcoming_birthdays:
        emp = item["employee"]
        item["has_wished"] = emp.user.id in wished_b if item["is_today"] else False
        emp.has_wished = item["has_wished"]

    context = {
        "title": "All Birthdays",
        "birthdays": upcoming_birthdays,
        "today": today,
    }
    return render(request, "core/all_birthdays.html", context)


@login_required
def all_anniversaries(request):
    """View All Work Anniversaries – shows upcoming anniversaries for the next 365 days (real data)."""
    today = timezone.localtime().date()
    future_date = today + timedelta(days=365)

    if hasattr(request.user, "employee_profile"):
        company = request.user.employee_profile.company
    elif hasattr(request.user, "company"):
        company = request.user.company
    else:
        company = None

    if not company:
        return render(request, "core/all_anniversaries.html", {"anniversaries": [], "today": today})

    employees_qs = (
        Employee.objects.filter(company=company, is_active=True, employment_status="ACTIVE")
        .filter(Q(exit_date__isnull=True) | Q(exit_date__gt=today))
        .select_related("user")
    )

    upcoming_anniversaries = []
    for emp in employees_qs:
        if not emp.date_of_joining:
            continue
        years_completed = today.year - emp.date_of_joining.year
        try:
            this_year_anniv = emp.date_of_joining.replace(year=today.year)
        except ValueError:
            this_year_anniv = emp.date_of_joining.replace(year=today.year, month=2, day=28)

        if this_year_anniv < today:
            try:
                next_anniv = emp.date_of_joining.replace(year=today.year + 1)
                years_completed += 1
            except ValueError:
                next_anniv = emp.date_of_joining.replace(year=today.year + 1, month=2, day=28)
                years_completed += 1
        else:
            next_anniv = this_year_anniv

        if today <= next_anniv <= future_date and years_completed > 0:
            days_left = (next_anniv - today).days
            upcoming_anniversaries.append(
                {
                    "employee": emp,
                    "date": next_anniv,
                    "years": years_completed,
                    "is_today": days_left == 0,
                    "days_left": days_left,
                }
            )

    upcoming_anniversaries.sort(key=lambda x: x["days_left"])

    wished_b, wished_a = get_wished_users_today(request.user, today)
    for item in upcoming_anniversaries:
        emp = item["employee"]
        item["has_wished"] = emp.user.id in wished_a if item["is_today"] else False
        emp.has_wished = item["has_wished"]

    context = {
        "title": "All Work Anniversaries",
        "anniversaries": upcoming_anniversaries,
        "today": today,
    }
    return render(request, "core/all_anniversaries.html", context)


@login_required
def all_announcements(request):
    """View All Announcements – shows all active announcements for the company (real data)."""
    from companies.models import Announcement

    today = timezone.localtime().date()

    if hasattr(request.user, "employee_profile"):
        company = request.user.employee_profile.company
    elif hasattr(request.user, "company"):
        company = request.user.company
    else:
        company = None

    if not company:
        return render(request, "core/all_announcements.html", {"announcements": [], "today": today})

    announcements = (
        Announcement.objects.filter(company=company, is_active=True)
        .exclude(title__startswith="Resignation Alert:")
        .order_by("-created_at")
    )

    context = {
        "title": "All Announcements",
        "announcements": announcements,
        "today": today,
    }
    return render(request, "core/all_announcements.html", context)


@login_required
def debug_error_log(request):
    """Temporary debug view - superadmin only - shows last 100 lines of errors.log"""
    if not request.user.is_superuser:
        from django.http import HttpResponseForbidden

        return HttpResponseForbidden("Superadmin only")

    import os

    log_path = os.path.join(settings.BASE_DIR, "_logs", "errors.log")
    try:
        with open(log_path, encoding="utf-8", errors="replace") as f:
            lines = f.readlines()
        last_lines = lines[-100:]
        content = "".join(last_lines)
    except FileNotFoundError:
        content = f"Log file not found at: {log_path}"
    except Exception as e:
        content = f"Error reading log: {e}"

    return HttpResponse(f"<pre style='font-size:12px;padding:20px'>{content}</pre>")
