"""Cap tool JSON. Never dump ledgers or ORM rows into the model."""

from __future__ import annotations

import json
from datetime import date, datetime
from decimal import Decimal

from django.conf import settings

from core.inr import inr_amount


def max_rows() -> int:
    return int(getattr(settings, "CHAT_TOOL_MAX_ROWS", 50))


def max_bytes() -> int:
    return int(getattr(settings, "CHAT_TOOL_MAX_BYTES", 16 * 1024))


def ledger_line_cap() -> int:
    return 20


def money(val) -> dict:
    if val is None:
        val = Decimal("0")
    if not isinstance(val, Decimal):
        val = Decimal(str(val))
    return {"amount": str(val), "inr": inr_amount(val)}


def as_iso(val) -> str:
    if val is None:
        return ""
    if isinstance(val, datetime):
        return val.date().isoformat()
    if isinstance(val, date):
        return val.isoformat()
    return str(val)


def _default(obj):
    if isinstance(obj, Decimal):
        return str(obj)
    if isinstance(obj, (date, datetime)):
        return as_iso(obj)
    raise TypeError(type(obj).__name__)


def cap_list(rows: list, limit: int | None = None) -> tuple[list, bool]:
    n = max_rows() if limit is None else limit
    if len(rows) <= n:
        return rows, False
    return rows[:n], True


def bounded(payload: dict) -> dict:
    text = json.dumps(payload, default=_default, ensure_ascii=False)
    if len(text.encode("utf-8")) <= max_bytes():
        return payload
    return {
        "ok": False,
        "error": "Result too large. Narrow the question.",
        "truncated": True,
    }


def dumps(payload: dict) -> str:
    return json.dumps(bounded(payload), default=_default, ensure_ascii=False)
