"""Detect the mobile PWA host (app.voltxresources.com) vs the desktop ERP."""

from django.conf import settings


def host_name(request) -> str:
    return (request.get_host() or "").split(":")[0].lower()


def is_mobile_host(request) -> bool:
    host = host_name(request)
    if host.startswith("app."):
        return True
    extra = getattr(settings, "MOBILE_HOSTS", ())
    return host in extra


def wants_mobile_chrome(request) -> bool:
    """Login / 2FA should use the mobile shell when the user is heading to /app/."""
    if is_mobile_host(request):
        return True
    nxt = (request.GET.get("next") or request.POST.get("next") or "")[:200]
    if nxt.startswith("/app"):
        return True
    pending = request.session.get("pending_2fa_next") or ""
    return str(pending).startswith("/app")
