import base64
import re

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.files.base import ContentFile
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render

from .letter_utils import (
    detect_company_template,
    extract_employee_letter_defaults,
    render_letter_html,
    render_letter_pdf_bytes,
)
from .models import Employee, EmployeeLetter

User = get_user_model()


def _is_letter_admin(user):
    return user.is_superuser or user.role in [User.Role.SUPERADMIN, User.Role.COMPANY_ADMIN, User.Role.EMPLOYEE_MANAGER]


@login_required
def generate_employee_letter(request, pk=None):
    """
    Generate Offer Letter or Relieving Letter with auto-extracted employee details.
    Saves the generated PDF to EmployeeLetter so it appears on the employee's
    ID Proofs & My Profile pages.
    """
    if not _is_letter_admin(request.user):
        messages.error(request, "You do not have permission to generate letters.")
        return redirect("employee_list")

    employees_qs = (
        Employee.objects.select_related("user", "company")
        .only("id", "badge_id", "is_active", "user__first_name", "user__last_name", "user__username", "company__name")
        .order_by("user__first_name", "user__last_name")
    )
    active_company = None
    active_company_id = request.session.get("active_company_id")
    if active_company_id:
        from companies.models import Company

        active_company = Company.objects.filter(id=active_company_id, is_active=True).first()
    if not active_company and getattr(request.user, "company", None):
        active_company = request.user.company

    if active_company:
        employees_qs = employees_qs.filter(company=active_company)
    elif not request.user.is_superuser and request.user.role != User.Role.SUPERADMIN:
        employees_qs = employees_qs.filter(company=request.user.company)

    status_filter = (request.GET.get("status") or "all").lower()
    if status_filter == "active":
        employees_qs = employees_qs.filter(is_active=True)
    elif status_filter == "inactive":
        employees_qs = employees_qs.filter(is_active=False)
    else:
        status_filter = "all"

    selected_id = pk or request.GET.get("employee_id") or request.POST.get("employee_pk")
    employee = None
    if selected_id:
        detail_qs = Employee.objects.select_related(
            "user", "company", "location", "manager", "manager__employee_profile", "assigned_shift"
        )
        if active_company:
            detail_qs = detail_qs.filter(company=active_company)
        elif not request.user.is_superuser and request.user.role != User.Role.SUPERADMIN:
            detail_qs = detail_qs.filter(company=request.user.company)
        employee = get_object_or_404(detail_qs, pk=selected_id)

    doc_type = (request.POST.get("doc_type") or request.GET.get("doc_type") or "offer").lower()
    if doc_type not in ("offer", "relieving"):
        doc_type = "offer"

    if request.method == "POST":
        if not employee:
            messages.error(request, "Please select an employee first.")
            return redirect("generate_employee_letter_hub")

        company_template = request.POST.get("company_template") or detect_company_template(employee)
        action = request.POST.get("action", "generate")

        form_data = {k: (v[-1] if isinstance(v, list) and v else "") for k, v in request.POST.lists()}
        for field_name, target_key in (("sig_hr_upload", "sig_hr_path"), ("sig_ceo_upload", "sig_ceo_path")):
            uploaded_sig = request.FILES.get(field_name)
            if uploaded_sig and uploaded_sig.size > 0:
                mime = uploaded_sig.content_type or "image/png"
                b64 = base64.b64encode(uploaded_sig.read()).decode("ascii")
                form_data[target_key] = f"data:{mime};base64,{b64}"

        if action == "preview":
            html_content = render_letter_html(
                form_data,
                company_template=company_template,
                doc_type=doc_type,
                preview_mode=True,
            )
            return HttpResponse(html_content)

        try:
            html_content = render_letter_html(
                form_data,
                company_template=company_template,
                doc_type=doc_type,
                preview_mode=False,
            )
            pdf_bytes = render_letter_pdf_bytes(html_content)
            safe_name = re.sub(r'[/\\?%*:|"<>]', "_", employee.user.get_full_name() or employee.user.username).replace(
                " ", "_"
            )
            prefix = "Relieving_Letter" if doc_type == "relieving" else "Offer_Letter"
            filename = f"{company_template.title()}_{prefix}_{safe_name}.pdf"

            if action == "download":
                response = HttpResponse(pdf_bytes, content_type="application/pdf")
                response["Content-Disposition"] = f'attachment; filename="{filename}"'
                return response

            letter = EmployeeLetter.objects.create(
                employee=employee,
                letter_type="RELIEVING" if doc_type == "relieving" else "OFFER",
                company_template=company_template,
                generated_by=request.user,
            )
            letter.pdf_file.save(filename, ContentFile(pdf_bytes), save=True)

            label = "Relieving Letter" if doc_type == "relieving" else "Offer Letter"
            messages.success(
                request,
                f"{label} generated and saved to {employee.user.get_full_name()}'s ID Proofs & Profile!",
            )
            return redirect("employee_id_proofs", pk=employee.pk)
        except Exception as exc:
            messages.error(request, f"Failed to generate PDF: {exc}")

    defaults = extract_employee_letter_defaults(employee) if employee else {}
    existing_letters = (
        list(employee.letters.only("id", "letter_type", "company_template", "pdf_file", "created_at"))
        if employee
        else []
    )

    return render(
        request,
        "employees/generate_letter.html",
        {
            "employees": employees_qs,
            "employee": employee,
            "active_company": active_company,
            "status_filter": status_filter,
            "doc_type": doc_type,
            "defaults": defaults,
            "existing_letters": existing_letters,
        },
    )


@login_required
def delete_employee_letter(request, pk):
    """Delete a generated Offer/Relieving letter (Admin only)."""
    if not _is_letter_admin(request.user):
        messages.error(request, "Permission denied.")
        return redirect("employee_list")

    letter = get_object_or_404(EmployeeLetter, pk=pk)
    emp_pk = letter.employee_id
    if request.method == "POST":
        if letter.pdf_file:
            letter.pdf_file.delete(save=False)
        letter.delete()
        messages.success(request, "Letter deleted successfully.")
    return redirect("employee_id_proofs", pk=emp_pk)
