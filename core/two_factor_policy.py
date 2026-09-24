"""Single gate for Google Authenticator — dev branch can turn the whole flow off
without touching login/setup/middleware code.

Production (main): TWO_FACTOR_ENABLED defaults True; dev/local_settings.py absent.
Dev branch: dev/local_settings.py sets TWO_FACTOR_ENABLED = False.
"""

from django.conf import settings

from . import security


def is_enabled() -> bool:
    return getattr(settings, "TWO_FACTOR_ENABLED", True)


def login_needs_verification(user) -> bool:
    """Password ok but user still needs the 6-digit code (or trusted cookie)."""
    return is_enabled() and security.active_device(user) is not None


def setup_mandatory(user) -> bool:
    """Every account must scan the QR before using the app."""
    if not is_enabled():
        return False
    return security.two_factor_required(user)


def owner_mandatory(user) -> bool:
    """Nobody can disable 2FA while the requirement is on."""
    if not is_enabled():
        return False
    return security.two_factor_required(user)
