"""Keeps the device list fresh, enforces feature grants, and Owner 2FA setup."""

from django.contrib import messages
from django.shortcuts import redirect
from django.utils import timezone

from . import access, security, two_factor_policy
from .models import UserSession

TOUCH_SECONDS = 120  # how often a browsing session refreshes its "last seen"
LAST_TOUCH_KEY = "session_touched_at"


class ActiveSessionMiddleware:
    """Mirrors the logged-in Django session into UserSession so it can be
    listed and signed out from the Devices screen."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated and request.session.session_key:
            self._touch(request, user)
        return self.get_response(request)

    def _touch(self, request, user):
        now = timezone.now()
        last = request.session.get(LAST_TOUCH_KEY)
        if last and (now - timezone.datetime.fromisoformat(last)).total_seconds() < TOUCH_SECONDS:
            return
        request.session[LAST_TOUCH_KEY] = now.isoformat()
        updated = UserSession.objects.filter(
            session_key=request.session.session_key, user=user
        ).update(last_seen_at=now, ip_address=security.client_ip(request))
        if not updated:
            # Session started before this feature existed, or was revoked elsewhere.
            security.record_session(request, user)


class AccessControlMiddleware:
    """Logged-in users only reach screens they were granted."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        user = getattr(request, "user", None)
        if user is None or not user.is_authenticated:
            return None
        if request.path.startswith(("/static/", "/media/")):
            return None
        feature = access.resolve_feature(request)
        if access._allowed_for_request(user, feature):
            return None
        return access.deny_response(request)


class TwoFactorSetupMiddleware:
    """Owners cannot use the app until Google Authenticator is set up."""

    EXEMPT_URL_NAMES = {
        "two-factor-setup", "two-factor-verify", "login", "logout",
    }

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        user = getattr(request, "user", None)
        url_name = getattr(request.resolver_match, "url_name", None)
        if (
            user is None
            or not user.is_authenticated
            or url_name in self.EXEMPT_URL_NAMES
            or request.path.startswith(("/static/", "/media/", "/api/"))
        ):
            return None
        if not two_factor_policy.setup_mandatory(user) or security.active_device(user):
            return None
        messages.warning(
            request,
            "Owner accounts must protect this company data with Google Authenticator. "
            "Scan the QR code to finish.",
        )
        return redirect("two-factor-setup")
