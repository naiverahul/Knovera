"""Mobile PWA vs desktop ERP — user picks after login, not by UA or host."""

from django.conf import settings
from django.urls import reverse

COOKIE = "knovera_experience"
SESSION_KEY = "knovera_experience"
MOBILE = "mobile"
DESKTOP = "desktop"
VALUES = frozenset({MOBILE, DESKTOP})
COOKIE_MAX_AGE = 365 * 24 * 3600


def host_name(request) -> str:
    return (request.get_host() or "").split(":")[0].lower()


def is_mobile_host(request) -> bool:
    host = host_name(request)
    if host.startswith("app."):
        return True
    extra = getattr(settings, "MOBILE_HOSTS", ())
    return host in extra


def chosen_experience(request) -> str | None:
    for raw in (request.session.get(SESSION_KEY), request.COOKIES.get(COOKIE)):
        if raw in VALUES:
            return raw
    return None


def experience_path(choice: str) -> str:
    return reverse("mobile-app") if choice == MOBILE else reverse("dashboard")


def post_login_path(request) -> str:
    choice = chosen_experience(request)
    if choice:
        return experience_path(choice)
    return reverse("experience-choose")


def apply_experience(request, response, choice: str, remember: bool) -> None:
    if choice not in VALUES:
        return
    request.session[SESSION_KEY] = choice
    if remember:
        response.set_cookie(
            COOKIE,
            choice,
            max_age=COOKIE_MAX_AGE,
            httponly=True,
            secure=getattr(settings, "SECURE_COOKIES", False),
            samesite="Lax",
        )
    elif COOKIE in request.COOKIES:
        response.delete_cookie(COOKIE)


def wants_mobile_shell(request) -> bool:
    return chosen_experience(request) == MOBILE


def wants_mobile_chrome(request) -> bool:
    """Login / 2FA shell follows a saved Mobile choice, never the User-Agent."""
    if wants_mobile_shell(request):
        return True
    return request.path.startswith("/app/")
