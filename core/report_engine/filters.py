"""Filter validation for report_engine registry schemas."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from django.utils import timezone


class FilterError(ValueError):
    """User-facing validation error (safe to relay to the chatbot)."""


def _parse_date(raw: Any) -> date | None:
    if raw in (None, ""):
        return None
    text = str(raw).strip()[:10]
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise FilterError(f"Invalid date {raw!r}; use YYYY-MM-DD.") from exc


def _parse_int(raw: Any, name: str) -> int | None:
    if raw in (None, ""):
        return None
    try:
        return int(raw)
    except (TypeError, ValueError) as exc:
        raise FilterError(f"{name} must be an integer.") from exc


def _parse_boolish(raw: Any) -> str | None:
    if raw in (None, ""):
        return None
    return str(raw).strip()


def default_doc_window(days: int = 90) -> tuple[date, date]:
    today = timezone.localdate()
    return today - timedelta(days=days), today


def validate_filters(schema: dict, filters: dict | None, *, report_id: str) -> dict:
    """Validate and coerce filters. Returns a clean dict.

    Unknown keys are dropped. Type/enum/required errors raise FilterError.
    """
    raw = dict(filters or {})
    if "product_id" in (schema or {}) and raw.get("product_id") in (None, ""):
        for alias in ("pk", "product"):
            if raw.get(alias) not in (None, ""):
                raw["product_id"] = raw[alias]
                break
    out: dict[str, Any] = {}

    for name, spec in (schema or {}).items():
        if not isinstance(spec, dict):
            continue
        typ = spec.get("type") or "string"
        required = bool(spec.get("required"))
        enum = spec.get("enum")
        present = name in raw and raw[name] not in (None, "")

        if not present:
            if required:
                raise FilterError(f"Missing required filter: {name}.")
            if "default" in spec:
                out[name] = spec["default"]
            continue

        val = raw[name]
        if typ == "date":
            coerced = _parse_date(val)
        elif typ == "int":
            coerced = _parse_int(val, name)
        elif typ == "string":
            coerced = str(val).strip()
        elif typ == "bool":
            coerced = _parse_boolish(val)
        else:
            coerced = val

        if enum is not None and coerced not in enum and coerced != "":
            # Allow empty string when enum includes ""
            raise FilterError(
                f"{name} must be one of: {', '.join(repr(x) for x in enum)}."
            )
        out[name] = coerced

    # Alias party_id from party/customer/supplier when schema has party_id
    if "party_id" in schema and "party_id" not in out:
        for alias in ("party", "customer", "supplier"):
            if alias in raw and raw[alias] not in (None, ""):
                out["party_id"] = _parse_int(raw[alias], "party_id")
                break

    if "product_id" in schema and "product_id" not in out:
        for alias in ("pk", "product"):
            if alias in raw and raw[alias] not in (None, ""):
                out["product_id"] = _parse_int(raw[alias], "product_id")
                break

    # Single-day date expands to from=to when both fields exist in schema
    if out.get("date") and "from" in schema and "to" in schema:
        d = out["date"]
        out.setdefault("from", d)
        out.setdefault("to", d)

    if out.get("from") and out.get("to") and out["from"] > out["to"]:
        out["from"], out["to"] = out["to"], out["from"]

    out["_report_id"] = report_id
    return out


def apply_default_date_window(
    filters: dict,
    *,
    default_days: int | None,
    silent_default: bool = True,
) -> dict:
    """Fill from/to when omitted. Party ledger sets silent_default=False."""
    if default_days is None:
        return filters
    has_date = bool(filters.get("date") or filters.get("from") or filters.get("to") or filters.get("range"))
    if has_date:
        return filters
    if not silent_default:
        return filters
    start, end = default_doc_window(default_days)
    filters = dict(filters)
    filters["from"] = start
    filters["to"] = end
    filters["_default_window"] = True
    return filters


def has_any(filters: dict, keys: list[str]) -> bool:
    for k in keys:
        if filters.get(k) not in (None, ""):
            return True
    return False
