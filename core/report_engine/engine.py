"""Validate filters, run query, encode TOON for the chatbot."""

from __future__ import annotations

from typing import Any

from core.report_engine.filters import (
    FilterError,
    apply_default_date_window,
    has_any,
    validate_filters,
)
from core.report_engine.queries import QueryError
from core.report_engine.registry import REPORTS, get_report
from core.report_engine.toon_codec import encode as toon_encode

SUMMARY_CHAR_CAP = 2000   # ~500 tokens
ROWS_CHAR_CAP = 8000      # ~2000 tokens
ROWS_DEFAULT_LIMIT = 20
ROWS_MAX_LIMIT = 80       # match mobile_ops._pager max_limit


def _jsonable(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {str(k): _jsonable(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_jsonable(v) for v in obj]
    if isinstance(obj, tuple):
        return [_jsonable(v) for v in obj]
    if hasattr(obj, "isoformat"):
        try:
            return obj.isoformat()
        except Exception:
            return str(obj)
    return obj


def _toon_payload(raw: dict, *, mode: str, report_id: str) -> dict:
    """Shape query _result into a TOON-friendly dict."""
    agg = dict(raw.get("aggregates") or {})
    out: dict[str, Any] = {
        "ok": bool(raw.get("ok", True)),
        "report_id": report_id,
        "mode": mode,
        "row_count": int(raw.get("row_count") or 0),
        "total_count": int(raw.get("total_count") or 0),
        "truncated": bool(raw.get("truncated")),
        "aggregates": agg,
    }
    if mode == "rows":
        out["page"] = raw.get("page") or 1
        out["limit"] = raw.get("limit") or ROWS_DEFAULT_LIMIT
        out["rows"] = raw.get("rows") or []
    return out


def _check_rows_narrowing(spec, filters: dict) -> str | None:
    if not spec.rows_require_any:
        return None
    narrowed = False
    for key in spec.rows_require_any:
        val = filters.get(key)
        if val in (None, ""):
            continue
        if key == "filter" and str(val).strip() in {"all", ""}:
            continue
        narrowed = True
        break
    if spec.report_id == "mobile_expenses":
        if not filters.get("kind"):
            return spec.rows_require_message
        if not has_any(filters, ["from", "to", "date"]):
            return (
                "mobile_expenses rows mode with kind also needs from/to/date. "
                "Kind lists without a date window page full history."
            )
        return None
    if not narrowed:
        return spec.rows_require_message or (
            f"{spec.report_id} rows mode needs a narrowing filter "
            f"({', '.join(spec.rows_require_any)})."
        )
    return None


def _cap_encode(payload: dict, *, mode: str) -> str:
    data = _jsonable(payload)
    text = toon_encode(data)
    cap = SUMMARY_CHAR_CAP if mode == "summary" else ROWS_CHAR_CAP
    if len(text) <= cap:
        return text
    slim = {k: v for k, v in data.items() if k not in {"detail", "lines", "recent", "bom"}}
    rows = slim.get("rows")
    if isinstance(rows, list) and len(rows) > 5:
        slim["rows"] = rows[:5]
        slim["truncated"] = True
        slim["row_count"] = len(slim["rows"])
    text2 = toon_encode(slim)
    if len(text2) <= cap:
        return text2
    return toon_encode({
        "ok": False,
        "error": (
            f"Result still over budget after trim ({len(text)} chars). "
            "Narrow the filter (shorter date range, party_id, q, or pk)."
        ),
        "truncated": True,
        "total_count": data.get("total_count", 0),
        "row_count": 0,
    })


def run_report(report_id: str, filters: dict | None = None, mode: str = "summary", user=None) -> str:
    """Run a registered report. Returns TOON text (or a short TOON error)."""
    mode = (mode or "summary").strip().lower()
    if mode not in {"summary", "rows"}:
        return toon_encode({"ok": False, "error": "mode must be summary or rows."})

    spec = get_report(report_id)
    if spec is None:
        known = ", ".join(sorted(REPORTS.keys())[:12]) + ", …"
        return toon_encode({
            "ok": False,
            "error": f"Unknown report_id {report_id!r}. Call list_reports. Examples: {known}",
        })

    if user is None:
        return toon_encode({"ok": False, "error": "Signed-in user required."})

    try:
        clean = validate_filters(spec.filter_schema, filters, report_id=spec.report_id)
        clean = apply_default_date_window(
            clean,
            default_days=spec.default_days,
            silent_default=spec.silent_date_default,
        )
    except FilterError as exc:
        return toon_encode({"ok": False, "error": str(exc)})

    if mode == "rows":
        err = _check_rows_narrowing(spec, clean)
        if err:
            return toon_encode({"ok": False, "error": err, "report_id": spec.report_id})
        if "limit" not in clean or clean.get("limit") in (None, ""):
            clean["limit"] = ROWS_DEFAULT_LIMIT
        else:
            try:
                clean["limit"] = min(max(1, int(clean["limit"])), ROWS_MAX_LIMIT)
            except (TypeError, ValueError):
                clean["limit"] = ROWS_DEFAULT_LIMIT

    try:
        # Prefer mode= on the primary query (unified queries API).
        payload = spec.query(user, clean, mode=mode)
    except TypeError:
        # Older summary/query split
        try:
            if mode == "summary" and spec.summary is not None:
                payload = spec.summary(user, clean)
            else:
                payload = spec.query(user, clean)
        except QueryError as exc:
            return toon_encode({"ok": False, "error": exc.message})
        except Exception as exc:  # noqa: BLE001
            return toon_encode({"ok": False, "error": f"Report failed: {exc}"})
    except QueryError as exc:
        return toon_encode({"ok": False, "error": exc.message})
    except Exception as exc:  # noqa: BLE001
        return toon_encode({"ok": False, "error": f"Report failed: {exc}"})

    if not isinstance(payload, dict):
        return toon_encode({"ok": False, "error": "Report returned invalid payload."})

    shaped = _toon_payload(payload, mode=mode, report_id=spec.report_id)
    return _cap_encode(shaped, mode=mode)
