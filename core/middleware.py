"""Keeps the device list fresh, enforces feature grants, Owner 2FA setup, and
serves printable pages as PDF."""

import logging
import re

from django.contrib import messages
from django.http import HttpResponse, JsonResponse
from django.shortcuts import redirect
from django.urls import reverse
from django.utils import timezone
from django.utils.text import slugify

from . import access, branding, pdf, security, two_factor_policy
from .mobile_host import MOBILE, chosen_experience, is_mobile_host
from .models import UserSession

log = logging.getLogger(__name__)

TOUCH_SECONDS = 120  # how often a browsing session refreshes its "last seen"
LAST_TOUCH_KEY = "session_touched_at"


class MobileHostMiddleware:
    """Host flag only. Shell is chosen after login, not by UA or app.* rewrite."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.is_mobile_host = is_mobile_host(request)
        return self.get_response(request)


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
        if request.path.startswith((
            "/static/", "/media/",
            "/app/sw.js", "/app/manifest.json", "/app/app.css", "/app/app.js",
        )):
            return None
        feature = access.resolve_feature(request)
        if access._allowed_for_request(user, feature):
            return None
        return access.deny_response(request)


class TwoFactorSetupMiddleware:
    """Signed-in users cannot use the app until Google Authenticator is set up.

    Machine agents (scale / backup) stay exempt. Browser APIs — including
    /api/mobile/ and /api/gate/ used by the PWA — must not skip this check.
    """

    EXEMPT_URL_NAMES = {
        "two-factor-setup", "two-factor-verify", "login", "logout",
    }
    EXEMPT_PREFIXES = (
        "/static/",
        "/media/",
        "/app/sw.js",
        "/app/manifest.json",
        "/app/app.css",
        "/app/app.js",
        "/api/scale/",
        "/api/backup/",
    )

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
            or request.path.startswith(self.EXEMPT_PREFIXES)
        ):
            return None
        if not two_factor_policy.setup_mandatory(user) or security.active_device(user):
            return None
        if request.path.startswith("/api/"):
            return JsonResponse(
                {
                    "detail": (
                        "Set up Google Authenticator before using this app."
                    ),
                    "code": "2fa_setup",
                },
                status=403,
            )
        messages.warning(
            request,
            "Protect this company data with Google Authenticator. "
            "Scan the QR code to finish.",
        )
        if chosen_experience(request) == MOBILE or request.path.startswith("/app/"):
            return redirect(reverse("two-factor-setup") + "?next=/app/")
        return redirect("two-factor-setup")


class PdfRenderMiddleware:
    """Serves any printable page as a PDF when `?format=pdf` is present.

    Keeping the conversion here means every current and future print screen —
    vouchers, slips, reports, lists — goes out through one code path that
    carries the YTNA AI watermark and credit line. JSON, Excel and CSV
    responses are untouched, so e-invoice payloads stay byte-exact.
    """

    PARAM = "format"
    VALUE = "pdf"

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if self._is_csv(response):
            return self._tag_csv(response)
        if not self._wants_pdf(request, response):
            return response
        options = pdf.PdfOptions(landscape=request.GET.get("landscape") == "1")
        try:
            payload = pdf.html_to_pdf(response.content.decode(response.charset), options)
        except pdf.PdfError:
            log.exception("PDF conversion failed for %s; serving HTML instead", request.path)
            messages.error(
                request, "Could not build the PDF. Showing the print page instead.",
            )
            self._open_browser_print(response)
            return response
        out = HttpResponse(payload, content_type="application/pdf")
        out["Content-Disposition"] = f'inline; filename="{self._filename(request, response)}"'
        return out

    def _media_type(self, response) -> str:
        raw = response.headers.get("Content-Type") or ""
        return raw.split(";")[0].strip().lower()

    def _is_csv(self, response) -> bool:
        if getattr(response, "streaming", False) or response.status_code != 200:
            return False
        return self._media_type(response) in {"text/csv", "application/csv"}

    def _tag_csv(self, response):
        """CSV cannot hold a watermark, so the credit goes on its own last row."""
        charset = response.charset or "utf-8"
        body = response.content.decode(charset)
        line = branding.credit_line()
        if branding.CREDIT_PREFIX in body:
            return response
        if body and not body.endswith("\n"):
            body += "\r\n"
        response.content = f"{body}\r\n{line}\r\n".encode(charset)
        response["Content-Length"] = str(len(response.content))
        return response

    def _wants_pdf(self, request, response) -> bool:
        if request.method != "GET" or request.GET.get(self.PARAM) != self.VALUE:
            return False
        if getattr(response, "streaming", False) or response.status_code != 200:
            return False
        return self._media_type(response) == "text/html"

    def _open_browser_print(self, response):
        """Use native printing when the optional server PDF engine is unavailable."""
        charset = response.charset or "utf-8"
        body = response.content.decode(charset)
        script = "<script>window.addEventListener('load',()=>window.print())</script>"
        response.content = body.replace("</body>", f"{script}</body>", 1).encode(charset)

    def _filename(self, request, response) -> str:
        title = ""
        match = re.search(rb"<title>(.*?)</title>", response.content, re.S)
        if match:
            title = match.group(1).decode(response.charset, "replace")
        slug = slugify(title.split("|")[0]) or slugify(request.path) or "document"
        return f"{slug[:80]}.pdf"


# Write routes the tutorial cookie must not reach. GET stays open.
_TUTORIAL_WRITE_PREFIXES = (
    "/parties/",
    "/products/",
    "/units/",
    "/categories/",
    "/banks/",
    "/vouchers/",
    "/purchases/",
    "/production/",
    "/dispatch/",
    "/packaging/",
    "/reels/",
    "/booking/",
    "/bills/",
    "/expenses/",
    "/api/booking",
    "/api/mobile/party/",
    "/api/mobile/bill",
    "/api/mobile/purchase",
    "/api/mobile/booking",
    "/api/mobile/production",
    "/api/mobile/voucher",
    "/api/mobile/dispatch",
    "/api/mobile/expenses",
)


class TutorialLockMiddleware:
    """Cookie knovera_tutorial=1 blocks writes. No session key, no log."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if (
            request.COOKIES.get("knovera_tutorial") == "1"
            and request.method in ("POST", "PUT", "PATCH", "DELETE")
            and request.path.startswith(_TUTORIAL_WRITE_PREFIXES)
        ):
            return HttpResponse("Tutorial practice is not saved.", status=409)
        return self.get_response(request)
