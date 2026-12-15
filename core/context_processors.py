"""Template context shared across chrome (unread count + access keys)."""


def notifications(request):
    if not getattr(request, "user", None) or not request.user.is_authenticated:
        return {"notif_unread": 0, "notif_kinds": []}
    from .access import notification_kinds
    from .models import AppNotification

    kinds = notification_kinds(request.user)
    if not kinds:
        return {"notif_unread": 0, "notif_kinds": []}
    return {
        "notif_unread": AppNotification.objects.filter(is_read=False, kind__in=kinds).count(),
        "notif_kinds": kinds,
    }


def access(request):
    if not getattr(request, "user", None) or not request.user.is_authenticated:
        return {"access_keys": frozenset(), "home_url": "/"}
    from django.urls import reverse

    from .access import fallback_url_name, granted_keys

    return {
        "access_keys": granted_keys(request.user),
        "home_url": reverse(fallback_url_name(request.user)),
    }


def branding(request):
    from django.conf import settings

    from .models import CompanyProfile

    company = CompanyProfile.get()
    name = (company.name or "").strip()
    return {
        "app_name": getattr(settings, "APP_DISPLAY_NAME", "Orflax ERP"),
        "company_name": name,
        "mobile_asset": _mobile_asset(),
        "script_prefix": getattr(settings, "SCRIPT_PREFIX", "") or "",
        "csrf_cookie_name": getattr(settings, "CSRF_COOKIE_NAME", "csrftoken"),
        "production_in_erp": getattr(settings, "PRODUCTION_IN_ERP", False),
        "erp_url": getattr(settings, "ERP_URL", "/") or "/",
    }


def _mobile_asset() -> str:
    from pathlib import Path

    root = Path(__file__).resolve().parent / "static" / "core" / "mobile"
    try:
        return str(int((root / "app.css").stat().st_mtime) ^ int((root / "app.js").stat().st_mtime))
    except OSError:
        return "3"
