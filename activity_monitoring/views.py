from django.contrib.auth.mixins import LoginRequiredMixin
from django.http import JsonResponse
from django.shortcuts import redirect
from django.views import View
from rest_framework import permissions, status, views
from rest_framework.response import Response


class ActivityIngestView(views.APIView):
    """Activity monitoring is disabled; instruct any active tracker to stop."""

    authentication_classes = []
    permission_classes = [permissions.AllowAny]

    def post(self, request, *args, **kwargs):
        return Response(
            {
                "status": "disabled",
                "tracking_enabled": False,
                "action": "stop",
                "message": "Activity monitoring has been disabled.",
            },
            status=status.HTTP_410_GONE,
        )

    def get(self, request, *args, **kwargs):
        return self.post(request, *args, **kwargs)


class HeartbeatView(views.APIView):
    """Activity monitoring heartbeat is disabled."""

    authentication_classes = []
    permission_classes = [permissions.AllowAny]

    def post(self, request, *args, **kwargs):
        return Response(
            {
                "status": "disabled",
                "tracking_enabled": False,
                "action": "stop",
            },
            status=status.HTTP_410_GONE,
        )

    def get(self, request, *args, **kwargs):
        return self.post(request, *args, **kwargs)


class ActivityDashboardView(LoginRequiredMixin, View):
    """Redirect away from disabled Activity Monitoring dashboard."""

    def get(self, request, *args, **kwargs):
        return redirect("dashboard")


class BrowserActivityDetailView(LoginRequiredMixin, View):
    """Redirect away from disabled Browser Activity view."""

    def get(self, request, *args, **kwargs):
        return redirect("dashboard")


class AppActivityDetailView(LoginRequiredMixin, View):
    """Redirect away from disabled App Activity view."""

    def get(self, request, *args, **kwargs):
        return redirect("dashboard")


def download_agent(request):
    """Agent download is disabled."""
    return JsonResponse(
        {"status": "disabled", "message": "Activity monitoring has been disabled."},
        status=410,
    )


def delete_screenshot(request, screenshot_id):
    """Screenshot deletion endpoint is disabled."""
    return JsonResponse(
        {"status": "disabled", "message": "Activity monitoring has been disabled."},
        status=410,
    )
