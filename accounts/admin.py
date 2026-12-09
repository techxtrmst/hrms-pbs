from django.contrib import admin
from django.contrib.auth.admin import UserAdmin
from hijack.contrib.admin import HijackUserAdminMixin
from import_export.admin import ImportExportModelAdmin
from unfold.admin import ModelAdmin
from unfold.contrib.import_export.forms import ExportForm, ImportForm

from core.middleware import is_debug_mode_enabled

from .models import LinkedAccount, User


class ConditionalHijackMixin(HijackUserAdminMixin):
    """
    Hijack mixin that only enables impersonation in debug mode.

    When debug mode is disabled:
    - Hijack button is hidden from user list
    - Hijack column is not shown
    """

    def get_changelist_instance(self, request):
        """Only add hijack column when debug mode is enabled."""
        if not is_debug_mode_enabled(request):
            # Skip HijackUserAdminMixin's customization, go to parent
            return super(HijackUserAdminMixin, self).get_changelist_instance(request)
        return super().get_changelist_instance(request)


@admin.register(User)
class CustomUserAdmin(ConditionalHijackMixin, UserAdmin, ModelAdmin, ImportExportModelAdmin):
    """
    Custom User Admin with Unfold styling, import/export, and hijack (impersonation).
    Hijack is only available when debug mode is enabled.
    """

    import_form_class = ImportForm
    export_form_class = ExportForm

    list_display = ("email", "username", "role", "company", "is_staff", "is_active")
    list_filter = ("role", "company", "is_staff", "is_active")
    search_fields = ("email", "username", "first_name", "last_name")
    ordering = ("email",)
    filter_horizontal = ("managed_companies",)

    fieldsets = UserAdmin.fieldsets + (
        ("Company Info", {"fields": ("company", "managed_companies", "role", "is_finance_manager")}),
        ("Security Settings", {"fields": ("must_change_password",)}),
    )
    add_fieldsets = UserAdmin.add_fieldsets + (
        ("Company Info", {"fields": ("company", "managed_companies", "role", "is_finance_manager")}),
        ("Security Settings", {"fields": ("must_change_password",)}),
    )


@admin.register(LinkedAccount)
class LinkedAccountAdmin(ModelAdmin):
    list_display = ("primary_user", "linked_user", "created_at")
    search_fields = ("primary_user__email", "linked_user__email")
    list_filter = ("created_at",)
