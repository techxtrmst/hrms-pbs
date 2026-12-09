from django.contrib.auth.models import AbstractUser
from django.db import models

from companies.models import Company


class User(AbstractUser):
    class Role(models.TextChoices):
        SUPERADMIN = "SUPERADMIN", "Super Admin"
        COMPANY_ADMIN = "COMPANY_ADMIN", "Company Admin"
        EMPLOYEE_MANAGER = "EMPLOYEE_MANAGER", "HR"
        MANAGER = "MANAGER", "Manager"
        EMPLOYEE = "EMPLOYEE", "Employee"
        TECH_SUPPORT = "TECH_SUPPORT", "Tech Support"

    email = models.EmailField(unique=True)
    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="users", null=True, blank=True)
    managed_companies = models.ManyToManyField(
        Company,
        blank=True,
        related_name="managing_users",
        help_text="Additional companies this user can switch to and manage with the same email.",
    )
    role = models.CharField(max_length=50, choices=Role.choices, default=Role.EMPLOYEE)
    must_change_password = models.BooleanField(default=True)
    is_finance_manager = models.BooleanField(default=False)

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = ["username", "first_name", "last_name"]

    def __str__(self):
        return self.email

    def get_accessible_companies(self):
        """Return active companies this user can access (primary company + managed_companies)."""
        qs = Company.objects.filter(is_active=True)
        if self.role == self.Role.SUPERADMIN:
            return qs.order_by("name")
        company_ids = set(self.managed_companies.filter(is_active=True).values_list("id", flat=True))
        primary_company_id = getattr(self, "_primary_company_id", self.company_id)
        primary_company = getattr(self, "_primary_company", self.company)
        if primary_company_id and primary_company and primary_company.is_active:
            company_ids.add(primary_company_id)
        return qs.filter(id__in=company_ids).order_by("name")


class LinkedAccount(models.Model):
    """
    Stores permanent links between user accounts across companies/roles for 1-click switching.
    """

    primary_user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="linked_accounts")
    linked_user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="linked_to_accounts")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ("primary_user", "linked_user")
        verbose_name = "Linked Account"
        verbose_name_plural = "Linked Accounts"

    def __str__(self):
        return f"{self.primary_user.email} -> {self.linked_user.email}"
