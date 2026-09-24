"""Two-factor helpers: trusted-device cookies, recovery codes, session records."""

import hashlib
import secrets

from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.core.cache import cache
from django.utils import timezone

from .models import RecoveryCode, TrustedDevice, TwoFactorDevice, UserSession

TRUST_COOKIE = "stockflow_trusted_device"
TRUSTED_DEVICE_DAYS = getattr(settings, "TRUSTED_DEVICE_DAYS", 30)
TRUST_COOKIE_MAX_AGE = TRUSTED_DEVICE_DAYS * 24 * 3600
RECOVERY_CODE_COUNT = 10
RECOVERY_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no look-alike chars


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


# ---------------------------------------------------------------- request info

def client_ip(request) -> str | None:
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
    ip = forwarded.split(",")[0].strip() if forwarded else request.META.get("REMOTE_ADDR", "")
    return ip or None


def device_label(request) -> str:
    """Short human label like "Chrome on Windows" for the device list."""
    ua = request.META.get("HTTP_USER_AGENT", "")
    browsers = [
        ("Edg/", "Edge"), ("OPR/", "Opera"), ("Chrome/", "Chrome"),
        ("Firefox/", "Firefox"), ("Safari/", "Safari"),
    ]
    systems = [
        ("Windows", "Windows"), ("Android", "Android"), ("iPhone", "iPhone"), ("iPad", "iPad"),
        ("Mac OS X", "Mac"), ("Macintosh", "Mac"), ("Linux", "Linux"),
    ]
    browser = next((name for token, name in browsers if token in ua), "Browser")
    system = next((name for token, name in systems if token in ua), "Unknown OS")
    return f"{browser} on {system}"


def user_agent(request) -> str:
    return request.META.get("HTTP_USER_AGENT", "")[:300]


# ---------------------------------------------------------------- login throttle

def _max_attempts() -> int:
    return getattr(settings, "LOGIN_MAX_ATTEMPTS", 8)


def _lockout_seconds() -> int:
    return getattr(settings, "LOGIN_LOCKOUT_SECONDS", 900)


def _login_attempt_key(request, username: str) -> str:
    who = (username or "").strip().lower()
    where = client_ip(request) or "unknown"
    return "login-fails:" + hashlib.sha256(f"{who}|{where}".encode()).hexdigest()


def login_lockout_seconds(request, username: str) -> int:
    """Seconds left before this username/IP pair may try a password again."""
    entry = cache.get(_login_attempt_key(request, username))
    if not entry or entry["count"] < _max_attempts():
        return 0
    left = int(entry["until"] - timezone.now().timestamp())
    return max(left, 0)


def note_login_failure(request, username: str) -> None:
    key = _login_attempt_key(request, username)
    window = _lockout_seconds()
    entry = cache.get(key) or {"count": 0, "until": 0}
    entry["count"] += 1
    entry["until"] = timezone.now().timestamp() + window
    cache.set(key, entry, window)


def clear_login_failures(request, username: str) -> None:
    cache.delete(_login_attempt_key(request, username))


# ---------------------------------------------------------------- 2FA state

def active_device(user) -> TwoFactorDevice | None:
    if not user or not user.is_authenticated:
        return None
    device = TwoFactorDevice.objects.filter(user=user, confirmed_at__isnull=False).first()
    return device


def is_owner(user) -> bool:
    return bool(user) and user.is_authenticated and (
        user.is_superuser or user.groups.filter(name="Owner").exists()
    )


def two_factor_required(user) -> bool:
    """Every signed-in user must run Google Authenticator.

    REQUIRE_OWNER_2FA=False (tests, or STOCKFLOW_REQUIRE_OWNER_2FA=0) turns
    the requirement off for the whole company. Machine paths /api/scale/ and
    /api/backup/ stay exempt in middleware.
    """
    if not getattr(settings, "TWO_FACTOR_ENABLED", True):
        return False
    if not getattr(settings, "REQUIRE_OWNER_2FA", True):
        return False
    return bool(user) and user.is_authenticated


# ---------------------------------------------------------------- recovery codes

def generate_recovery_codes(user) -> list[str]:
    """Replace any existing codes and return the plaintext set — shown once."""
    RecoveryCode.objects.filter(user=user).delete()
    codes = []
    for _ in range(RECOVERY_CODE_COUNT):
        raw = "".join(secrets.choice(RECOVERY_ALPHABET) for _ in range(10))
        codes.append(f"{raw[:5]}-{raw[5:]}")
    RecoveryCode.objects.bulk_create(
        [RecoveryCode(user=user, code_hash=make_password(c)) for c in codes]
    )
    return codes


def normalize_recovery_code(raw: str) -> str:
    cleaned = (raw or "").strip().upper().replace(" ", "").replace("-", "")
    return f"{cleaned[:5]}-{cleaned[5:]}" if len(cleaned) == 10 else cleaned


def consume_recovery_code(user, raw: str) -> bool:
    candidate = normalize_recovery_code(raw)
    if not candidate:
        return False
    for code in RecoveryCode.objects.filter(user=user, used_at__isnull=True):
        if check_password(candidate, code.code_hash):
            code.used_at = timezone.now()
            code.save(update_fields=["used_at"])
            return True
    return False


def unused_recovery_count(user) -> int:
    return RecoveryCode.objects.filter(user=user, used_at__isnull=True).count()


# ---------------------------------------------------------------- trusted devices

def find_trusted_device(request, user) -> TrustedDevice | None:
    token = request.COOKIES.get(TRUST_COOKIE)
    if not token:
        return None
    device = TrustedDevice.objects.filter(token_hash=_hash_token(token), user=user).first()
    if not device or not device.is_valid:
        return None
    return device


def remember_device(request, response, user) -> TrustedDevice:
    token = secrets.token_urlsafe(32)
    device = TrustedDevice.objects.create(
        user=user,
        token_hash=_hash_token(token),
        label=device_label(request),
        ip_address=client_ip(request),
        user_agent=user_agent(request),
        expires_at=TrustedDevice.default_expiry(),
    )
    response.set_cookie(
        TRUST_COOKIE,
        token,
        max_age=TRUST_COOKIE_MAX_AGE,
        httponly=True,
        secure=getattr(settings, "SECURE_COOKIES", False),
        samesite="Lax",
    )
    return device


def touch_trusted_device(device: TrustedDevice) -> None:
    device.last_used_at = timezone.now()
    device.save(update_fields=["last_used_at"])


def revoke_trusted_device(device: TrustedDevice) -> None:
    device.revoked_at = timezone.now()
    device.save(update_fields=["revoked_at"])


# ---------------------------------------------------------------- session records

def record_session(request, user, trusted_device=None) -> UserSession:
    if not request.session.session_key:
        request.session.save()
    record, _ = UserSession.objects.update_or_create(
        session_key=request.session.session_key,
        defaults={
            "user": user,
            "label": device_label(request),
            "ip_address": client_ip(request),
            "user_agent": user_agent(request),
            "trusted_device": trusted_device,
            "last_seen_at": timezone.now(),
        },
    )
    return record


def end_session(record: UserSession) -> None:
    """Drop the Django session too, so that browser is logged out immediately."""
    from django.contrib.sessions.models import Session

    Session.objects.filter(session_key=record.session_key).delete()
    record.delete()


def end_all_sessions(user, keep_session_key: str | None = None) -> int:
    records = UserSession.objects.filter(user=user)
    if keep_session_key:
        records = records.exclude(session_key=keep_session_key)
    count = 0
    for record in records:
        end_session(record)
        count += 1
    return count
