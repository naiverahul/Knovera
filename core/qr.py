"""Dispatch-slip QR: UUID payload, ECC H, 4-module quiet zone."""

from __future__ import annotations

import base64
import io
import uuid

BORDER = 4
BOX_SIZE = 12
PRINT_SIZES_MM = (25, 35, 50, 75)
DEFAULT_PRINT_MM = 50


class QrIntegrityError(Exception):
    """Generated PNG did not round-trip to the payload. Do not print."""


def normalize_qr_token(raw: str) -> str:
    s = (raw or "").strip()
    try:
        return str(uuid.UUID(s))
    except ValueError:
        return s


def tokens_match(got: str, expected: str) -> bool:
    return normalize_qr_token(got) == normalize_qr_token(expected)


def print_size_mm(raw) -> int:
    s = ("" if raw is None else str(raw)).strip().lower().removesuffix("mm")
    try:
        n = int(s)
    except ValueError:
        return DEFAULT_PRINT_MM
    return n if n in PRINT_SIZES_MM else DEFAULT_PRINT_MM


def _code(text: str):
    import qrcode
    from qrcode.constants import ERROR_CORRECT_H

    payload = (text or "").strip()
    if not payload:
        raise QrIntegrityError("Empty QR payload")
    qr = qrcode.QRCode(
        error_correction=ERROR_CORRECT_H,
        box_size=BOX_SIZE,
        border=BORDER,
    )
    qr.add_data(payload)
    qr.make(fit=True)
    return qr


def _png(qr) -> bytes:
    buf = io.BytesIO()
    qr.make_image(fill_color="black", back_color="white").save(buf, format="PNG")
    return buf.getvalue()


def _svg(qr) -> bytes:
    from qrcode.image.svg import SvgPathImage

    class WhiteSvg(SvgPathImage):
        background = "#ffffff"

    buf = io.BytesIO()
    qr.make_image(image_factory=WhiteSvg).save(buf)
    return buf.getvalue()


def decode_png(png: bytes) -> str:
    import zxingcpp
    from PIL import Image

    im = Image.open(io.BytesIO(png))
    hits = zxingcpp.read_barcodes(im, formats=zxingcpp.BarcodeFormat.QRCode)
    if not hits:
        raise QrIntegrityError("QR did not decode")
    return hits[0].text


def render_pair(text: str) -> tuple[bytes, bytes]:
    qr = _code(text)
    png = _png(qr)
    got = decode_png(png)
    if not tokens_match(got, text):
        raise QrIntegrityError("QR round-trip mismatch")
    return png, _svg(qr)


def png_bytes(text: str) -> bytes:
    return render_pair(text)[0]


def svg_data_uri(text: str) -> str:
    _, svg = render_pair(text)
    return "data:image/svg+xml;base64," + base64.b64encode(svg).decode("ascii")
