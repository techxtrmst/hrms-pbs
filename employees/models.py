from datetime import timedelta

from django.conf import settings
from django.db import models
from django.db.models.signals import post_save
from django.dispatch import receiver
from django.utils import timezone
from loguru import logger

from companies.models import Company


class Employee(models.Model):
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="employee_profile",
    )
    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="employees")
    manager = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="subordinates_user",
    )
    profile_picture = models.ImageField(upload_to="employee_avatars/", null=True, blank=True)

    # Personal Details
    mobile_number = models.CharField(max_length=15, blank=True, null=True)
    personal_email = models.EmailField(
        blank=True,
        null=True,
        verbose_name="Personal Email",
        help_text="Personal Email Address for information only",
    )
    GENDER_CHOICES = [("M", "Male"), ("F", "Female"), ("O", "Other")]
    gender = models.CharField(max_length=1, choices=GENDER_CHOICES, blank=True, null=True)
    MARITAL_STATUS_CHOICES = [
        ("S", "Single"),
        ("M", "Married"),
        ("D", "Divorced"),
        ("W", "Widowed"),
    ]
    marital_status = models.CharField(max_length=1, choices=MARITAL_STATUS_CHOICES, blank=True, null=True)
    dob = models.DateField(verbose_name="Date of Birth", null=True, blank=True)
    permanent_address = models.TextField(blank=True, null=True)
    current_address = models.TextField(blank=True, null=True, verbose_name="Current Address")
    profile_edited = models.BooleanField(default=False, help_text="Has the employee edited their profile?")
    emergency_contact = models.CharField(
        max_length=100,
        blank=True,
        null=True,
        help_text="Legacy field - use EmergencyContact model instead",
    )
    badge_id = models.CharField(max_length=20, unique=True, null=True, verbose_name="Employee ID")

    # Job Profile
    designation = models.CharField(max_length=100)
    pseudo_name = models.CharField(max_length=100, blank=True, null=True, verbose_name="Pseudo Name")
    department = models.CharField(max_length=100)
    WORK_TYPE_CHOICES = [
        ("FT", "Full Time"),
        ("PT", "Part Time"),
        ("CT", "Contract"),
        ("RM", "Remote"),
    ]
    work_type = models.CharField(max_length=2, choices=WORK_TYPE_CHOICES, default="FT")
    assigned_shift = models.ForeignKey(
        "companies.ShiftSchedule",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="assigned_employees",
    )
    shift_schedule = models.CharField(
        max_length=100,
        null=True,
        blank=True,
        help_text="Legacy: Assigned shift schedule (e.g., 09:00 AM - 06:00 PM)",
    )
    date_of_joining = models.DateField(null=True, blank=True)

    # Rejoining Fields
    is_rejoining = models.BooleanField(
        default=False,
        help_text="True if this employee is a rejoining ex-employee. Bypasses probation period check.",
    )
    original_joining_date = models.DateField(
        null=True,
        blank=True,
        verbose_name="Original Joining Date",
        help_text="The very first date this employee joined the organization (before any exit). Used to calculate total service tenure for rejoining employees.",
    )

    # Location (for holiday filtering)
    location = models.ForeignKey(
        "companies.Location",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="employees",
        help_text="Employee work location for holiday filtering",
    )

    # Financial Details
    bank_name = models.CharField(max_length=100, blank=True, null=True)
    account_number = models.CharField(max_length=50, blank=True, null=True)
    ifsc_code = models.CharField(max_length=20, blank=True, null=True, verbose_name="IFSC Code")
    uan = models.CharField(max_length=20, blank=True, null=True, verbose_name="UAN")
    pan_number = models.CharField(max_length=20, blank=True, null=True, verbose_name="PAN Number")
    pf_enabled = models.BooleanField(default=False, verbose_name="Provident Fund")
    annual_ctc = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        null=True,
        blank=True,
        verbose_name="Annual CTC",
    )

    # Exit Management Fields
    EMPLOYMENT_STATUS_CHOICES = [
        ("ACTIVE", "Active"),
        ("RESIGNED", "Resigned"),
        ("ABSCONDED", "Absconded"),
        ("TERMINATED", "Terminated"),
    ]
    employment_status = models.CharField(
        max_length=20,
        choices=EMPLOYMENT_STATUS_CHOICES,
        default="ACTIVE",
        help_text="Current employment status",
    )
    exit_date = models.DateField(
        null=True,
        blank=True,
        verbose_name="Last Working Date",
        help_text="Date when employee exited the organization",
    )
    exit_note = models.TextField(
        null=True,
        blank=True,
        verbose_name="Exit Reason/Note",
        help_text="Detailed reason for employee exit",
    )
    is_active = models.BooleanField(
        default=True,
        help_text="Whether employee is currently active in the organization",
    )
    is_support_agent = models.BooleanField(
        default=False, verbose_name="Support Agent", help_text="Designate this employee as a system support agent."
    )
    biometric_id = models.CharField(
        max_length=50, null=True, blank=True, unique=True, help_text="ID as registered in the biometric machine"
    )

    # Week-off Configuration (Individual employee week-offs)
    week_off_monday = models.BooleanField(default=False, help_text="Monday is week-off")
    week_off_tuesday = models.BooleanField(default=False, help_text="Tuesday is week-off")
    week_off_wednesday = models.BooleanField(default=False, help_text="Wednesday is week-off")
    week_off_thursday = models.BooleanField(default=False, help_text="Thursday is week-off")
    week_off_friday = models.BooleanField(default=False, help_text="Friday is week-off")
    week_off_saturday = models.BooleanField(default=True, help_text="Saturday is week-off")
    week_off_sunday = models.BooleanField(default=True, help_text="Sunday is week-off")
    week_off_rules = models.JSONField(
        default=dict,
        blank=True,
        help_text="Optional per-weekday week-of-month rules, e.g. {'5': [2, 4]} for 2nd & 4th Saturday.",
    )

    # Email Notification Tracking
    last_birthday_email_year = models.IntegerField(null=True, blank=True, help_text="Year of last sent birthday email")
    last_anniversary_email_year = models.IntegerField(
        null=True, blank=True, help_text="Year of last sent anniversary email"
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.user.get_full_name()} ({self.designation})"

    def is_week_off(self, date):
        """Check if the given date is a week-off for this employee (supports week-of-month rules)."""
        day_of_week = date.weekday()  # 0=Monday, 6=Sunday
        rules = self.week_off_rules or {}
        day_key = str(day_of_week)
        if day_key in rules and isinstance(rules[day_key], list) and len(rules[day_key]) > 0:
            week_of_month = ((date.day - 1) // 7) + 1
            return week_of_month in rules[day_key]

        week_off_map = {
            0: self.week_off_monday,
            1: self.week_off_tuesday,
            2: self.week_off_wednesday,
            3: self.week_off_thursday,
            4: self.week_off_friday,
            5: self.week_off_saturday,
            6: self.week_off_sunday,
        }
        return week_off_map.get(day_of_week, False)

    def get_week_off_summary(self):
        """Return a human-readable summary of this employee's week-off schedule."""
        day_names = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
        ordinals = {1: "1st", 2: "2nd", 3: "3rd", 4: "4th", 5: "5th"}
        flags = [
            self.week_off_monday,
            self.week_off_tuesday,
            self.week_off_wednesday,
            self.week_off_thursday,
            self.week_off_friday,
            self.week_off_saturday,
            self.week_off_sunday,
        ]
        rules = self.week_off_rules or {}
        parts = []
        for idx, name in enumerate(day_names):
            weeks = rules.get(str(idx))
            if isinstance(weeks, list) and len(weeks) > 0:
                w_str = "&".join(ordinals.get(int(w), str(w)) for w in sorted(weeks))
                parts.append(f"{w_str} {name}")
            elif flags[idx]:
                parts.append(name)
        return ", ".join(parts) if parts else "None"

    def get_working_days_display(self):
        """Return working day badges, including partial week-of-month days like 'Sat (1st, 3rd, 5th)'."""
        day_names = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
        ordinals = {1: "1st", 2: "2nd", 3: "3rd", 4: "4th", 5: "5th"}
        flags = [
            self.week_off_monday,
            self.week_off_tuesday,
            self.week_off_wednesday,
            self.week_off_thursday,
            self.week_off_friday,
            self.week_off_saturday,
            self.week_off_sunday,
        ]
        rules = self.week_off_rules or {}
        working_days = []
        for idx, name in enumerate(day_names):
            weeks = rules.get(str(idx))
            if isinstance(weeks, list) and len(weeks) > 0:
                off_set = {int(w) for w in weeks}
                if len(off_set) < 5:
                    off_str = "&".join(ordinals.get(w, str(w)) for w in sorted(off_set))
                    working_days.append({"label": f"{name} (except {off_str})", "partial": True, "is_working": True})
                else:
                    working_days.append({"label": name, "partial": False, "is_working": False})
            elif not flags[idx]:
                working_days.append({"label": name, "partial": False, "is_working": True})
            else:
                working_days.append({"label": name, "partial": False, "is_working": False})
        return working_days

    def get_probation_status(self):
        """
        Get probation status for the employee.
        Returns:
        - 'IN_PROBATION': Employee is still in probation period (< 3 months)
        - 'COMPLETED': Employee has completed probation period (>= 3 months)
        - 'COMPLETED_TODAY': Employee completed probation today (exactly 3 months)

        Bluebix employees have NO probation period — they receive leaves and are active from Day 1.
        For rejoining employees (is_rejoining=True), we use original_joining_date
        to calculate total service tenure. If their combined prior + current service
        already exceeds 3 months, probation is treated as COMPLETED immediately.
        """
        if self.company and "bluebix" in self.company.name.lower():
            return "COMPLETED"

        from dateutil.relativedelta import relativedelta
        from django.utils import timezone

        today = timezone.now().date()

        # --- Rejoining employees: use original_joining_date for probation check ---
        if self.is_rejoining and self.original_joining_date:
            probation_end_date = self.original_joining_date + relativedelta(months=3)
            if today < probation_end_date:
                return "IN_PROBATION"
            elif today == probation_end_date:
                return "COMPLETED_TODAY"
            else:
                return "COMPLETED"

        # --- Regular (new) employees: use date_of_joining ---
        if not self.date_of_joining:
            return "IN_PROBATION"

        probation_end_date = self.date_of_joining + relativedelta(months=3)

        if today < probation_end_date:
            return "IN_PROBATION"
        elif today == probation_end_date:
            return "COMPLETED_TODAY"
        else:
            return "COMPLETED"

    def get_probation_end_date(self):
        """
        Get the exact date when probation period ends (3 months from joining).
        For Bluebix, no probation period exists (returns date_of_joining).
        For rejoining employees, uses original_joining_date to reflect true tenure.
        """
        if self.company and "bluebix" in self.company.name.lower():
            return self.date_of_joining

        from dateutil.relativedelta import relativedelta

        # Rejoining: probation calculated from original (first-ever) joining date
        if self.is_rejoining and self.original_joining_date:
            return self.original_joining_date + relativedelta(months=3)

        if not self.date_of_joining:
            return None

        return self.date_of_joining + relativedelta(months=3)

    def is_probation_completed(self):
        """Check if employee has completed probation period"""
        if self.company and "bluebix" in self.company.name.lower():
            return True
        status = self.get_probation_status()
        return status in ["COMPLETED", "COMPLETED_TODAY"]

    def save(self, *args, **kwargs):
        """Auto-generate employee ID if not set"""
        if not self.badge_id and self.location:
            # Generate employee ID based on location
            location_name = self.location.name.upper()

            # Determine prefix based on location
            # Check for India or Hyderabad locations
            if "HYDERABAD" in location_name or "HYD" in location_name or "INDIA" in location_name:
                if self.company.name.upper() in ["PETABYTZ", "PETABYTES"]:
                    prefix = "PBTHYD"
                elif self.company.name.upper() in ["SOFTSTANDARD", "SOFT STANDARD"]:
                    prefix = "SSSHYD"
                elif "BLUEBIX" in self.company.name.upper():
                    prefix = "BBSHYD"
                else:
                    # Default prefix for other companies in Hyderabad
                    prefix = "EMPHYD"
            elif "DHAKA" in location_name or "BANGLADESH" in location_name:
                company_code = self.company.name[:3].upper()
                prefix = f"{company_code}DHAKA"
            else:
                # For other locations, use first 3 letters of company + first 3 of location
                company_code = self.company.name[:3].upper()
                location_code = location_name[:3].upper()
                prefix = f"{company_code}{location_code}"

            # Get the last employee with this prefix
            last_employee = Employee.objects.filter(badge_id__startswith=prefix).order_by("-badge_id").first()

            if last_employee and last_employee.badge_id:
                # Extract the number part and increment
                try:
                    last_number = int(last_employee.badge_id[len(prefix) :])
                    new_number = last_number + 1
                except (ValueError, IndexError):
                    new_number = 1
            else:
                new_number = 1

            # Format: PREFIX + 3-digit number (e.g., PBTHYD001)
            self.badge_id = f"{prefix}{new_number:03d}"

        super().save(*args, **kwargs)


class EmergencyContact(models.Model):
    """
    Model to store multiple emergency contacts for each employee
    """

    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name="emergency_contacts")
    name = models.CharField(max_length=100, help_text="Full name of emergency contact")
    phone_number = models.CharField(max_length=15, help_text="Contact phone number")
    relationship = models.CharField(
        max_length=50,
        help_text="Relationship to employee (e.g., Spouse, Parent, Sibling)",
    )
    is_primary = models.BooleanField(default=False, help_text="Primary emergency contact")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-is_primary", "created_at"]
        verbose_name = "Emergency Contact"
        verbose_name_plural = "Emergency Contacts"

    def __str__(self):
        return f"{self.name} ({self.relationship}) - {self.employee.user.get_full_name()}"

    def save(self, *args, **kwargs):
        """Ensure only one primary contact per employee"""
        if self.is_primary:
            # Set all other contacts for this employee to non-primary
            EmergencyContact.objects.filter(employee=self.employee, is_primary=True).exclude(pk=self.pk).update(
                is_primary=False
            )
        super().save(*args, **kwargs)


class EmployeeIDProof(models.Model):
    employee = models.OneToOneField(Employee, on_delete=models.CASCADE, related_name="id_proofs")
    aadhar_front = models.ImageField(upload_to="id_proofs/aadhar/", null=True, blank=True)
    aadhar_back = models.ImageField(upload_to="id_proofs/aadhar/", null=True, blank=True)
    pan_card = models.ImageField(upload_to="id_proofs/pan/", null=True, blank=True)

    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"ID Proofs - {self.employee.user.get_full_name()}"


class EmployeeLetter(models.Model):
    """Stores generated Offer Letters and Relieving Letters for an employee."""

    LETTER_TYPE_CHOICES = [
        ("OFFER", "Offer Letter"),
        ("RELIEVING", "Relieving Letter"),
    ]
    COMPANY_TEMPLATE_CHOICES = [
        ("bluebix", "Bluebix"),
        ("petabytz", "PetaBytz"),
        ("softstandard", "SoftStandard"),
    ]

    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name="letters")
    letter_type = models.CharField(max_length=20, choices=LETTER_TYPE_CHOICES)
    company_template = models.CharField(max_length=30, choices=COMPANY_TEMPLATE_CHOICES, default="bluebix")
    pdf_file = models.FileField(upload_to="employee_letters/")
    generated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="generated_letters",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.get_letter_type_display()} - {self.employee.user.get_full_name()}"


class Attendance(models.Model):
    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name="attendances")
    date = models.DateField()
    clock_in = models.DateTimeField(null=True, blank=True)  # First clock-in of the day
    clock_out = models.DateTimeField(null=True, blank=True)  # Last clock-out of the day
    STATUS_CHOICES = [
        ("PRESENT", "Present"),
        ("ABSENT", "Absent"),
        ("HALF_DAY", "Half Day"),
        ("LEAVE", "On Leave"),
        ("WFH", "Work From Home"),
        ("REMOTE", "Remote"),
        ("HYBRID", "Hybrid"),
        ("ON_DUTY", "On Duty"),
        ("WEEKLY_OFF", "Weekly Off"),
        ("HOLIDAY", "Holiday"),
        ("MISSING_PUNCH", "Missing Punch"),
        ("DOOR_OPEN", "Door Access Only"),
    ]
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="ABSENT")
    location_in = models.CharField(max_length=255, null=True, blank=True)  # Lat,Long
    location_out = models.CharField(max_length=255, null=True, blank=True)

    # Early/Late tracking
    is_late = models.BooleanField(default=False, help_text="Marked late based on shift timing")
    late_by_minutes = models.IntegerField(default=0, help_text="Minutes late after grace period")

    total_working_hours = models.FloatField(default=0.0, help_text="Total hours worked today across all sessions")

    # Grace Period Logic
    is_grace_used = models.BooleanField(default=False, help_text="Logged in late but within grace period")
    is_half_day_late = models.BooleanField(default=False, help_text="Marked as Half Day due to late login exceed")

    is_early_departure = models.BooleanField(default=False, help_text="Left before shift end time")
    early_departure_minutes = models.IntegerField(default=0, help_text="Minutes before shift end")

    # Multiple click handling
    clock_in_attempts = models.IntegerField(default=0, help_text="Number of clock-in attempts (max 3)")
    daily_clock_count = models.IntegerField(default=0, help_text="Number of valid clock-ins today")
    is_currently_clocked_in = models.BooleanField(default=False, help_text="Currently clocked in status")
    max_daily_clocks = models.IntegerField(default=999, help_text="Maximum allowed clock-ins per day")

    # Working hours tracking
    total_working_hours = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=0.00,
        help_text="Total working hours for the day",
    )

    # Location tracking
    location_tracking_active = models.BooleanField(
        default=False, help_text="Whether location tracking is currently active"
    )
    location_tracking_end_time = models.DateTimeField(
        null=True, blank=True, help_text="When location tracking should stop"
    )

    # Session tracking
    daily_sessions_count = models.IntegerField(default=0, help_text="Number of sessions today")
    max_daily_sessions = models.IntegerField(default=999, help_text="Maximum allowed sessions per day")
    current_session_type = models.CharField(
        max_length=20,
        null=True,
        blank=True,
        help_text="Current session type (WEB/REMOTE)",
    )

    # Timezone tracking
    user_timezone = models.CharField(
        max_length=50,
        default="Asia/Kolkata",
        help_text="User's timezone when attendance was recorded",
    )

    # Session tracking
    current_session_type = models.CharField(
        max_length=20,
        null=True,
        blank=True,
        choices=[
            ("WEB", "Web"),
            ("REMOTE", "Remote"),
            ("BIOMETRIC", "Biometric Device"),
            ("MOBILE", "Mobile App"),
        ],
        help_text="Current session type (WEB/REMOTE/BIOMETRIC)",
    )

    class Meta:
        unique_together = [["employee", "date"]]
        ordering = ["-date"]

    def __str__(self):
        return f"{self.employee} - {self.date}"

    @property
    def local_clock_in(self):
        """Return clock_in converted to user's timezone"""
        if not self.clock_in:
            return None
        import pytz

        tz_name = self.user_timezone or "Asia/Kolkata"
        try:
            tz = pytz.timezone(tz_name)
            return self.clock_in.astimezone(tz)
        except pytz.UnknownTimeZoneError:
            return self.clock_in

    @property
    def local_clock_out(self):
        """Return clock_out converted to user's timezone"""
        if not self.clock_out:
            return None
        import pytz

        tz_name = self.user_timezone or "Asia/Kolkata"
        try:
            tz = pytz.timezone(tz_name)
            return self.clock_out.astimezone(tz)
        except pytz.UnknownTimeZoneError:
            return self.clock_out

    def calculate_late_arrival(self):
        """Calculate if employee is late based on their shift schedule and location timezone"""
        from datetime import datetime

        import pytz

        from companies.models import ShiftSchedule

        if not self.clock_in:
            return

        # Get location timezone - prioritize user_timezone stored on record
        tz_name = getattr(self, "user_timezone", None)
        if not tz_name:
            from core.utils import get_user_timezone

            tz_name = get_user_timezone(self.employee.user, self.employee.company)

        local_tz = pytz.timezone(tz_name)

        # Convert clock_in to local timezone
        local_clock_in = self.clock_in.astimezone(local_tz)
        local_clock_in.time()

        # Determine Shift
        shift = self.employee.assigned_shift
        if not shift:
            # Fallback (Legacy)
            if self.employee.shift_schedule:
                shift = ShiftSchedule.objects.filter(
                    company=self.employee.company,
                    name__iexact=self.employee.shift_schedule,
                ).first()
            if not shift:
                shift = ShiftSchedule.objects.filter(company=self.employee.company).first()

        if not shift:
            return

        # Calculate expected shift start time
        shift_start = shift.start_time

        # Convert to datetime for calculation
        # Use timezone-aware comparison for accurate late calculation (Night Shift Support)
        shift_start_dt = local_tz.localize(datetime.combine(self.date, shift_start))
        clock_in_dt = local_clock_in  # Already aware and in local_tz

        # Check if shift is flexible
        if getattr(shift, "is_flexible", False):
            self.is_late = False
            self.is_grace_used = False
            self.is_half_day_late = False
            self.late_by_minutes = 0
            return

        # Reset flags first
        self.is_late = False
        self.is_grace_used = False
        self.is_half_day_late = False
        self.late_by_minutes = 0

        # Check Late Logic: any clock-in after shift start time is marked Late
        if clock_in_dt > shift_start_dt:
            self.is_late = True
            self.late_by_minutes = int((clock_in_dt - shift_start_dt).total_seconds() / 60)
            self.is_grace_used = True

            # Check how many late logins were already recorded this month
            grace_count = (
                Attendance.objects.filter(
                    employee=self.employee,
                    date__month=self.date.month,
                    date__year=self.date.year,
                    is_grace_used=True,
                )
                .exclude(pk=self.pk)
                .count()
            )

            if grace_count >= shift.allowed_late_logins:
                # Limit Exceeded -> Apply Penalty while keeping is_late=True
                if shift.grace_exceeded_action == "HALF_DAY":
                    self.is_half_day_late = True
                    if self.status not in ["ON_DUTY", "WFH", "LEAVE"]:
                        self.status = "HALF_DAY"
                elif shift.grace_exceeded_action == "LOP":
                    # Send email notification for LOP alert (without changing status)
                    try:
                        from .utils import send_lop_notification_email

                        # grace_count is excluding today, so current count is grace_count + 1
                        send_lop_notification_email(self.employee, grace_count + 1)
                    except Exception as e:
                        import logging

                        logger = logging.getLogger(__name__)
                        logger.error(f"Failed to trigger LOP email: {e}")

    def calculate_early_departure(self):
        """Calculate if employee left early based on location timezone"""
        from datetime import datetime

        import pytz

        if not self.clock_out:
            return

        # Get location timezone - prioritize user_timezone stored on record
        tz_name = getattr(self, "user_timezone", None)
        if not tz_name:
            from core.utils import get_user_timezone

            tz_name = get_user_timezone(self.employee.user, self.employee.company)

        local_tz = pytz.timezone(tz_name)

        # Convert clock_out to local timezone
        local_clock_out = self.clock_out.astimezone(local_tz)
        local_clock_out.time()

        # Determine Shift
        shift = self.employee.assigned_shift
        if not shift:
            # Fallback (Legacy)
            from companies.models import ShiftSchedule

            if self.employee.shift_schedule:
                shift = ShiftSchedule.objects.filter(
                    company=self.employee.company,
                    name__iexact=self.employee.shift_schedule,
                ).first()
            if not shift:
                shift = ShiftSchedule.objects.filter(company=self.employee.company).first()

        if not shift:
            return

        # Calculate expected end time
        # Use timezone-aware comparison and handle overnight shifts (Night Shift Support)
        shift_start = shift.start_time
        shift_start_dt = local_tz.localize(datetime.combine(self.date, shift_start))
        shift_end_dt = local_tz.localize(datetime.combine(self.date, shift.end_time))

        # If end time is before or equal to start time, it's an overnight shift
        if shift_end_dt <= shift_start_dt:
            shift_end_dt += timedelta(days=1)

        threshold_dt = shift_end_dt - timedelta(minutes=shift.early_departure_threshold_minutes)
        clock_out_dt = local_clock_out  # Already aware and in local_tz

        # Check if shift is flexible
        if getattr(shift, "is_flexible", False):
            self.is_early_departure = False
            self.early_departure_minutes = 0
            return

        if clock_out_dt < threshold_dt:
            self.is_early_departure = True
            self.early_departure_minutes = int((threshold_dt - clock_out_dt).total_seconds() / 60)
        else:
            self.is_early_departure = False
            self.early_departure_minutes = 0

    @property
    def effective_hours(self):
        """Calculate effective hours using session-based approach for accuracy"""
        try:
            # Use cumulative calculation including current session if active
            total_hours = self.get_cumulative_working_hours_including_current()

            if total_hours > 0:
                hours = int(total_hours)
                minutes = int((total_hours - hours) * 60)

                # Cap display at 24 hours
                if hours > 24:
                    hours = 24
                    minutes = 0

                # Show '+' if currently clocked in (active session or direct clock_in without clock_out)
                is_active = self.is_currently_clocked_in or (self.clock_in and not self.clock_out)
                return f"{hours}:{minutes:02d}{'+' if is_active else ''}"

            return "0:00"
        except Exception as e:
            logger.error(f"Error calculating effective hours: {str(e)}")
            return "0:00"

    @property
    def visual_width(self):
        # Percentage for the visual bar (assuming 9 hours shift)
        if self.clock_in and self.clock_out:
            diff = self.clock_out - self.clock_in
            hours = diff.total_seconds() / 3600
            percent = max(0, min((hours / 9) * 100, 100))
            return percent
        elif self.clock_in:
            # If currently clocked in, calculate from clock_in to now
            diff = timezone.now() - self.clock_in
            hours = diff.total_seconds() / 3600
            percent = max(0, min((hours / 9) * 100, 100))
            return percent
        return 0

    @property
    def early_departure_width(self):
        # Percentage of 9 hours shift for the early departure period
        if self.is_early_departure and self.early_departure_minutes:
            percent = (self.early_departure_minutes / 540) * 100
            return max(0, min(percent, 100 - self.visual_width))
        return 0

    @property
    def attendance_status_display(self):
        """Display attendance status with late/early indicators"""
        status_text = self.get_status_display()
        if self.is_late:
            status_text += f" (Late by {self.late_by_minutes} min)"
        if self.is_early_departure:
            status_text += f" (Early by {self.early_departure_minutes} min)"
        return status_text

    def get_shift_completion_percentage(self):
        """Calculate what percentage of the shift has been completed"""
        # Get total worked hours from all completed sessions
        sessions = AttendanceSession.objects.filter(
            employee=self.employee,
            date=self.date,
            clock_in__isnull=False,
            clock_out__isnull=False,
        )

        total_minutes = 0
        for session in sessions:
            duration = session.clock_out - session.clock_in
            total_minutes += duration.total_seconds() / 60

        worked_hours = total_minutes / 60
        expected_hours = self.get_shift_duration_hours()

        if expected_hours > 0:
            percentage = (worked_hours / expected_hours) * 100
            return min(percentage, 100)  # Cap at 100%

        return 0

    def get_combined_session_summary(self):
        """Get a summary of all sessions combined for the day"""
        AttendanceSession.objects.filter(employee=self.employee, date=self.date).order_by("session_number")

    def calculate_total_working_hours(self):
        """Calculate total working hours from sessions or direct clock times with 24-hour daily cap"""
        from decimal import Decimal

        sessions = AttendanceSession.objects.filter(
            employee=self.employee,
            date=self.date,
            clock_in__isnull=False,
        )

        total_seconds = 0

        # If we have sessions, calculate from sessions
        if sessions.exists():
            for session in sessions:
                if session.clock_in:
                    # Determine end time for this session (Night Shift Support: Remove midnight cap)
                    session_end = session.clock_out or timezone.now()

                    # Calculate session duration
                    if session_end > session.clock_in:
                        duration = session_end - session.clock_in
                        session_seconds = duration.total_seconds()

                        # Ensure non-negative duration
                        if session_seconds > 0:
                            total_seconds += session_seconds
        else:
            # Fallback: Calculate from direct clock_in/clock_out (for regularized attendance)
            if self.clock_in and self.clock_out:
                duration = self.clock_out - self.clock_in
                session_seconds = duration.total_seconds()

                # Ensure non-negative duration
                if session_seconds > 0:
                    total_seconds = session_seconds
            elif self.clock_in:
                # If only clock_in exists (currently active), calculate up to now
                duration = timezone.now() - self.clock_in
                session_seconds = duration.total_seconds()

                # Ensure non-negative duration
                if session_seconds > 0:
                    total_seconds = session_seconds

        # Cap total hours at 24 hours (86400 seconds) per day
        if total_seconds > 86400:
            total_seconds = 86400

        # Convert to hours and round to 2 decimal places
        total_hours = Decimal(total_seconds / 3600).quantize(Decimal("0.01"))

        # Ensure maximum of 24.00 hours
        if total_hours > 24:
            total_hours = Decimal("24.00")

        self.total_working_hours = total_hours
        return total_hours

    def can_clock_in(self):
        """Check if employee can clock in"""
        # Can't clock in if already clocked in
        if self.is_currently_clocked_in:
            return False

        # Can't clock in if max sessions reached
        return not self.daily_sessions_count >= self.max_daily_sessions

    def can_clock_out(self):
        """Check if employee can clock out"""
        # Can only clock out if currently clocked in
        return self.is_currently_clocked_in

    def get_cumulative_working_hours_including_current(self):
        """Calculate total working hours including current active session"""
        try:
            from django.utils import timezone

            from .models import AttendanceSession

            # Get all completed sessions for today
            completed_sessions = AttendanceSession.objects.filter(
                employee=self.employee,
                date=self.date,
                clock_in__isnull=False,
                clock_out__isnull=False,
            )

            total_seconds = 0

            # If we have sessions, calculate from sessions
            if completed_sessions.exists():
                # Calculate total hours from completed sessions
                for session in completed_sessions:
                    duration = session.clock_out - session.clock_in
                    total_seconds += duration.total_seconds()

                # Add current active session if exists
                current_session = self.get_current_session()
                if current_session and current_session.clock_in:
                    current_duration = timezone.now() - current_session.clock_in
                    total_seconds += current_duration.total_seconds()
            else:
                # Fallback: Calculate from direct clock_in/clock_out (for regularized attendance)
                if self.clock_in and self.clock_out:
                    duration = self.clock_out - self.clock_in
                    total_seconds = duration.total_seconds()
                elif self.clock_in:
                    # If only clock_in exists (currently active), calculate up to now
                    current_time = timezone.now()
                    # Ensure we're comparing timezone-aware datetimes
                    if timezone.is_naive(self.clock_in):
                        # If clock_in is naive, assume it's in the same timezone as current time
                        clock_in_aware = timezone.make_aware(self.clock_in)
                    else:
                        clock_in_aware = self.clock_in

                    duration = current_time - clock_in_aware
                    total_seconds = duration.total_seconds()

            # Ensure non-negative duration
            if total_seconds < 0:
                total_seconds = 0

            # Convert to hours
            return round(total_seconds / 3600, 2)

        except Exception as e:
            logger.error(f"Error calculating cumulative working hours: {str(e)}")
            return 0.0

    def get_shift_duration_hours(self):
        """Calculate expected shift duration in hours based on employee's shift"""
        from datetime import datetime

        shift = self.employee.assigned_shift
        if not shift:
            # Fallback to default 9 hours
            return 9.0

        # Calculate duration from shift start to end time
        start_dt = datetime.combine(self.date, shift.start_time)
        end_dt = datetime.combine(self.date, shift.end_time)

        # Handle overnight shifts
        if end_dt < start_dt:
            from datetime import timedelta

            end_dt += timedelta(days=1)

        duration = (end_dt - start_dt).total_seconds() / 3600
        return duration

    def is_shift_complete(self):
        """Check if employee has worked the full shift duration"""

        if not self.clock_in:
            return False

        # If shift is flexible, consider it complete
        shift = self.employee.assigned_shift
        if shift and getattr(shift, "is_flexible", False):
            return True

        # If already clocked out, check actual hours worked
        if self.clock_out:
            worked_hours = (self.clock_out - self.clock_in).total_seconds() / 3600
        else:
            # Currently clocked in, check hours so far
            worked_hours = (timezone.now() - self.clock_in).total_seconds() / 3600

        expected_hours = self.get_shift_duration_hours()

        # Consider shift complete if worked at least 90% of expected hours
        return worked_hours >= (expected_hours * 0.9)

    def should_stop_location_tracking(self):
        """Determine if location tracking should be stopped"""

        if not self.location_tracking_active:
            return False

        # Stop if clocked out
        # User requested tracking until actual clock-out, so we ignore location_tracking_end_time for stopping
        # if self.location_tracking_end_time and timezone.now() >= self.location_tracking_end_time:
        #    return True

        return bool(self.clock_out)

    def get_current_session(self):
        """Get the currently active session (not clocked out)"""
        from .models import AttendanceSession

        return (
            AttendanceSession.objects.filter(
                employee=self.employee,
                date=self.date,
                clock_out__isnull=True,
                is_active=True,
            )
            .order_by("-session_number")
            .first()
        )


class AttendanceSession(models.Model):
    """Individual clock-in/clock-out sessions within a day"""

    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name="attendance_sessions")
    date = models.DateField()
    session_number = models.IntegerField(help_text="Session number for the day (1, 2, 3)")

    # Session timing
    clock_in = models.DateTimeField()
    clock_out = models.DateTimeField(null=True, blank=True)

    # Location coordinates (matching existing structure)
    clock_in_latitude = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)
    clock_in_longitude = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)
    clock_out_latitude = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)
    clock_out_longitude = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)

    # Session type and status
    SESSION_TYPE_CHOICES = [
        ("WEB", "Web/Office"),
        ("REMOTE", "Remote/WFH"),
    ]
    session_type = models.CharField(max_length=50, choices=SESSION_TYPE_CHOICES)
    is_active = models.BooleanField(default=True)
    location_validated = models.BooleanField(default=False)

    # Session duration (in minutes to match existing structure)
    duration_minutes = models.IntegerField(default=0, help_text="Duration of this session in minutes")

    # Timestamps
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "employees_attendancesession"
        unique_together = [["employee", "date", "session_number"]]
        ordering = ["date", "session_number"]

    def __str__(self):
        return f"{self.employee} - {self.date} - Session {self.session_number} ({self.session_type})"

    @property
    def duration_hours(self):
        """Convert duration from minutes to hours"""
        return round(self.duration_minutes / 60, 2) if self.duration_minutes else 0.0

    def calculate_duration(self):
        """Calculate and update session duration"""
        if self.clock_in and self.clock_out:
            duration = self.clock_out - self.clock_in
            self.duration_minutes = int(duration.total_seconds() / 60)
        else:
            self.duration_minutes = 0
        return self.duration_minutes

    def save(self, *args, **kwargs):
        # Auto-calculate duration on save
        self.calculate_duration()
        super().save(*args, **kwargs)

    def get_location_logs(self):
        """Get all location logs for this session"""
        return self.location_logs.all().order_by("timestamp")

    def get_location_count(self):
        """Get count of location logs for this session"""
        return self.location_logs.count()

    def get_latest_location(self):
        """Get the most recent location for this session"""
        return self.location_logs.first()  # First due to ordering by -timestamp


class SessionLocationLog(models.Model):
    """Location tracking for specific attendance sessions"""

    session = models.ForeignKey(AttendanceSession, on_delete=models.CASCADE, related_name="location_logs")
    timestamp = models.DateTimeField(auto_now_add=True)
    latitude = models.DecimalField(max_digits=10, decimal_places=7)
    longitude = models.DecimalField(max_digits=10, decimal_places=7)
    accuracy = models.FloatField(null=True, blank=True, help_text="GPS accuracy in meters")

    class Meta:
        ordering = ["-timestamp"]

    def __str__(self):
        return f"{self.session.employee} - Session {self.session.session_number} - {self.timestamp}"


class LocationLog(models.Model):
    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name="location_logs")
    attendance_session = models.ForeignKey(
        "AttendanceSession",
        on_delete=models.CASCADE,
        related_name="employee_location_logs",  # Changed to avoid conflict
        null=True,
        blank=True,
    )
    timestamp = models.DateTimeField(auto_now_add=True)
    latitude = models.DecimalField(max_digits=10, decimal_places=7)
    longitude = models.DecimalField(max_digits=10, decimal_places=7)

    # Tracking metadata
    LOG_TYPE_CHOICES = [
        ("CLOCK_IN", "Clock In"),
        ("CLOCK_OUT", "Clock Out"),
        ("HOURLY", "Hourly Tracking"),
        ("MANUAL", "Manual Update"),
    ]
    log_type = models.CharField(max_length=20, choices=LOG_TYPE_CHOICES, default="MANUAL")
    accuracy = models.FloatField(null=True, blank=True, help_text="GPS accuracy in meters")
    address = models.TextField(null=True, blank=True, help_text="Reverse geocoded address")

    # Tracking status
    is_valid = models.BooleanField(default=True, help_text="Whether this location is valid")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-timestamp"]
        indexes = [
            models.Index(fields=["employee", "timestamp"]),
            models.Index(fields=["attendance_session", "log_type"]),
        ]

    def __str__(self):
        return f"{self.employee} - {self.get_log_type_display()} - {self.timestamp.strftime('%Y-%m-%d %H:%M')}"


class LeaveBalance(models.Model):
    employee = models.OneToOneField(Employee, on_delete=models.CASCADE, related_name="leave_balance")

    # Leave Allocations
    casual_leave_allocated = models.FloatField(default=12.0, help_text="Total CL allocated per year")
    sick_leave_allocated = models.FloatField(default=12.0, help_text="Total SL allocated per year")

    # Combined Sick/Casual Leave for specific companies (like Bluebix)
    combined_sick_casual_allocated = models.FloatField(
        default=0.0, help_text="Combined SL/CL allocation for companies like Bluebix"
    )
    combined_sick_casual_used = models.FloatField(default=0.0, help_text="Combined SL/CL used")

    # Leave Used
    casual_leave_used = models.FloatField(default=0.0)
    sick_leave_used = models.FloatField(default=0.0)
    unpaid_leave = models.FloatField(default=0.0)

    # Carry forward / Lapsed
    carry_forward_leave = models.FloatField(default=0.0, help_text="Leave carried from previous year")
    lapsed_leave = models.FloatField(default=0.0, help_text="Leave that expired")

    # Tracking for automatic accruals
    last_accrual_month = models.IntegerField(null=True, blank=True, help_text="Last month leaves were accrued")
    last_accrual_year = models.IntegerField(null=True, blank=True, help_text="Last year leaves were accrued")

    updated_at = models.DateTimeField(auto_now=True)

    @property
    def casual_leave_balance(self):
        # For Bluebix and Softstandard, use combined balance
        if self.employee.company.name.lower() in ["bluebix", "softstandard", "softstandard solutions"]:
            return max(0.0, (self.combined_sick_casual_allocated or 0.0) - (self.combined_sick_casual_used or 0.0))
        return max(0.0, (self.casual_leave_allocated or 0.0) - (self.casual_leave_used or 0.0))

    @property
    def sick_leave_balance(self):
        # For Bluebix and Softstandard, use combined balance
        if self.employee.company.name.lower() in ["bluebix", "softstandard", "softstandard solutions"]:
            return max(0.0, (self.combined_sick_casual_allocated or 0.0) - (self.combined_sick_casual_used or 0.0))
        return max(0.0, (self.sick_leave_allocated or 0.0) - (self.sick_leave_used or 0.0))

    @property
    def combined_sick_casual_balance(self):
        """Combined sick/casual leave balance for companies like Bluebix"""
        return max(0.0, (self.combined_sick_casual_allocated or 0.0) - (self.combined_sick_casual_used or 0.0))

    def get_available_balance(self, leave_type):
        """Get available balance for a specific leave type"""
        # For Bluebix and Softstandard, both CL and SL use the same combined pool
        if self.employee.company.name.lower() in ["bluebix", "softstandard", "softstandard solutions"]:
            if leave_type in ["CL", "SL"]:
                return self.combined_sick_casual_balance
            else:
                return 0.0

        # For other companies, use separate pools
        if leave_type == "CL":
            return self.casual_leave_balance
        elif leave_type == "SL":
            return self.sick_leave_balance
        else:
            return 0.0

    def can_apply_leave(self, leave_type, days_requested):
        """Check if employee can apply for the requested leave"""
        available_balance = self.get_available_balance(leave_type)

        if leave_type == "UL":  # Unpaid Leave (LOP) - always allowed
            return {
                "can_apply": True,
                "available": 0.0,
                "shortfall": days_requested,
                "will_be_lop": True,
            }

        # For other leave types, check if there's sufficient balance
        shortfall = max(0.0, days_requested - available_balance)
        will_be_lop = shortfall > 0.0

        return {
            "can_apply": True,  # Always allow application, excess will be LOP
            "available": available_balance,
            "shortfall": shortfall,
            "will_be_lop": will_be_lop,
        }

    def apply_leave_deduction(self, leave_type, days_approved):
        """Deduct approved leave from balance"""
        # For Bluebix and Softstandard, both CL and SL deduct from combined pool
        if self.employee.company.name.lower() in ["bluebix", "softstandard", "softstandard solutions"]:
            if leave_type in ["CL", "SL"]:
                self.combined_sick_casual_used = (self.combined_sick_casual_used or 0.0) + days_approved
            elif leave_type == "UL":
                self.unpaid_leave = (self.unpaid_leave or 0.0) + days_approved
        else:
            # For other companies, use separate pools
            if leave_type == "CL":
                self.casual_leave_used = (self.casual_leave_used or 0.0) + days_approved
            elif leave_type == "SL":
                self.sick_leave_used = (self.sick_leave_used or 0.0) + days_approved
            elif leave_type == "UL":
                self.unpaid_leave = (self.unpaid_leave or 0.0) + days_approved
        # OD (On Duty) and OT (Others) don't affect leave balance

        self.save()

    def validate_and_save(self):
        """Validate leave balance data before saving"""
        # Ensure non-negative allocated leaves
        self.casual_leave_allocated = max(0.0, self.casual_leave_allocated or 0.0)
        self.sick_leave_allocated = max(0.0, self.sick_leave_allocated or 0.0)
        self.combined_sick_casual_allocated = max(0.0, self.combined_sick_casual_allocated or 0.0)

        # Ensure non-negative used leaves
        self.casual_leave_used = max(0.0, self.casual_leave_used or 0.0)
        self.sick_leave_used = max(0.0, self.sick_leave_used or 0.0)
        self.combined_sick_casual_used = max(0.0, self.combined_sick_casual_used or 0.0)
        self.unpaid_leave = max(0.0, self.unpaid_leave or 0.0)

        # Ensure non-negative carry forward
        self.carry_forward_leave = max(0.0, self.carry_forward_leave or 0.0)

        self.save()
        return self

    def fix_negative_balances(self):
        """
        Fix negative leave balances by moving them to LOP.
        Returns the amount of LOP added.
        """
        lop_added = 0.0

        # Determine if we're using combined or separate
        is_combined = self.employee.company.name.lower() in ["bluebix", "softstandard", "softstandard solutions"]

        if is_combined:
            allocated = self.combined_sick_casual_allocated or 0.0
            used = self.combined_sick_casual_used or 0.0
            carry = self.carry_forward_leave or 0.0
            surplus = used - (allocated + carry)
            if surplus > 0.0:
                self.combined_sick_casual_used = (self.combined_sick_casual_used or 0.0) - surplus
                self.unpaid_leave = (self.unpaid_leave or 0.0) + surplus
                lop_added += surplus
        else:
            # Check CL (including carry forward)
            allocated = self.casual_leave_allocated or 0.0
            used = self.casual_leave_used or 0.0
            carry = self.carry_forward_leave or 0.0
            cl_surplus = used - (allocated + carry)
            if cl_surplus > 0.0:
                self.casual_leave_used = (self.casual_leave_used or 0.0) - cl_surplus
                self.unpaid_leave = (self.unpaid_leave or 0.0) + cl_surplus
                lop_added += cl_surplus

            # Check SL
            sl_allocated = self.sick_leave_allocated or 0.0
            sl_used = self.sick_leave_used or 0.0
            sl_surplus = sl_used - sl_allocated
            if sl_surplus > 0.0:
                self.sick_leave_used = (self.sick_leave_used or 0.0) - sl_surplus
                self.unpaid_leave = (self.unpaid_leave or 0.0) + sl_surplus
                lop_added += sl_surplus

        if lop_added > 0.0:
            self.save()

        return lop_added

    @property
    def total_balance(self):
        # For Bluebix and Softstandard, return combined balance (but don't double count)
        if self.employee.company.name.lower() in ["bluebix", "softstandard", "softstandard solutions"]:
            return self.combined_sick_casual_balance
        return self.casual_leave_balance + self.sick_leave_balance

    @property
    def has_negative_balance(self):
        return self.casual_leave_balance < 0.0 or self.sick_leave_balance < 0.0

    def __str__(self):
        return f"Balance: {self.employee.user.get_full_name()}"


class LeaveRequest(models.Model):
    LEAVE_TYPES = [
        ("CL", "Casual Leave"),
        ("SL", "Sick Leave"),
        ("UL", "Unpaid Leave (LOP)"),
        ("OD", "On Duty"),
        ("OT", "Others"),
    ]
    STATUS_CHOICES = [
        ("PENDING", "Pending"),
        ("APPROVED", "Approved"),
        ("REJECTED", "Rejected"),
        ("CANCELLED", "Cancelled"),
    ]
    DURATION_CHOICES = [
        ("FULL", "Full Day"),
        ("FIRST_HALF", "First Half"),
        ("SECOND_HALF", "Second Half"),
    ]
    APPROVAL_LEVEL_CHOICES = [
        ("MANAGER", "Manager"),
        ("HR", "HR/Admin"),
    ]

    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name="leave_requests")
    leave_type = models.CharField(max_length=2, choices=LEAVE_TYPES)
    start_date = models.DateField()
    end_date = models.DateField()
    duration = models.CharField(max_length=12, choices=DURATION_CHOICES, default="FULL")
    reason = models.TextField(blank=True)
    supporting_document = models.FileField(upload_to="leave_documents/", null=True, blank=True)

    # Status and Approval
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default="PENDING")
    approval_level = models.CharField(max_length=10, choices=APPROVAL_LEVEL_CHOICES, default="MANAGER")
    current_step = models.PositiveIntegerField(default=1, help_text="Current step in the approval workflow")
    workflow = models.ForeignKey("core.ApprovalWorkflow", on_delete=models.SET_NULL, null=True, blank=True)

    # Admin/Manager Actions
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="approved_leaves",
    )
    approved_at = models.DateTimeField(null=True, blank=True)
    approval_type = models.CharField(
        max_length=20,
        choices=[
            ("FULL", "Approved (Full Balance)"),
            ("WITH_LOP", "Approved with LOP"),
            ("ONLY_AVAILABLE", "Approved (Only Available Days)"),
        ],
        null=True,
        blank=True,
        help_text="How the leave was approved",
    )
    admin_comment = models.TextField(blank=True, null=True, help_text="Admin/Manager remarks")
    rejection_reason = models.TextField(blank=True, null=True)

    # Timestamps
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    @property
    def has_passed(self):
        """Check if the leave request end date has passed based on employee's timezone"""
        try:
            import pytz

            from core.utils import get_user_timezone

            tz_name = get_user_timezone(self.employee.user, self.employee.company)
            tz = pytz.timezone(tz_name)
            today = timezone.now().astimezone(tz).date()
        except Exception:
            today = timezone.localdate()

        end = self.end_date
        from datetime import datetime

        if isinstance(end, str):
            try:
                end = datetime.strptime(end, "%Y-%m-%d").date()
            except ValueError:
                try:
                    end = datetime.fromisoformat(end).date()
                except (ValueError, TypeError):
                    return False
        elif isinstance(end, datetime):
            end = end.date()

        return end < today

    @property
    def days_pending(self):
        """Number of days this request has been pending"""
        if self.created_at:
            from django.utils import timezone

            return (timezone.now() - self.created_at).days
        return 0

    @property
    def days_until_auto_approval(self):
        """Days remaining until 60-day auto-approval triggers"""
        return max(0, 60 - self.days_pending)

    @property
    def total_days(self):
        """Calculate total leave days excluding employee's week-offs"""
        from datetime import datetime, timedelta

        if self.duration in ["FIRST_HALF", "SECOND_HALF", "HALF"]:  # Include legacy "HALF" option
            return 0.5

        # Helper to convert string to date if needed
        def to_date(date_obj):
            if isinstance(date_obj, str):
                try:
                    return datetime.strptime(date_obj, "%Y-%m-%d").date()
                except ValueError:
                    # Try ISO format
                    try:
                        return datetime.fromisoformat(date_obj).date()
                    except (ValueError, TypeError):
                        logger.debug(
                            "Failed to parse date for leave calculation",
                            date_obj=date_obj,
                        )
                        return None
            elif isinstance(date_obj, datetime):
                return date_obj.date()
            return date_obj

        start = to_date(self.start_date)
        end = to_date(self.end_date)

        if start and end:
            try:
                emp = self.employee
                if emp:
                    count = 0.0
                    curr = start
                    while curr <= end:
                        if not emp.is_week_off(curr):
                            count += 1.0
                        curr += timedelta(days=1)
                    return count
            except Exception:
                pass

            days = (end - start).days + 1
            return float(days)

        # Fallback if conversion fails
        return 1.0

    @property
    def is_negative_balance(self):
        """Check if this leave will result in negative balance"""
        try:
            validation = self.validate_leave_application()
            return validation.get("will_be_lop", False)
        except Exception:
            return False

    def validate_leave_application(self):
        """Validate leave application and return detailed information"""
        try:
            balance = self.employee.leave_balance
            leave_check = balance.can_apply_leave(self.leave_type, self.total_days)

            return {
                "is_valid": leave_check["can_apply"] or self.leave_type == "UL",
                "available_balance": leave_check["available"],
                "requested_days": self.total_days,
                "shortfall": leave_check["shortfall"],
                "will_be_lop": leave_check["will_be_lop"],
                "leave_type_display": self.get_leave_type_display(),
                "message": self._generate_validation_message(leave_check),
            }
        except Exception as e:
            return {
                "is_valid": False,
                "error": str(e),
                "message": "Unable to validate leave application. Please contact HR.",
            }

    def _generate_validation_message(self, leave_check):
        """Generate user-friendly validation message"""
        if self.leave_type == "UL":
            return f"Unpaid Leave (LOP) application for {self.total_days} day(s) will be submitted as Pending. If approved or unattended after 60 days, it will be processed as Loss of Pay."

        if self.leave_type in ["OD", "OT"]:
            return f"{self.get_leave_type_display()} application for {self.total_days} day(s) will be submitted as Pending for review."

        available = leave_check.get("available", 0.0)
        shortfall = leave_check.get("shortfall", 0.0)

        if not leave_check.get("will_be_lop"):
            return f"Leave application will be submitted as Pending ({self.total_days} day(s) available in your {self.get_leave_type_display()} bucket). If no action is taken within 60 days, it will be automatically approved."
        else:
            if available <= 0:
                return f"You have 0 {self.get_leave_type_display()} balance. This leave will be submitted as Pending, and will be processed as {self.total_days} day(s) of Loss of Pay (LOP) upon approval or after 60 days."
            else:
                return f"You have {available} day(s) of {self.get_leave_type_display()} available. {available} day(s) will be Paid Leave and {shortfall} day(s) will be Loss of Pay (LOP) upon approval or after 60 days."

    def process_auto_approval(self, user_or_system=None, reason_suffix=None):
        """
        Auto-approves the leave request based on the employee's available leave bucket.
        - If sufficient balance available: Approved as FULL (deducted from leave type balance).
        - If partial balance available: Approved as WITH_LOP (available deducted from leave balance, remainder to UL).
        - If 0 balance available or leave_type == 'UL': Approved as WITH_LOP / FULL UL (deducted from UL).
        - If OD/OT: Approved as FULL without bucket deduction.

        Updates attendance records, logs LeaveTransactions, sets status='APPROVED', and saves.
        """
        if self.status != "PENDING":
            return {
                "status": self.status,
                "message": f"Leave request is already {self.status}.",
            }

        from datetime import timedelta

        from django.utils import timezone

        from .models import Attendance, LeaveBalance, LeaveTransaction

        balance, _ = LeaveBalance.objects.get_or_create(employee=self.employee)
        requested_days = self.total_days
        leave_label = self.get_leave_type_display()
        auto_prefix = reason_suffix or "Auto-approved"

        paid_days = 0.0
        lop_days = 0.0

        if self.leave_type == "UL":
            approval_type = "WITH_LOP"
            lop_days = requested_days
            balance.apply_leave_deduction("UL", lop_days)
            LeaveTransaction.log(
                employee=self.employee,
                transaction_type="DEBIT",
                leave_type="UL",
                amount=lop_days,
                reason=f"{auto_prefix} Unpaid Leave (LOP) for Request #{self.id} ({self.start_date} to {self.end_date})",
                created_by=user_or_system
                if (user_or_system and getattr(user_or_system, "is_authenticated", False))
                else None,
            )
            comment = f"{auto_prefix} as Unpaid Leave (LOP) for {lop_days} day(s)."
            msg = f"Your Unpaid Leave (LOP) request for {lop_days} day(s) has been automatically approved."

        elif self.leave_type in ["OD", "OT"]:
            approval_type = "FULL"
            paid_days = requested_days
            comment = f"{auto_prefix} {leave_label} for {requested_days} day(s)."
            msg = f"Your {leave_label} request for {requested_days} day(s) has been automatically approved."

        else:
            available = balance.get_available_balance(self.leave_type)
            if available >= requested_days:
                approval_type = "FULL"
                paid_days = requested_days
                balance.apply_leave_deduction(self.leave_type, paid_days)
                LeaveTransaction.log(
                    employee=self.employee,
                    transaction_type="DEBIT",
                    leave_type=self.leave_type,
                    amount=paid_days,
                    reason=f"{auto_prefix} {leave_label} for Request #{self.id} ({self.start_date} to {self.end_date})",
                    created_by=user_or_system
                    if (user_or_system and getattr(user_or_system, "is_authenticated", False))
                    else None,
                )
                comment = f"{auto_prefix} as Paid Leave ({paid_days} day(s) from {leave_label} bucket)."
                msg = f"Your leave request for {paid_days} day(s) has been automatically approved as Paid Leave."

            elif available > 0:
                approval_type = "WITH_LOP"
                paid_days = available
                lop_days = requested_days - available
                balance.apply_leave_deduction(self.leave_type, paid_days)
                balance.apply_leave_deduction("UL", lop_days)

                created_user = (
                    user_or_system if (user_or_system and getattr(user_or_system, "is_authenticated", False)) else None
                )
                LeaveTransaction.log(
                    employee=self.employee,
                    transaction_type="DEBIT",
                    leave_type=self.leave_type,
                    amount=paid_days,
                    reason=f"{auto_prefix} (Paid Portion) for Request #{self.id}: {leave_label} ({self.start_date} to {self.end_date})",
                    created_by=created_user,
                )
                LeaveTransaction.log(
                    employee=self.employee,
                    transaction_type="DEBIT",
                    leave_type="UL",
                    amount=lop_days,
                    reason=f"{auto_prefix} (LOP Portion) for Request #{self.id} ({self.start_date} to {self.end_date})",
                    created_by=created_user,
                )
                comment = f"{auto_prefix}: {paid_days} day(s) {leave_label} (Paid) and {lop_days} day(s) Loss of Pay (LOP) due to balance limit."
                msg = f"Your leave request has been automatically approved: {paid_days} day(s) Paid Leave and {lop_days} day(s) Loss of Pay (LOP)."

            else:
                approval_type = "WITH_LOP"
                lop_days = requested_days
                balance.apply_leave_deduction("UL", lop_days)
                LeaveTransaction.log(
                    employee=self.employee,
                    transaction_type="DEBIT",
                    leave_type="UL",
                    amount=lop_days,
                    reason=f"{auto_prefix} as LOP for Request #{self.id}: Insufficient {leave_label} balance ({self.start_date} to {self.end_date})",
                    created_by=user_or_system
                    if (user_or_system and getattr(user_or_system, "is_authenticated", False))
                    else None,
                )
                comment = (
                    f"{auto_prefix} as Loss of Pay (LOP) for {lop_days} day(s) due to exhausted {leave_label} balance."
                )
                msg = f"Your leave request for {lop_days} day(s) has been automatically approved as Loss of Pay (LOP) since your {leave_label} balance is exhausted."

        self.status = "APPROVED"
        self.approval_type = approval_type
        self.approved_at = timezone.now()
        self.approved_by = (
            user_or_system if (user_or_system and getattr(user_or_system, "is_authenticated", False)) else None
        )
        if not self.admin_comment:
            self.admin_comment = comment
        else:
            self.admin_comment = f"{self.admin_comment} | {comment}"
        self.save()

        # Create attendance records for each day of the leave
        current_date = self.start_date
        while current_date <= self.end_date:
            if not self.employee.is_week_off(current_date):
                if self.leave_type == "OD":
                    attendance_status = "ON_DUTY"
                elif self.duration in ["FIRST_HALF", "SECOND_HALF", "HALF"]:
                    attendance_status = "HALF_DAY"
                else:
                    attendance_status = "LEAVE"

                Attendance.objects.update_or_create(
                    employee=self.employee,
                    date=current_date,
                    defaults={
                        "status": attendance_status,
                        "clock_in": None,
                        "clock_out": None,
                    },
                )
            current_date += timedelta(days=1)

        return {
            "status": "APPROVED",
            "approval_type": approval_type,
            "paid_days": paid_days,
            "lop_days": lop_days,
            "message": msg,
        }

    def save(self, *args, **kwargs):
        """Override save to validate leave application"""
        if not self.pk:  # Only validate on creation
            validation = self.validate_leave_application()
            if not validation["is_valid"] and self.leave_type != "UL":
                # Convert to mixed leave (partial paid + LOP) if needed
                pass  # We'll handle this in the view

        super().save(*args, **kwargs)

    def approve_leave(self, approved_by_user=None, approval_type="FULL"):
        """
        Approve leave and deduct from balance

        Args:
            approved_by_user: User who is approving (can be None for system)
            approval_type: 'FULL', 'WITH_LOP', or 'ONLY_AVAILABLE'
        """
        if self.status != "PENDING":
            return False

        # Deduct from leave balance first, then update status
        try:
            balance = self.employee.leave_balance
            validation = self.validate_leave_application()

            if approval_type == "ONLY_AVAILABLE":
                # Approve only available days, don't process LOP
                available = validation["available_balance"]
                if available > 0:
                    balance.apply_leave_deduction(self.leave_type, available)
                # Update the leave request to reflect only approved days
                # Note: This changes the original request
                from datetime import timedelta

                if self.duration == "HALF":
                    # Can't split half day
                    if available >= 0.5:
                        balance.apply_leave_deduction(self.leave_type, 0.5)
                    else:
                        return False  # Can't approve
                else:
                    # Adjust end date to match available days
                    self.end_date = self.start_date + timedelta(days=int(available) - 1)

            elif self.leave_type == "UL" or approval_type == "WITH_LOP":
                # Direct unpaid leave application OR approval with LOP
                if self.leave_type == "UL":
                    balance.apply_leave_deduction("UL", self.total_days)
                elif validation["will_be_lop"]:
                    # Split into paid leave + LOP
                    available = validation["available_balance"]
                    lop_days = validation["shortfall"]

                    # Deduct available balance from requested leave type
                    if available > 0:
                        balance.apply_leave_deduction(self.leave_type, available)

                    # Deduct remaining days as LOP
                    if lop_days > 0:
                        balance.apply_leave_deduction("UL", lop_days)
                else:
                    # Full deduction from requested leave type (sufficient balance)
                    balance.apply_leave_deduction(self.leave_type, self.total_days)
            else:
                # FULL approval - deduct from requested leave type
                if validation["will_be_lop"] and approval_type != "WITH_LOP":
                    # Insufficient balance and not approved with LOP
                    return False
                balance.apply_leave_deduction(self.leave_type, self.total_days)

            # Update status after successful deduction
            self.status = "APPROVED"
            self.approved_by = approved_by_user
            self.approved_at = timezone.now()
            self.approval_type = approval_type
            self.save()

            # Create attendance records for each day of the leave
            from datetime import timedelta

            current_date = self.start_date
            while current_date <= self.end_date:
                # Skip weekends/weekly offs if they exist
                if not self.employee.is_week_off(current_date):
                    # Determine attendance status based on duration
                    if self.duration in ["FIRST_HALF", "SECOND_HALF", "HALF"]:  # Include legacy "HALF" option
                        attendance_status = "HALF_DAY"
                    else:
                        attendance_status = "LEAVE"

                    # Create or update attendance record
                    Attendance.objects.update_or_create(
                        employee=self.employee,
                        date=current_date,
                        defaults={
                            "status": attendance_status,
                            "clock_in": None,
                            "clock_out": None,
                        },
                    )
                current_date += timedelta(days=1)
            # Log Leave Transactions
            from .models import LeaveTransaction

            if approval_type == "ONLY_AVAILABLE":
                available = validation["available_balance"]
                if available > 0:
                    amount_deducted = 0.5 if self.duration == "HALF" else available
                    LeaveTransaction.log(
                        employee=self.employee,
                        transaction_type="DEBIT",
                        leave_type=self.leave_type,
                        amount=float(amount_deducted),
                        reason=f"Approved (Only Available Days) for Request #{self.id}: {self.get_leave_type_display()} from {self.start_date} to {self.end_date}",
                        created_by=approved_by_user,
                    )
            elif self.leave_type == "UL" or approval_type == "WITH_LOP":
                if self.leave_type == "UL":
                    LeaveTransaction.log(
                        employee=self.employee,
                        transaction_type="DEBIT",
                        leave_type="UL",
                        amount=self.total_days,
                        reason=f"Approved Unpaid Leave (LOP) for Request #{self.id} from {self.start_date} to {self.end_date}",
                        created_by=approved_by_user,
                    )
                elif validation["will_be_lop"]:
                    available = validation["available_balance"]
                    lop_days = validation["shortfall"]
                    if available > 0:
                        LeaveTransaction.log(
                            employee=self.employee,
                            transaction_type="DEBIT",
                            leave_type=self.leave_type,
                            amount=available,
                            reason=f"Approved with LOP (Paid Portion) for Request #{self.id}: {self.get_leave_type_display()} from {self.start_date} to {self.end_date}",
                            created_by=approved_by_user,
                        )
                    if lop_days > 0:
                        LeaveTransaction.log(
                            employee=self.employee,
                            transaction_type="DEBIT",
                            leave_type="UL",
                            amount=lop_days,
                            reason=f"Approved with LOP (Unpaid Portion) for Request #{self.id} from {self.start_date} to {self.end_date}",
                            created_by=approved_by_user,
                        )
                else:
                    LeaveTransaction.log(
                        employee=self.employee,
                        transaction_type="DEBIT",
                        leave_type=self.leave_type,
                        amount=self.total_days,
                        reason=f"Approved for Request #{self.id}: {self.get_leave_type_display()} from {self.start_date} to {self.end_date}",
                        created_by=approved_by_user,
                    )
            else:
                LeaveTransaction.log(
                    employee=self.employee,
                    transaction_type="DEBIT",
                    leave_type=self.leave_type,
                    amount=self.total_days,
                    reason=f"Approved for Request #{self.id}: {self.get_leave_type_display()} from {self.start_date} to {self.end_date}",
                    created_by=approved_by_user,
                )

            return True

        except Exception as e:
            # Don't change status if deduction fails
            logger.error(f"Error approving leave: {e}")
            return False

    def reverse_leave_deduction(self):
        """Reverse the leave deduction if the leave was approved."""
        if self.status != "APPROVED":
            return False

        try:
            balance = self.employee.leave_balance
            transactions = LeaveTransaction.objects.filter(
                employee=self.employee, transaction_type="DEBIT", reason__contains=f"Request #{self.id}"
            )

            for tx in transactions:
                # Revert the used balance
                if self.employee.company.name.lower() in ["bluebix", "softstandard", "softstandard solutions"]:
                    if tx.leave_type in ["CL", "SL"]:
                        balance.combined_sick_casual_used = max(
                            0.0, (balance.combined_sick_casual_used or 0.0) - tx.amount
                        )
                    elif tx.leave_type == "UL":
                        balance.unpaid_leave = max(0.0, (balance.unpaid_leave or 0.0) - tx.amount)
                else:
                    if tx.leave_type == "CL":
                        balance.casual_leave_used = max(0.0, (balance.casual_leave_used or 0.0) - tx.amount)
                    elif tx.leave_type == "SL":
                        balance.sick_leave_used = max(0.0, (balance.sick_leave_used or 0.0) - tx.amount)
                    elif tx.leave_type == "UL":
                        balance.unpaid_leave = max(0.0, (balance.unpaid_leave or 0.0) - tx.amount)
                tx.delete()

            balance.save()

            # Delete attendance records created for this leave request
            from .models import Attendance

            Attendance.objects.filter(
                employee=self.employee, date__range=(self.start_date, self.end_date), status__in=["LEAVE", "HALF_DAY"]
            ).delete()

            return True
        except Exception as e:
            logger.error(f"Error reversing leave deduction: {e}")
            return False

    def __str__(self):
        return f"{self.get_leave_type_display()} - {self.employee.user.get_full_name()} ({self.start_date} to {self.end_date})"


class LeaveTransaction(models.Model):
    TRANSACTION_TYPES = [
        ("CREDIT", "Credit"),
        ("DEBIT", "Debit"),
    ]
    LEAVE_TYPES = [
        ("CL", "Casual Leave"),
        ("SL", "Sick Leave"),
        ("COMBINED", "Combined Sick/Casual"),
        ("UL", "Unpaid Leave (LOP)"),
        ("OD", "On Duty"),
        ("OT", "Others"),
    ]
    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name="leave_transactions")
    transaction_type = models.CharField(max_length=10, choices=TRANSACTION_TYPES)
    leave_type = models.CharField(max_length=10, choices=LEAVE_TYPES)
    amount = models.FloatField(help_text="Number of days added or subtracted")
    reason = models.TextField(blank=True, help_text="e.g., Monthly Accrual, Leave Request Approved, Manual adjustment")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="processed_leave_transactions",
        help_text="User who made the change. Null if system (accrual)",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.employee.user.get_full_name()} - {self.transaction_type} {self.amount} {self.leave_type} ({self.created_at.strftime('%Y-%m-%d')})"

    @classmethod
    def log(cls, employee, transaction_type, leave_type, amount, reason, created_by=None):
        if amount == 0:
            return None
        return cls.objects.create(
            employee=employee,
            transaction_type=transaction_type,
            leave_type=leave_type,
            amount=amount,
            reason=reason,
            created_by=created_by,
        )


class Payslip(models.Model):
    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name="payslips")
    month = models.DateField(help_text="Select any date in the month")
    pdf_file = models.FileField(upload_to="payslips/", null=True, blank=True)
    arrears = models.DecimalField(max_digits=12, decimal_places=2, default=0)

    # Bulk Payslip Extra Fields
    asset_damage_recovery = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    cash = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    cash_advance = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    cash_advance_settlement = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    cess = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    city_compensatory_allowance = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    commission = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    daily_allowance = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    dearness_allowance = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    employee_gratuity = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    employee_gratuity_contribution = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    employee_pf_abry = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    employer_pf_abry = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    final_settlement = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    food_coupons = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    general_expenses = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    incentives = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    income_tax = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    joining_bonus = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    leave_encashment = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    loan_disbursement = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    loan_emi = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    lwf = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    lwf_employer = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    medical_allowance = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    notice_period_buyout = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    nps_employer = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    over_time = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    professional_allowance = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    shift_allowance = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    surcharge = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    voluntary_pf = models.DecimalField(max_digits=12, decimal_places=2, default=0)

    # Financial Breakdown
    basic = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    hra = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    lta = models.DecimalField(max_digits=12, decimal_places=2, default=0, verbose_name="Conveyance Allowance")
    other_allowance = models.DecimalField(max_digits=12, decimal_places=2, default=0, verbose_name="Special Allowance")
    conveyance_allowance = models.DecimalField(max_digits=12, decimal_places=2, default=0, verbose_name="Conveyance")
    special_allowance = models.DecimalField(
        max_digits=12, decimal_places=2, default=0, verbose_name="Medical Allowance"
    )
    travel_allowance = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    reimbursement = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    monthly_gross = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    gross_salary = models.DecimalField(max_digits=12, decimal_places=2, default=0)

    # Deductions
    employee_pf = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    employer_pf = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    professional_tax = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    tds_deduction = models.DecimalField(max_digits=12, decimal_places=2, default=0)

    # Meta info
    worked_days = models.FloatField(default=0)
    total_days = models.IntegerField(default=30)
    is_draft = models.BooleanField(default=False)

    net_salary = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    generated_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-month"]

    @property
    def total_deductions(self):
        """Calculate total deductions (Employee PF + Professional Tax)"""
        return self.employee_pf + self.professional_tax

    def __str__(self):
        return f"Payslip - {self.employee.user.get_full_name()} - {self.month.strftime('%b %Y')}"


class HandbookSection(models.Model):
    title = models.CharField(max_length=100)
    content = models.TextField(help_text="HTML content is supported")
    order = models.IntegerField(default=0)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["order"]

    def __str__(self):
        return self.title


class PolicySection(models.Model):
    title = models.CharField(max_length=100)
    content = models.TextField(help_text="HTML content is supported")
    order = models.IntegerField(default=0)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["order"]
        verbose_name_plural = "Policy Sections"

    def __str__(self):
        return self.title


class RegularizationRequest(models.Model):
    STATUS_CHOICES = [
        ("PENDING", "Pending"),
        ("APPROVED", "Approved"),
        ("REJECTED", "Rejected"),
        ("CANCELLED", "Cancelled"),
    ]

    CHANGE_TYPE_CHOICES = [
        ("MISSED_PUNCH", "Missed Punch"),
        ("SYSTEM_ERROR", "System Error"),
        ("WEB_CLONING", "Web Cloning"),
        ("REMOTE_CLOCK_IN", "Remote Clock-in"),
        ("WEEK_OFF_WORK", "Week-Off Work"),
        ("OTHER", "Other"),
    ]

    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name="regularization_requests")
    date = models.DateField(help_text="Date to be regularized")
    change_type = models.CharField(
        max_length=20, choices=CHANGE_TYPE_CHOICES, default="MISSED_PUNCH", verbose_name="Change Type"
    )
    check_in = models.TimeField(null=True, blank=True, verbose_name="New Check-In Time")
    check_out = models.TimeField(null=True, blank=True, verbose_name="New Check-Out Time")
    reason = models.TextField(help_text="Reason for regularization")

    # Status
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default="PENDING")

    # Approval
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="approved_regularizations",
    )
    approved_at = models.DateTimeField(null=True, blank=True)
    manager_comment = models.TextField(blank=True, null=True, verbose_name="Manager Remarks")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"Regularization - {self.employee.user.get_full_name()} ({self.date})"


class ExitInitiative(models.Model):
    """
    Model to track employee exit requests with approval workflow
    Supports resignation (with approval), absconding, and termination
    """

    EXIT_TYPE_CHOICES = [
        ("RESIGNATION", "Resignation"),
        ("ABSCONDED", "Absconded"),
        ("TERMINATED", "Terminated"),
    ]

    STATUS_CHOICES = [
        ("PENDING", "Pending Approval"),
        ("APPROVED", "Approved"),
        ("REJECTED", "Rejected"),
        ("COMPLETED", "Completed"),  # Employee has left
    ]

    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name="exit_initiatives")
    exit_type = models.CharField(max_length=20, choices=EXIT_TYPE_CHOICES, help_text="Type of exit")
    submission_date = models.DateField(help_text="Date when exit was initiated")
    exit_note = models.TextField(help_text="Reason for exit")

    # Notice period (for absconding/termination)
    notice_period_days = models.IntegerField(
        null=True,
        blank=True,
        help_text="Notice period in days (for absconding/termination)",
    )

    # Last working day
    last_working_day = models.DateField(null=True, blank=True, help_text="Calculated or approved last working day")

    # Approval workflow (for resignations)
    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default="PENDING",
        help_text="Status of exit request (mainly for resignations)",
    )
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="approved_exits",
    )
    approved_at = models.DateTimeField(null=True, blank=True)
    rejection_reason = models.TextField(blank=True, null=True, help_text="Reason for rejection (if applicable)")

    # Timestamps
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Exit Initiative"
        verbose_name_plural = "Exit Initiatives"

    def __str__(self):
        return f"{self.get_exit_type_display()} - {self.employee.user.get_full_name()} ({self.submission_date})"

    def calculate_last_working_day(self):
        """
        Calculate last working day based on exit type
        - For resignation: 2 months from approval date
        - For absconding/termination: submission date + notice period
        """
        from datetime import timedelta

        from dateutil.relativedelta import relativedelta

        if self.exit_type == "RESIGNATION" and self.approved_at:
            # 2 months from approval date
            self.last_working_day = self.approved_at.date() + relativedelta(months=2)
        elif self.exit_type in ["ABSCONDED", "TERMINATED"] and self.notice_period_days:
            # Submission date + notice period
            self.last_working_day = self.submission_date + timedelta(days=self.notice_period_days)

        return self.last_working_day


# Signal to automatically create leave balance for new employees
@receiver(post_save, sender=Employee)
def create_leave_balance(sender, instance, created, **kwargs):
    """Automatically create leave balance when a new employee is created"""
    if created:
        # New employees start with 0 leaves during probation period
        # Leaves will be allocated after probation completion or manually by admin
        LeaveBalance.objects.get_or_create(
            employee=instance,
            defaults={
                "casual_leave_allocated": 0.0,
                "sick_leave_allocated": 0.0,
            },
        )


# Signal to clear cache when leave balance is updated
@receiver(post_save, sender=LeaveBalance)
def invalidate_leave_balance_cache(sender, instance, **kwargs):
    """Clear cached data when leave balance is updated"""
    from django.core.cache import cache

    employee = instance.employee
    company = employee.company

    # Clear employee-specific cache
    cache_keys_to_clear = [
        f"employee_leave_balance_{employee.id}",
        f"employee_dashboard_data_{employee.id}",
        f"employee_profile_data_{employee.id}",
        f"employee_personal_home_{employee.id}",
        f"leave_config_data_{company.id}",
        f"company_leave_summary_{company.id}",
    ]

    for cache_key in cache_keys_to_clear:
        cache.delete(cache_key)

    logger.info(f"Cache invalidated for employee {employee.user.get_full_name()} leave balance update")


class WorkHistory(models.Model):
    EVENT_TYPES = [
        ("DESIGNATION", "Designation Change"),
        ("CTC", "CTC Change"),
        ("JOINING", "Joined"),
        ("PROBATION", "Probation"),
        ("OTHER", "Other"),
    ]

    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name="work_history")
    title = models.CharField(max_length=255)
    description = models.TextField(blank=True, null=True)
    reason = models.TextField(blank=True, null=True, help_text="Reason for the change")
    date = models.DateField(default=timezone.now)
    event_type = models.CharField(max_length=20, choices=EVENT_TYPES, default="OTHER")

    # Optional: Track old and new values for changes
    previous_value = models.CharField(max_length=255, blank=True, null=True)
    new_value = models.CharField(max_length=255, blank=True, null=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-date", "-created_at"]
        verbose_name_plural = "Work History"

    def __str__(self):
        return f"{self.title} - {self.employee.user.get_full_name()}"


class SupportTicket(models.Model):
    STATUS_CHOICES = [
        ("OPEN", "Open"),
        ("IN_PROGRESS", "In Progress"),
        ("DONE", "Done"),
    ]
    PRIORITY_CHOICES = [
        ("LOW", "Low"),
        ("MEDIUM", "Medium"),
        ("HIGH", "High"),
    ]
    CATEGORY_CHOICES = [
        ("HR", "HR Queries"),
        ("IT", "IT & Hardware"),
        ("PAYROLL", "Payroll & Salary"),
        ("GENERAL", "General Support"),
    ]

    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name="created_tickets")
    assigned_to = models.ForeignKey(
        Employee,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="assigned_tickets",
        help_text="Support agent handling this ticket",
    )
    subject = models.CharField(max_length=255)
    description = models.TextField()
    category = models.CharField(max_length=20, choices=CATEGORY_CHOICES, default="GENERAL")
    priority = models.CharField(max_length=20, choices=PRIORITY_CHOICES, default="MEDIUM")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="OPEN")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"Ticket #{self.id} - {self.subject} ({self.status})"


class TicketMessage(models.Model):
    ticket = models.ForeignKey(SupportTicket, on_delete=models.CASCADE, related_name="messages")
    sender = models.ForeignKey(Employee, on_delete=models.CASCADE)
    message = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at"]

    def __str__(self):
        return f"Msg by {self.sender.user.get_full_name()} on Ticket #{self.ticket.id}"
