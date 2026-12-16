import calendar
import contextlib
import json
from datetime import date
from decimal import Decimal

from django.conf import settings
from django.contrib import messages
from django.core.files.base import ContentFile
from django.db.models import Count, Q, Sum
from django.db.models.functions import Lower, TruncMonth
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt

from companies.models import Company, PayrollConfiguration
from core.email_utils import get_company_email_connection, get_hr_email_connection, send_payslip_email
from core.utils import render_to_pdf, save_pdf_to_model
from employees.models import Employee, Payslip
from employees.payroll_utils import calculate_payslip_breakdown, num2words_flexible

from .decorators import finance_manager_required
from .models import (
    BankAccount,
    BankStatement,
    FinanceAuditLog,
    PayrollBatch,
    PurchaseRequest,
    ReconciliationResult,
    Transaction,
)
from .reconciliation import ReconciliationService


def get_client_ip(request):
    x_forwarded_for = request.META.get("HTTP_X_FORWARDED_FOR")
    ip = x_forwarded_for.split(",")[0] if x_forwarded_for else request.META.get("REMOTE_ADDR")
    return ip


@finance_manager_required
def dashboard(request):
    """Centralized Finance Portal Dashboard for cross-company payroll"""
    is_readonly = getattr(request, "is_finance_readonly", False)

    # Tech Support must not access the payroll view — redirect to the overview
    if is_readonly and request.GET.get("view") == "payroll":
        return redirect("finance_portal:dashboard")

    if request.GET.get("view") != "payroll":
        companies = list(Company.objects.filter(is_active=True).order_by("name"))

        # Accounts & Cash (single query)
        accounts = list(BankAccount.objects.all().order_by("-balance"))
        total_balance = sum((acc.balance for acc in accounts), Decimal("0"))
        active_accounts_count = sum(1 for acc in accounts if acc.status == "active")

        # Purchases (single SQL aggregate + top 5 recent)
        purchase_stats = PurchaseRequest.objects.aggregate(
            pending_count=Count("id", filter=Q(status="pending")),
            pending_amount=Sum("estimated_amount", filter=Q(status="pending")),
            approved_count=Count("id", filter=Q(status="approved")),
            rejected_count=Count("id", filter=Q(status="rejected")),
        )
        pending_purchases_count = purchase_stats["pending_count"] or 0
        pending_purchases_amount = purchase_stats["pending_amount"] or Decimal("0")
        approved_purchases_count = purchase_stats["approved_count"] or 0
        rejected_purchases_count = purchase_stats["rejected_count"] or 0
        recent_pending_purchases = list(PurchaseRequest.objects.filter(status="pending")[:5])

        total_purchases = pending_purchases_count + approved_purchases_count + rejected_purchases_count
        if total_purchases > 0:
            pending_purchases_pct = round((pending_purchases_count / total_purchases) * 100)
            approved_purchases_pct = round((approved_purchases_count / total_purchases) * 100)
            rejected_purchases_pct = 100 - pending_purchases_pct - approved_purchases_pct
        else:
            pending_purchases_pct = 0
            approved_purchases_pct = 0
            rejected_purchases_pct = 0

        # Transactions (single SQL aggregate + top 5 recent)
        tx_stats = Transaction.objects.aggregate(
            total_count=Count("id"),
            total_amount=Sum("amount"),
            flagged_count=Count("id", filter=Q(status="flagged")),
            pending_review_count=Count("id", filter=Q(status="pending_review")),
            completed_count=Count("id", filter=Q(status="completed")),
        )
        total_transactions_count = tx_stats["total_count"] or 0
        total_transactions_amount = tx_stats["total_amount"] or Decimal("0")
        flagged_transactions_count = tx_stats["flagged_count"] or 0
        pending_review_transactions_count = tx_stats["pending_review_count"] or 0
        completed_transactions_count = tx_stats["completed_count"] or 0
        recent_transactions = list(Transaction.objects.order_by("-created_at")[:5])

        # Historical Transactions (last 6 months in a single SQL GROUP BY query)
        import datetime

        today_date = datetime.date.today()
        month_names = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
        month_keys = []
        last_6_months_labels = []
        for i in range(5, -1, -1):
            m = today_date.month - i
            y = today_date.year
            if m <= 0:
                m += 12
                y -= 1
            month_keys.append((y, m))
            last_6_months_labels.append(month_names[m - 1])

        start_y, start_m = month_keys[0]
        six_months_start = timezone.make_aware(datetime.datetime(start_y, start_m, 1))
        monthly_totals_qs = (
            Transaction.objects.filter(created_at__gte=six_months_start)
            .annotate(tx_month=TruncMonth("created_at"))
            .values("tx_month")
            .annotate(total=Sum("amount"))
        )
        monthly_totals_map = {
            (row["tx_month"].year, row["tx_month"].month): float(row["total"] or 0)
            for row in monthly_totals_qs
            if row["tx_month"] is not None
        }
        last_6_months_data = [monthly_totals_map.get(ym, 0.0) for ym in month_keys]

        # Reconciliations (single SQL aggregate)
        recon_stats = ReconciliationResult.objects.aggregate(
            mismatched_count=Count("id", filter=Q(match_status="mismatch")),
            matched_count=Count("id", filter=Q(match_status="matched")),
        )
        mismatched_reconciliations_count = recon_stats["mismatched_count"] or 0
        matched_reconciliations_count = recon_stats["matched_count"] or 0

        # Recent Security Alert logs
        security_audit_logs = list(FinanceAuditLog.objects.filter(action="SECURITY_FLAG").order_by("-timestamp")[:5])
        general_audit_logs = list(
            FinanceAuditLog.objects.all().select_related("user", "company").order_by("-timestamp")[:10]
        )

        # Prepare Charts Data
        bank_labels = [f"{acc.bank_name} ({acc.account_number[-4:]})" for acc in accounts]
        bank_balances = [float(acc.balance) for acc in accounts]

        purchase_labels = ["Pending", "Approved", "Rejected"]
        purchase_counts = [pending_purchases_count, approved_purchases_count, rejected_purchases_count]

        transaction_labels = ["Completed", "Pending Review", "Flagged"]
        transaction_counts = [
            completed_transactions_count,
            pending_review_transactions_count,
            flagged_transactions_count,
        ]

        reconciliation_labels = ["Matched", "Mismatched"]
        reconciliation_counts = [matched_reconciliations_count, mismatched_reconciliations_count]

        charts_data = {
            "bank_labels": bank_labels,
            "bank_balances": bank_balances,
            "purchase_labels": purchase_labels,
            "purchase_counts": purchase_counts,
            "transaction_labels": transaction_labels,
            "transaction_counts": transaction_counts,
            "reconciliation_labels": reconciliation_labels,
            "reconciliation_counts": reconciliation_counts,
            "transaction_breakdown_labels": last_6_months_labels,
            "transaction_breakdown_data": last_6_months_data,
        }

        context = {
            "title": "Finance Executive Overview Dashboard",
            "companies": companies,
            "accounts": accounts,
            "total_balance": total_balance,
            "active_accounts_count": active_accounts_count,
            "pending_purchases_count": pending_purchases_count,
            "pending_purchases_amount": pending_purchases_amount,
            "approved_purchases_count": approved_purchases_count,
            "rejected_purchases_count": rejected_purchases_count,
            "pending_purchases_pct": pending_purchases_pct,
            "approved_purchases_pct": approved_purchases_pct,
            "rejected_purchases_pct": rejected_purchases_pct,
            "total_transactions_count": total_transactions_count,
            "total_transactions_amount": total_transactions_amount,
            "flagged_transactions_count": flagged_transactions_count,
            "mismatched_reconciliations_count": mismatched_reconciliations_count,
            "matched_reconciliations_count": matched_reconciliations_count,
            "security_audit_logs": security_audit_logs,
            "general_audit_logs": general_audit_logs,
            "recent_transactions": recent_transactions,
            "recent_pending_purchases": recent_pending_purchases,
            "charts_data_json": json.dumps(charts_data),
            "is_finance_readonly": is_readonly,
        }
        return render(request, "finance_portal/superadmin_dashboard.html", context)

    companies = Company.objects.filter(is_active=True).order_by("name")

    today = date.today()
    selected_month = int(request.GET.get("month", today.month))
    selected_year = int(request.GET.get("year", today.year))
    selected_company_id = request.GET.get("company", "all")

    # Month range calculation
    num_days = calendar.monthrange(selected_year, selected_month)[1]
    month_start = date(selected_year, selected_month, 1)
    month_end = date(selected_year, selected_month, num_days)

    # Base query for employees who were employed during the selected month
    employees = Employee.objects.filter(Q(date_of_joining__isnull=True) | Q(date_of_joining__lte=month_end)).filter(
        Q(is_active=True) | Q(employment_status="ACTIVE") | (Q(exit_date__isnull=False) & Q(exit_date__gte=month_start))
    )

    if selected_company_id and selected_company_id != "all":
        employees = employees.filter(company_id=selected_company_id)

    employees = employees.select_related("user", "company", "location").order_by(
        Lower("company__name"), Lower("user__first_name"), Lower("user__last_name")
    )

    # Get payslips for selected month/year
    existing_payslips = Payslip.objects.filter(month__month=selected_month, month__year=selected_year)
    if selected_company_id and selected_company_id != "all":
        existing_payslips = existing_payslips.filter(employee__company_id=selected_company_id)

    payslip_map = {slip.employee_id: slip for slip in existing_payslips}

    # Package employee details with payslips, separating active from ex-employees
    active_employee_data = []
    ex_employee_data = []
    active_calculated_count = 0
    ex_calculated_count = 0

    for emp in employees:
        emp.monthly_ctc = float(emp.annual_ctc or 0.0) / 12
        slip = payslip_map.get(emp.id)
        is_active = emp.is_active and emp.employment_status == "ACTIVE" and emp.exit_date is None
        item = {"employee": emp, "payslip": slip}

        if is_active:
            if slip:
                active_calculated_count += 1
            active_employee_data.append(item)
        else:
            if slip:
                ex_calculated_count += 1
            ex_employee_data.append(item)

    months = [{"value": i, "name": calendar.month_name[i]} for i in range(1, 13)]
    years = range(today.year - 2, today.year + 2)

    # Add days in month to context for default worked days
    days_in_month = num_days

    # Payroll cycle: previous month's day count is used for calculation denominator
    if selected_month == 1:
        prev_month_days = calendar.monthrange(selected_year - 1, 12)[1]
    else:
        prev_month_days = calendar.monthrange(selected_year, selected_month - 1)[1]

    # Fetch recent payroll batches
    batches = PayrollBatch.objects.all().prefetch_related("companies")[:10]
    audit_logs = FinanceAuditLog.objects.all().select_related("user", "company")[:15]

    context = {
        "title": "Centralized Finance Portal",
        "companies": companies,
        "active_employee_data": active_employee_data,
        "ex_employee_data": ex_employee_data,
        "active_calculated_count": active_calculated_count,
        "ex_calculated_count": ex_calculated_count,
        "selected_month": selected_month,
        "selected_year": selected_year,
        "selected_company_id": selected_company_id,
        "months": months,
        "years": years,
        "batches": batches,
        "audit_logs": audit_logs,
        "days_in_month": days_in_month,
        "prev_month_days": prev_month_days,
        "is_finance_readonly": is_readonly,
    }
    return render(request, "finance_portal/dashboard.html", context)


def generate_payslip_internal(
    employee,
    month,
    year,
    worked_days=None,
    monthly_gross=None,
    is_draft=False,
    travel_allowance=0.0,
    tds_deduction=0.0,
    arrears=0.0,
    incentives=0.0,
    reimbursement=0.0,
    net_pay_override=None,
    pf_override=None,
    pt_override=None,
    use_exact_gross=False,
    existing_payslip=None,
    payroll_config=None,
):
    """
    Core payroll generation helper (mirroring core/views.py process_payslip_generation).
    Calculates breakdown, saves Payslip, and optionally renders PDF (skipped if is_draft=True).
    """
    total_days = calendar.monthrange(year, month)[1]
    month_date = date(year, month, 1)
    travel_allowance = float(travel_allowance or 0.0)
    tds_deduction = float(tds_deduction or 0.0)
    arrears = float(arrears or 0.0)
    incentives = float(incentives or 0.0)
    reimbursement = float(reimbursement or 0.0)

    if worked_days is None:
        worked_days = float(total_days)

    # If custom monthly gross is supplied (e.g. from Excel upload), use it to calculate annual CTC
    annual_ctc = float(monthly_gross) * 12 if monthly_gross is not None else float(employee.annual_ctc or 0.0)

    pf_enabled_for_calc = (float(pf_override) > 0) if pf_override is not None else employee.pf_enabled

    # Calculate breakdown
    breakdown = calculate_payslip_breakdown(
        annual_ctc,
        total_days if use_exact_gross else worked_days,
        total_days,
        pf_enabled_for_calc,
        location=employee.location,
        company=employee.company,
        month=None if use_exact_gross else month,
        year=None if use_exact_gross else year,
        travel_allowance=travel_allowance,
        tds_deduction=tds_deduction,
        arrears=arrears,
        incentives=incentives,
        reimbursement=reimbursement,
        payroll_config=payroll_config,
    )

    if existing_payslip is not None:
        payslip = existing_payslip
    else:
        payslip, _ = Payslip.objects.get_or_create(employee=employee, month=month_date)

    # Set payslip fields
    payslip.basic = breakdown["basic"]
    payslip.hra = breakdown["hra"]
    payslip.lta = breakdown["lta"]
    payslip.other_allowance = breakdown["other_allowance"]
    payslip.travel_allowance = breakdown["travel_allowance"]
    payslip.tds_deduction = breakdown["tds_deduction"]
    payslip.arrears = breakdown.get("arrears", arrears)
    payslip.incentives = breakdown.get("incentives", incentives)
    payslip.reimbursement = breakdown.get("reimbursement", reimbursement)

    # Map allowances
    payslip.conveyance_allowance = breakdown.get(
        "conveyance_allowance", breakdown.get("conveyance", breakdown.get("lta", 0.0))
    )
    payslip.special_allowance = breakdown.get("special_allowance", breakdown.get("other_allowance", 0.0))

    payslip.monthly_gross = breakdown["full_monthly_gross"]
    payslip.gross_salary = breakdown["gross_monthly"]

    if pf_override is not None:
        pf_val = float(pf_override)
        payslip.employee_pf = pf_val if pf_val > 0 else 0.0
        payslip.employer_pf = 0.0
    else:
        payslip.employee_pf = breakdown["employee_pf"]
        payslip.employer_pf = breakdown["employer_pf"]

    payslip.professional_tax = float(pt_override) if pt_override is not None else breakdown["professional_tax"]

    if net_pay_override is not None:
        payslip.net_salary = float(net_pay_override)
    elif pf_override is not None or pt_override is not None:
        negative_arrears = arrears if arrears < 0 else 0.0
        payslip.net_salary = round(
            float(payslip.gross_salary)
            - float(payslip.employee_pf)
            - float(payslip.employer_pf)
            - float(payslip.professional_tax)
            - float(payslip.tds_deduction or 0)
            + negative_arrears
        )
    else:
        payslip.net_salary = breakdown["net_salary"]

    payslip.worked_days = worked_days
    payslip.total_days = total_days if use_exact_gross else breakdown.get("display_days", total_days)
    payslip.is_draft = is_draft

    if not is_draft:
        # Generate branding and currency details for PDF context
        currency = "INR"
        currency_name = "Rupees"
        if employee.location:
            currency = employee.location.currency or "INR"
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
        tds_rounded = round(payslip.tds_deduction or 0)
        total_taxes_deductions_rounded = pt_rounded + tds_rounded + arrears_negative_rounded

        context = {
            "payslip": payslip,
            "company": employee.company,
            "branding": branding,
            "net_salary_words": num2words_flexible(round(payslip.net_salary or 0), currency_name),
            "currency": currency,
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
            "payable_units": f"{int(payslip.worked_days)} Days",
        }

        filename = f"payslip_{employee.badge_id}_{month_date.strftime('%b_%Y')}.pdf"
        pdf_content = render_to_pdf("employees/payslip_pdf.html", context)
        if pdf_content:
            payslip.pdf_file.save(filename, ContentFile(pdf_content), save=False)
        payslip.save()
    else:
        # Clear existing PDF files when generating draft
        payslip.pdf_file = None
        payslip.save()

    return payslip


def finalize_payslip_internal(payslip):
    """
    Core payroll finalization helper. Renders the PDF using values currently stored in the
    Payslip record, changes is_draft to False, and saves it.
    """
    employee = payslip.employee
    month_date = payslip.month

    # Generate branding and currency details for PDF context
    currency = "INR"
    currency_name = "Rupees"
    if employee.location:
        currency = employee.location.currency or "INR"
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
    tds_rounded = round(payslip.tds_deduction or 0)
    total_taxes_deductions_rounded = pt_rounded + tds_rounded + arrears_negative_rounded

    context = {
        "payslip": payslip,
        "company": employee.company,
        "branding": branding,
        "net_salary_words": num2words_flexible(round(payslip.net_salary or 0), currency_name),
        "currency": currency,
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
        "payable_units": f"{int(payslip.worked_days)} Days",
    }

    filename = f"payslip_{employee.badge_id}_{month_date.strftime('%b_%Y')}.pdf"
    save_pdf_to_model(payslip, "employees/payslip_pdf.html", context, filename)

    payslip.is_draft = False
    payslip.save()
    return payslip


@finance_manager_required
def process_draft_payroll(request):
    """Process Phase 1 bulk or individual draft payroll for a company or single employee with backend attendance count"""
    if request.method != "POST":
        return redirect("finance_portal:dashboard")

    company_id = request.POST.get("company_id", "all")
    month = int(request.POST.get("month"))
    year = int(request.POST.get("year"))
    employee_id = request.POST.get("employee_id")

    # Calculate range
    num_days = calendar.monthrange(year, month)[1]
    month_start = date(year, month, 1)
    month_end = date(year, month, num_days)

    if employee_id:
        employees = Employee.objects.filter(id=employee_id)
        if not employees.exists():
            messages.error(request, "Employee not found.")
            return redirect(f"/finance/?view=payroll&company={company_id}&month={month}&year={year}")
    else:
        # Filter employees
        employees = Employee.objects.filter(Q(date_of_joining__isnull=True) | Q(date_of_joining__lte=month_end)).filter(
            Q(is_active=True)
            | Q(employment_status="ACTIVE")
            | (Q(exit_date__isnull=False) & Q(exit_date__gte=month_start))
        )

        # Apply company filter
        target_companies = Company.objects.filter(is_active=True)
        if company_id and company_id != "all":
            employees = employees.filter(company_id=company_id)
            target_companies = target_companies.filter(id=company_id)

    if not employees.exists():
        messages.error(request, "No eligible employees found for the selected company/companies.")
        return redirect(f"/finance/?view=payroll&company={company_id}&month={month}&year={year}")

    from employees.models import Attendance

    employees_list = list(employees.select_related("user", "company", "location"))
    worked_days_map = {
        row["employee_id"]: row["worked"]
        for row in Attendance.objects.filter(
            employee__in=employees_list,
            date__year=year,
            date__month=month,
        )
        .filter(Q(clock_in__isnull=False) | Q(status__in=["PRESENT", "WFH", "ON_DUTY", "HYBRID"]))
        .values("employee_id")
        .annotate(worked=Count("id"))
    }

    processed_count = 0
    errors = []

    for emp in employees_list:
        try:
            worked_days = worked_days_map.get(emp.id, 0)

            # Default to total days if employee has no attendance records at all
            if worked_days == 0:
                worked_days = num_days

            # Generate Phase 1 draft payslip
            generate_payslip_internal(emp, month, year, worked_days=float(worked_days), is_draft=True)
            processed_count += 1
        except Exception as e:
            errors.append(f"Error for {emp.user.get_full_name()}: {str(e)}")

    # Audit log
    if employee_id:
        emp_obj = employees.first()
        comp_obj = emp_obj.company
        details = f"Processed Individual Phase 1 Draft payroll for {emp_obj.user.get_full_name()} ({emp_obj.badge_id}). Period: {month}/{year}."
        action_name = "INDIVIDUAL_PAYROLL_DRAFT"
        if errors:
            messages.error(request, f"Failed to generate draft for {emp_obj.user.get_full_name()}: {errors[0]}")
        else:
            messages.success(request, f"Successfully generated Phase 1 Draft for {emp_obj.user.get_full_name()}!")
    else:
        comp_name_str = "All Companies" if company_id == "all" else target_companies.first().name
        details = f"Processed Phase 1 Draft payroll for {comp_name_str}. Period: {month}/{year}. Total: {employees.count()}, Success: {processed_count}."
        action_name = "BULK_PAYROLL_DRAFT"
        comp_obj = None if company_id == "all" else target_companies.first()
        if errors:
            messages.warning(
                request, f"Draft payroll generated with some errors ({len(errors)} failed out of {employees.count()})."
            )
        else:
            messages.success(request, f"Successfully generated Phase 1 Draft payroll for {processed_count} employees!")

    FinanceAuditLog.objects.create(
        user=request.user,
        action=action_name,
        company=comp_obj,
        details=details,
        ip_address=get_client_ip(request),
    )

    return redirect(f"/finance/?view=payroll&company={company_id}&month={month}&year={year}")


@finance_manager_required
@csrf_exempt
def save_draft_payslip(request):
    """
    AJAX endpoint to update draft payslip fields dynamically.
    Recalculates net and gross based on edited values.
    Also saves annual_ctc back to the Employee if provided.
    """
    if request.method != "POST":
        return JsonResponse({"status": "error", "message": "Only POST requests allowed"}, status=405)

    try:
        data = json.loads(request.body)
        payslip_id = data.get("payslip_id")
        payslip = get_object_or_404(Payslip, id=payslip_id)

        # Update customizable fields
        payslip.worked_days = float(data.get("worked_days", payslip.worked_days))
        payslip.basic = float(data.get("basic", payslip.basic))
        payslip.hra = float(data.get("hra", payslip.hra))
        payslip.conveyance_allowance = float(data.get("conveyance_allowance", payslip.conveyance_allowance))
        payslip.special_allowance = float(data.get("special_allowance", payslip.special_allowance))
        payslip.employee_pf = float(data.get("employee_pf", payslip.employee_pf))
        payslip.employer_pf = float(data.get("employer_pf", payslip.employer_pf))
        payslip.professional_tax = float(data.get("professional_tax", payslip.professional_tax))

        if "travel_allowance" in data:
            payslip.travel_allowance = float(data["travel_allowance"])
        if "tds_deduction" in data:
            payslip.tds_deduction = float(data["tds_deduction"])
        if "arrears" in data:
            payslip.arrears = float(data["arrears"])
        if "incentives" in data:
            payslip.incentives = float(data["incentives"])
        if "reimbursement" in data:
            payslip.reimbursement = float(data["reimbursement"])

        # Dynamic salary calculations based on manual overrides
        positive_arrears = float(payslip.arrears) if float(payslip.arrears or 0) > 0 else 0.0
        if "gross_salary" in data:
            payslip.gross_salary = float(data["gross_salary"])
            payslip.monthly_gross = payslip.gross_salary
        else:
            payslip.gross_salary = (
                payslip.basic
                + payslip.hra
                + payslip.conveyance_allowance
                + payslip.special_allowance
                + float(payslip.travel_allowance or 0.0)
                + float(payslip.incentives or 0.0)
                + float(payslip.reimbursement or 0.0)
                + positive_arrears
            )
            payslip.monthly_gross = payslip.gross_salary

        if "net_salary" in data:
            payslip.net_salary = float(data["net_salary"])
        else:
            payslip.net_salary = (
                payslip.gross_salary
                - payslip.employee_pf
                - payslip.employer_pf
                - payslip.professional_tax
                - float(payslip.tds_deduction or 0.0)
                + (float(payslip.arrears or 0.0) if float(payslip.arrears or 0) < 0 else 0.0)
            )
        payslip.save()

        # Also save annual_ctc to Employee if provided
        new_ctc = data.get("annual_ctc")
        if new_ctc is not None:
            employee = payslip.employee
            employee.annual_ctc = float(new_ctc)
            employee.save(update_fields=["annual_ctc"])

        # Check if user requested to finalize immediately
        if data.get("finalize"):
            finalize_payslip_internal(payslip)
            FinanceAuditLog.objects.create(
                user=request.user,
                company=payslip.employee.company,
                action="INDIVIDUAL_PAYROLL_FINALIZE",
                details=f"Saved and finalized individual payslip for {payslip.employee.user.get_full_name()} ({payslip.month.strftime('%b %Y')}). Net: {payslip.net_salary}.",
                ip_address=get_client_ip(request),
            )
            return JsonResponse(
                {
                    "status": "success",
                    "finalized": True,
                    "net_salary": payslip.net_salary,
                    "gross_salary": payslip.gross_salary,
                    "message": "Payslip submitted and finalized successfully!",
                }
            )

        # Log change to security audit log
        FinanceAuditLog.objects.create(
            user=request.user,
            company=payslip.employee.company,
            action="EDIT_DRAFT_PAYSLIP",
            details=f"Manually edited draft payslip for {payslip.employee.user.get_full_name()} ({payslip.month.strftime('%b %Y')}). Net: {payslip.net_salary}.",
            ip_address=get_client_ip(request),
        )

        return JsonResponse(
            {
                "status": "success",
                "net_salary": payslip.net_salary,
                "gross_salary": payslip.gross_salary,
                "message": "Draft saved successfully!",
            }
        )

    except Exception as e:
        return JsonResponse({"status": "error", "message": str(e)}, status=400)


@finance_manager_required
def finalize_single_payslip(request, payslip_id):
    """Finalize a single draft payslip, render official PDF, and save."""
    if request.method != "POST":
        return redirect("finance_portal:dashboard")

    payslip = get_object_or_404(Payslip, id=payslip_id)
    company_id = request.POST.get("company_id", payslip.employee.company_id if payslip.employee.company else "all")
    month = int(request.POST.get("month", payslip.month.month))
    year = int(request.POST.get("year", payslip.month.year))
    auto_send_email = request.POST.get("auto_send_email") == "on"

    try:
        finalize_payslip_internal(payslip)
        if auto_send_email:
            send_payslip_email(payslip)

        FinanceAuditLog.objects.create(
            user=request.user,
            action="INDIVIDUAL_PAYROLL_FINALIZE",
            company=payslip.employee.company,
            details=f"Finalized individual payslip for {payslip.employee.user.get_full_name()} ({payslip.employee.badge_id}). Period: {month}/{year}. Net: {payslip.net_salary}.",
            ip_address=get_client_ip(request),
        )

        messages.success(
            request, f"Successfully finalized and submitted payslip for {payslip.employee.user.get_full_name()}!"
        )
    except Exception as e:
        messages.error(request, f"Failed to finalize payslip: {str(e)}")

    return redirect(f"/finance/?view=payroll&company={company_id}&month={month}&year={year}")


@finance_manager_required
@csrf_exempt
def update_employee_ctc(request):
    """
    AJAX endpoint: given an employee_id and new annual_ctc,
    recalculates the full payslip breakdown and returns all component values
    so the frontend can auto-populate the Edit Draft form fields.
    Also persists annual_ctc on the Employee record.
    """
    if request.method != "POST":
        return JsonResponse({"status": "error", "message": "Only POST allowed"}, status=405)

    try:
        data = json.loads(request.body)
        payslip_id = data.get("payslip_id")
        new_ctc = float(data.get("annual_ctc", 0))
        payslip = get_object_or_404(Payslip, id=payslip_id)
        employee = payslip.employee

        if new_ctc <= 0:
            return JsonResponse({"status": "error", "message": "CTC must be a positive number"}, status=400)

        # Save CTC on employee
        employee.annual_ctc = new_ctc
        employee.save(update_fields=["annual_ctc"])

        # Recalculate breakdown using existing worked_days
        worked_days = float(payslip.worked_days or 30)
        month_obj = payslip.month  # date(year, month, 1)
        total_days = calendar.monthrange(month_obj.year, month_obj.month)[1]

        breakdown = calculate_payslip_breakdown(
            new_ctc,
            worked_days,
            total_days,
            employee.pf_enabled,
            location=employee.location,
            company=employee.company,
            month=month_obj.month,
            year=month_obj.year,
        )

        conveyance = breakdown.get("conveyance_allowance", breakdown.get("conveyance", breakdown.get("lta", 0.0)))
        special = breakdown.get("special_allowance", breakdown.get("other_allowance", 0.0))

        basic = breakdown["basic"]
        hra = breakdown["hra"]
        employee_pf = breakdown["employee_pf"]
        employer_pf = breakdown["employer_pf"]
        professional_tax = breakdown["professional_tax"]
        gross = breakdown["gross_monthly"]
        net = breakdown["net_salary"]
        monthly_gross = breakdown["full_monthly_gross"]

        # Update payslip with recalculated values
        payslip.basic = basic
        payslip.hra = hra
        payslip.conveyance_allowance = conveyance
        payslip.special_allowance = special
        payslip.employee_pf = employee_pf
        payslip.employer_pf = employer_pf
        payslip.professional_tax = professional_tax
        payslip.gross_salary = gross
        payslip.monthly_gross = monthly_gross
        payslip.net_salary = net
        payslip.save()

        # Audit log
        FinanceAuditLog.objects.create(
            user=request.user,
            company=employee.company,
            action="UPDATE_CTC",
            details=f"CTC updated for {employee.user.get_full_name()} to {new_ctc} ({month_obj.strftime('%b %Y')}). Recalculated Net: {net}.",
            ip_address=get_client_ip(request),
        )

        return JsonResponse(
            {
                "status": "success",
                "annual_ctc": new_ctc,
                "monthly_gross": round(new_ctc / 12, 2),
                "basic": round(basic, 2),
                "hra": round(hra, 2),
                "conveyance": round(conveyance, 2),
                "special": round(special, 2),
                "employee_pf": round(employee_pf, 2),
                "employer_pf": round(employer_pf, 2),
                "professional_tax": round(professional_tax, 2),
                "gross": round(gross, 2),
                "net": round(net, 2),
            }
        )

    except Exception as e:
        return JsonResponse({"status": "error", "message": str(e)}, status=400)


@finance_manager_required
def process_bulk_payroll(request):
    """Process bulk payroll or finalize existing Phase 1 drafts for a company or all companies"""
    if request.method != "POST":
        return redirect("finance_portal:dashboard")

    company_id = request.POST.get("company_id", "all")
    month = int(request.POST.get("month"))
    year = int(request.POST.get("year"))
    auto_send_email = request.POST.get("auto_send_email") == "on"

    # Calculate range
    num_days = calendar.monthrange(year, month)[1]
    month_start = date(year, month, 1)
    month_end = date(year, month, num_days)

    # Filter employees
    employees = Employee.objects.filter(Q(date_of_joining__isnull=True) | Q(date_of_joining__lte=month_end)).filter(
        Q(is_active=True) | Q(employment_status="ACTIVE") | (Q(exit_date__isnull=False) & Q(exit_date__gte=month_start))
    )

    # Apply company filter
    target_companies = Company.objects.filter(is_active=True)
    if company_id and company_id != "all":
        employees = employees.filter(company_id=company_id)
        target_companies = target_companies.filter(id=company_id)

    if not employees.exists():
        messages.error(request, "No eligible employees found for the selected company/companies.")
        return redirect(f"/finance/?view=payroll&company={company_id}&month={month}&year={year}")

    # Check for existing draft payslips for this employee subset and period
    draft_payslips = Payslip.objects.filter(employee__in=employees, month__month=month, month__year=year, is_draft=True)

    if draft_payslips.exists():
        # Phase 2: Finalize drafts
        processed_count = 0
        total_amount = 0.0
        errors = []

        batch = PayrollBatch.objects.create(
            month=month,
            year=year,
            status="PROCESSING",
            total_employees=draft_payslips.count(),
            processed_employees=0,
            total_amount=0.0,
            created_by=request.user,
        )
        batch.companies.add(*target_companies)

        for slip in draft_payslips:
            try:
                # Finalize draft (saves is_draft=False and renders PDF)
                finalize_payslip_internal(slip)

                # Send email if auto-send requested
                if auto_send_email:
                    send_payslip_email(slip)

                processed_count += 1
                if slip.net_salary:
                    total_amount += float(slip.net_salary)

                batch.processed_employees = processed_count
                batch.total_amount = total_amount
                batch.save()
            except Exception as e:
                errors.append(f"Error finalizing draft for {slip.employee.user.get_full_name()}: {str(e)}")

        if errors and processed_count == 0:
            batch.status = "FAILED"
        else:
            batch.status = "COMPLETED"
        batch.save()

        # Audit log
        company_log = None if company_id == "all" else target_companies.first()
        comp_name_str = "All Companies" if company_id == "all" else target_companies.first().name
        details = f"Finalized bulk payroll from drafts for {comp_name_str}. Period: {month}/{year}. Processed: {processed_count}/{batch.total_employees}."
        if errors:
            details += f" Errors: {len(errors)}"

        FinanceAuditLog.objects.create(
            user=request.user,
            action="BULK_PAYROLL_FINALIZE",
            company=company_log,
            details=details,
            ip_address=get_client_ip(request),
        )

        if errors:
            messages.warning(request, f"Payroll finalized with some errors ({len(errors)} failed).")
        else:
            messages.success(request, f"Successfully finalized and sent payroll for {processed_count} employees!")

        return redirect(f"/finance/?view=payroll&company={company_id}&month={month}&year={year}")

    # Fallback to direct bulk process if no drafts exist
    # Create the Batch record
    batch = PayrollBatch.objects.create(
        month=month,
        year=year,
        status="PROCESSING",
        total_employees=employees.count(),
        processed_employees=0,
        total_amount=0.0,
        created_by=request.user,
    )
    batch.companies.add(*target_companies)

    processed_count = 0
    total_amount = 0.0
    errors = []

    for emp in employees:
        try:
            # Generate payslip
            payslip = generate_payslip_internal(emp, month, year)

            # Send email if requested
            if auto_send_email:
                send_payslip_email(payslip)

            processed_count += 1
            if payslip.net_salary:
                total_amount += float(payslip.net_salary)

            # Update batch progress
            batch.processed_employees = processed_count
            batch.total_amount = total_amount
            batch.save()

        except Exception as e:
            errors.append(f"Error for {emp.user.get_full_name()}: {str(e)}")

    # Finalize batch
    if errors and processed_count == 0:
        batch.status = "FAILED"
    else:
        batch.status = "COMPLETED"
    batch.save()

    # Audit log
    company_log = None if company_id == "all" else target_companies.first()
    comp_name_str = "All Companies" if company_id == "all" else target_companies.first().name
    details = f"Processed bulk payroll for {comp_name_str}. Period: {month}/{year}. Total Employees: {batch.total_employees}, Processed: {processed_count}, Net Payroll: {total_amount:.2f}."
    if errors:
        details += f" Errors encountered: {len(errors)}"

    FinanceAuditLog.objects.create(
        user=request.user,
        action="BULK_PAYROLL_PROCESS",
        company=company_log,
        details=details,
        ip_address=get_client_ip(request),
    )

    if errors:
        messages.warning(
            request, f"Payroll batch processed with some errors ({len(errors)} failed out of {batch.total_employees})."
        )
    else:
        messages.success(request, f"Successfully processed payroll batch for {processed_count} employees!")

    return redirect(f"/finance/?view=payroll&company={company_id}&month={month}&year={year}")


@finance_manager_required
def send_single_payslip_email_view(request, payslip_id):
    """View to email a single generated payslip manually from the dashboard"""
    payslip = get_object_or_404(Payslip, id=payslip_id)
    if not payslip.pdf_file:
        # Generate the PDF if it's missing for some reason
        try:
            generate_payslip_internal(payslip.employee, payslip.month.month, payslip.month.year)
            payslip.refresh_from_db()
        except Exception as e:
            return JsonResponse({"status": "error", "message": f"Could not generate PDF: {str(e)}"}, status=500)

    success = send_payslip_email(payslip)

    # Audit log
    FinanceAuditLog.objects.create(
        user=request.user,
        action="SEND_SINGLE_PAYSLIP",
        company=payslip.employee.company,
        details=f"Emailed payslip to {payslip.employee.user.get_full_name()} for {payslip.month.strftime('%B %Y')}.",
        ip_address=get_client_ip(request),
    )

    if success:
        if request.headers.get("x-requested-with") == "XMLHttpRequest" or request.GET.get("ajax"):
            return JsonResponse({"status": "success", "message": "Email sent successfully!"})
        messages.success(request, f"Payslip successfully emailed to {payslip.employee.user.get_full_name()}!")
    else:
        if request.headers.get("x-requested-with") == "XMLHttpRequest" or request.GET.get("ajax"):
            return JsonResponse({"status": "error", "message": "Failed to send email. Check logs."}, status=500)
        messages.error(
            request, f"Failed to send email to {payslip.employee.user.get_full_name()}. Please check configuration."
        )

    return redirect(
        f"/finance/?company={payslip.employee.company.id}&month={payslip.month.month}&year={payslip.month.year}"
    )


@finance_manager_required
def process_bulk_excel_upload(request):
    """
    Process cross-company or single-company payroll via Excel upload.
    Matches active employees by badge number, calculates breakdown,
    saves PDF payslips, and optionally dispatches payslips to user emails immediately.
    """
    if request.method != "POST":
        return redirect("finance_portal:dashboard")

    import openpyxl

    excel_file = request.FILES.get("excel_file")
    if not excel_file:
        messages.error(request, "Please upload a valid Excel file.")
        return redirect("finance_portal:dashboard")

    company_id = request.POST.get("company_id", "all")
    month = int(request.POST.get("month", date.today().month))
    year = int(request.POST.get("year", date.today().year))
    auto_send_email = request.POST.get("auto_send_email") == "on"

    wb = None
    try:
        wb = openpyxl.load_workbook(excel_file, read_only=True, data_only=True)
        ws = wb.active

        # Detect whether headers are in Row 1 or Row 2 (Row 1 may be a title banner or the header row)
        row1 = list(ws.iter_rows(min_row=1, max_row=1, values_only=True))[0]
        row2 = list(ws.iter_rows(min_row=2, max_row=2, values_only=True))[0]

        def _looks_like_header(r):
            if not r:
                return False
            joined = " ".join(str(v).strip().lower() for v in r if v is not None)
            return any(t in joined for t in ["employee", "badge", "gross", "payable"])

        if _looks_like_header(row1):
            header_row = row1
            start_row = 2
        elif row2 and any(row2):
            header_row = row2
            start_row = 3
        else:
            header_row = row1
            start_row = 2

        header_map = {}
        for idx, value in enumerate(header_row):
            if value:
                header_map[str(value).strip().lower()] = idx

        # Support flexible / alternative names without overwriting Employee Number with Employee Name
        badge_key = "employee number" if "employee number" in header_map else None
        gross_key = "monthly earned gross" if "monthly earned gross" in header_map else None
        days_key = (
            "no of payable units (days / hours / units)"
            if "no of payable units (days / hours / units)" in header_map
            else None
        )

        for key in header_map:
            if (
                not badge_key
                and "name" not in key
                and any(term in key for term in ["employee", "badge", "id", "number", "emp"])
            ):
                badge_key = key
            if not gross_key and any(term in key for term in ["gross", "amount", "salary", "ctc", "earned"]):
                gross_key = key
            if not days_key and any(term in key for term in ["day", "hour", "unit", "payable", "worked"]):
                days_key = key

        # Fill standard defaults if not matched
        if not badge_key:
            badge_key = "employee number"
        if not gross_key:
            gross_key = "monthly earned gross"
        if not days_key:
            days_key = "no of payable units (days / hours / units)"

        # Validate critical headers exist
        missing = []
        for col in [badge_key, gross_key]:
            if col not in header_map:
                missing.append(col)
        if missing:
            messages.error(
                request,
                "Could not find required columns in your file. Ensure headers for employee number/badge ID and gross salary are present.",
            )
            return redirect("finance_portal:dashboard")

        def _parse_optional_float(row_data, col_name):
            idx = header_map.get(col_name)
            if idx is None or idx >= len(row_data):
                return None
            val = row_data[idx]
            if val is None or str(val).strip() == "":
                return None
            try:
                return float(str(val).replace(",", "").strip())
            except (TypeError, ValueError):
                return None

        has_pf_col = "pf employee" in header_map

        # Collect valid rows from Excel first so HTTP request returns immediately
        parsed_rows = []
        for row in ws.iter_rows(min_row=start_row, values_only=True):
            if len(row) <= max(header_map[badge_key], header_map[gross_key]):
                continue

            badge_val = row[header_map[badge_key]]
            gross_val = row[header_map[gross_key]]
            if badge_val is None or gross_val is None:
                continue

            badge_id = str(badge_val).strip()
            days_val = row[header_map[days_key]] if days_key in header_map else None
            if not badge_id:
                continue

            try:
                monthly_gross = float(str(gross_val).replace(",", "").strip())
                worked_days = float(days_val) if days_val is not None else None
            except (TypeError, ValueError):
                parsed_rows.append({"badge_id": badge_id, "monthly_gross": None})
                continue

            pf_val = _parse_optional_float(row, "pf employee")
            if has_pf_col and pf_val is None:
                pf_val = 0.0

            parsed_rows.append(
                {
                    "badge_id": badge_id,
                    "monthly_gross": monthly_gross,
                    "worked_days": worked_days,
                    "net_pay": _parse_optional_float(row, "net pay"),
                    "pf_employee": pf_val if has_pf_col else None,
                    "professional_tax": _parse_optional_float(row, "professional tax"),
                    "incentives": _parse_optional_float(row, "incentives") or 0.0,
                    "reimbursement": _parse_optional_float(row, "reimbursement") or 0.0,
                    "arrears": _parse_optional_float(row, "arrears") or 0.0,
                    "tds_deduction": _parse_optional_float(row, "incometax") or 0.0,
                }
            )

        if not parsed_rows:
            messages.warning(request, "No valid employee rows found in the uploaded Excel file.")
            return redirect(f"/finance/?view=payroll&company={company_id}&month={month}&year={year}")

        # Initialize PayrollBatch
        batch = PayrollBatch.objects.create(
            month=month,
            year=year,
            total_employees=len(parsed_rows),
            processed_employees=0,
            total_amount=0.0,
            status="PROCESSING",
            created_by=request.user,
        )
        selected_company_id = None
        if company_id != "all":
            selected_company = Company.objects.get(id=company_id)
            selected_company_id = selected_company.id
            batch.companies.add(selected_company)

        user_id = request.user.id
        client_ip = get_client_ip(request)

        def _run_bulk_excel_worker():
            from concurrent.futures import ThreadPoolExecutor, as_completed

            from django.db import connections

            success_count = 0
            error_count = 0
            total_amount = 0.0
            generated_payslips = []

            try:
                # 1. Bulk pre-fetch employees, payroll configs, and existing payslips in 3 queries
                valid_badge_ids = {item["badge_id"] for item in parsed_rows if item["monthly_gross"] is not None}
                emp_qs = Employee.objects.filter(badge_id__in=valid_badge_ids, is_active=True).select_related(
                    "user", "company", "location"
                )
                if company_id != "all":
                    emp_qs = emp_qs.filter(company_id=company_id)

                employee_map = {}
                for emp in emp_qs:
                    if emp.badge_id not in employee_map:
                        employee_map[emp.badge_id] = emp

                company_ids = {emp.company_id for emp in employee_map.values() if emp.company_id}
                config_map = {
                    cfg.company_id: cfg for cfg in PayrollConfiguration.objects.filter(company_id__in=company_ids)
                }

                month_date = date(year, month, 1)
                existing_payslip_map = {
                    p.employee_id: p
                    for p in Payslip.objects.filter(
                        employee_id__in=[emp.id for emp in employee_map.values()],
                        month=month_date,
                    )
                }

                def _process_single_row(item):
                    try:
                        badge_id = item["badge_id"]
                        monthly_gross = item["monthly_gross"]
                        if monthly_gross is None:
                            return None

                        employee = employee_map.get(badge_id)
                        if not employee:
                            return None

                        use_exact = item["net_pay"] is not None or item["pf_employee"] is not None
                        payslip = generate_payslip_internal(
                            employee=employee,
                            month=month,
                            year=year,
                            worked_days=item["worked_days"],
                            monthly_gross=monthly_gross,
                            tds_deduction=item["tds_deduction"],
                            arrears=item["arrears"],
                            incentives=item["incentives"],
                            reimbursement=item["reimbursement"],
                            net_pay_override=item["net_pay"],
                            pf_override=item["pf_employee"],
                            pt_override=item["professional_tax"],
                            use_exact_gross=use_exact,
                            existing_payslip=existing_payslip_map.get(employee.id),
                            payroll_config=config_map.get(employee.company_id),
                        )
                        return payslip
                    except Exception:
                        import traceback

                        traceback.print_exc()
                        return None
                    finally:
                        connections.close_all()

                # SQLite does not handle concurrent writes well; PostgreSQL/MySQL scales with a thread pool
                db_engine = settings.DATABASES.get("default", {}).get("ENGINE", "")
                max_workers = 1 if "sqlite" in db_engine else 6

                with ThreadPoolExecutor(max_workers=max_workers) as executor:
                    futures = [executor.submit(_process_single_row, item) for item in parsed_rows]
                    for future in as_completed(futures):
                        payslip = future.result()
                        if payslip is not None:
                            success_count += 1
                            total_amount += float(payslip.net_salary or 0.0)
                            generated_payslips.append(payslip)
                        else:
                            error_count += 1

                # 2. Batch email sending using 1 shared SMTP connection per company
                if auto_send_email and generated_payslips:
                    slips_by_company = {}
                    for slip in generated_payslips:
                        slips_by_company.setdefault(slip.employee.company_id, []).append(slip)

                    for comp_slips in slips_by_company.values():
                        company = comp_slips[0].employee.company
                        conn = get_company_email_connection(company) if company.hr_email else get_hr_email_connection()
                        try:
                            conn.open()
                            for slip in comp_slips:
                                send_payslip_email(slip, connection=conn)
                        except Exception:
                            import traceback

                            traceback.print_exc()
                        finally:
                            with contextlib.suppress(Exception):
                                conn.close()

                batch_obj = PayrollBatch.objects.get(id=batch.id)
                batch_obj.total_employees = success_count + error_count
                batch_obj.processed_employees = success_count
                batch_obj.total_amount = total_amount
                batch_obj.status = "COMPLETED" if success_count > 0 else "FAILED"
                batch_obj.save()

                FinanceAuditLog.objects.create(
                    user_id=user_id,
                    company_id=selected_company_id,
                    action="EXCEL_BULK_PAYROLL",
                    ip_address=client_ip,
                    details=(
                        f"Processed Excel bulk upload in background. "
                        f"Processed: {success_count}, Errors/Mismatches: {error_count}. Batch ID: {batch_obj.batch_id}."
                    ),
                )
            except Exception:
                import traceback

                traceback.print_exc()
                PayrollBatch.objects.filter(id=batch.id).update(status="FAILED")
            finally:
                connections.close_all()

        import threading

        worker = threading.Thread(target=_run_bulk_excel_worker, daemon=True)
        worker.start()

        messages.success(
            request,
            f"Processing {len(parsed_rows)} payslips in the background (Batch {batch.batch_id}). "
            "Refresh in a few seconds to view the generated payslips.",
        )

    except Exception as e:
        import traceback

        traceback.print_exc()
        messages.error(request, f"Failed to read or parse Excel file: {str(e)}")
    finally:
        if wb is not None:
            with contextlib.suppress(Exception):
                wb.close()

    return redirect(f"/finance/?view=payroll&company={company_id}&month={month}&year={year}")


@finance_manager_required
def preview_draft_payslip(request, payslip_id):
    """
    Dynamically renders and streams an on-the-fly PDF preview of a draft or final payslip.
    """
    from django.http import Http404, HttpResponse

    from core.utils import render_to_pdf

    try:
        payslip = Payslip.objects.get(pk=payslip_id)
    except Payslip.DoesNotExist:
        raise Http404("Payslip not found.")

    employee = payslip.employee

    # Generate branding and currency details for PDF context
    currency = "INR"
    currency_name = "Rupees"
    if employee.location:
        currency = employee.location.currency or "INR"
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
    tds_rounded = round(payslip.tds_deduction or 0)
    total_taxes_deductions_rounded = pt_rounded + tds_rounded + arrears_negative_rounded

    context = {
        "payslip": payslip,
        "company": employee.company,
        "branding": branding,
        "net_salary_words": num2words_flexible(round(payslip.net_salary or 0), currency_name),
        "currency": currency,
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
        "payable_units": f"{int(payslip.worked_days)} Days",
    }

    pdf_content = render_to_pdf("employees/payslip_pdf.html", context)
    if pdf_content:
        response = HttpResponse(pdf_content, content_type="application/pdf")
        response["Content-Disposition"] = f'inline; filename="draft_payslip_{payslip.id}.pdf"'
        return response
    else:
        return HttpResponse("Error generating draft preview PDF.", status=500)


@finance_manager_required
@csrf_exempt
def recalculate_components(request):
    """
    AJAX endpoint called when Annual CTC or Worked Days change.
    Recalculates the full payslip breakdown using the new/current CTC and worked days,
    updates the draft payslip record in the database, and returns all recalculated components.
    """
    if request.method != "POST":
        return JsonResponse({"status": "error", "message": "Only POST allowed"}, status=405)

    try:
        data = json.loads(request.body)
        payslip_id = data.get("payslip_id")
        payslip = get_object_or_404(Payslip, id=payslip_id)
        employee = payslip.employee

        # If annual_ctc is passed, update it on the employee
        new_ctc_val = data.get("annual_ctc")
        if new_ctc_val is not None:
            new_ctc = float(new_ctc_val)
            employee.annual_ctc = new_ctc
            employee.save(update_fields=["annual_ctc"])
        else:
            new_ctc = float(employee.annual_ctc or 0.0)

        # Update worked_days
        new_worked_days_val = data.get("worked_days")
        if new_worked_days_val is not None:
            worked_days = float(new_worked_days_val)
            payslip.worked_days = worked_days
            payslip.save(update_fields=["worked_days"])
        else:
            worked_days = float(payslip.worked_days or 0.0)

        # Allow frontend to override pf_enabled per-draft (falls back to employee setting)
        pf_enabled_override = data.get("pf_enabled")
        if pf_enabled_override is not None:
            pf_enabled = bool(pf_enabled_override)
            # Persist the override to the employee record so subsequent reloads are consistent
            if employee.pf_enabled != pf_enabled:
                employee.pf_enabled = pf_enabled
                employee.save(update_fields=["pf_enabled"])
        else:
            pf_enabled = employee.pf_enabled

        # Perform recalculation
        month_obj = payslip.month
        total_days = calendar.monthrange(month_obj.year, month_obj.month)[1]

        breakdown = calculate_payslip_breakdown(
            new_ctc,
            worked_days,
            total_days,
            pf_enabled,
            location=employee.location,
            company=employee.company,
            month=month_obj.month,
            year=month_obj.year,
        )

        conveyance = breakdown.get("conveyance_allowance", breakdown.get("conveyance", breakdown.get("lta", 0.0)))
        special = breakdown.get("special_allowance", breakdown.get("other_allowance", 0.0))

        basic = breakdown["basic"]
        hra = breakdown["hra"]
        employee_pf = breakdown["employee_pf"]
        employer_pf = breakdown["employer_pf"]
        professional_tax = breakdown["professional_tax"]
        gross = breakdown["gross_monthly"]
        net = breakdown["net_salary"]
        monthly_gross = breakdown["full_monthly_gross"]

        # Update travel_allowance & tds_deduction & arrears if passed or keep existing
        travel_allowance_val = data.get("travel_allowance")
        if travel_allowance_val is not None:
            payslip.travel_allowance = float(travel_allowance_val)

        tds_deduction_val = data.get("tds_deduction")
        if tds_deduction_val is not None:
            payslip.tds_deduction = float(tds_deduction_val)

        arrears_val = data.get("arrears")
        if arrears_val is not None:
            payslip.arrears = float(arrears_val)

        incentives_val = data.get("incentives")
        if incentives_val is not None:
            payslip.incentives = float(incentives_val)

        reimbursement_val = data.get("reimbursement")
        if reimbursement_val is not None:
            payslip.reimbursement = float(reimbursement_val)

        travel_allowance = float(payslip.travel_allowance or 0.0)
        tds_deduction = float(payslip.tds_deduction or 0.0)
        arrears = float(payslip.arrears or 0.0)
        incentives = float(payslip.incentives or 0.0)
        reimbursement = float(payslip.reimbursement or 0.0)
        positive_arrears = arrears if arrears > 0 else 0.0

        # Update payslip with recalculated values
        payslip.basic = basic
        payslip.hra = hra
        payslip.conveyance_allowance = conveyance
        payslip.special_allowance = special
        payslip.employee_pf = employee_pf
        payslip.employer_pf = employer_pf
        payslip.professional_tax = professional_tax
        payslip.gross_salary = gross + travel_allowance + positive_arrears + incentives + reimbursement
        payslip.monthly_gross = monthly_gross + travel_allowance + positive_arrears + incentives + reimbursement
        payslip.net_salary = net + travel_allowance + arrears + incentives + reimbursement - tds_deduction
        payslip.save()

        # Audit log
        FinanceAuditLog.objects.create(
            user=request.user,
            company=employee.company,
            action="RECALCULATE_DRAFT",
            details=f"Recalculated draft payslip for {employee.user.get_full_name()} (CTC: {new_ctc}, Worked Days: {worked_days}). Net: {payslip.net_salary}.",
            ip_address=get_client_ip(request),
        )

        return JsonResponse(
            {
                "status": "success",
                "annual_ctc": new_ctc,
                "worked_days": worked_days,
                "monthly_gross": round(new_ctc / 12, 2),
                "basic": round(basic, 2),
                "hra": round(hra, 2),
                "conveyance": round(conveyance, 2),
                "special": round(special, 2),
                "employee_pf": round(employee_pf, 2),
                "employer_pf": round(employer_pf, 2),
                "professional_tax": round(professional_tax, 2),
                "gross": round(payslip.gross_salary, 2),
                "net": round(payslip.net_salary, 2),
                "travel_allowance": round(travel_allowance, 2),
                "tds_deduction": round(tds_deduction, 2),
                "arrears": round(arrears, 2),
                "incentives": round(incentives, 2),
                "reimbursement": round(reimbursement, 2),
                "pf_enabled": pf_enabled,
            }
        )

    except Exception as e:
        return JsonResponse({"status": "error", "message": str(e)}, status=400)


@finance_manager_required
def company_payroll_settings(request, company_id):
    """
    Configure statutory rules, salary component mapping, and per-location PT slabs
    specifically for the given company_id. Accessible by finance managers.
    """
    from companies.models import LocationProfessionalTax, PayrollConfiguration

    company = get_object_or_404(Company, id=company_id)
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

        # Log change to security audit log
        FinanceAuditLog.objects.create(
            user=request.user,
            company=company,
            action="UPDATE_PAYROLL_CONFIG",
            details=f"Updated payroll configuration for {company.name}.",
            ip_address=get_client_ip(request),
        )

        messages.success(request, f"Payroll configuration for {company.name} updated successfully.")
        return redirect(f"/finance/?company={company.id}")

    return render(
        request,
        "core/payroll_settings.html",
        {
            "config": config,
            "company": company,
            "location_pt_configs": location_pt_configs,
        },
    )


@finance_manager_required
def search_employees_finance(request):
    """API endpoint for searching employees within the finance portal scope"""
    query = request.GET.get("q", "").strip()
    company_id = request.GET.get("company", "all")

    month_val = request.GET.get("month")
    year_val = request.GET.get("year")

    if not query or len(query) < 1:
        return JsonResponse({"employees": [], "debug": "Query too short"})

    employees = Employee.objects.all()
    if company_id and company_id != "all":
        employees = employees.filter(company_id=company_id)

    for term in query.split():
        employees = employees.filter(
            Q(user__first_name__icontains=term) | Q(user__last_name__icontains=term) | Q(badge_id__icontains=term)
        )
    employees = employees.select_related("user", "location", "company")[:15]

    results = []
    for emp in employees:
        has_payslip = False
        saved_worked_days = None
        saved_travel_allowance = 0.0
        saved_tds_deduction = 0.0
        saved_arrears = 0.0
        saved_arrears_type = "+"
        saved_incentives = 0.0
        saved_reimbursement = 0.0
        if month_val and year_val:
            try:
                from datetime import date

                payslip_date = date(int(year_val), int(month_val), 1)
                payslip = Payslip.objects.filter(employee=emp, month=payslip_date).first()
                if payslip:
                    has_payslip = True
                    saved_worked_days = float(payslip.worked_days) if payslip.worked_days is not None else None
                    saved_travel_allowance = float(payslip.travel_allowance or 0.0)
                    saved_tds_deduction = float(payslip.tds_deduction or 0.0)
                    saved_incentives = float(payslip.incentives or 0.0)
                    saved_reimbursement = float(payslip.reimbursement or 0.0)
                    raw_arr = float(payslip.arrears or 0.0)
                    if raw_arr < 0:
                        saved_arrears_type = "-"
                        saved_arrears = abs(raw_arr)
                    else:
                        saved_arrears_type = "+"
                        saved_arrears = raw_arr
            except (ValueError, TypeError):
                pass

        result = {
            "id": emp.id,
            "name": emp.user.get_full_name() or "No Name",
            "employee_id": emp.badge_id or f"EMP-{emp.id}",
            "department": emp.department or "N/A",
            "location": emp.location.name if emp.location else "N/A",
            "designation": emp.designation or "N/A",
            "email": emp.user.email,
            "phone": emp.mobile_number or "N/A",
            "status": emp.employment_status,
            "exit_date": emp.exit_date.strftime("%Y-%m-%d") if emp.exit_date else None,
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
            "has_payslip": has_payslip,
            "saved_worked_days": saved_worked_days,
            "saved_travel_allowance": saved_travel_allowance,
            "saved_tds_deduction": saved_tds_deduction,
            "saved_arrears": saved_arrears,
            "saved_arrears_type": saved_arrears_type,
            "saved_incentives": saved_incentives,
            "saved_reimbursement": saved_reimbursement,
        }
        results.append(result)

    return JsonResponse({"employees": results, "count": len(results)})


@finance_manager_required
@csrf_exempt
def calculate_payslip_preview(request):
    """API to calculate payslip breakdown without saving in the finance portal"""
    if request.method == "POST":
        try:
            data = json.loads(request.body)
            employee_id = data.get("employee_id")
            annual_ctc = data.get("annual_ctc")
            worked_days = data.get("worked_days")
            month = int(data.get("month"))
            year = int(data.get("year"))
            pf_enabled = data.get("pf_enabled")
            travel_allowance = float(data.get("travel_allowance", 0.0) or 0.0)
            tds_deduction = float(data.get("tds_deduction", 0.0) or 0.0)
            raw_arrears = float(data.get("arrears", 0.0) or 0.0)
            arrears_type = str(data.get("arrears_type", "+")).strip().lower()
            arrears = -abs(raw_arrears) if arrears_type in ["-", "minus"] or raw_arrears < 0 else abs(raw_arrears)
            incentives = float(data.get("incentives", 0.0) or 0.0)
            reimbursement = float(data.get("reimbursement", 0.0) or 0.0)

            # A finance manager can manage any employee in the active companies
            employee = get_object_or_404(Employee, id=employee_id)
            if pf_enabled is None:
                pf_enabled = employee.pf_enabled

            total_days = calendar.monthrange(year, month)[1]

            breakdown = calculate_payslip_breakdown(
                annual_ctc,
                worked_days,
                total_days,
                pf_enabled,
                location=employee.location,
                company=employee.company,
                month=month,
                year=year,
                travel_allowance=travel_allowance,
                tds_deduction=tds_deduction,
                arrears=arrears,
                incentives=incentives,
                reimbursement=reimbursement,
            )
            return JsonResponse({"status": "success", "breakdown": breakdown})
        except Exception as e:
            return JsonResponse({"status": "error", "message": str(e)}, status=400)
    return JsonResponse({"status": "error", "message": "Invalid method"}, status=405)


@finance_manager_required
def process_single_payroll(request):
    """Process single employee payroll from the calculator (generates draft payslip)"""
    if request.method != "POST":
        return redirect("finance_portal:dashboard")

    employee_id = request.POST.get("employee_id")
    annual_ctc = request.POST.get("annual_ctc")
    worked_days = float(request.POST.get("worked_days") or 0)
    month = int(request.POST.get("month"))
    year = int(request.POST.get("year"))
    pf_enabled = request.POST.get("pf_enabled") == "on"
    travel_allowance = 0.0
    if request.POST.get("travel_allowance_enabled") == "on":
        travel_allowance = float(request.POST.get("travel_allowance") or 0.0)
    tds_deduction = 0.0
    if request.POST.get("tds_deduction_enabled") == "on":
        tds_deduction = float(request.POST.get("tds_deduction") or 0.0)
    arrears = 0.0
    if request.POST.get("arrears_enabled") == "on":
        raw_arrears = float(request.POST.get("arrears") or 0.0)
        arrears_type = str(request.POST.get("arrears_type", "+")).strip().lower()
        arrears = -abs(raw_arrears) if arrears_type in ["-", "minus"] or raw_arrears < 0 else abs(raw_arrears)
    incentives = 0.0
    if request.POST.get("incentives_enabled") == "on":
        incentives = float(request.POST.get("incentives") or 0.0)
    reimbursement = 0.0
    if request.POST.get("reimbursement_enabled") == "on":
        reimbursement = float(request.POST.get("reimbursement") or 0.0)

    try:
        employee = get_object_or_404(Employee, id=employee_id)

        # Update employee's annual CTC and PF status if changed in the calculator
        if annual_ctc:
            new_ctc = float(str(annual_ctc).replace(",", ""))
            if float(employee.annual_ctc or 0) != new_ctc:
                employee.annual_ctc = new_ctc
        employee.pf_enabled = pf_enabled
        employee.save()

        # Generate Phase 1 draft payslip (is_draft=True)
        generate_payslip_internal(
            employee,
            month,
            year,
            worked_days=worked_days,
            travel_allowance=travel_allowance,
            tds_deduction=tds_deduction,
            arrears=arrears,
            incentives=incentives,
            reimbursement=reimbursement,
            is_draft=True,
        )
        messages.success(request, f"Successfully generated draft payslip for {employee.user.get_full_name()}!")

        # Log change to security audit log
        FinanceAuditLog.objects.create(
            user=request.user,
            company=employee.company,
            action="SINGLE_PAYROLL_DRAFT",
            details=f"Generated draft payslip for {employee.user.get_full_name()} ({month}/{year}) via calculator.",
            ip_address=get_client_ip(request),
        )

    except Exception as e:
        messages.error(request, f"Error generating payslip: {str(e)}")

    selected_company_id = request.GET.get("company", "all")
    return redirect(f"/finance/?view=payroll&company={selected_company_id}&month={month}&year={year}")


@finance_manager_required
def bank_accounts_list(request):
    accounts = list(BankAccount.objects.all().order_by("-created_at"))
    total_balance = sum((acc.balance for acc in accounts), Decimal("0"))
    active_count = sum(1 for acc in accounts if acc.status == "active")
    inactive_count = sum(1 for acc in accounts if acc.status == "inactive")
    return render(
        request,
        "finance_portal/bank_accounts.html",
        {
            "accounts": accounts,
            "total_balance": total_balance,
            "active_count": active_count,
            "inactive_count": inactive_count,
            "is_finance_readonly": getattr(request, "is_finance_readonly", False),
        },
    )


@finance_manager_required
def bank_account_create(request):
    # Tech Support cannot create bank accounts
    if getattr(request, "is_finance_readonly", False):
        messages.error(request, "Access Denied: Tech Support cannot create bank accounts.")
        return redirect("finance_portal:bank_accounts")
    if request.method == "POST":
        bank_name = request.POST.get("bank_name")
        account_number = request.POST.get("account_number")
        branch_name = request.POST.get("branch_name")
        ifsc_code = request.POST.get("ifsc_code")
        currency = request.POST.get("currency", "USD")
        balance = request.POST.get("balance", "0.0")

        BankAccount.objects.create(
            bank_name=bank_name,
            account_number=account_number,
            branch_name=branch_name,
            ifsc_code=ifsc_code,
            currency=currency,
            balance=Decimal(str(balance or "0.0")),
        )
        messages.success(request, "Bank account added successfully!")
        return redirect("finance_portal:bank_accounts")
    return render(request, "finance_portal/bank_account_form.html")


@finance_manager_required
def bank_account_edit_balance(request):
    # Tech Support cannot edit bank balances
    if getattr(request, "is_finance_readonly", False):
        messages.error(request, "Access Denied: Tech Support cannot edit account balances.")
        return redirect("finance_portal:bank_accounts")
    if request.method == "POST":
        account_id = request.POST.get("account_id")
        new_balance_str = request.POST.get("new_balance", "").strip()
        reason = request.POST.get("reason", "").strip()

        if not account_id or not new_balance_str:
            messages.error(request, "Account and new balance are required.")
            return redirect("finance_portal:bank_accounts")

        if not reason:
            messages.error(request, "Please provide a reason for the balance adjustment.")
            return redirect("finance_portal:bank_accounts")

        try:
            new_balance = Decimal(str(new_balance_str))
            if new_balance < 0:
                raise ValueError("Negative balance")
        except Exception:
            messages.error(request, "Invalid balance amount. Please enter a valid positive number.")
            return redirect("finance_portal:bank_accounts")

        bank_acc = get_object_or_404(BankAccount, pk=account_id)
        old_balance = bank_acc.balance
        bank_acc.balance = new_balance
        bank_acc.save()

        FinanceAuditLog.objects.create(
            user=request.user,
            action="MANUAL_BALANCE_ADJUSTMENT",
            details=(
                f"Balance for '{bank_acc.bank_name} ({bank_acc.account_number})' "
                f"manually updated from {old_balance} to {new_balance}. "
                f"Reason: {reason}"
            ),
        )
        messages.success(
            request,
            f"Balance for {bank_acc.bank_name} updated from {bank_acc.currency} {old_balance} → {bank_acc.currency} {new_balance}.",
        )
    return redirect("finance_portal:bank_accounts")


@finance_manager_required
def purchases_list(request):
    purchases = list(PurchaseRequest.objects.all().order_by("-created_at"))
    stats = PurchaseRequest.objects.aggregate(
        pending_amount=Sum("estimated_amount", filter=Q(status="pending")),
        pending_count=Count("id", filter=Q(status="pending")),
        approved_amount=Sum("estimated_amount", filter=Q(status="approved")),
        approved_count=Count("id", filter=Q(status="approved")),
    )
    pending_amount = stats["pending_amount"] or Decimal("0")
    pending_count = stats["pending_count"] or 0
    approved_amount = stats["approved_amount"] or Decimal("0")
    approved_count = stats["approved_count"] or 0
    total_value = pending_amount + approved_amount
    return render(
        request,
        "finance_portal/purchases.html",
        {
            "purchases": purchases,
            "pending_amount": pending_amount,
            "pending_count": pending_count,
            "approved_amount": approved_amount,
            "approved_count": approved_count,
            "total_value": total_value,
            "is_finance_readonly": getattr(request, "is_finance_readonly", False),
        },
    )


@finance_manager_required
def purchase_create(request):
    # Tech Support CAN submit purchase requests — this is their only write action
    if request.method == "POST":
        item_name = request.POST.get("item_name")
        description = request.POST.get("description")
        estimated_amount = request.POST.get("estimated_amount")
        reason = request.POST.get("reason")

        PurchaseRequest.objects.create(
            raised_by=request.user,
            item_name=item_name,
            description=description,
            estimated_amount=Decimal(str(estimated_amount or "0.0")),
            reason=reason,
        )
        messages.success(request, "Purchase request raised successfully!")
        return redirect("finance_portal:purchases")
    return render(request, "finance_portal/purchase_form.html")


@finance_manager_required
def purchase_approve(request):
    # Tech Support cannot approve or reject purchase requests
    if getattr(request, "is_finance_readonly", False):
        messages.error(request, "Access Denied: Tech Support cannot approve or reject purchase requests.")
        return redirect("finance_portal:purchases")
    if not (
        request.user.role in {"SUPERADMIN", "COMPANY_ADMIN"}
        or request.user.is_superuser
        or getattr(request.user, "is_finance_manager", False)
    ):
        messages.error(
            request, "Access Denied: Only platform superadmins are permitted to approve or reject purchase requests."
        )
        return redirect("finance_portal:purchases")

    if request.method == "POST":
        pk = request.POST.get("purchase_id")
        action = request.POST.get("action")  # 'approve' or 'reject'
        comment = request.POST.get("admin_comment")

        purchase = get_object_or_404(PurchaseRequest, pk=pk)
        if action == "approve":
            purchase.status = "approved"
        else:
            purchase.status = "rejected"
        purchase.admin_comment = comment
        purchase.approved_by = request.user
        purchase.approved_at = timezone.now()
        purchase.save()

        FinanceAuditLog.objects.create(
            user=request.user,
            action=f"PURCHASE_{action.upper()}",
            details=f"Purchase Request ID {purchase.id} ({purchase.item_name}) has been {action}d.",
        )
        messages.success(request, f"Purchase request {action}d successfully!")
    return redirect("finance_portal:purchases")


@finance_manager_required
def transaction_submit(request):
    # Tech Support cannot submit transactions — block any POST attempts
    if getattr(request, "is_finance_readonly", False) and request.method == "POST":
        messages.error(request, "Access Denied: Tech Support cannot create transactions.")
        return redirect("finance_portal:transaction_submit")
    exclude_ids = Transaction.objects.filter(purchase_request__isnull=False).values_list(
        "purchase_request_id", flat=True
    )
    purchases = PurchaseRequest.objects.filter(status="approved").exclude(id__in=exclude_ids).order_by("-created_at")
    accounts = BankAccount.objects.filter(status="active").order_by("bank_name")

    if request.method == "POST":
        purchase_id = request.POST.get("purchase_request_id")
        bank_account_id = request.POST.get("bank_account_id")
        transaction_id = request.POST.get("transaction_id")
        amount_str = request.POST.get("amount")
        screenshot = request.FILES.get("screenshot")
        transaction_type = request.POST.get("transaction_type", "debit")

        purchase = (
            get_object_or_404(PurchaseRequest, pk=purchase_id)
            if (purchase_id and transaction_type == "debit")
            else None
        )
        bank_acc = get_object_or_404(BankAccount, pk=bank_account_id) if bank_account_id else None
        amount = Decimal(str(amount_str or "0.0"))

        if transaction_type == "credit":
            # Credits are always auto-completed — no approval needed
            status = "completed"
            mismatch_reason = ""
        else:
            # Debits require a registered bank account; else flagged for review
            status = "completed" if bank_acc else "pending_review"
            mismatch_reason = "" if bank_acc else "Unregistered bank account details provided"

        # Validate amount
        if amount <= 0:
            messages.error(request, "Amount must be greater than zero.")
            return redirect("finance_portal:transaction_submit")

        # Check for duplicate transaction_id before inserting
        if transaction_id and Transaction.objects.filter(transaction_id=transaction_id).exists():
            messages.error(
                request, f"Transaction ID '{transaction_id}' already exists. Please use a unique Transaction ID."
            )
            return redirect("finance_portal:transaction_submit")

        try:
            tx = Transaction.objects.create(
                purchase_request=purchase,
                bank_account=bank_acc,
                bank_name=bank_acc.bank_name if bank_acc else request.POST.get("bank_name", "Unknown"),
                account_number=bank_acc.account_number if bank_acc else request.POST.get("account_number", "Unknown"),
                transaction_id=transaction_id or None,
                transaction_type=transaction_type,
                amount=amount,
                screenshot=screenshot,
                status=status,
                mismatch_reason=mismatch_reason,
                submitted_by=request.user,
            )
        except Exception as e:
            messages.error(request, f"Failed to record transaction: {e}")
            return redirect("finance_portal:transaction_submit")

        if transaction_type == "credit":
            if bank_acc:
                # Registered account — credit the balance directly
                bank_acc.balance += amount
                bank_acc.save()
                FinanceAuditLog.objects.create(
                    user=request.user,
                    action="BALANCE_ADDITION",
                    details=f"Credited {amount} to registered account {bank_acc} for transaction {tx.id}.",
                )
            else:
                # Manual/unregistered bank — still record as completed credit
                FinanceAuditLog.objects.create(
                    user=request.user,
                    action="CREDIT_RECORDED",
                    details=f"Credit of {amount} recorded for unregistered bank '{request.POST.get('bank_name', 'Unknown')}' (transaction {tx.id}). Manual balance update may be required.",
                )
            messages.success(request, f"Credit of ${amount} recorded successfully! Balance has been updated.")
        else:
            if bank_acc:
                bank_acc.balance -= amount
                bank_acc.save()
                FinanceAuditLog.objects.create(
                    user=request.user,
                    action="BALANCE_DEDUCTION",
                    details=f"Deducted {amount} from account {bank_acc} for transaction {tx.id}.",
                )
                messages.success(request, "Transaction recorded and balance auto-deducted successfully!")
            else:
                messages.warning(
                    request, "Transaction recorded. Marked for Admin review due to unregistered bank account details."
                )

        return redirect("finance_portal:transaction_submit")

    transactions = list(Transaction.objects.all().order_by("-created_at"))
    tx_stats = Transaction.objects.aggregate(
        total_tx_amount=Sum("amount"),
        completed_count=Count("id", filter=Q(status="completed")),
        flagged_count=Count("id", filter=Q(status="flagged")),
    )
    total_tx_amount = tx_stats["total_tx_amount"] or Decimal("0")
    completed_count = tx_stats["completed_count"] or 0
    flagged_count = tx_stats["flagged_count"] or 0
    return render(
        request,
        "finance_portal/transactions.html",
        {
            "transactions": transactions,
            "purchases": purchases,
            "accounts": accounts,
            "total_tx_amount": total_tx_amount,
            "completed_count": completed_count,
            "flagged_count": flagged_count,
            "is_finance_readonly": getattr(request, "is_finance_readonly", False),
        },
    )


@finance_manager_required
def reconcile_statement(request):
    # Tech Support cannot upload statements or trigger reconciliation
    if getattr(request, "is_finance_readonly", False) and request.method == "POST":
        messages.error(request, "Access Denied: Tech Support cannot perform reconciliation.")
        return redirect("finance_portal:reconcile_statement")
    accounts = BankAccount.objects.filter(status="active").order_by("bank_name")
    if request.method == "POST":
        bank_account_id = request.POST.get("bank_account_id")
        statement_file = request.FILES.get("statement_file")

        bank_acc = get_object_or_404(BankAccount, pk=bank_account_id)

        statement = BankStatement.objects.create(bank_account=bank_acc, statement_file=statement_file, status="pending")

        try:
            results = ReconciliationService.reconcile(
                statement_id=statement.id,
                file_path=statement.statement_file.path,
                bank_account_id=bank_acc.id,
                user=request.user,
            )
            messages.success(
                request,
                f"Reconciliation completed! Total: {results['total']}, Flagged/Mismatches: {results['flagged']}.",
            )
        except Exception as e:
            messages.error(request, f"Error during reconciliation process: {str(e)}")

        return redirect("finance_portal:reconcile_statement")

    statements = BankStatement.objects.all().order_by("-uploaded_at")
    total_statements = statements.count()
    mismatches = ReconciliationResult.objects.filter(match_status="mismatch").count()
    matches = ReconciliationResult.objects.filter(match_status="match").count()
    return render(
        request,
        "finance_portal/reconciliation.html",
        {
            "statements": statements,
            "accounts": accounts,
            "total_statements": total_statements,
            "mismatches": mismatches,
            "matches": matches,
            "is_finance_readonly": getattr(request, "is_finance_readonly", False),
        },
    )


@finance_manager_required
def reconciliation_details(request, pk):
    statement = get_object_or_404(BankStatement, pk=pk)

    if request.method == "POST":
        result_id = request.POST.get("result_id")
        explanation_text = request.POST.get("explanation", "").strip()

        result = get_object_or_404(ReconciliationResult, pk=result_id, bank_statement=statement)
        result.explanation = explanation_text
        result.save()

        FinanceAuditLog.objects.create(
            user=request.user,
            action="RECONCILE_EXPLANATION",
            details=f"Explanation provided for Reconciliation Result ID {result.id}: {explanation_text[:100]}...",
        )

        messages.success(request, "Explanation submitted successfully!")
        return redirect("finance_portal:reconciliation_details", pk=pk)

    results = statement.reconciliation_results.all().order_by("statement_entry_date")
    return render(request, "finance_portal/reconciliation_detail.html", {"statement": statement, "results": results})


@finance_manager_required
def audit_logs_list(request):
    logs = FinanceAuditLog.objects.all().select_related("user", "company").order_by("-timestamp")

    # Simple search filter
    query = request.GET.get("q", "").strip()
    if query:
        logs = logs.filter(Q(action__icontains=query) | Q(details__icontains=query) | Q(user__email__icontains=query))

    return render(request, "finance_portal/audit_logs.html", {"logs": logs, "query": query})
