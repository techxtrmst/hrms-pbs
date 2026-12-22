import html
import os
import re
import shutil
import subprocess
import tempfile
from datetime import date, datetime

import jinja2
from django.conf import settings

try:
    import weasyprint
except Exception:
    weasyprint = None

from .payroll_utils import calculate_payslip_breakdown

LETTER_TEMPLATES_DIR = os.path.join(os.path.dirname(__file__), "letter_templates")
LETTER_STATIC_BASE_DIR = os.path.join(os.path.dirname(__file__), "static", "employees", "letters")
_JINJA_ENV = None


def _get_jinja_env():
    global _JINJA_ENV
    if _JINJA_ENV is None:
        _JINJA_ENV = jinja2.Environment(
            loader=jinja2.FileSystemLoader(LETTER_TEMPLATES_DIR),
            autoescape=jinja2.select_autoescape(["html", "xml"]),
        )
        _JINJA_ENV.filters["currency"] = format_indian_currency
    return _JINJA_ENV


def format_indian_currency(amount):
    """Format a numeric amount using Indian comma grouping (e.g., 3,60,000)."""
    if amount is None or amount == "":
        return ""
    try:
        amount_str = str(amount).replace(",", "").strip()
        if "." in amount_str:
            parts = amount_str.split(".", 1)
            integer_part = parts[0]
            decimal_part = "." + parts[1]
        else:
            integer_part = amount_str
            decimal_part = ""
        n = len(integer_part)
        if n <= 3:
            return integer_part + decimal_part
        last_three = integer_part[-3:]
        remaining = integer_part[:-3]
        out = []
        while len(remaining) > 2:
            out.append(remaining[-2:])
            remaining = remaining[:-2]
        if remaining:
            out.append(remaining)
        out.reverse()
        return ",".join(out) + "," + last_three + decimal_part
    except Exception:
        return str(amount)


def number_to_indian_words(amount):
    """Convert an integer/float amount into Indian English words (Lakhs/Crores)."""
    try:
        num = int(round(float(str(amount).replace(",", "").strip())))
    except Exception:
        return ""
    if num <= 0:
        return "Zero Indian Rupees"

    ones = [
        "",
        "One",
        "Two",
        "Three",
        "Four",
        "Five",
        "Six",
        "Seven",
        "Eight",
        "Nine",
        "Ten",
        "Eleven",
        "Twelve",
        "Thirteen",
        "Fourteen",
        "Fifteen",
        "Sixteen",
        "Seventeen",
        "Eighteen",
        "Nineteen",
    ]
    tens = ["", "", "Twenty", "Thirty", "Forty", "Fifty", "Sixty", "Seventy", "Eighty", "Ninety"]

    def _two_digits(n):
        if n < 20:
            return ones[n]
        return (tens[n // 10] + (" " + ones[n % 10] if n % 10 else "")).strip()

    def _three_digits(n):
        if n < 100:
            return _two_digits(n)
        return (ones[n // 100] + " Hundred" + (" " + _two_digits(n % 100) if n % 100 else "")).strip()

    parts = []
    crore = num // 10000000
    num %= 10000000
    lakh = num // 100000
    num %= 100000
    thousand = num // 1000
    num %= 1000

    if crore:
        parts.append(_two_digits(crore) + (" Crore" if crore == 1 else " Crores"))
    if lakh:
        parts.append(_two_digits(lakh) + (" Lakh" if lakh == 1 else " Lakhs"))
    if thousand:
        parts.append(_two_digits(thousand) + " Thousand")
    if num:
        parts.append(_three_digits(num))

    return " ".join(parts) + " Indian Rupees"


def detect_company_template(employee):
    """Map an HRMS Company name to one of the supported letter templates."""
    company_name = (employee.company.name if employee and employee.company else "").lower()
    if "petabytz" in company_name or "peta" in company_name:
        return "petabytz"
    if "softstandard" in company_name or "soft standard" in company_name:
        return "softstandard"
    return "bluebix"


def _ordinal_suffix(day):
    if 11 <= (day % 100) <= 13:
        return "th"
    return {1: "st", 2: "nd", 3: "rd"}.get(day % 10, "th")


def _parse_date_like(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value or "").strip()
    if not text:
        return None
    cleaned = re.sub(r"(\d+)(st|nd|rd|th)\b", r"\1", text, flags=re.IGNORECASE)
    for fmt in ("%d %B %Y", "%d %b %Y", "%d-%b-%Y", "%d-%m-%Y", "%Y-%m-%d", "%d/%m/%Y", "%B %d, %Y", "%b %d, %Y"):
        try:
            return datetime.strptime(cleaned, fmt).date()
        except ValueError:
            continue
    return None


def _format_ordinal_date_text(value, zero_pad=False):
    parsed = _parse_date_like(value)
    if parsed:
        day_str = f"{parsed.day:02d}" if zero_pad else str(parsed.day)
        return f"{day_str}{_ordinal_suffix(parsed.day)} {parsed.strftime('%B %Y')}"
    return str(value or "").strip()


def _format_ordinal_date_html(value, zero_pad=False):
    parsed = _parse_date_like(value)
    if parsed:
        day_str = f"{parsed.day:02d}" if zero_pad else str(parsed.day)
        return f"{day_str}<sup>{_ordinal_suffix(parsed.day)}</sup> {parsed.strftime('%B %Y')}"
    escaped = html.escape(str(value or "").strip())
    return re.sub(r"(\d+)(st|nd|rd|th)\b", r"\1<sup>\2</sup>", escaped, flags=re.IGNORECASE)


RELIEVING_COMPANY_CONFIG = {
    "bluebix": {
        "template": "relieving_letters/bluebix_relieving.html",
        "logo_path": "static/images/logo.png",
        "default_footer": "Plot no 201 & 202, 1st Floor, DMR Corporate, Kavuri Hills Rd,Hyderabad, Telangana 500081.",
        "default_sig": "static/images/petabytz/sig_sanjay_k.png",
        "default_signatory_name": "Sanjay Kumar",
        "default_signatory_title": "CEO & Founder",
        "pdf_prefix": "Bluebix_Relieving_Letter",
    },
    "petabytz": {
        "template": "relieving_letters/petabytz_relieving.html",
        "logo_path": "static/images/petabytz/img_7.png",
        "default_footer": "1st Floor, DMR Corporate, Kavuri Hills, Madhapur, Hyderabad - 500033",
        "default_sig": "static/images/petabytz/sig_sanjay_k.png",
        "default_signatory_name": "Sanjay Kumar",
        "default_signatory_title": "CEO & Founder",
        "pdf_prefix": "PetaBytz_Relieving_Letter",
    },
    "softstandard": {
        "template": "relieving_letters/softstandard_relieving.html",
        "logo_path": "static/images/softstandard/logo.jpg",
        "default_footer": "1st Floor I DMR Corporate I Kavuri Hills I Madhapur I HYD – 500033",
        "default_sig": "static/images/petabytz/sig_sanjay_k.png",
        "default_signatory_name": "Sanjay Kumar",
        "default_signatory_title": "CEO",
        "pdf_prefix": "SoftStandard_Relieving_Letter",
    },
}


def extract_employee_letter_defaults(employee, company_template=None):
    """Extract all Offer & Relieving letter fields automatically from an Employee record."""
    if not company_template:
        company_template = detect_company_template(employee)

    today_str = date.today().strftime("%d %B %Y")
    full_name = employee.user.get_full_name() or employee.user.username
    prefix = "Ms." if employee.gender == "F" else "Mr."
    loc_name = employee.location.name if employee.location else "Hyderabad, Telangana"
    address = employee.current_address or employee.permanent_address or loc_name
    joining_str = (
        employee.date_of_joining.strftime("%d-%m-%Y") if employee.date_of_joining else date.today().strftime("%d-%m-%Y")
    )
    joining_words_str = (
        employee.date_of_joining.strftime("%d %b %Y") if employee.date_of_joining else date.today().strftime("%d %b %Y")
    )
    relieving_str = employee.exit_date.strftime("%d %b %Y") if employee.exit_date else date.today().strftime("%d %b %Y")

    shift_str = "09:00 AM to 06:00 PM"
    if employee.assigned_shift:
        shift_str = f"{employee.assigned_shift.start_time.strftime('%I:%M %p')} to {employee.assigned_shift.end_time.strftime('%I:%M %p')}"
    elif employee.shift_schedule:
        shift_str = employee.shift_schedule

    manager_str = "Reporting Manager"
    if employee.manager:
        mgr_name = employee.manager.get_full_name() or employee.manager.username
        mgr_desig = ""
        if hasattr(employee.manager, "employee_profile") and employee.manager.employee_profile.designation:
            mgr_desig = f" ({employee.manager.employee_profile.designation})"
        manager_str = f"{mgr_name}{mgr_desig}"

    # Salary breakdown from employee.annual_ctc
    annual_ctc_val = float(employee.annual_ctc or 0)
    if annual_ctc_val > 0:
        bd = calculate_payslip_breakdown(
            annual_ctc=annual_ctc_val,
            worked_days=30,
            total_days=30,
            pf_enabled=employee.pf_enabled,
            location=employee.location,
            company=employee.company,
        )
        basic_m = round(bd.get("basic", 0))
        hra_m = round(bd.get("hra", 0))
        conv_m = round(bd.get("conveyance_allowance", 0))
        lta_m = round(bd.get("lta", 0))
        spec_m = round(bd.get("special_allowance", 0))
        gross_m = round(bd.get("monthly_gross", basic_m + hra_m + conv_m + lta_m + spec_m))
        emp_pf_m = round(bd.get("employee_pf", 0))
        er_pf_m = round(bd.get("employer_pf", 0))
        pt_m = round(bd.get("professional_tax", 0))
        total_ded_m = round(bd.get("total_deductions", emp_pf_m + pt_m))
        net_m = round(bd.get("net_salary", max(0, gross_m - total_ded_m)))
        ctc_m = round(annual_ctc_val / 12)
    else:
        basic_m = hra_m = conv_m = lta_m = spec_m = gross_m = 0
        emp_pf_m = er_pf_m = pt_m = total_ded_m = net_m = ctc_m = 0

    company_display = employee.company.name if employee.company else "BLUEBIX SOLUTIONS INC"
    if company_template == "petabytz" and not employee.company:
        company_display = "PetaBytz Technology Services Private Limited"
    elif company_template == "softstandard" and not employee.company:
        company_display = "SoftStandard Solutions LLP"

    data = {
        "company_template": company_template,
        "offer_date": today_str,
        "candidate_name": full_name,
        "candidate_prefix": prefix,
        "candidate_location": loc_name,
        "candidate_address": address,
        "mobile_number": employee.mobile_number or "",
        "email": employee.personal_email or employee.user.email or "",
        "company_name": company_display,
        "job_title": employee.designation or "Employee",
        "department": employee.department or "",
        "work_location": loc_name,
        "joining_date": joining_str,
        "reporting_time": "10:00 AM",
        "annual_ctc": format_indian_currency(round(annual_ctc_val)) if annual_ctc_val else "0",
        "annual_ctc_words": number_to_indian_words(annual_ctc_val) if annual_ctc_val else "Zero Indian Rupees",
        "work_shift": shift_str,
        "reporting_manager": manager_str,
        "probation_period": "three months",
        "probation_notice_period": "15 days",
        "notice_period": "two months",
        "employee_id": employee.badge_id or "",
        # Monthly salary
        "basic_monthly": format_indian_currency(basic_m),
        "hra_monthly": format_indian_currency(hra_m),
        "conveyance_monthly": format_indian_currency(conv_m),
        "lta_monthly": format_indian_currency(lta_m),
        "special_allowance_monthly": format_indian_currency(spec_m),
        "other_allowance_monthly": format_indian_currency(spec_m),
        "gross_monthly": format_indian_currency(gross_m),
        "employer_pf_monthly": format_indian_currency(er_pf_m),
        "total_a_monthly": format_indian_currency(er_pf_m),
        "ctc_monthly": format_indian_currency(ctc_m),
        "employee_pf_monthly": format_indian_currency(emp_pf_m),
        "professional_tax_monthly": format_indian_currency(pt_m),
        "total_b_monthly": format_indian_currency(total_ded_m),
        "total_deductions_monthly": format_indian_currency(total_ded_m),
        "net_salary_monthly": format_indian_currency(net_m),
        # Annual salary
        "basic_annual": format_indian_currency(basic_m * 12),
        "hra_annual": format_indian_currency(hra_m * 12),
        "conveyance_annual": format_indian_currency(conv_m * 12),
        "lta_annual": format_indian_currency(lta_m * 12),
        "special_allowance_annual": format_indian_currency(spec_m * 12),
        "other_allowance_annual": format_indian_currency(spec_m * 12),
        "gross_annual": format_indian_currency(gross_m * 12),
        "employer_pf_annual": format_indian_currency(er_pf_m * 12),
        "total_a_annual": format_indian_currency(er_pf_m * 12),
        "ctc_annual": format_indian_currency(round(annual_ctc_val)),
        "employee_pf_annual": format_indian_currency(emp_pf_m * 12),
        "professional_tax_annual": format_indian_currency(pt_m * 12),
        "total_b_annual": format_indian_currency(total_ded_m * 12),
        "total_deductions_annual": format_indian_currency(total_ded_m * 12),
        "net_salary_annual": format_indian_currency(net_m * 12),
        # Signatories
        "ceo_name": "Sanjay Kumar",
        "signatory_name": "Sanjay Kumar",
        "signatory_designation": "Designated Partner",
        "hr_name": "Askani David Raj",
        "sig_ceo_path": (
            "static/images/softstandard/sig_ceo.png"
            if company_template == "softstandard"
            else "static/images/petabytz/sig_sanjay_k.png"
        ),
        "sig_hr_path": (
            "static/images/softstandard/sig_hr.png"
            if company_template == "softstandard"
            else "static/images/sig_hr.png"
        ),
        # Relieving fields
        "letter_date": (
            _format_ordinal_date_text(date.today(), zero_pad=(company_template == "softstandard"))
            if company_template in ("petabytz", "softstandard")
            else date.today().strftime("%d-%b-%Y")
        ),
        "resignation_date": (
            _format_ordinal_date_text(employee.exit_date or date.today(), zero_pad=(company_template == "softstandard"))
            if company_template in ("petabytz", "softstandard")
            else relieving_str
        ),
        "rel_joining_date": (
            _format_ordinal_date_text(
                employee.date_of_joining or date.today(), zero_pad=(company_template == "softstandard")
            )
            if company_template in ("petabytz", "softstandard")
            else joining_words_str
        ),
        "relieving_date": (
            _format_ordinal_date_text(employee.exit_date or date.today(), zero_pad=(company_template == "softstandard"))
            if company_template in ("petabytz", "softstandard")
            else relieving_str
        ),
        "relieving_signatory_name": "Sanjay Kumar",
        "relieving_signatory_title": "CEO" if company_template == "softstandard" else "CEO & Founder",
    }
    return data


def _build_letter_context(post_data, company_template, doc_type):
    """Build complete template context from submitted form data."""
    if hasattr(post_data, "lists"):
        data = {k: (v[-1] if isinstance(v, list) and v else "") for k, v in post_data.lists()}
    else:
        data = {k: (v[-1] if isinstance(v, list) and v else v) for k, v in dict(post_data).items()}

    # Keep alias fields in sync across Bluebix / PetaBytz / SoftStandard templates
    if data.get("conveyance_monthly") and not data.get("lta_monthly_edited"):
        data["lta_monthly"] = data["conveyance_monthly"]
    if data.get("conveyance_annual") and not data.get("lta_annual_edited"):
        data["lta_annual"] = data["conveyance_annual"]
    if data.get("special_allowance_monthly") and not data.get("other_allowance_monthly_edited"):
        data["other_allowance_monthly"] = data["special_allowance_monthly"]
    if data.get("special_allowance_annual") and not data.get("other_allowance_annual_edited"):
        data["other_allowance_annual"] = data["special_allowance_annual"]
    if doc_type == "relieving":
        cfg = RELIEVING_COMPANY_CONFIG.get(company_template, RELIEVING_COMPANY_CONFIG["bluebix"])
        resig = data.get("resignation_date") or ""
        rel_date = data.get("relieving_date") or ""
        join_date = data.get("rel_joining_date") or data.get("joining_date") or ""
        desig = data.get("job_title") or data.get("designation") or "Employee"
        data.setdefault("candidate_prefix", "Mr.")
        data.setdefault("designation", desig)
        data.setdefault("location", data.get("work_location") or data.get("candidate_location") or "Hyderabad")
        data["joining_date"] = join_date
        data.setdefault("signatory_name", cfg["default_signatory_name"])
        data.setdefault("signatory_title", cfg.get("default_signatory_title", "HR Manager"))
        data.setdefault("footer_address", cfg["default_footer"])
        data["logo_path"] = cfg["logo_path"]
        data.setdefault("sig_hr_path", cfg["default_sig"])

        if company_template == "petabytz":
            data.setdefault("letter_date", _format_ordinal_date_text(date.today()))
            data["letter_date_html"] = _format_ordinal_date_html(data.get("letter_date"))
            data.setdefault("subject", "Relieving Letter/Experience Letter")
            resig_html = _format_ordinal_date_html(resig)
            rel_html = _format_ordinal_date_html(rel_date)
            join_html = _format_ordinal_date_html(join_date)
            safe_desig = html.escape(desig)
            if not data.get("text_para1"):
                data["text_para1"] = (
                    f"This letter is to acknowledge the acceptance of your resignation dated {resig_html}. "
                    f"You are hereby relieved from your duties as a {safe_desig}, effective from the close of "
                    f"business on {rel_html}."
                )
            if not data.get("text_para2"):
                data["text_para2"] = (
                    f"During your tenure with us, from <strong>{join_html} to {rel_html}</strong>, you have "
                    f"demonstrated enthusiasm, punctuality, and dedication towards your responsibilities. "
                    f"Your contributions to the organization have been greatly appreciated."
                )
            if not data.get("text_para3"):
                data["text_para3"] = "We wish you all the best in your future endeavors."
            return cfg["template"], data

        if company_template == "softstandard":
            data.setdefault("letter_date", _format_ordinal_date_text(date.today(), zero_pad=True))
            data["letter_date_html"] = _format_ordinal_date_html(data.get("letter_date"), zero_pad=True)
            data.setdefault("subject", "Relieving Letter/Experience Letter")
            resig_html = _format_ordinal_date_html(resig, zero_pad=True)
            rel_html = _format_ordinal_date_html(rel_date, zero_pad=True)
            join_html = _format_ordinal_date_html(join_date, zero_pad=True)
            safe_desig = html.escape(desig)
            if not data.get("text_para1"):
                data["text_para1"] = (
                    f"This letter is to formally acknowledge and accept your resignation dated <strong>{resig_html}</strong>. "
                    f"You are hereby relieved from your duties as <strong>{safe_desig}</strong>, effective from the close "
                    f"of business on <strong>{rel_html}</strong>."
                )
            if not data.get("text_para2"):
                data["text_para2"] = (
                    f"During your tenure with us from <strong>{join_html} to {rel_html}</strong>, you demonstrated "
                    f"enthusiasm, punctuality, and dedication towards your responsibilities. Your contributions and "
                    f"efforts towards the organization have been greatly appreciated."
                )
            if not data.get("text_para3"):
                data["text_para3"] = (
                    "We thank you for your services and support during your tenure with the organization and "
                    "wish you continued success and growth in your future professional endeavours."
                )
            if not data.get("text_para4"):
                data["text_para4"] = "We wish you all the very best for your future career."
            return cfg["template"], data

        data.setdefault("letter_date", date.today().strftime("%d-%b-%Y"))
        data.setdefault("subject", "Relieving Letter/Experience letter")
        if not data.get("text_para1"):
            data["text_para1"] = (
                f"This is in reference to your resignation date: <strong>{resig}</strong> "
                f"wherein you had requested to be relieved from your services on <strong>{rel_date}</strong>. "
                f"Your resignation has been accepted and you are relieved from your duties as <strong>{desig}</strong>."
            )
        if not data.get("text_para2"):
            data["text_para2"] = (
                f"During your tenure with the organization from <strong>{join_date}</strong> to "
                f"<strong>{rel_date}</strong>, you were found to be enthusiastic, Punctual, and hard-working "
                f"toward your responsibilities. We appreciate your contributions made to the organization and wish "
                f"you all the best in your future endeavors."
            )
        return cfg["template"], data

    # Offer letter defaults for wording blocks
    comp_name = data.get("company_name") or "BLUEBIX SOLUTIONS INC"
    work_shift = data.get("work_shift") or "09:00 AM to 06:00 PM"
    probation = data.get("probation_period") or "three months"
    notice = data.get("notice_period") or "two months"
    prob_notice = data.get("probation_notice_period") or "15 days"
    loc = data.get("work_location") or "Hyderabad"

    data.setdefault(
        "text_base_location",
        f"<strong>Base Location:</strong> Your base location will be {loc}.<br>However, during your employment, you may be posted or transferred to any of the company's offices, projects, divisions, departments, units, or clients at any location in India or abroad, as applicable.",
    )
    data.setdefault(
        "text_working_hours",
        f"<strong>Working Hours:</strong> The general working hours for this position are from {work_shift} IST (Should also be flexible to work at any time as per the client's needs), Monday to Friday. Flexibility to work outside these hours may be required. The office is closed on Saturdays and Sundays, but you may be required to be available on weekends upon the company's request. Compensatory off may be provided for extra hours worked.",
    )
    data.setdefault(
        "text_probation",
        f"<strong>Probation:</strong> You will be on probation for {probation} from your joining date. Your services will be confirmed after the successful completion of the probation period, subject to performance evaluation. The probation period may be extended at the management's discretion, and you will remain on probation until a written confirmation is issued.",
    )
    data.setdefault(
        "text_notice_termination",
        f"<strong>Notice and Termination:</strong> The notice period is {notice}. During the probation period, your services may be terminated at any time without notice, pay, or advance intimation. Reasons for termination include, but are not limited to, theft, harassment, absconding from duties, inaccessibility during office working hours, frequent leaves, and low productivity.",
    )
    data.setdefault(
        "text_termination_details",
        "After successful completion of the probation period, your services may be terminated by giving two weeks' notice or two weeks' salary in lieu thereof. Upon termination of employment, you are required to immediately hand over to the Company all correspondence, specifications, formulae, books, documents, market data, cost data, drawings, effects, or records belonging to the Company or relating to its business. You shall not retain or make copies of these items. Additionally, you must return all company property in your possession upon termination of employment.",
    )
    data.setdefault(
        "text_confidentiality_policy",
        "Please note that salary information is confidential and should not be discussed with colleagues or within the Company. Breaching this policy will be considered a violation of Company Policy.",
    )
    data.setdefault(
        "text_confidentiality_1",
        f"As an employee of {comp_name}, you will have access to confidential information that is essential to our business operations. This information includes but is not limited to trade secrets, proprietary data, customer lists, financial information, marketing strategies, product development plans, and other sensitive information.",
    )
    data.setdefault(
        "text_confidentiality_2",
        "You are required to maintain the confidentiality of all such information during and after your employment with the company. You must not disclose any confidential information to any third party without prior written consent from the company. Additionally, you must take all necessary precautions to protect the confidentiality of this information and prevent unauthorized access or disclosure.",
    )
    data.setdefault(
        "text_data_protection",
        "In accordance with data protection laws and regulations, you must ensure that any personal data you handle as part of your job responsibilities is processed lawfully, fairly, and transparently. You must only collect and use personal data for legitimate business purposes and ensure that it is kept secure at all times. Any breach of confidentiality or data protection policies will be treated as a serious disciplinary matter and may result in termination of employment and legal action.",
    )
    data.setdefault(
        "text_declaration",
        "I have read and accept all the terms and conditions of this offer and the enclosed annexure. I confirm that I am not entitled to any other benefits unless specifically agreed in writing by the company.",
    )

    # SoftStandard extra blocks
    data.setdefault(
        "text_intro",
        f'Subsequent to the discussions that you had with request to your internal movement within the organization, we are pleased to extend an offer of employment to you from <span class="bold">{comp_name}</span> as a <span class="bold">{data.get("job_title", "")}</span> position. This letter sets out the key terms of the employment. Your responsibilities and duties are detailed in the employment contract.',
    )
    data.setdefault(
        "text_joining",
        f'Your joining date is <span class="bold">{data.get("joining_date", "")}</span>. Please make yourself available at <span class="bold">{data.get("reporting_time", "10:00 AM")}</span> IST in our office on that day. Your <span class="bold">CTC</span> (the cost to the company per annum is <span class="bold">INR {data.get("annual_ctc", "")} ({data.get("annual_ctc_words", "")})</span> take home plus incentive as variable pay. Details are available in the annexure of the employment contract. Your formal appointment letter will be given on the date of your joining. You will be required to sign a <span class="bold">Non-Disclosure Agreement</span> on joining the organization.',
    )
    data.setdefault(
        "text_termination_a",
        f"Your employment/ services will be governed by Company’s rules and regulations applicable from time to time. If the Company is not satisfied with your performance on any account, the Company reserves the right to terminate your employment with a notice of {prob_notice} or by paying proportionate salary in lieu of any short notice only if you are a confirmed Permanent employee of the organization. This in no way limits the Company’s right to terminate your employment without notice in the event of serious misconduct which include, committing a criminal offence, theft, fraud, embezzlement, intoxication, violence, sexual harassment, damage to the Company’s reputation etc.",
    )
    data.setdefault(
        "text_termination_b",
        'The Company reserves the right to terminate your services without giving any reasons during probation, not giving any kind of compensation or notice as mentioned in point "a".',
    )
    data.setdefault(
        "text_contingency",
        f"{comp_name} is a client Company registered with {comp_name}. You will hereby be receiving any and all official communications from {comp_name}.",
    )
    data.setdefault(
        "text_closing",
        f"We are sure you will have a rewarding and exciting career with {comp_name}. If you have questions, please do not hesitate to contact us in the signature below. Please send us a signed scan copy of this letter as an acknowledgement of the above offer.",
    )

    if company_template == "petabytz":
        return "offer_letters/petabytz_offer.html", data
    if company_template == "softstandard":
        return "offer_letters/softstandard_offer.html", data
    return "offer_letters/bluebix_offer.html", data


def render_letter_html(post_data, company_template="bluebix", doc_type="offer", preview_mode=False):
    """Render the Jinja2 letter template into HTML."""
    template_name, context = _build_letter_context(post_data, company_template, doc_type)
    context["preview_mode"] = preview_mode

    tpl = _get_jinja_env().get_template(template_name)
    html_content = tpl.render(**context)

    if preview_mode:
        static_prefix = getattr(settings, "STATIC_URL", "/static/").rstrip("/") + "/employees/letters/"
        if '<base href="/">' in html_content:
            html_content = html_content.replace('<base href="/">', f'<base href="{static_prefix}">', 1)
        elif "<head>" in html_content:
            html_content = html_content.replace("<head>", f'<head>\n<base href="{static_prefix}">', 1)
    return html_content


def render_letter_pdf_bytes(html_content):
    """Render HTML string to PDF bytes using WeasyPrint or headless Edge/Chrome fallback."""
    if weasyprint is not None:
        return weasyprint.HTML(string=html_content, base_url=LETTER_STATIC_BASE_DIR).write_pdf()

    browser_candidates = [
        shutil.which("chrome"),
        shutil.which("msedge"),
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    ]
    browser_exe = next((p for p in browser_candidates if p and os.path.exists(p)), None)
    if not browser_exe:
        raise RuntimeError("Neither WeasyPrint nor Chrome/Edge is available to render PDF.")

    base_uri = LETTER_STATIC_BASE_DIR.replace("\\", "/").rstrip("/") + "/"
    if '<base href="/">' in html_content:
        html_with_base = html_content.replace('<base href="/">', f'<base href="file:///{base_uri}">', 1)
    else:
        html_with_base = html_content.replace("<head>", f'<head>\n<base href="file:///{base_uri}">', 1)

    tmp_html = None
    tmp_pdf = None
    tmp_profile_dir = None
    try:
        with tempfile.NamedTemporaryFile("w", suffix=".html", delete=False, encoding="utf-8") as f:
            f.write(html_with_base)
            tmp_html = f.name
        with tempfile.NamedTemporaryFile("wb", suffix=".pdf", delete=False) as f_pdf:
            tmp_pdf = f_pdf.name
        tmp_profile_dir = tempfile.mkdtemp(prefix="hrms_pdf_")

        tmp_uri = "file:///" + tmp_html.replace("\\", "/")
        res = subprocess.run(
            [
                browser_exe,
                "--headless=new",
                "--no-sandbox",
                "--disable-gpu",
                "--no-pdf-header-footer",
                f"--user-data-dir={tmp_profile_dir}",
                f"--print-to-pdf={os.path.abspath(tmp_pdf)}",
                tmp_uri,
            ],
            capture_output=True,
            text=True,
            timeout=45,
        )
        if res.returncode != 0 or not os.path.exists(tmp_pdf) or os.path.getsize(tmp_pdf) == 0:
            raise RuntimeError(f"Headless browser PDF generation failed: {res.stderr or res.stdout}")
        with open(tmp_pdf, "rb") as f_out:
            return f_out.read()
    finally:
        if tmp_html and os.path.exists(tmp_html):
            os.remove(tmp_html)
        if tmp_pdf and os.path.exists(tmp_pdf):
            os.remove(tmp_pdf)
        if tmp_profile_dir and os.path.exists(tmp_profile_dir):
            shutil.rmtree(tmp_profile_dir, ignore_errors=True)
