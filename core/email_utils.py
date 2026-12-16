"""
Utility functions for sending birthday and anniversary emails
Supports company-specific email configuration
"""

import contextlib
import logging

import environ
from django.conf import settings
from django.core.mail import EmailMultiAlternatives, get_connection
from django.template.loader import render_to_string
from django.utils import timezone

env = environ.Env()
logger = logging.getLogger(__name__)


def get_hr_email_connection():
    """
    Get email connection for hrms@petabytz.com with forced .env reload
    to ensure detailed password updates are picked up without server restart.
    """
    # Force reload .env
    try:
        environ.Env.read_env(settings.BASE_DIR / ".env")
    except Exception as e:
        logger.warning(f"Could not reload .env file: {e}")

    # Use EMAIL_HOST_PASSWORD (standard Django env var) with fallback to PETABYTZ_HR_EMAIL_PASSWORD
    password = env("EMAIL_HOST_PASSWORD", default=env("PETABYTZ_HR_EMAIL_PASSWORD", default=""))

    return get_connection(
        backend="django.core.mail.backends.smtp.EmailBackend",
        host="smtp.office365.com",
        port=587,
        use_tls=True,
        username="hrms@petabytz.com",
        password=password,
        fail_silently=False,
    )


def get_company_email_connection(company):
    """
    Get email connection for a specific company

    Args:
        company: Company model instance

    Returns:
        EmailBackend connection or None if company email not configured
    """
    # Check if company has email configuration
    if company.hr_email and company.hr_email_password:
        # Use company-specific email settings
        connection = get_connection(
            backend="django.core.mail.backends.smtp.EmailBackend",
            host="smtp.office365.com",  # Office 365 for all companies
            port=587,
            use_tls=True,
            username=company.hr_email,
            password=company.hr_email_password,
            fail_silently=False,
        )
        return connection
    else:
        # Fall back to default Django email settings
        return get_connection()


def send_birthday_email(employee):
    """
    Send individual birthday email to an employee using hrms@petabytz.com

    Args:
        employee: Employee model instance

    Returns:
        bool: True if email sent successfully, False otherwise
    """
    try:
        # Check if employee has email
        if not employee.user.email:
            logger.warning(f"Employee {employee.user.get_full_name()} has no email address")
            return False

        # MANDATORY: Use hrms@petabytz.com for all birthday emails
        from_email = "Petabytz HR <hrms@petabytz.com>"

        # Get connection
        connection = get_hr_email_connection()

        # Prepare context for email template
        context = {
            "employee_name": employee.user.get_full_name(),
            "company_name": employee.company.name,
        }

        # Render HTML email
        html_content = render_to_string("core/emails/birthday_email.html", context)

        # Create email
        subject = f"🎉 Happy Birthday {employee.user.first_name}!"
        recipient_list = [employee.user.email]

        # Send email
        email = EmailMultiAlternatives(subject, "", from_email, recipient_list, connection=connection)
        email.attach_alternative(html_content, "text/html")
        email.send()

        logger.info(f"Birthday email sent to {employee.user.get_full_name()} ({employee.user.email}) from {from_email}")
        return True

    except Exception as e:
        logger.error(f"Failed to send birthday email to {employee.user.get_full_name()}: {str(e)}")
        return False


def send_anniversary_email(employee, years):
    """
    Send individual work anniversary email to an employee using hrms@petabytz.com

    Args:
        employee: Employee model instance
        years: Number of years of service

    Returns:
        bool: True if email sent successfully, False otherwise
    """
    try:
        # Check if employee has email
        if not employee.user.email:
            logger.warning(f"Employee {employee.user.get_full_name()} has no email address")
            return False

        # MANDATORY: Use hrms@petabytz.com for all anniversary emails
        from_email = "Petabytz HR <hrms@petabytz.com>"

        # Get connection
        connection = get_hr_email_connection()

        # Prepare context for email template
        context = {
            "employee_name": employee.user.get_full_name(),
            "company_name": employee.company.name,
            "years_of_service": years,
        }

        # Render HTML email
        html_content = render_to_string("core/emails/anniversary_email.html", context)

        # Create email
        subject = f"🎊 Congratulations on {years} Year{'s' if years != 1 else ''} with {employee.company.name}!"
        recipient_list = [employee.user.email]

        # Send email
        email = EmailMultiAlternatives(subject, "", from_email, recipient_list, connection=connection)
        email.attach_alternative(html_content, "text/html")
        email.send()

        logger.info(
            f"Anniversary email sent to {employee.user.get_full_name()} ({employee.user.email}) from {from_email} - {years} years"
        )
        return True

    except Exception as e:
        logger.error(f"Failed to send anniversary email to {employee.user.get_full_name()}: {str(e)}")
        return False


def send_birthday_announcement(employee, company_employees, recipient_list=None):
    """
    Send birthday announcement to all employees in the company using hrms@petabytz.com

    Args:
        employee: Employee model instance (birthday person)
        company_employees: QuerySet of all employees in the company (used if recipient_list not provided)
        recipient_list: Optional list of email addresses to send to

    Returns:
        int: Number of emails sent successfully
    """
    try:
        # MANDATORY: Use hrms@petabytz.com for all birthday announcements
        from_email = "Petabytz HR <hrms@petabytz.com>"

        # Get connection
        connection = get_hr_email_connection()

        # Prepare context for email template
        context = {
            "employee_name": employee.user.get_full_name(),
            "employee_first_name": employee.user.first_name,
            "department": employee.department,
            "designation": employee.designation,
            "company_name": employee.company.name,
        }

        # Render HTML email
        html_content = render_to_string("core/emails/birthday_announcement.html", context)

        # Create email
        subject = f"🎂 {employee.user.first_name}'s Birthday Today!"

        # Get recipient list if not provided
        if recipient_list is None:
            # Get all employee emails (excluding the birthday person and those without email)
            recipient_list = [emp.user.email for emp in company_employees if emp.user.email and emp.id != employee.id]

        # Filter out empty emails just in case
        recipient_list = [email for email in recipient_list if email]

        if not recipient_list:
            logger.warning(f"No recipients found for birthday announcement of {employee.user.get_full_name()}")
            return 0

        # Send email
        email = EmailMultiAlternatives(subject, "", from_email, recipient_list, connection=connection)
        email.attach_alternative(html_content, "text/html")
        email.send()

        logger.info(
            f"Birthday announcement sent to {len(recipient_list)} employees for {employee.user.get_full_name()} from {from_email}"
        )
        return len(recipient_list)

    except Exception as e:
        logger.error(f"Failed to send birthday announcement for {employee.user.get_full_name()}: {str(e)}")
        return 0


def send_anniversary_announcement(employee, years, company_employees, recipient_list=None):
    """
    Send work anniversary announcement to all employees in the company using hrms@petabytz.com

    Args:
        employee: Employee model instance (anniversary person)
        years: Number of years of service
        company_employees: QuerySet of all employees in the company
        recipient_list: Optional list of email addresses to send to

    Returns:
        int: Number of emails sent successfully
    """
    try:
        # MANDATORY: Use hrms@petabytz.com for all anniversary announcements
        from_email = "Petabytz HR <hrms@petabytz.com>"

        # Get connection
        connection = get_hr_email_connection()

        # Prepare context for email template
        context = {
            "employee_name": employee.user.get_full_name(),
            "employee_first_name": employee.user.first_name,
            "department": employee.department,
            "designation": employee.designation,
            "company_name": employee.company.name,
            "years_of_service": years,
        }

        # Render HTML email
        html_content = render_to_string("core/emails/anniversary_announcement.html", context)

        # Create email
        subject = f"🏆 {employee.user.first_name}'s {years} Year Work Anniversary!"

        # Get recipient list if not provided
        if recipient_list is None:
            # Get all employee emails (excluding the anniversary person and those without email)
            recipient_list = [emp.user.email for emp in company_employees if emp.user.email and emp.id != employee.id]

        # Filter out empty emails just in case
        recipient_list = [email for email in recipient_list if email]

        if not recipient_list:
            logger.warning(f"No recipients found for anniversary announcement of {employee.user.get_full_name()}")
            return 0

        # Send email
        email = EmailMultiAlternatives(subject, "", from_email, recipient_list, connection=connection)
        email.attach_alternative(html_content, "text/html")
        email.send()

        logger.info(
            f"Anniversary announcement sent to {len(recipient_list)} employees for {employee.user.get_full_name()} from {from_email} - {years} years"
        )
        return len(recipient_list)

    except Exception as e:
        logger.error(f"Failed to send anniversary announcement for {employee.user.get_full_name()}: {str(e)}")
        return 0


def send_consolidated_celebrations_announcement(company, birthdays, anniversaries, company_employees):
    """
    Send a consolidated email containing all birthdays and work anniversaries today to all company employees.
    """
    try:
        from_email = "Petabytz HR <hrms@petabytz.com>"
        connection = get_hr_email_connection()

        # Format lists for template context
        birthday_list = []
        for emp in birthdays:
            birthday_list.append(
                {
                    "name": emp.user.get_full_name(),
                    "designation": emp.designation,
                    "department": emp.department,
                }
            )

        anniversary_list = []
        for emp, years in anniversaries:
            anniversary_list.append(
                {
                    "name": emp.user.get_full_name(),
                    "designation": emp.designation,
                    "department": emp.department,
                    "years": years,
                }
            )

        context = {
            "company_name": company.name,
            "birthdays": birthday_list,
            "anniversaries": anniversary_list,
        }

        # Render HTML email
        html_content = render_to_string("core/emails/consolidated_celebrations_announcement.html", context)

        # Subject building
        celebrating_names = []
        if birthdays:
            celebrating_names.extend([emp.user.first_name for emp in birthdays])
        if anniversaries:
            celebrating_names.extend([emp.user.first_name for emp, _ in anniversaries])

        names_str = ", ".join(celebrating_names)
        if len(celebrating_names) > 3:
            names_str = f"{', '.join(celebrating_names[:3])} and others"

        subject = f"🎉 Today's Celebrations! Let's wish {names_str}"

        # Get recipient list: all company employees (excluding those without email)
        all_emails = {emp.user.email for emp in company_employees if emp.user.email}
        all_emails = {email for email in all_emails if email}

        # Find celebrating employees' emails
        celebrating_emails = set()
        for emp in birthdays:
            if emp.user.email:
                celebrating_emails.add(emp.user.email)
        for emp, _ in anniversaries:
            if emp.user.email:
                celebrating_emails.add(emp.user.email)

        # To: celebrating employees
        to_emails = list(celebrating_emails)
        # Cc: the rest of the company
        cc_emails = list(all_emails - celebrating_emails)

        # Fallback if no celebrating employees have valid emails
        if not to_emails:
            if all_emails:
                to_emails = [list(all_emails)[0]]
                cc_emails = list(all_emails - set(to_emails))
            else:
                logger.warning(
                    f"No recipients found for consolidated celebration announcement for company {company.name}"
                )
                return 0

        # Send email
        email = EmailMultiAlternatives(subject, "", from_email, to=to_emails, cc=cc_emails, connection=connection)
        email.attach_alternative(html_content, "text/html")
        email.send()

        total_recipients = len(to_emails) + len(cc_emails)
        logger.info(
            f"Consolidated announcement sent to {total_recipients} employees (To: {len(to_emails)}, Cc: {len(cc_emails)}) "
            f"for company {company.name} ({len(birthdays)} birthdays, {len(anniversaries)} anniversaries)"
        )
        return total_recipients

    except Exception as e:
        logger.error(f"Failed to send consolidated announcement for company {company.name}: {str(e)}")
        import traceback

        logger.error(traceback.format_exc())
        return 0


def send_probation_completion_email(employee):
    """
    Send probation completion email to an employee using hrms@petabytz.com
    Sent when employee completes 3 months from joining date

    Args:
        employee: Employee model instance

    Returns:
        bool: True if email sent successfully, False otherwise
    """
    try:
        # Check if employee has email
        if not employee.user.email:
            logger.warning(f"Employee {employee.user.get_full_name()} has no email address")
            return False

        # MANDATORY: Use hrms@petabytz.com for all probation emails
        from_email = "Petabytz HR <hrms@petabytz.com>"

        # Get connection
        connection = get_hr_email_connection()

        # Prepare context for email template
        context = {
            "employee_name": employee.user.get_full_name(),
            "company_name": employee.company.name,
        }

        # Render HTML email
        html_content = render_to_string("core/emails/probation_completion_email.html", context)

        # Create email
        subject = f"🏆 Congratulations! Probation Period Completed - Welcome to {employee.company.name}!"
        recipient_list = [employee.user.email]

        # Send email
        email = EmailMultiAlternatives(subject, "", from_email, recipient_list, connection=connection)
        email.attach_alternative(html_content, "text/html")
        email.send()

        logger.info(
            f"Probation completion email sent to {employee.user.get_full_name()} ({employee.user.email}) from {from_email}"
        )
        return True

    except Exception as e:
        logger.error(f"Failed to send probation completion email to {employee.user.get_full_name()}: {str(e)}")
        return False


def send_shift_change_notification(employee, old_shift, new_shift):
    """
    Send email notification to employee when their shift is changed

    Args:
        employee: Employee model instance
        old_shift: Previous ShiftSchedule instance (can be None)
        new_shift: New ShiftSchedule instance (can be None)

    Returns:
        bool: True if email sent successfully, False otherwise
    """
    try:
        # Check if employee has email
        if not employee.user.email:
            logger.warning(f"Employee {employee.user.get_full_name()} has no email address")
            return False

        company = employee.company

        # Get company email connection
        connection = get_company_email_connection(company)

        # Determine from email
        if company.hr_email and company.hr_email_name:
            from_email = f"{company.hr_email_name} <{company.hr_email}>"
        elif company.hr_email:
            from_email = f"{company.name} HR <{company.hr_email}>"
        else:
            from_email = "Petabytz HR <hrms@petabytz.com>"

        # Format shift information
        def format_shift_info(shift):
            if shift:
                working_days = shift.working_days_list
                return {
                    "name": shift.name,
                    "start_time": shift.start_time.strftime("%I:%M %p"),
                    "end_time": shift.end_time.strftime("%I:%M %p"),
                    "working_days": ", ".join(working_days),
                    "grace_period": shift.grace_period_minutes,
                    "lunch_break": f"{shift.lunch_break_start.strftime('%I:%M %p')} - {shift.lunch_break_end.strftime('%I:%M %p')}"
                    if shift.lunch_break_start and shift.lunch_break_end
                    else "Not specified",
                }
            return {
                "name": "No Shift Assigned",
                "start_time": "N/A",
                "end_time": "N/A",
                "working_days": "N/A",
                "grace_period": "N/A",
                "lunch_break": "N/A",
            }

        old_shift_info = format_shift_info(old_shift)
        new_shift_info = format_shift_info(new_shift)

        # Prepare context for email template
        context = {
            "employee_name": employee.user.get_full_name(),
            "employee_id": employee.badge_id or "N/A",
            "department": employee.department,
            "designation": employee.designation,
            "company_name": company.name,
            "old_shift": old_shift_info,
            "new_shift": new_shift_info,
            "change_date": timezone.now().strftime("%d %B %Y at %I:%M %p"),
        }

        # Render HTML email
        html_content = render_to_string("core/emails/shift_change_notification.html", context)

        # Create email subject
        subject = f"🕒 Shift Assignment Updated - {new_shift.name}" if new_shift else "🕒 Shift Assignment Removed"

        # Send email to employee
        email = EmailMultiAlternatives(
            subject,
            "",  # Plain text content (empty, using HTML)
            from_email,
            [employee.user.email],
            connection=connection,
        )
        email.attach_alternative(html_content, "text/html")
        email.send()

        logger.info(f"Shift change notification sent to {employee.user.get_full_name()} ({employee.user.email})")
        return True

    except Exception as e:
        logger.error(f"Failed to send shift change notification to {employee.user.get_full_name()}: {str(e)}")
        import traceback

        logger.error(f"Shift change notification traceback: {traceback.format_exc()}")
        return False


def send_leave_request_notification(leave_request):
    """
    Send leave request notification to company HR email and reporting manager

    Args:
        leave_request: LeaveRequest model instance

    Returns:
        dict: Status of emails sent {'manager': bool, 'hr': bool}
    """
    result = {"manager": False, "hr": False}

    try:
        from datetime import datetime

        employee = leave_request.employee
        company = employee.company

        # Use company's HR email or fallback to hrms@petabytz.com
        company_hr_email = company.hr_email or "hrms@petabytz.com"
        hr_display_name = company.hr_email_name or f"{company.name} HR"
        from_email = f"{hr_display_name} <{company_hr_email}>"

        # Get connection using helper that reloads env
        connection = get_hr_email_connection()

        # Helper function to format dates safely
        def format_date(date_obj, format_str="%d %B %Y"):
            if isinstance(date_obj, str):
                # Try to parse string to date
                try:
                    date_obj = datetime.strptime(date_obj, "%Y-%m-%d").date()
                except Exception:
                    return date_obj  # Return as-is if parsing fails
            return date_obj.strftime(format_str) if hasattr(date_obj, "strftime") else str(date_obj)

        def format_datetime(dt_obj, format_str="%d %B %Y at %I:%M %p"):
            if isinstance(dt_obj, str):
                # Try to parse string to datetime
                try:
                    dt_obj = datetime.fromisoformat(dt_obj.replace("Z", "+00:00"))
                except Exception:
                    return dt_obj  # Return as-is if parsing fails
            return dt_obj.strftime(format_str) if hasattr(dt_obj, "strftime") else str(dt_obj)

        # Prepare context for email template
        context = {
            "employee_name": employee.user.get_full_name(),
            "employee_id": employee.badge_id or "N/A",
            "department": employee.department,
            "designation": employee.designation,
            "leave_type": leave_request.get_leave_type_display(),
            "start_date": format_date(leave_request.start_date),
            "end_date": format_date(leave_request.end_date),
            "duration": leave_request.get_duration_display(),
            "total_days": leave_request.total_days,
            "reason": leave_request.reason,
            "company_name": company.name,
            "request_date": format_datetime(leave_request.created_at),
        }

        # Log context for debugging
        logger.info(f"Email context: {context}")

        # Render HTML email
        try:
            html_content = render_to_string("core/emails/leave_request_notification.html", context)
            logger.info(f"Template rendered successfully, length: {len(html_content)}")
        except Exception as e:
            logger.error(f"Failed to render email template: {str(e)}")
            import traceback

            logger.error(f"Template rendering traceback: {traceback.format_exc()}")
            # Fallback to simple HTML
            html_content = f"""
            <html>
            <body>
                <h2>Leave Request from {context["employee_name"]}</h2>
                <p><strong>Leave Type:</strong> {context["leave_type"]}</p>
                <p><strong>Duration:</strong> {context["start_date"]} to {context["end_date"]}</p>
                <p><strong>Days:</strong> {context["total_days"]}</p>
                <p><strong>Reason:</strong> {context["reason"]}</p>
            </body>
            </html>
            """

        # Create email subject
        subject = f"📋 Leave Application: {employee.user.get_full_name()} - {leave_request.get_leave_type_display()}"

        # Build recipient list - Use company's HR email
        recipients = [company_hr_email]

        # Add reporting manager to recipients if exists
        if employee.manager and employee.manager.email:
            recipients.append(employee.manager.email)

        # Send to all recipients (company HR + manager)
        try:
            email = EmailMultiAlternatives(subject, "", from_email, recipients, connection=connection)
            email.attach_alternative(html_content, "text/html")
            email.send()
            result["hr"] = True
            if employee.manager and employee.manager.email:
                result["manager"] = True
            logger.info(
                f"Leave request notification sent to {', '.join(recipients)} for {employee.user.get_full_name()}"
            )
        except Exception as e:
            logger.error(f"Failed to send leave request email: {str(e)}")
            logger.error(f"Error type: {type(e).__name__}")
            logger.error(
                f"Connection details - Host: {connection.host}, Port: {connection.port}, Username: {connection.username}"
            )
            logger.error(f"Recipients: {recipients}")
            import traceback

            logger.error(f"Full traceback: {traceback.format_exc()}")

        # Send Acknowledgment to Employee
        if employee.user.email:
            try:
                ack_subject = f"✅ Acknowledgement: {subject}"
                email = EmailMultiAlternatives(
                    ack_subject,
                    "",
                    from_email,
                    [employee.user.email],
                    connection=connection,
                )
                email.attach_alternative(html_content, "text/html")
                email.send()
                logger.info(f"Leave acknowledgment sent to {employee.user.email}")
            except Exception as e:
                logger.error(f"Failed to send leave ack to employee: {e}")

        return result

    except Exception as e:
        logger.error(f"Failed to send leave request notifications: {str(e)}")
        import traceback

        logger.error(f"Full traceback: {traceback.format_exc()}")
        return result


def send_regularization_request_notification(regularization_request):
    """
    Send regularization request notification to company HR email and reporting manager

    Args:
        regularization_request: RegularizationRequest model instance

    Returns:
        dict: Status of emails sent {'manager': bool, 'hr': bool}
    """
    result = {"manager": False, "hr": False}

    try:
        employee = regularization_request.employee
        company = employee.company

        # Use company-specific HR email
        company_hr_email = company.hr_email or "hrms@petabytz.com"
        hr_display_name = company.hr_email_name or f"{company.name} HR"
        from_email = f"{hr_display_name} <{company_hr_email}>"

        # Get connection using helper
        connection = get_hr_email_connection()

        # Prepare context for email template
        context = {
            "employee_name": employee.user.get_full_name(),
            "employee_id": employee.badge_id or "N/A",
            "department": employee.department,
            "designation": employee.designation,
            "date": regularization_request.date.strftime("%d %B %Y"),
            "check_in": regularization_request.check_in.strftime("%I:%M %p")
            if regularization_request.check_in
            else "Not specified",
            "check_out": regularization_request.check_out.strftime("%I:%M %p")
            if regularization_request.check_out
            else "Not specified",
            "reason": regularization_request.reason,
            "company_name": company.name,
            "request_date": regularization_request.created_at.strftime("%d %B %Y at %I:%M %p"),
        }

        # Render HTML email
        html_content = render_to_string("core/emails/regularization_request_notification.html", context)

        # Create email subject
        if regularization_request.change_type == "WEEK_OFF_WORK":
            subject = f"⚠️ Extra Work Day Request: {employee.user.get_full_name()} clocked in on a Week-Off"
        else:
            subject = f"⏰ Attendance Regularization Request from {employee.user.get_full_name()}"

        # Build recipient list - Use company-specific HR email
        recipients = [company_hr_email]

        # Add reporting manager to recipients if exists
        if employee.manager and employee.manager.email:
            recipients.append(employee.manager.email)

        # Deduplicate recipients to prevent sending multiple emails to the same address
        recipients = list(set(recipients))

        # Send to all recipients (hrms@petabytz.com + manager)
        try:
            email = EmailMultiAlternatives(subject, "", from_email, recipients, connection=connection)
            email.attach_alternative(html_content, "text/html")
            email.send()
            result["hr"] = True
            if employee.manager and employee.manager.email:
                result["manager"] = True
            logger.info(
                f"Regularization request notification sent to {', '.join(recipients)} for {employee.user.get_full_name()}"
            )
        except Exception as e:
            logger.error(f"Failed to send regularization request email: {str(e)}")

        # Send Acknowledgment to Employee
        if employee.user.email:
            try:
                ack_subject = f"✅ Acknowledgement: {subject}"
                email = EmailMultiAlternatives(
                    ack_subject,
                    "",
                    from_email,
                    [employee.user.email],
                    connection=connection,
                )
                email.attach_alternative(html_content, "text/html")
                email.send()
                logger.info(f"Regularization acknowledgment sent to {employee.user.email}")
            except Exception as e:
                logger.error(f"Failed to send regularization ack to employee: {e}")

        return result

    except Exception as e:
        logger.error(f"Failed to send regularization request notifications: {str(e)}")
        return result


def send_welcome_email_with_link(employee, domain):
    """
    Send welcome email with activation/password reset link
    MANDATORY: Always sends from hrms@petabytz.com for all companies

    Args:
        employee: Employee model instance
        domain: Domain name for the link (e.g. 'example.com')

    Returns:
        bool: True if email sent successfully
    """
    try:
        user = employee.user
        if not user.email:
            logger.warning(f"Employee {user.get_full_name()} has no email address")
            return False

        company_name = employee.company.name
        # Authenticated sender with clear company display name
        from_email = f"{company_name} HR <hrms@petabytz.com>"
        reply_to_email = employee.company.hr_email or "hrms@petabytz.com"

        # Get standardized connection
        connection = get_hr_email_connection()

        # Generate Reset Link
        from django.contrib.auth.tokens import default_token_generator
        from django.urls import reverse
        from django.utils.encoding import force_bytes
        from django.utils.http import urlsafe_base64_encode

        token = default_token_generator.make_token(user)
        uid = urlsafe_base64_encode(force_bytes(user.pk))

        # Protocol handling
        protocol = "https" if not domain.startswith("127.0.0.1") and not domain.startswith("localhost") else "http"

        # Construct the link
        try:
            link = f"{protocol}://{domain}{reverse('password_reset_confirm', kwargs={'uidb64': uid, 'token': token})}"
        except Exception:
            # Fallback if URL name differs
            link = f"{protocol}://{domain}/accounts/reset/{uid}/{token}/"

        context = {
            "employee_name": user.get_full_name(),
            "first_name": user.first_name or "Team Member",
            "company_name": company_name,
            "activation_link": link,
            "username": user.username,
        }

        try:
            html_content = render_to_string("core/emails/welcome_email.html", context)
        except Exception:
            # Fallback Template
            html_content = f"<html><body><h2>Welcome to {company_name}!</h2><p>Please activate your account: <a href='{link}'>{link}</a></p></body></html>"

        text_content = f"""Hello {user.first_name or user.get_full_name()},

Welcome to {company_name}!

An employee account has been created for you on the HRMS portal. To complete your setup and create your password, please activate your account using the secure link below:

{link}

Quick Setup Steps:
1. Click the activation link above.
2. Choose a secure password for your login.
3. Sign in to access your employee dashboard.

Security Notice:
- This activation link is valid for 24 hours.
- For security reasons, please do not share this email or link with anyone.

Best regards,
{company_name} HR Team
HRMS Portal
"""

        subject = f"Welcome to {company_name} - Activate Your Account"
        recipient_list = [user.email]

        headers = {
            "Reply-To": reply_to_email,
            "X-Mailer": "Petabytz-HRMS-Platform",
            "X-Auto-Response-Suppress": "All",
            "Auto-Submitted": "auto-generated",
        }

        email = EmailMultiAlternatives(
            subject=subject,
            body=text_content,
            from_email=from_email,
            to=recipient_list,
            headers=headers,
            connection=connection,
        )
        email.attach_alternative(html_content, "text/html")
        email.send()

        logger.info(f"Welcome email sent to {user.email} from {from_email}")
        return True

    except Exception as e:
        logger.error(f"Failed to send welcome email: {str(e)}")
        return False


def send_leave_rejection_notification(leave_request):
    """
    Send email to employee when leave is rejected.
    MANDATORY: Uses hrms@petabytz.com as sender
    """
    try:
        employee = leave_request.employee
        company = employee.company

        # MANDATORY: Use hrms@petabytz.com for all leave notifications
        from_email = "Petabytz HR <hrms@petabytz.com>"

        # Get connection using helper
        connection = get_hr_email_connection()

        # Determine who rejected
        rejected_by = "Management"
        if leave_request.approved_by:
            rejected_by = leave_request.approved_by.get_full_name()
            if leave_request.approved_by == employee.manager:
                rejected_by += " (Manager)"
            elif leave_request.approved_by.role == "COMPANY_ADMIN":
                rejected_by += " (HR/Admin)"

        context = {
            "employee_name": employee.user.get_full_name(),
            "leave_type": leave_request.get_leave_type_display(),
            "start_date": leave_request.start_date.strftime("%d %B %Y"),
            "end_date": leave_request.end_date.strftime("%d %B %Y"),
            "total_days": leave_request.total_days,
            "rejection_reason": leave_request.rejection_reason or "No reason provided",
            "rejected_by": rejected_by,
            "company_name": company.name,
        }

        # Render HTML email
        try:
            html_content = render_to_string("core/emails/leave_rejection_notification.html", context)
        except Exception as e:
            logger.error(f"Failed to render leave rejection template: {e}")
            # Fallback to simple HTML
            html_content = f"""
            <html>
            <body>
                <h2>Leave Request Rejected</h2>
                <p>Dear {context["employee_name"]},</p>
                <p>Your leave request has been REJECTED.</p>
                <p><strong>Reason:</strong> {context["rejection_reason"]}</p>
                <p><strong>Rejected By:</strong> {context["rejected_by"]}</p>
            </body>
            </html>
            """

        subject = f"❌ Leave Request Rejected: {leave_request.get_leave_type_display()}"

        email = EmailMultiAlternatives(subject, "", from_email, [employee.user.email], connection=connection)
        email.attach_alternative(html_content, "text/html")
        email.send()

        logger.info(f"Leave rejection email sent to {employee.user.email}")
        return True

    except Exception as e:
        logger.error(f"Failed to send leave rejection email: {str(e)}")
        return False


def send_regularization_rejection_notification(reg_request):
    """
    Send email when regularization is rejected.
    Uses company-specific HR email as sender
    """
    try:
        employee = reg_request.employee
        company = employee.company

        # Use company-specific HR email
        company_hr_email = company.hr_email or "hrms@petabytz.com"
        hr_display_name = company.hr_email_name or f"{company.name} HR"
        from_email = f"{hr_display_name} <{company_hr_email}>"

        # Get connection using helper
        connection = get_hr_email_connection()

        context = {
            "employee_name": employee.user.get_full_name(),
            "date": reg_request.date.strftime("%d %B %Y"),
            "reason": reg_request.manager_comment or "No reason provided",
            "company_name": company.name,
        }

        if reg_request.change_type == "WEEK_OFF_WORK":
            subject = f"❌ Extra Work Day Request Rejected: {context['date']}"
            html_content = f"""
            <html>
            <body style="font-family: sans-serif; color: #333;">
                <h2 style="color: #d32f2f;">Extra Work Day Request Rejected</h2>
                <p>Dear {context["employee_name"]},</p>
                <p>Your request to approve working on a week-off day on <strong>{context["date"]}</strong> has been <strong>rejected</strong>.</p>
                <p><strong>Reason:</strong> {context["reason"]}</p>
                <br>
                <p style="color: #666;">Regards,<br>{context["company_name"]} Team</p>
            </body>
            </html>
            """
        else:
            subject = f"❌ Regularization Rejected: {context['date']}"
            html_content = f"""
            <html>
            <body style="font-family: sans-serif; color: #333;">
                <h2 style="color: #d32f2f;">Regularization Request Rejected</h2>
                <p>Dear {context["employee_name"]},</p>
                <p>Your Attendance Regularization for <strong>{context["date"]}</strong> has been <strong>rejected</strong>.</p>
                <p><strong>Reason:</strong> {context["reason"]}</p>
                <br>
                <p style="color: #666;">Regards,<br>{context["company_name"]} Team</p>
            </body>
            </html>
            """

        email = EmailMultiAlternatives(subject, "", from_email, [employee.user.email], connection=connection)
        email.attach_alternative(html_content, "text/html")
        email.send()
        logger.info(f"Regularization rejection email sent to {employee.user.email}")
        return True
    except Exception as e:
        logger.error(f"Failed to send regularization rejection email: {str(e)}")
        return False


def send_leave_approval_notification(leave_request):
    """
    Send email to employee when leave is APPROVED.
    MANDATORY: Uses hrms@petabytz.com as sender
    """
    try:
        employee = leave_request.employee
        company = employee.company

        # MANDATORY: Use hrms@petabytz.com for all leave notifications
        from_email = "Petabytz HR <hrms@petabytz.com>"

        # Get connection using helper
        connection = get_hr_email_connection()

        context = {
            "employee_name": employee.user.get_full_name(),
            "leave_type": leave_request.get_leave_type_display(),
            "start_date": leave_request.start_date.strftime("%d %B %Y"),
            "end_date": leave_request.end_date.strftime("%d %B %Y"),
            "total_days": leave_request.total_days,
            "approved_by": leave_request.approved_by.get_full_name()
            if leave_request.approved_by
            else "System (Auto-Approved)",
            "company_name": company.name,
        }

        # Render HTML email
        try:
            html_content = render_to_string("core/emails/leave_approval_notification.html", context)
        except Exception as e:
            logger.error(f"Failed to render leave approval template: {e}")
            # Fallback to simple HTML if template fails
            html_content = f"""
            <html>
            <body>
                <h2>Leave Request Approved</h2>
                <p>Dear {context["employee_name"]},</p>
                <p>Your leave request has been APPROVED.</p>
                <p><strong>Approved By:</strong> {context["approved_by"]}</p>
            </body>
            </html>
            """

        subject = f"✅ Leave Request Approved: {context['leave_type']}"

        email = EmailMultiAlternatives(subject, "", from_email, [employee.user.email], connection=connection)
        email.attach_alternative(html_content, "text/html")
        email.send()
        return True
    except Exception as e:
        logger.error(f"Failed to send leave approval email: {str(e)}")
        return False


def send_regularization_approval_notification(reg_request):
    """
    Send email when regularization is APPROVED.
    Uses company-specific HR email as sender
    """
    try:
        employee = reg_request.employee
        company = employee.company

        # Use company-specific HR email
        company_hr_email = company.hr_email or "hrms@petabytz.com"
        hr_display_name = company.hr_email_name or f"{company.name} HR"
        from_email = f"{hr_display_name} <{company_hr_email}>"

        # Get connection using helper
        connection = get_hr_email_connection()

        context = {
            "employee_name": employee.user.get_full_name(),
            "date": reg_request.date.strftime("%d %B %Y"),
            "company_name": company.name,
        }

        if reg_request.change_type == "WEEK_OFF_WORK":
            subject = f"✅ Extra Work Day Request Approved: {context['date']}"
            html_content = f"""
            <html>
            <body style="font-family: sans-serif; color: #333;">
                <h2 style="color: #2e7d32;">Extra Work Day Request Approved</h2>
                <p>Dear {context["employee_name"]},</p>
                <p>Your request to approve working on a week-off day on <strong>{context["date"]}</strong> has been <strong>APPROVED</strong>.</p>
                <p>Your attendance records have been updated to 'Present' for this day.</p>
                <br>
                <p style="color: #666;">Regards,<br>{context["company_name"]} Team</p>
            </body>
            </html>
            """
        else:
            subject = f"✅ Regularization Approved: {context['date']}"
            html_content = f"""
            <html>
            <body style="font-family: sans-serif; color: #333;">
                <h2 style="color: #2e7d32;">Regularization Request Approved</h2>
                <p>Dear {context["employee_name"]},</p>
                <p>Your Attendance Regularization request for <strong>{context["date"]}</strong> has been <strong>APPROVED</strong>.</p>
                <p>Your attendance records have been updated to 'Present' or 'On Duty' as requested.</p>
                <br>
                <p style="color: #666;">Regards,<br>{context["company_name"]} Team</p>
            </body>
            </html>
            """

        email = EmailMultiAlternatives(subject, "", from_email, [employee.user.email], connection=connection)
        email.attach_alternative(html_content, "text/html")
        email.send()
        return True
    except Exception as e:
        logger.error(f"Reg approval mail failed: {e}")
        return False


def send_payslip_email(payslip, connection=None):
    """
    Send generated payslip PDF to employee as an email attachment.
    """
    try:
        employee = payslip.employee
        user = employee.user
        company = employee.company

        if not user.email:
            logger.warning(f"Employee {user.get_full_name()} has no email address. Cannot send payslip.")
            return False

        if not payslip.pdf_file:
            logger.warning(f"Payslip for {user.get_full_name()} ({payslip.month}) has no PDF generated. Cannot send.")
            return False

        # Get connection (reuse provided batch connection if available)
        if connection is None:
            connection = get_company_email_connection(company)

        # Determine from email
        if company.hr_email and company.hr_email_name:
            from_email = f"{company.hr_email_name} <{company.hr_email}>"
        elif company.hr_email:
            from_email = f"{company.name} HR <{company.hr_email}>"
        else:
            # Safe fallback if no company settings configured
            if connection is None:
                connection = get_hr_email_connection()
            from_email = "Petabytz HR <hrms@petabytz.com>"

        # Prepare context for email template
        month_str = payslip.month.strftime("%B %Y")

        # Round net salary safely
        net_val = 0
        if payslip.net_salary is not None:
            import contextlib

            with contextlib.suppress(ValueError, TypeError):
                net_val = round(float(payslip.net_salary))

        context = {
            "employee_name": user.get_full_name(),
            "month": month_str,
            "company_name": company.name,
            "net_salary": net_val,
        }

        # Render HTML email
        try:
            html_content = render_to_string("core/emails/payslip_email.html", context)
        except Exception:
            # Fallback inline HTML if template doesn't exist yet
            html_content = f"""
            <html>
            <body style="font-family: Arial, sans-serif; line-height: 1.6; color: #333;">
                <div style="max-width: 600px; margin: 0 auto; padding: 20px; border: 1px solid #e0e0e0; border-radius: 8px;">
                    <h2 style="color: #1f3c88; border-bottom: 2px solid #1f3c88; padding-bottom: 10px;">Payslip for {month_str}</h2>
                    <p>Dear <strong>{user.get_full_name()}</strong>,</p>
                    <p>Please find attached your payslip for the month of <strong>{month_str}</strong> from <strong>{company.name}</strong>.</p>
                    <div style="background-color: #f8f9fa; padding: 15px; border-radius: 6px; margin: 20px 0; border-left: 4px solid #1f3c88;">
                        <table style="width: 100%;">
                            <tr>
                                <td style="font-weight: bold; color: #555;">Net Salary Paid:</td>
                                <td style="text-align: right; font-weight: bold; color: #2e7d32; font-size: 1.1em;">{net_val}</td>
                            </tr>
                        </table>
                    </div>
                    <p>If you have any questions or require clarification regarding your pay breakdown, please contact the HR department.</p>
                    <br>
                    <p style="color: #666; font-size: 0.9em; border-top: 1px solid #eee; padding-top: 15px; margin-top: 20px;">
                        Regards,<br>
                        <strong>HR & Finance Team</strong><br>
                        {company.name}
                    </p>
                </div>
            </body>
            </html>
            """

        subject = f"📄 Payslip for {month_str} - {company.name}"
        recipient_list = [user.email]

        # Create email
        email = EmailMultiAlternatives(subject, "", from_email, recipient_list, connection=connection)
        email.attach_alternative(html_content, "text/html")

        # Attach PDF
        pdf_name = payslip.pdf_file.name.split("/")[-1]
        # Make sure we read the file correctly from storage
        try:
            # If pdf_file is in FileField, we can read its bytes
            payslip.pdf_file.open("rb")
            pdf_data = payslip.pdf_file.read()
            payslip.pdf_file.close()
        except Exception:
            pdf_data = payslip.pdf_file.read()

        email.attach(pdf_name, pdf_data, "application/pdf")

        email.send()
        logger.info(f"Payslip email sent successfully to {user.get_full_name()} ({user.email}) for {month_str}")
        return True

    except Exception as e:
        logger.error(f"Failed to send payslip email: {str(e)}", exc_info=True)
        return False


def _get_company_from_email(company):
    """Resolve the sender email address for a company."""
    if company.hr_email and company.hr_email_name:
        return f"{company.hr_email_name} <{company.hr_email}>"
    if company.hr_email:
        return f"{company.name} HR <{company.hr_email}>"
    return "Petabytz HR <hrms@petabytz.com>"


def send_missed_clockin_reminder_email(employee, target_date=None, connection=None):
    """
    Send an automated missed clock-in reminder email to an employee.

    Args:
        employee: Employee model instance
        target_date: date object (defaults to local current date)
        connection: Optional existing email backend connection

    Returns:
        bool: True if email sent successfully, False otherwise
    """
    try:
        if not employee.user or not employee.user.email:
            logger.warning(f"Employee {employee} has no email address; skipping missed clock-in reminder")
            return False

        company = employee.company
        if connection is None:
            connection = get_company_email_connection(company)

        from_email = _get_company_from_email(company)
        target_date = target_date or timezone.localtime().date()
        date_str = target_date.strftime("%d %b %Y")

        shift = getattr(employee, "assigned_shift", None)
        shift_name = shift.name if shift else None
        shift_start = shift.start_time.strftime("%I:%M %p") if shift and shift.start_time else None

        context = {
            "employee_name": employee.user.get_full_name() or employee.user.username,
            "date_str": date_str,
            "shift_name": shift_name,
            "shift_start": shift_start,
            "location_name": employee.location.name if employee.location else "N/A",
            "company_name": company.name,
        }

        html_content = render_to_string("core/emails/missed_clockin_reminder.html", context)
        subject = f"⏰ Missed Clock-in Reminder - {date_str}"
        plain_text = (
            f"Dear {context['employee_name']},\n\n"
            f"Our records show you have not clocked in yet for {date_str}. "
            f"Please log in to the HRMS portal and clock in as soon as possible, "
            f"or inform your manager/HR if you are on leave.\n\n"
            f"Regards,\n{company.name} HR Team"
        )

        email = EmailMultiAlternatives(
            subject,
            plain_text,
            from_email,
            [employee.user.email],
            connection=connection,
        )
        email.attach_alternative(html_content, "text/html")
        email.send()

        logger.info(f"Missed clock-in reminder sent to {context['employee_name']} ({employee.user.email})")
        return True

    except Exception as e:
        logger.error(f"Failed to send missed clock-in reminder to {employee}: {str(e)}", exc_info=True)
        return False


def send_missed_clockin_reminders_bulk(employees, target_date=None):
    """
    Send missed clock-in reminder emails to a list of employees using a single SMTP connection per company.

    Args:
        employees: Iterable of Employee instances
        target_date: date object (defaults to local current date)

    Returns:
        dict: Summary counts {"total", "sent", "skipped", "failed"}
    """
    employees_list = list(employees)
    summary = {
        "total": len(employees_list),
        "sent": 0,
        "skipped": 0,
        "failed": 0,
    }

    if not employees_list:
        return summary

    target_date = target_date or timezone.localtime().date()
    company = employees_list[0].company
    connection = get_company_email_connection(company)

    try:
        connection.open()
    except Exception as e:
        logger.warning(f"Could not pre-open SMTP connection for {company.name}: {e}")

    try:
        for emp in employees_list:
            if not emp.user or not emp.user.email:
                summary["skipped"] += 1
                continue
            if send_missed_clockin_reminder_email(emp, target_date=target_date, connection=connection):
                summary["sent"] += 1
            else:
                summary["failed"] += 1
    finally:
        with contextlib.suppress(Exception):
            connection.close()

    return summary
