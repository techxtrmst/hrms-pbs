import threading
import time
import uuid

import pytz
from django.core.cache import cache
from django.http import HttpResponseForbidden
from django.shortcuts import redirect
from django.utils import timezone
from loguru import logger

from companies.models import Company

_thread_locals = threading.local()


def get_current_company():
    """Get the current company from thread local storage"""
    return getattr(_thread_locals, "company", None)


def get_current_user():
    """Get the current user from thread local storage"""
    return getattr(_thread_locals, "user", None)


class CompanyIsolationMiddleware:
    """
    Multi-tenant middleware that:
    1. Identifies company by domain (e.g., petabytz.com, bluebix.com)
    2. Ensures complete data isolation between companies
    3. Validates user belongs to the correct company
    4. Enforces password change on first login
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def get_company_from_domain(self, request):
        """
        Identify company from the request domain
        Supports both primary domain and allowed domains
        """
        host = request.get_host().split(":")[0].lower()

        if host in ["localhost", "127.0.0.1"]:
            return None

        cache_key = f"company_by_domain:{host}"
        cached = cache.get(cache_key)
        if cached is not None:
            return None if cached == "__none__" else cached

        # Try to find company by primary domain (uses index, very fast)
        company = Company.objects.filter(primary_domain__iexact=host, is_active=True).first()
        if company:
            cache.set(cache_key, company, 300)
            return company

        # Fallback: Search in allowed_domains TextField (narrow search)
        # Using __icontains is faster than looping over ALL companies in Python
        candidate_companies = Company.objects.filter(allowed_domains__icontains=host, is_active=True)
        for company in candidate_companies:
            if company.is_domain_allowed(host):
                cache.set(cache_key, company, 300)
                return company

        cache.set(cache_key, "__none__", 300)
        return None

    def __call__(self, request):
        # Store user in thread locals
        _thread_locals.user = getattr(request, "user", None)

        # Get company from domain
        domain_company = self.get_company_from_domain(request)

        if request.user and request.user.is_authenticated:
            # Import User model to check role
            from accounts.models import User

            # Get current path
            path = request.path_info

            # Skip company validation for:
            # 1. Django admin panel (for superusers)
            # 2. Static/media files
            # 3. SuperAdmin custom portal
            # 4. Account management pages
            # 5. Observability dashboard (for staff users)
            if (
                path.startswith("/admin/")
                or path.startswith("/static/")
                or path.startswith("/media/")
                or path.startswith("/superadmin/")
                or path.startswith("/observability/")
                or path.startswith("/accounts/logout/")
                or path.startswith("/accounts/change-password/")
            ):
                # Still store company info if available
                request.company = request.user.company or domain_company
                _thread_locals.company = request.company

                # Check password change requirement (but EXCLUDE /admin/ and /observability/)
                if (
                    request.user.must_change_password
                    and not path.startswith("/admin/")
                    and not path.startswith("/observability/")
                    and not path.startswith("/accounts/logout/")
                    and not path.startswith("/accounts/change-password/")
                    and not path.startswith("/static/")
                    and not path.startswith("/media/")
                ):
                    return redirect("change_password")

                response = self.get_response(request)
                return response

            # Skip company validation for SUPERADMIN users (for non-admin paths)
            is_superadmin = hasattr(request.user, "role") and request.user.role == User.Role.SUPERADMIN

            user_company = request.user.company

            # Support multi-company switching with the same email via managed_companies
            active_company_id = request.session.get("active_company_id")
            if active_company_id and active_company_id != getattr(user_company, "id", None):
                has_company_access = (
                    is_superadmin
                    or request.user.company_id == active_company_id
                    or request.user.managed_companies.filter(id=active_company_id, is_active=True).exists()
                )
                if has_company_access:
                    switched_company = Company.objects.filter(id=active_company_id, is_active=True).first()
                    if switched_company:
                        request.user._primary_company = user_company
                        request.user._primary_company_id = getattr(user_company, "id", None)
                        user_company = switched_company
                        # Update in-memory company on request.user so views reading request.user.company
                        # respect the switched company without mutating the database record.
                        request.user.company = switched_company
                    else:
                        request.session.pop("active_company_id", None)
                else:
                    request.session.pop("active_company_id", None)

            # Validate user belongs to the correct company (if domain company is identified)
            if not is_superadmin and domain_company and user_company and domain_company.id != user_company.id:
                # Check if user has verified linked account access or managed_companies access with the domain company
                from accounts.models import LinkedAccount

                has_linked_access = LinkedAccount.objects.filter(
                    primary_user=request.user,
                    linked_user__company=domain_company,
                    linked_user__is_active=True,
                ).exists()
                has_managed_access = (
                    request.user.company_id == domain_company.id
                    or request.user.managed_companies.filter(id=domain_company.id, is_active=True).exists()
                )

                if not has_linked_access and not has_managed_access:
                    # User is trying to access wrong company's domain
                    return HttpResponseForbidden(
                        f"Access Denied: You are not authorized to access {domain_company.name}. "
                        f"Please use your company's domain: {user_company.primary_domain}"
                    )

            # Set company (prefer user's company for localhost development)
            request.company = user_company or domain_company
            _thread_locals.company = request.company

            # Validate user has a company assigned (skip for SUPERADMIN)
            if not is_superadmin and not request.company:
                return HttpResponseForbidden(
                    "Access Denied: Your account is not associated with any company. Please contact your administrator."
                )

            # Force Password Change on First Login
            if (
                request.user.must_change_password
                and not path.startswith("/accounts/logout/")
                and not path.startswith("/accounts/change-password/")
                and not path.startswith("/static/")
                and not path.startswith("/media/")
            ):
                return redirect("change_password")

        else:
            # For unauthenticated users, store domain company for login page customization
            request.company = domain_company
            _thread_locals.company = domain_company

        # Activate User Timezone
        from core.utils import get_user_timezone

        tz_name = get_user_timezone(request.user, request.company)

        try:
            timezone.activate(pytz.timezone(tz_name))
        except pytz.UnknownTimeZoneError:
            logger.warning("Unknown timezone", timezone=tz_name)
            timezone.activate(pytz.timezone("Asia/Kolkata"))

        response = self.get_response(request)
        return response


class LoggingMiddleware:
    """
    Middleware for request/response logging using Loguru.

    Logs:
    - Request start with method, path, user
    - Response with status code and duration
    - Provides request_id for tracing
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        # Generate unique request ID
        request_id = str(uuid.uuid4())[:8]
        request.request_id = request_id

        # Skip logging for static files and health checks
        if self._should_skip_logging(request.path):
            return self.get_response(request)

        # Get user identifier
        user = "anonymous"
        if hasattr(request, "user") and request.user.is_authenticated:
            user = request.user.email or str(request.user.id)

        # Bind context to logger for this request
        with logger.contextualize(
            request_id=request_id,
            user=user,
            method=request.method,
            path=request.path,
        ):
            start_time = time.time()

            logger.debug(
                "Request started",
                client_ip=self._get_client_ip(request),
                user_agent=request.META.get("HTTP_USER_AGENT", "")[:100],
            )

            try:
                response = self.get_response(request)
            except Exception as e:
                # Log exception and re-raise
                logger.exception(
                    "Request failed with exception",
                    exception_type=type(e).__name__,
                )
                raise

            # Calculate duration
            duration = (time.time() - start_time) * 1000  # ms

            # Log access with status
            try:
                log_level = (
                    "info" if response.status_code < 400 else "warning" if response.status_code < 500 else "error"
                )

                # Log access entry
                logger.bind(
                    access_log=True,
                    status=response.status_code,
                    duration=f"{duration:.2f}",
                ).log(
                    log_level.upper(),
                    f"{request.method} {request.path} - {response.status_code}",
                )
            except Exception:
                # Observability should not crash the request
                pass

            return response

    def _should_skip_logging(self, path: str) -> bool:
        """Check if path should skip logging."""
        skip_prefixes = [
            "/static/",
            "/media/",
            "/favicon.ico",
            "/api/health/",
            "/__debug__/",
        ]
        return any(path.startswith(prefix) for prefix in skip_prefixes)

    def _get_client_ip(self, request) -> str:
        """Extract client IP from request headers."""
        x_forwarded_for = request.META.get("HTTP_X_FORWARDED_FOR")
        if x_forwarded_for:
            return x_forwarded_for.split(",")[0].strip()
        return request.META.get("REMOTE_ADDR", "")


class DebugModeMiddleware:
    """
    Middleware to enable debug mode for the admin panel.

    When ?debug=true is passed to any admin URL:
    - Sets 'admin_debug_mode' in session to True
    - Enables visibility of sensitive sections (observability, hijack)

    When ?debug=false is passed:
    - Removes the debug mode flag

    This allows developers to access sensitive features without exposing
    them to regular admin users.
    """

    DEBUG_SESSION_KEY = "admin_debug_mode"

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        # Check for debug parameter on admin pages
        if request.path.startswith("/admin/") or request.path.startswith("/observability/"):
            debug_param = request.GET.get("debug", "").lower()

            if debug_param == "true":
                request.session[self.DEBUG_SESSION_KEY] = True
                request.session.modified = True
                logger.info("Debug mode enabled for admin session", user=getattr(request.user, "email", "anonymous"))
            elif debug_param == "false":
                request.session.pop(self.DEBUG_SESSION_KEY, None)
                request.session.modified = True
                logger.info("Debug mode disabled for admin session", user=getattr(request.user, "email", "anonymous"))

        return self.get_response(request)


def is_debug_mode_enabled(request):
    """Check if debug mode is enabled for the current session."""
    if not hasattr(request, "session"):
        return False
    return request.session.get(DebugModeMiddleware.DEBUG_SESSION_KEY, False)
