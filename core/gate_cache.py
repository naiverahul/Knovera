"""Ed25519-signed pending-gate snapshot for offline PWA confirm."""

from __future__ import annotations

import base64
import hashlib
import json
from datetime import timedelta

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from django.conf import settings
from django.utils import timezone

from .models import Dispatch

SIGN_FIELDS = (
    "id",
    "slip_no",
    "qr_token",
    "party",
    "vehicle",
    "can_dispatch",
    "cache_seq",
    "issued_at",
    "expires_at",
)


def canonical(obj) -> bytes:
    return json.dumps(obj, separators=(",", ":"), sort_keys=True, ensure_ascii=False).encode("utf-8")


def _seed() -> bytes:
    raw = (getattr(settings, "GATE_CACHE_SIGNING_KEY", "") or "").strip()
    if raw:
        try:
            blob = bytes.fromhex(raw)
        except ValueError:
            blob = base64.b64decode(raw)
        if len(blob) != 32:
            raise ValueError("GATE_CACHE_SIGNING_KEY must be 32 bytes")
        return blob
    return hashlib.sha256(f"{settings.SECRET_KEY}:gate-cache-ed25519".encode()).digest()


def private_key() -> Ed25519PrivateKey:
    return Ed25519PrivateKey.from_private_bytes(_seed())


def public_key_b64() -> str:
    return base64.b64encode(private_key().public_key().public_bytes_raw()).decode("ascii")


def sign_bytes(data: bytes) -> str:
    return base64.b64encode(private_key().sign(data)).decode("ascii")


def verify_bytes(data: bytes, signature_b64: str, pubkey_b64: str) -> bool:
    try:
        key = Ed25519PublicKey.from_public_bytes(base64.b64decode(pubkey_b64))
        key.verify(base64.b64decode(signature_b64), data)
        return True
    except (InvalidSignature, ValueError, TypeError):
        return False


def _slip_row(dispatch: Dispatch, issued_at: str, expires_at: str) -> dict:
    can_dispatch = dispatch.gated_at is None and dispatch.status == Dispatch.Status.PUBLISHED
    return {
        "id": dispatch.pk,
        "slip_no": dispatch.slip_no,
        "qr_token": dispatch.qr_token,
        "party": dispatch.party.name,
        "vehicle": dispatch.vehicle_number or "",
        "can_dispatch": can_dispatch,
        "cache_seq": dispatch.pk,
        "issued_at": issued_at,
        "expires_at": expires_at,
    }


def build_snapshot(dispatches) -> dict:
    ttl = int(getattr(settings, "GATE_CACHE_TTL_SECONDS", 14400))
    now = timezone.now()
    issued_at = now.isoformat()
    expires_at = (now + timedelta(seconds=ttl)).isoformat()
    slips = [_slip_row(d, issued_at, expires_at) for d in dispatches]
    payload = {"issued_at": issued_at, "expires_at": expires_at, "slips": slips}
    signature = sign_bytes(canonical(payload))
    return {
        "ok": True,
        "issued_at": issued_at,
        "expires_at": expires_at,
        "slips": slips,
        "signature": signature,
    }


def verify_snapshot(body: dict, pubkey_b64: str) -> bool:
    payload = {
        "issued_at": body.get("issued_at"),
        "expires_at": body.get("expires_at"),
        "slips": body.get("slips") or [],
    }
    return verify_bytes(canonical(payload), body.get("signature") or "", pubkey_b64)
