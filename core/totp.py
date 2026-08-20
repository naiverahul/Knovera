"""RFC 6238 TOTP, implemented on the standard library only.

Compatible with Google Authenticator / Authy / Microsoft Authenticator:
SHA-1, 6 digits, 30 second steps, base32 secret.
"""

import base64
import hashlib
import hmac
import secrets
import struct
import time
from urllib.parse import quote

DIGITS = 6
PERIOD = 30
SECRET_BYTES = 20  # 160-bit, the size Google Authenticator expects


def random_secret() -> str:
    """Base32 secret without padding — what the QR code and manual entry use."""
    return base64.b32encode(secrets.token_bytes(SECRET_BYTES)).decode().rstrip("=")


def normalize_secret(raw: str) -> str:
    return (raw or "").strip().replace(" ", "").upper()


def _decode_secret(secret: str) -> bytes:
    secret = normalize_secret(secret)
    padding = "=" * (-len(secret) % 8)
    return base64.b32decode(secret + padding, casefold=True)


def code_at(secret: str, counter: int) -> str:
    digest = hmac.new(_decode_secret(secret), struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF
    return str(value % (10 ** DIGITS)).zfill(DIGITS)


def current_counter(at: float | None = None) -> int:
    return int((at if at is not None else time.time()) // PERIOD)


def verify(secret: str, code: str, window: int = 1, after_counter: int = 0) -> int | None:
    """Return the matched counter, or None. Codes at or below after_counter are
    rejected so a stolen code cannot be replayed inside its 30 second window."""
    code = (code or "").strip().replace(" ", "").replace("-", "")
    if not code.isdigit() or len(code) != DIGITS:
        return None
    now = current_counter()
    for counter in range(now - window, now + window + 1):
        if counter <= after_counter or counter < 0:
            continue
        if hmac.compare_digest(code_at(secret, counter), code):
            return counter
    return None


def provisioning_uri(secret: str, account: str, issuer: str) -> str:
    """otpauth:// URI to render as the QR code the phone scans."""
    label = quote(f"{issuer}:{account}", safe="")
    return (
        f"otpauth://totp/{label}?secret={normalize_secret(secret)}"
        f"&issuer={quote(issuer, safe='')}&algorithm=SHA1&digits={DIGITS}&period={PERIOD}"
    )
