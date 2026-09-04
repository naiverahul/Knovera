"""Detect the mobile PWA host (app.voltxresources.com) vs the desktop ERP."""

import re

from django.conf import settings

# iPad stays on desktop ERP (office). Phones get the PWA even on the desktop host.
_PHONE_UA = re.compile(
    r"(iPhone|iPod|Android.*Mobile|webOS|BlackBerry|IEMobile|Opera Mini)",
    re.I,
)


def host_name(request) -> str:
    return (request.get_host() or "").split(":")[0].lower()


def is_mobile_host(request) -> bool:
    host = host_name(request)
    if host.startswith("app."):
        return True
    extra = getattr(settings, "MOBILE_HOSTS", ())
    return host in extra


def is_phone_ua(request) -> bool:
    ch = (request.META.get("HTTP_SEC_CH_UA_MOBILE") or "").strip()
    if ch == "?1":
        return True
    if ch == "?0":
        return False
    ua = request.META.get("HTTP_USER_AGENT") or ""
    if "iPad" in ua:
        return False
    return bool(_PHONE_UA.search(ua))


def wants_mobile_shell(request) -> bool:
    """Serve /app/ at / — dedicated mobile host, or a phone on the desktop host."""
    return is_mobile_host(request) or is_phone_ua(request)


def wants_mobile_chrome(request) -> bool:
    """Login / 2FA should use the mobile shell when the user is heading to /app/."""
    if wants_mobile_shell(request):
        return True
    nxt = (request.GET.get("next") or request.POST.get("next") or "")[:200]
    if nxt.startswith("/app"):
        return True
    pending = request.session.get("pending_2fa_next") or ""
    return str(pending).startswith("/app")
