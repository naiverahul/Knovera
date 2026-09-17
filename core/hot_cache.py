"""Versioned Redis/LocMem snapshots for hot read paths.

Rate-eval has its own module. This covers dashboard KPIs and booking picker
APIs so repeat GETs do not rebuild from Postgres until a write bumps the epoch.
TTL is a backstop if a signal is missed.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import Any, Callable

from django.conf import settings
from django.core.cache import cache
from django.utils import timezone

_VER_DASH = "hot:ver:dash"
_VER_BOOK = "hot:ver:book"
_DASH = "hot:dash:{date}:v{ver}"
_BAL = "hot:bb:{party}:{kind}:{pids}:{exb}:{exk}:v{ver}"
_STAND = "hot:bs:{party}:{kind}:{exb}:{exp}:v{ver}"


def _ttl() -> int:
    return int(getattr(settings, "HOT_CACHE_TTL", 60))


def _ver(key: str) -> int:
    v = cache.get(key)
    if v is None:
        cache.set(key, 0, None)
        return 0
    return int(v)


def _incr(key: str) -> None:
    try:
        cache.incr(key)
    except ValueError:
        cache.set(key, 1, None)


def bump_dashboard() -> None:
    _incr(_VER_DASH)


def bump_booking() -> None:
    _incr(_VER_BOOK)
    bump_dashboard()


def dash_version() -> int:
    return _ver(_VER_DASH)


def book_version() -> int:
    return _ver(_VER_BOOK)


def _ids_token(ids) -> str:
    if not ids:
        return "all"
    return ",".join(str(i) for i in sorted(ids))


def get_dashboard(builder: Callable[[], dict]) -> dict:
    today = timezone.localdate().isoformat()
    key = _DASH.format(date=today, ver=dash_version())
    data = cache.get(key)
    if isinstance(data, dict):
        return data
    data = builder()
    cache.set(key, data, _ttl())
    return data


def get_material_balances(
    party_id: int, product_ids, exclude_bill, exclude_booking, builder, *, kind="sale",
):
    key = _BAL.format(
        party=party_id,
        kind=kind or "sale",
        pids=_ids_token(product_ids),
        exb=exclude_bill or 0,
        exk=exclude_booking or 0,
        ver=book_version(),
    )
    data = cache.get(key)
    if isinstance(data, dict):
        return data
    data = builder()
    cache.set(key, data, _ttl())
    return data


def get_standing(party_id: int, kind: str, exclude_bill, exclude_purchase, builder):
    key = _STAND.format(
        party=party_id,
        kind=kind,
        exb=exclude_bill or 0,
        exp=exclude_purchase or 0,
        ver=book_version(),
    )
    data = cache.get(key)
    if isinstance(data, dict):
        return data
    data = builder()
    cache.set(key, data, _ttl())
    return data


def _dec(v) -> str:
    if v is None:
        return ""
    return str(v)


def _parse_dec(v):
    if v in (None, ""):
        return None
    return Decimal(str(v))


def hydrate_dashboard(payload: dict[str, Any]) -> dict[str, Any]:
    """Turn a pickle/JSON-safe snapshot back into template context."""
    cost_rows = []
    for row in payload.get("cost_rows") or []:
        last_date = row.get("last_date")
        if last_date:
            last_date = date.fromisoformat(last_date)
        cost_rows.append({
            "p": SimpleNamespace(pk=row["pk"], code=row["code"], name=row["name"]),
            "avg": _parse_dec(row["avg"]) or Decimal("0"),
            "last": _parse_dec(row.get("last")),
            "last_date": last_date,
            "on_hand": _parse_dec(row["on_hand"]) or Decimal("0"),
        })
    low_stock = []
    for row in payload.get("low_stock") or []:
        low_stock.append({
            "p": SimpleNamespace(pk=row["pk"], code=row["code"], name=row["name"]),
            "on_hand": _parse_dec(row["on_hand"]) or Decimal("0"),
        })
    recent = []
    for row in payload.get("recent") or []:
        created = datetime.fromisoformat(row["created_at"])
        recent.append(SimpleNamespace(
            created_at=created,
            product=SimpleNamespace(
                code=row["code"],
                unit=SimpleNamespace(code=row["unit"]),
            ),
            qty=_parse_dec(row["qty"]) or Decimal("0"),
            get_reason_display=row["reason"],
        ))
    prod = payload.get("prod_today") or {}
    return {
        "prod_today": {
            "kg": _parse_dec(prod.get("kg")) or Decimal("0"),
            "units": _parse_dec(prod.get("units")) or Decimal("0"),
        },
        "dispatches_today": payload.get("dispatches_today") or 0,
        "stock_value": _parse_dec(payload.get("stock_value")) or Decimal("0"),
        "receivables": _parse_dec(payload.get("receivables")) or Decimal("0"),
        "payables": _parse_dec(payload.get("payables")) or Decimal("0"),
        "sales_chart": payload.get("sales_chart") or "",
        "purchase_chart": payload.get("purchase_chart") or "",
        "top_customers": payload.get("top_customers") or [],
        "recent": recent,
        "backup_age_h": payload.get("backup_age_h"),
        "pending_slips": payload.get("pending_slips") or 0,
        "unbilled_slips": payload.get("unbilled_slips") or 0,
        "cost_rows": cost_rows,
        "low_stock": low_stock,
        "low_threshold": _parse_dec(payload.get("low_threshold")) or Decimal("0"),
        "pending_bookings": payload.get("pending_bookings") or 0,
        "ai_context": payload.get("ai_context") or {},
    }


def snapshot_cost_row(p, avg, last, last_date, on_hand) -> dict:
    return {
        "pk": p.pk,
        "code": p.code,
        "name": p.name,
        "avg": _dec(avg),
        "last": _dec(last) if last is not None else "",
        "last_date": last_date.isoformat() if last_date else "",
        "on_hand": _dec(on_hand),
    }


def snapshot_low_row(p, on_hand) -> dict:
    return {"pk": p.pk, "code": p.code, "name": p.name, "on_hand": _dec(on_hand)}


def snapshot_recent(row) -> dict:
    unit = ""
    if getattr(row.product, "unit_id", None) or getattr(row.product, "unit", None):
        unit = getattr(row.product.unit, "code", "") or ""
    reason = row.get_reason_display() if callable(getattr(row, "get_reason_display", None)) else str(
        getattr(row, "get_reason_display", "")
    )
    created = row.created_at
    return {
        "created_at": created.isoformat(),
        "code": row.product.code,
        "unit": unit or "NOS",
        "qty": _dec(row.qty),
        "reason": reason,
    }
