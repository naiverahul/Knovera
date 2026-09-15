"""Seven allowlisted read tools. Permission checked before any report call."""

from __future__ import annotations

from django.db.models import Q

from core import expense, purchase_reports, sales_reports
from core.ar_reports import ledger_period
from core.chat import dates, permissions, serialize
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


HANDLERS = {
    "find_party": (permissions.find_party_allowed, find_party),
    "party_ledger_summary": (permissions.find_party_allowed, party_ledger_summary),
    "stock_snapshot": (permissions.can_stock, stock_snapshot),
    "sales_summary": (permissions.can_sales, sales_summary),
    "purchase_summary": (permissions.can_purchase, purchase_summary),
    "ar_ap_totals": (permissions.ar_ap_allowed, ar_ap),
    "dashboard_kpis": (permissions.dashboard_tool_allowed, dashboard_kpis),
}

OPENAI_TOOLS = [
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


def execute(user, name: str, args: dict | None) -> dict:
    spec = HANDLERS.get(name)
    if spec is None:
        return {"ok": False, "error": "Unknown tool."}
    allowed, fn = spec
    if not allowed(user):
        return DENIED
    if not isinstance(args, dict):
        args = {}
    return fn(user, args)
