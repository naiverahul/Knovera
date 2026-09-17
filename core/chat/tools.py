"""Report tools, per-endpoint API tools, and generic call_app proxy."""

from __future__ import annotations

import html as html_lib
import json
import re
from urllib.parse import parse_qsl, urlencode, urlparse

from django.db.models import Q
from django.test import Client

from core import expense, purchase_reports, sales_reports
from core.ar_reports import ledger_period
from core.chat import api_catalog, dates, permissions, serialize
from core.hot_cache import get_dashboard
from core.models import Party, Product
from core.party_balance import ar_ap_totals, balance_as_of

DENIED = {"ok": False, "error": "You do not have access to that."}
NOT_FOUND = {"ok": False, "error": "Nothing matched that search."}


def _party_qs(user):
    qs = Party.objects.filter(is_active=True)
    cust = permissions.can_customers(user)
    supp = permissions.can_suppliers(user)
    if cust and supp:
        return qs
    if cust:
        return qs.filter(party_type__in=["customer", "both"])
    if supp:
        return qs.filter(party_type__in=["supplier", "both"])
    return qs.none()


def find_party(user, args: dict) -> dict:
    query = str(args.get("query") or "").strip()
    if not query:
        return {"ok": False, "error": "Need a party name or code."}
    qs = _party_qs(user).filter(Q(name__icontains=query) | Q(code__icontains=query)).order_by("name")
    rows, truncated = serialize.cap_list(list(qs[: serialize.max_rows() + 1]))
    matches = [
        {"id": p.pk, "name": p.name, "code": p.code, "type": p.party_type}
        for p in rows
    ]
    if not matches:
        return {**NOT_FOUND, "query": query}
    out = {"ok": True, "query": query, "matches": matches, "truncated": truncated}
    if len(matches) > 1:
        out["needs_clarification"] = True
    return serialize.bounded(out)


def _load_party(user, party_id):
    try:
        pk = int(party_id)
    except (TypeError, ValueError):
        return None
    party = Party.objects.filter(pk=pk, is_active=True).first()
    if party is None or not permissions.can_see_party(user, party):
        return None
    return party


def party_ledger_summary(user, args: dict) -> dict:
    party = _load_party(user, args.get("party_id"))
    if party is None:
        return {**NOT_FOUND, "error": "Party not found."}
    date_from, date_to, key = dates.resolve_period(
        args.get("period"), args.get("date_from"), args.get("date_to"), default="fy",
    )
    period = ledger_period(party, date_from, date_to)
    raw_lines = period["rows"][-serialize.ledger_line_cap() :]
    lines = []
    for row in raw_lines:
        lines.append({
            "date": serialize.as_iso(row.get("date")),
            "particular": str(row.get("particular") or "")[:200],
            "debit": serialize.money(row.get("debit")),
            "credit": serialize.money(row.get("credit")),
            "balance": serialize.money(row.get("balance")),
        })
    bal = balance_as_of(party.pk)
    return serialize.bounded({
        "ok": True,
        "party": {"id": party.pk, "name": party.name, "code": party.code, "type": party.party_type},
        "balance": serialize.money(bal),
        "opening": serialize.money(period["opening"]),
        "closing": serialize.money(period["closing"]),
        "total_dr": serialize.money(period["total_dr"]),
        "total_cr": serialize.money(period["total_cr"]),
        "period": {"from": date_from.isoformat(), "to": date_to.isoformat(), "key": key},
        "lines": lines,
        "line_count": len(period["rows"]),
        "lines_capped": len(period["rows"]) > len(lines),
    })


def stock_snapshot(user, args: dict) -> dict:
    query = str(args.get("query") or "").strip()
    if not query:
        return {"ok": False, "error": "Need a product name or code."}
    qs = Product.objects.filter(
        Q(name__icontains=query) | Q(code__icontains=query), is_active=True,
    ).select_related("unit").order_by("name")
    rows, truncated = serialize.cap_list(list(qs[: serialize.max_rows() + 1]))
    items = []
    for p in rows:
        unit = p.unit.code if p.unit_id else "NOS"
        qty = p.cached_stock
        items.append({
            "id": p.pk, "name": p.name, "code": p.code,
            "qty": str(qty if qty is not None else 0), "unit": unit,
        })
    if not items:
        return {**NOT_FOUND, "query": query}
    return serialize.bounded({"ok": True, "query": query, "items": items, "truncated": truncated})


def _pack_totals(totals: dict) -> dict:
    if not totals:
        return {}
    out = {
        "amount": serialize.money(totals.get("amount")),
        "tax": serialize.money(totals.get("tax")),
        "others": serialize.money(totals.get("others")),
        "bill_amount": serialize.money(totals.get("bill_amount")),
        "qty": str(totals.get("qty") or 0),
        "unit": totals.get("unit") or "",
    }
    for bucket in ("book", "return", "debit"):
        part = totals.get(bucket)
        if isinstance(part, dict):
            out[bucket] = {
                "bill_amount": serialize.money(part.get("bill_amount")),
                "qty": str(part.get("qty") or 0),
            }
    return out


def _top_parties(party_rows, limit=8) -> list:
    rows = []
    for r in (party_rows or [])[:limit]:
        rows.append({
            "name": r.get("party") or "",
            "amount": serialize.money(r.get("amount")),
            "bills": int(r.get("n") or 0),
        })
    return rows


def sales_summary(user, args: dict) -> dict:
    date_from, date_to, key = dates.resolve_period(
        args.get("period"), args.get("date_from"), args.get("date_to"), default="month",
    )
    party = None
    if args.get("party_id") not in (None, ""):
        party = _load_party(user, args.get("party_id"))
        if party is None:
            return {**NOT_FOUND, "error": "Party not found."}
    data = sales_reports.book(date_from, date_to, party=party, group="monthly")
    parties = sales_reports.party_wise(date_from, date_to, party=party, summary=True)
    party_rows = parties.get("rows") or []
    count = sum(int(r.get("n") or 0) for r in data.get("rows") or [])
    return serialize.bounded({
        "ok": True,
        "kind": "sales",
        "source": "sales book",
        "period": {"from": date_from.isoformat(), "to": date_to.isoformat(), "key": key},
        "invoice_count": count,
        "totals": _pack_totals(data.get("totals") or {}),
        "top_parties": _top_parties(party_rows),
        "parties_truncated": bool(parties.get("truncated")) or len(party_rows) > 8,
    })


def purchase_summary(user, args: dict) -> dict:
    date_from, date_to, key = dates.resolve_period(
        args.get("period"), args.get("date_from"), args.get("date_to"), default="month",
    )
    party = None
    if args.get("party_id") not in (None, ""):
        party = _load_party(user, args.get("party_id"))
        if party is None:
            return {**NOT_FOUND, "error": "Party not found."}
    data = purchase_reports.book(date_from, date_to, party=party, group="monthly")
    parties = purchase_reports.party_wise(date_from, date_to, party=party)
    party_rows = parties.get("rows") or []
    count = sum(int(r.get("n") or 0) for r in data.get("rows") or [])
    return serialize.bounded({
        "ok": True,
        "kind": "purchase",
        "source": "purchase book",
        "period": {"from": date_from.isoformat(), "to": date_to.isoformat(), "key": key},
        "invoice_count": count,
        "totals": _pack_totals(data.get("totals") or {}),
        "top_parties": _top_parties(party_rows),
        "parties_truncated": bool(parties.get("truncated")) or len(party_rows) > 8,
    })


def ar_ap(user, args: dict) -> dict:
    side = str(args.get("side") or "both").strip().lower()
    if side not in {"ar", "ap", "both"}:
        side = "both"
    rec, pay = ar_ap_totals()
    out = {"ok": True}
    if side in {"ar", "both"}:
        if not permissions.can_customers(user):
            if side == "ar":
                return DENIED
        else:
            out["receivables"] = serialize.money(rec)
    if side in {"ap", "both"}:
        if not permissions.can_suppliers(user):
            if side == "ap":
                return DENIED
        else:
            out["payables"] = serialize.money(pay)
    if "receivables" not in out and "payables" not in out:
        return DENIED
    return serialize.bounded(out)


def _dash_block() -> dict:
    from core.views import _dashboard_snapshot

    raw = get_dashboard(_dashboard_snapshot)
    low = list(raw.get("low_stock") or [])[: serialize.max_rows()]
    compact_low = []
    for row in low:
        if isinstance(row, dict):
            compact_low.append({
                "code": row.get("code") or row.get("p") and getattr(row.get("p"), "code", ""),
                "on_hand": str(row.get("on_hand") or row.get("qty") or 0),
            })
        else:
            compact_low.append({"code": str(row), "on_hand": ""})
    return {
        "prod_today": raw.get("prod_today") or {},
        "dispatches_today": raw.get("dispatches_today"),
        "stock_value": serialize.money(raw.get("stock_value") or 0),
        "receivables": serialize.money(raw.get("receivables") or 0),
        "payables": serialize.money(raw.get("payables") or 0),
        "pending_slips": raw.get("pending_slips"),
        "unbilled_slips": raw.get("unbilled_slips"),
        "pending_bookings": raw.get("pending_bookings"),
        "backup_age_h": raw.get("backup_age_h"),
        "low_threshold": raw.get("low_threshold"),
        "low_stock": compact_low,
    }


def _expense_block() -> dict:
    kpis = expense.dashboard_kpis()
    cats = kpis.get("categories") or {}
    cat_rows = []
    for code, amt in list(cats.items())[:8]:
        cat_rows.append({"code": str(code), **serialize.money(amt)})
    return {
        "today": serialize.as_iso(kpis.get("today")),
        "total_today": serialize.money(kpis.get("total_today")),
        "total_month": serialize.money(kpis.get("total_month")),
        "pending": serialize.money(kpis.get("pending")),
        "pending_n": kpis.get("pending_n"),
        "overdue": serialize.money(kpis.get("overdue")),
        "overdue_n": kpis.get("overdue_n"),
        "categories": cat_rows,
    }


def dashboard_kpis(user, args: dict) -> dict:
    out = {"ok": True}
    if permissions.can_dashboard(user):
        out["home"] = _dash_block()
    if permissions.can_expenses(user):
        out["expenses"] = _expense_block()
    if "home" not in out and "expenses" not in out:
        return DENIED
    return serialize.bounded(out)


_WRITE = {"POST", "PUT", "PATCH", "DELETE"}
_ALWAYS_BLOCK = (
    "/chat/",
    "/login",
    "/logout",
    "/admin",
    "/choose",
    "/security",
    "/settings/users",
    "/settings/devices",
    "/api/mobile/users",
    "/api/mobile/devices",
    "/api/backup/report",
)
_USER_WRITE_PREFIX = (
    "/settings/users",
    "/api/mobile/users",
    "/security",
    "/settings/devices",
)
_USER_CHANGE_RE = re.compile(
    r"(?i)(/settings/users/.+|/reset-2fa|/2fa/|recovery-codes|password)",
)


def _call_path_blocked(method: str, path: str) -> bool:
    p = (path or "/").lower()
    if not p.startswith("/"):
        p = "/" + p
    if not p.endswith("/"):
        p = p + "/"
    for prefix in _ALWAYS_BLOCK:
        if p.startswith(prefix if prefix.endswith("/") else prefix + "/"):
            return True
        if p.rstrip("/") == prefix.rstrip("/"):
            return True
    if _USER_CHANGE_RE.search(p):
        return True
    if method in _WRITE:
        for prefix in _USER_WRITE_PREFIX:
            if p.startswith(prefix.rstrip("/") + "/") or p.rstrip("/") == prefix.rstrip("/"):
                return True
    return False


def _split_app_path(raw: str) -> tuple[str, dict] | tuple[None, None]:
    raw = str(raw or "").strip()
    if not raw:
        return None, None
    parsed = urlparse(raw)
    if parsed.scheme or parsed.netloc:
        if parsed.scheme in {"http", "https"} and parsed.path:
            path, query = parsed.path, dict(parse_qsl(parsed.query, keep_blank_values=True))
        else:
            return None, None
    else:
        path = parsed.path or "/"
        query = dict(parse_qsl(parsed.query, keep_blank_values=True))
    if not path.startswith("/") or ".." in path.split("/"):
        return None, None
    return path, query


def _html_to_text(raw: str) -> str:
    text = re.sub(r"(?is)<script[^>]*>.*?</script>", " ", raw)
    text = re.sub(r"(?is)<style[^>]*>.*?</style>", " ", text)
    text = re.sub(r"(?is)<[^>]+>", " ", text)
    text = html_lib.unescape(text)
    return " ".join(text.split())


def call_app(user, args: dict) -> dict:
    path, q_from_url = _split_app_path(args.get("path") or "")
    if not path:
        return {"ok": False, "error": "Need a relative app path such as /api/mobile/production/."}
    method = str(args.get("method") or "GET").strip().upper()
    if method not in {"GET", "POST", "PUT", "PATCH", "DELETE"}:
        return {"ok": False, "error": "Method must be GET, POST, PUT, PATCH, or DELETE."}
    if _call_path_blocked(method, path):
        return {"ok": False, "error": "That path is blocked (user account, security, or chat)."}
    query = dict(q_from_url or {})
    extra = args.get("query")
    if isinstance(extra, dict):
        for key, val in extra.items():
            if val is None:
                continue
            query[str(key)] = val if isinstance(val, str) else json.dumps(val) if isinstance(val, (dict, list)) else str(val)
    body = args.get("body")
    if body is not None and not isinstance(body, (dict, list, str)):
        return {"ok": False, "error": "body must be an object, list, or string."}
    qs = ("?" + urlencode(query, doseq=True)) if query else ""
    url = path + qs
    client = Client()
    client.force_login(user)
    payload = ""
    content_type = "application/json"
    if isinstance(body, str):
        payload = body
    elif body is not None:
        payload = json.dumps(body)
    try:
        if method == "GET" and body is None:
            resp = client.get(url, HTTP_ACCEPT="application/json")
        else:
            resp = client.generic(
                method, url, data=payload, content_type=content_type,
                HTTP_ACCEPT="application/json",
            )
    except Exception:
        return {"ok": False, "error": "App request failed."}
    ctype = (resp.get("Content-Type") or "").split(";")[0].strip().lower()
    raw = resp.content.decode("utf-8", errors="replace")
    out = {
        "ok": 200 <= resp.status_code < 400,
        "status": resp.status_code,
        "path": path,
        "method": method,
    }
    if "json" in ctype:
        try:
            out["data"] = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            out["data"] = raw[: serialize.max_bytes()]
    elif "html" in ctype:
        out["text"] = _html_to_text(raw)[:4000]
    else:
        out["data"] = raw[: serialize.max_bytes()]
    if resp.status_code >= 400:
        out["error"] = f"HTTP {resp.status_code}"
    return serialize.bounded(out)


def _run_endpoint(ep: api_catalog.Endpoint, user, args: dict) -> dict:
    path = api_catalog.fill_path(ep, args)
    if not path:
        need = ", ".join(ep.path_params) or "path params"
        return {"ok": False, "error": f"Need {need}."}
    method = str(args.get("method") or ep.methods[0]).strip().upper()
    if method not in ep.methods:
        return {"ok": False, "error": f"Method must be one of {', '.join(ep.methods)}."}
    return call_app(user, {
        "path": path,
        "method": method,
        "query": api_catalog.collect_query(ep, args),
        "body": args.get("body"),
    })


def _endpoint_handler(ep: api_catalog.Endpoint):
    def handler(user, args: dict) -> dict:
        return _run_endpoint(ep, user, args)

    return handler


_REPORT_HANDLERS = {
    "find_party": (permissions.find_party_allowed, find_party),
    "party_ledger_summary": (permissions.find_party_allowed, party_ledger_summary),
    "stock_snapshot": (permissions.can_stock, stock_snapshot),
    "sales_summary": (permissions.can_sales, sales_summary),
    "purchase_summary": (permissions.can_purchase, purchase_summary),
    "ar_ap_totals": (permissions.ar_ap_allowed, ar_ap),
    "dashboard_kpis": (permissions.dashboard_tool_allowed, dashboard_kpis),
}

_REPORT_OPENAI = [
    {
        "type": "function",
        "function": {
            "name": "find_party",
            "description": "Find customers or suppliers by name or code. If several match, ask the user which one.",
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string"}},
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "party_ledger_summary",
            "description": "Party balance plus period Dr/Cr totals and the last 20 ledger lines.",
            "parameters": {
                "type": "object",
                "properties": {
                    "party_id": {"type": "integer"},
                    "period": {"type": "string", "description": "today, this month, last month, this fy, last 30 days, April 2026, or a date range"},
                    "date_from": {"type": "string"},
                    "date_to": {"type": "string"},
                },
                "required": ["party_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "stock_snapshot",
            "description": "Live on-hand stock for products matching a name or code.",
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string"}},
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "sales_summary",
            "description": "Sales book totals and top customers for a date range. Use these names only. No invoice list.",
            "parameters": {
                "type": "object",
                "properties": {
                    "period": {"type": "string"},
                    "date_from": {"type": "string"},
                    "date_to": {"type": "string"},
                    "party_id": {"type": "integer"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "purchase_summary",
            "description": "Purchase book totals and top suppliers for a date range. Use these names only. No bill list.",
            "parameters": {
                "type": "object",
                "properties": {
                    "period": {"type": "string"},
                    "date_from": {"type": "string"},
                    "date_to": {"type": "string"},
                    "party_id": {"type": "integer"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "ar_ap_totals",
            "description": "Company receivables (AR) and/or payables (AP) totals only. No party names and no overdue counts.",
            "parameters": {
                "type": "object",
                "properties": {
                    "side": {"type": "string", "enum": ["ar", "ap", "both"]},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "dashboard_kpis",
            "description": "Today's home dashboard KPIs, plus expense KPIs when the user may see expenses.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
]

_CALL_APP_OPENAI = {
    "type": "function",
    "function": {
        "name": "call_app",
        "description": (
            "Generic Stockflow path caller (signed-in user). "
            "Use only when no named tool or run_report fits. "
            "Call list_reports for allowed /reports/... paths. "
            "Prefer run_report for production/bills/purchases/stock/ledger/day-book/"
            "parties/bookings/vouchers/dispatches/expenses/products. "
            "Named api_* tools are writes and gate only. "
            "Blocked: login, 2FA, security sessions, user admin, devices, chat."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Relative path, e.g. /reports/sales/?from=2026-09-01&to=2026-09-16",
                },
                "method": {
                    "type": "string",
                    "enum": ["GET", "POST", "PUT", "PATCH", "DELETE"],
                },
                "query": {
                    "type": "object",
                    "description": "Query string keys such as from, to, q, page, limit",
                },
                "body": {
                    "type": "object",
                    "description": "JSON body for POST/PUT/PATCH",
                },
            },
            "required": ["path"],
        },
    },
}


def run_report_tool(user, args: dict):
    """Chat tool: engine-backed report. Returns TOON text (not a JSON dict)."""
    from core.report_engine.engine import run_report
    from core.report_engine.registry import CHATBOT_TO_REPORT

    report_id = str(args.get("report_id") or "").strip()
    if not report_id and args.get("name"):
        # Allow legacy api_mobile_* names
        report_id = CHATBOT_TO_REPORT.get(str(args.get("name")).strip(), "") or str(args.get("name")).strip()
    filters = args.get("filters") if isinstance(args.get("filters"), dict) else {}
    # Flatten top-level filter keys for convenience
    for key, val in args.items():
        if key in {"report_id", "name", "filters", "mode"}:
            continue
        if val is not None and val != "" and key not in filters:
            filters[key] = val
    mode = str(args.get("mode") or "summary").strip().lower() or "summary"
    return run_report(report_id, filters, mode=mode, user=user)


def list_reports_tool(user, args: dict):
    """Chat tool: registry summary as TOON so the model picks report_id."""
    from core.report_engine.manifest import list_reports_summary
    from core.report_engine.toon_codec import encode as toon_encode

    rows = list_reports_summary()
    paths = [
        {"method": method, "path": path, "label": label}
        for method, path, label in api_catalog.DESKTOP_PATHS
    ]
    return toon_encode({
        "ok": True,
        "report_count": len(rows),
        "reports": rows,
        "desktop_paths": paths,
        "note": (
            "Use run_report(report_id, filters, mode). Default mode=summary. "
            "Desktop HTML via call_app path from desktop_paths."
        ),
    })


_ENGINE_OPENAI = [
    {
        "type": "function",
        "function": {
            "name": "list_reports",
            "description": (
                "List chatbot report_ids and desktop /reports/... paths. "
                "Returns data in TOON format — a compact key:value / tabular text "
                "encoding of JSON, not JSON directly."
            ),
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_report",
            "description": (
                "Run a named internal report (production, bills, purchases, stock, "
                "stock_ledger, stock_day_book, parties, bookings, vouchers, dispatches, "
                "expenses, products). "
                "Default mode=summary returns aggregates only. mode=rows returns a "
                "paginated page (default limit 20, max 80) and may require narrowing "
                "filters on high-volume reports. "
                "Returns data in TOON format — a compact key:value / tabular text "
                "encoding of JSON, not JSON directly. Do not json.loads the result."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "report_id": {
                        "type": "string",
                        "description": "From list_reports, e.g. production_entries, mobile_bills",
                    },
                    "filters": {
                        "type": "object",
                        "description": "Report filters (from, to, date, q, pk, party_id, …)",
                    },
                    "mode": {
                        "type": "string",
                        "enum": ["summary", "rows"],
                        "description": "summary (default) or rows",
                    },
                },
                "required": ["report_id"],
            },
        },
    },
]

_ENGINE_HANDLERS = {
    "list_reports": (lambda user: True, list_reports_tool),
    "run_report": (lambda user: True, run_report_tool),
}

HANDLERS = {
    **_REPORT_HANDLERS,
    **_ENGINE_HANDLERS,
    "call_app": (lambda user: True, call_app),
}
for _ep in api_catalog.ENDPOINTS:
    if not api_catalog.endpoint_exposed_to_chat(_ep.name):
        continue
    HANDLERS[_ep.name] = (lambda user: True, _endpoint_handler(_ep))

# call_app stays the dedicated generic tool after the 7 report tools + engine tools.
OPENAI_TOOLS = [
    *_REPORT_OPENAI,
    *_ENGINE_OPENAI,
    _CALL_APP_OPENAI,
    *api_catalog.openai_endpoint_tools(),
]

REPORT_TOOL_COUNT = len(_REPORT_HANDLERS)
ENGINE_TOOL_COUNT = len(_ENGINE_HANDLERS)
GENERIC_TOOL_NAME = "call_app"


def execute(user, name: str, args: dict | None):
    spec = HANDLERS.get(name)
    if spec is None:
        return {"ok": False, "error": "Unknown tool."}
    allowed, fn = spec
    if not allowed(user):
        return DENIED
    if not isinstance(args, dict):
        args = {}
    return fn(user, args)
