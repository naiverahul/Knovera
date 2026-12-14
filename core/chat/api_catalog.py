"""Audited Stockflow app endpoints for chat tools.

JSON /api/* routes become named tools. Desktop HTML/report paths stay
available via generic call_app. Security / auth / user-admin paths excluded.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Endpoint:
    name: str
    path: str
    methods: tuple[str, ...]
    description: str
    path_params: tuple[str, ...] = ()
    query: dict[str, str] = field(default_factory=dict)
    body: str = ""


# Shared query fragments
_PAGE = {
    "page": "Page number (default 1)",
    "limit": "Page size (default 30, max 80)",
}
_DATE_RANGE = {
    "from": "ISO date YYYY-MM-DD (alias date_from). Omit with to/date/range → last 90 days, not all history.",
    "to": "ISO date YYYY-MM-DD (alias date_to). Omit with from/date/range → last 90 days, not all history.",
    "date": "Single ISO day; same as from=to. Invalid dates ignored (not 400) and fall back to last 90 days.",
    "range": "today | yesterday | week | month | custom. Omit → last 90 days, not all history.",
}
_PERIOD = {
    "range": "today | yesterday | week | month | custom",
    "from": "ISO date when range=custom",
    "to": "ISO date when range=custom",
}


ENDPOINTS: tuple[Endpoint, ...] = (
    # —— Mobile home / search ——
    Endpoint(
        "api_mobile_bootstrap",
        "/api/mobile/bootstrap/",
        ("GET",),
        "Signed-in user, company name, greeting, today's date ISO, unread count, nav keys.",
    ),
    Endpoint(
        "api_mobile_home",
        "/api/mobile/home/",
        ("GET",),
        "Home KPIs for today: production, sales, purchase, dispatch, AR/AP, expenses, stock value, factory blocks, attention items.",
    ),
    Endpoint(
        "api_mobile_search",
        "/api/mobile/search/",
        ("GET",),
        "Global search across dispatches, products, parties, bills, purchases, bookings.",
        query={"q": "Search text (required)"},
    ),
    Endpoint(
        "api_mobile_analytics",
        "/api/mobile/analytics/",
        ("GET",),
        "Analytics section: sales, purchase, inventory, factory, or profit trends.",
        query={"section": "sales | purchase | inventory | factory | profit"},
    ),
    Endpoint(
        "api_mobile_reports",
        "/api/mobile/reports/",
        ("GET",),
        "Mobile report cards plus optional kind summary (sales, purchase, dispatch, expenses, receivables, payables).",
        query={
            **_PERIOD,
            "kind": "sales | purchase | dispatch | expenses | receivables | payables",
        },
    ),
    Endpoint(
        "api_mobile_lookups",
        "/api/mobile/lookups/",
        ("GET",),
        "Lookup lists for forms: parties, products, banks, packaging types, etc.",
        query={"kind": "Optional lookup kind filter"},
    ),
    Endpoint(
        "api_mobile_company",
        "/api/mobile/company/",
        ("GET", "POST"),
        "Company profile read/update (name, GSTIN, FY start, low-stock threshold). Prefer GET.",
        body="POST fields: name, gstin, state_code, fy_start_month, low_stock_threshold, …",
    ),
    Endpoint(
        "api_mobile_materials",
        "/api/mobile/materials/",
        ("GET",),
        "Raw-material / factory material dashboard snapshot for a day (document date).",
        query={"date": "ISO day YYYY-MM-DD (alias from). Default today. Invalid dates ignored."},
    ),
    # —— Stock ——
    Endpoint(
        "api_mobile_stock",
        "/api/mobile/stock/",
        ("GET",),
        "On-hand stock split into raw and finished. Empty result is ok:true with empty lists — not an error.",
        query={"q": "Name/code filter", "filter": "low for low-stock only"},
    ),
    Endpoint(
        "api_mobile_stock_detail",
        "/api/mobile/stock/{pk}/",
        ("GET",),
        "One product stock detail with recent ledger moves. Optional date filters the day totals (document date, not insert time).",
        path_params=("pk",),
        query={
            "date": "ISO day YYYY-MM-DD for received/produced/dispatched totals (default today)",
            "from": "Alias of date",
        },
    ),
    # —— Parties ——
    Endpoint(
        "api_mobile_parties",
        "/api/mobile/parties/",
        ("GET", "POST"),
        "List or create customers/suppliers.",
        query={
            "type": "customer | supplier (default customer)",
            "q": "Name/code/city/phone/GSTIN search",
            "filter": "all | active | inactive | outstanding",
            **_PAGE,
        },
        body="POST create: name (required), phone, mobile, gstin, city, state_code, credit_days, …",
    ),
    Endpoint(
        "api_mobile_party",
        "/api/mobile/party/{pk}/",
        ("GET",),
        "Party profile + balance.",
        path_params=("pk",),
    ),
    Endpoint(
        "api_mobile_party_save",
        "/api/mobile/party/{pk}/save/",
        ("POST",),
        "Update an existing party.",
        path_params=("pk",),
        body="name, phone, mobile, gstin, city, address_line1, credit_days, is_active, …",
    ),
    Endpoint(
        "api_mobile_party_ledger",
        "/api/mobile/party/{pk}/ledger/",
        ("GET",),
        "Party ledger lines and running balance for a period.",
        path_params=("pk",),
        query={**_DATE_RANGE, "period": "Optional period key"},
    ),
    Endpoint(
        "api_mobile_party_bills",
        "/api/mobile/party/{pk}/bills/",
        ("GET",),
        "Open / recent bills for a party (receipt allocation helper).",
        path_params=("pk",),
    ),
    # —— Products ——
    Endpoint(
        "api_mobile_products",
        "/api/mobile/products/",
        ("GET", "POST"),
        "Product list or create.",
        query={
            "q": "Name/code search",
            "goods": "raw | finished (optional category goods_type filter)",
            "active": "1 to restrict to is_active products",
            **_PAGE,
        },
        body="POST: name, unit_id, sale_rate, gst_percent, category_id, …",
    ),
    Endpoint(
        "api_mobile_product_detail",
        "/api/mobile/product/{pk}/",
        ("GET", "POST"),
        "Product detail or update.",
        path_params=("pk",),
        body="POST update fields same as create",
    ),
    # —— Production ——
    Endpoint(
        "api_mobile_production",
        "/api/mobile/production/",
        ("GET", "POST"),
        "Production entries. GET filters by date; invalid dates are ignored (not 400). Empty day → ok:true, entries:[].",
        query={
            **_DATE_RANGE,
            "q": "Search remarks, product name, or numeric doc_no",
            **_PAGE,
        },
        body="POST: entry_date (YYYY-MM-DD), remarks, lines[{product_id, qty|units, …}]",
    ),
    Endpoint(
        "api_mobile_production_detail",
        "/api/mobile/production/{pk}/",
        ("GET", "POST", "DELETE"),
        "One production entry: read, replace lines, or delete.",
        path_params=("pk",),
        body="POST: entry_date, remarks, lines[…]",
    ),
    # —— Dispatch ——
    Endpoint(
        "api_mobile_dispatches",
        "/api/mobile/dispatches/",
        ("GET",),
        "Dispatch slip list.",
        query={
            "filter": "all | pending | unbilled | today",
            "q": "Slip no / party / vehicle",
        },
    ),
    Endpoint(
        "api_mobile_dispatch_detail",
        "/api/mobile/dispatch/{pk}/",
        ("GET",),
        "One dispatch slip with lines and gate status.",
        path_params=("pk",),
    ),
    Endpoint(
        "api_mobile_dispatch_save",
        "/api/mobile/dispatch/",
        ("POST",),
        "Create a dispatch slip.",
        body="party_id, vehicle_number, lines[{product_id, qty, …}], booking_id optional",
    ),
    Endpoint(
        "api_mobile_dispatch_cancel",
        "/api/mobile/dispatch/{pk}/cancel/",
        ("POST",),
        "Cancel a dispatch slip.",
        path_params=("pk",),
    ),
    # —— Bills / sales ——
    Endpoint(
        "api_mobile_bills",
        "/api/mobile/bills/",
        ("GET",),
        "Sales invoice list.",
        query={
            "q": "Bill no / party name",
            "kind": "all | invoice | export | credit_note | …",
            "party": "Customer id",
            "customer": "Alias of party",
            **_DATE_RANGE,
            **_PAGE,
        },
    ),
    Endpoint(
        "api_mobile_bill_detail",
        "/api/mobile/bill/{pk}/",
        ("GET",),
        "One sales bill with lines and tax breakdown.",
        path_params=("pk",),
    ),
    Endpoint(
        "api_mobile_bill_save",
        "/api/mobile/bill/",
        ("POST",),
        "Create sales bill, optionally from dispatch_id.",
        body="party_id, kind, dispatch_id?, lines[{product_id, qty, rate, …}]",
    ),
    # —— Purchases ——
    Endpoint(
        "api_mobile_purchases",
        "/api/mobile/purchases/",
        ("GET",),
        "Purchase bill list.",
        query={"q": "Purchase no / party", "supplier": "Supplier id", "party": "Alias of supplier", **_DATE_RANGE, **_PAGE},
    ),
    Endpoint(
        "api_mobile_purchase_detail",
        "/api/mobile/purchase/{pk}/",
        ("GET",),
        "One purchase with lines.",
        path_params=("pk",),
    ),
    Endpoint(
        "api_mobile_purchase_save",
        "/api/mobile/purchase/",
        ("POST",),
        "Create purchase bill.",
        body="party_id, purchase_date, lines[{product_id, qty, rate, …}]",
    ),
    # —— Bookings ——
    Endpoint(
        "api_mobile_bookings",
        "/api/mobile/bookings/",
        ("GET",),
        "Booking list.",
        query={"q": "Booking no / party", "status": "Booking status filter", **_DATE_RANGE, **_PAGE},
    ),
    Endpoint(
        "api_mobile_booking_detail",
        "/api/mobile/booking/{pk}/",
        ("GET",),
        "One booking with lines.",
        path_params=("pk",),
    ),
    Endpoint(
        "api_mobile_booking_dispatch",
        "/api/mobile/booking/{pk}/dispatch/",
        ("POST",),
        "Turn booking into a dispatch.",
        path_params=("pk",),
    ),
    Endpoint(
        "api_mobile_booking_action",
        "/api/mobile/booking/{pk}/action/",
        ("POST",),
        "Confirm / cancel / other booking action.",
        path_params=("pk",),
        body="action: confirm | cancel | …",
    ),
    # —— Vouchers ——
    Endpoint(
        "api_mobile_vouchers",
        "/api/mobile/vouchers/",
        ("GET", "POST"),
        "Receipt/payment vouchers list or create.",
        query={"vtype": "receipt | payment", **_DATE_RANGE, **_PAGE},
        body="POST: vtype, party_id, amount, voucher_date, mode, bank_id?, remarks",
    ),
    Endpoint(
        "api_mobile_voucher_detail",
        "/api/mobile/voucher/{pk}/",
        ("GET",),
        "One voucher detail.",
        path_params=("pk",),
    ),
    # —— Expenses ——
    Endpoint(
        "api_mobile_expenses",
        "/api/mobile/expenses/",
        ("GET",),
        "Expense KPIs (no kind) or list by kind.",
        query={
            "kind": "omit for KPIs; or electricity | salary | dihadi | commission | other",
            **_DATE_RANGE,
            **_PAGE,
        },
    ),
    Endpoint(
        "api_mobile_expense_action",
        "/api/mobile/expenses/action/",
        ("POST",),
        "Pay / cancel an expense row.",
        body="kind, id, action (pay|cancel), …",
    ),
    # —— Notifications ——
    Endpoint(
        "api_mobile_notifications",
        "/api/mobile/notifications/",
        ("GET",),
        "In-app notification list.",
        query={"tab": "all | unread | critical | action (hard-capped at 80 rows; no page/limit)"},
    ),
    Endpoint(
        "api_mobile_notification_read",
        "/api/mobile/notifications/{pk}/read/",
        ("POST",),
        "Mark one notification read.",
        path_params=("pk",),
    ),
    Endpoint(
        "api_mobile_notification_read_all",
        "/api/mobile/notifications/read-all/",
        ("POST",),
        "Mark all notifications read.",
    ),
    Endpoint(
        "api_mobile_notification_prefs",
        "/api/mobile/notifications/prefs/",
        ("GET", "POST"),
        "Notification mute preferences.",
        body="POST muted kind codes",
    ),
    # —— Machine / gate / booking JSON APIs ——
    Endpoint(
        "api_gate_lookup",
        "/api/gate/lookup/",
        ("GET",),
        "Look up a dispatch by gate QR token or slip.",
        query={"qr_token": "Gate QR payload", "slip_no": "Slip number"},  # nosec B105
    ),
    Endpoint(
        "api_gate_scan",
        "/api/gate/scan/",
        ("POST",),
        "Record a gate scan event.",
        body="token or slip_no, scanned_at optional, idempotency key",
    ),
    Endpoint(
        "api_gate_pending_cache",
        "/api/gate/pending-cache/",
        ("GET",),
        "Pending gate slips cache payload for offline gate.",
    ),
    Endpoint(
        "api_gate_health",
        "/api/gate/health/",
        ("GET",),
        "Gate API health check.",
    ),
    Endpoint(
        "api_dispatch_to_bill",
        "/api/dispatch/{dispatch_id}/bill/",
        ("POST",),
        "Create sales bill from a gated dispatch.",
        path_params=("dispatch_id",),
    ),
    Endpoint(
        "api_raw_material_price_history",
        "/api/raw-material-price/{product_code}/history/",
        ("GET",),
        "Raw material price history for a product code.",
        path_params=("product_code",),
    ),
    Endpoint(
        "api_booking_default_rate",
        "/api/booking/default-rate/",
        ("GET",),
        "Default booking rate for a product/party.",
        query={"product_id": "Product id", "party_id": "Party id"},
    ),
    Endpoint(
        "api_booking_material_balances",
        "/api/booking/material-balances/",
        ("GET",),
        "Material balances for booking UI.",
        query={"product_id": "Optional product filter"},
    ),
    Endpoint(
        "api_booking_standing",
        "/api/booking/standing/",
        ("GET",),
        "Standing / open bookings summary.",
    ),
    Endpoint(
        "api_booking_options",
        "/api/booking/options/",
        ("GET",),
        "Open bookings a voucher line may draw (per-line Booking column).",
        query={"party_id": "Party id", "product_id": "Product id", "kind": "sale or purchase"},
    ),
    Endpoint(
        "api_booking_create",
        "/api/booking/",
        ("POST",),
        "Create a booking via JSON API.",
        body="party_id, kind, booking_date, lines[{product_id, qty, booked_rate, …}]",
    ),
    Endpoint(
        "api_booking_reserve",
        "/api/booking/{pk}/reserve/",
        ("POST", "GET"),
        "Reserve / update booking commitment.",
        path_params=("pk",),
        body="Reservation fields",
    ),
    Endpoint(
        "api_receipt_party_bills",
        "/api/receipt/bills/{party_id}/",
        ("GET",),
        "Open bills for receipt voucher allocation.",
        path_params=("party_id",),
    ),
    Endpoint(
        "api_rate_eval",
        "/rate/eval/",
        ("GET", "POST"),
        "Evaluate rate-card formula for size/specs.",
        query={"category_id": "Category", "specs": "Spec string"},
        body="Optional POST body with rate inputs",
    ),
)

# Desktop HTML / report paths — knowledge only (use call_app). Not security.
DESKTOP_PATHS: tuple[tuple[str, str, str], ...] = (
    ("GET", "/", "Dashboard"),
    ("GET", "/parties/", "Party list"),
    ("GET", "/parties/{pk}/ledger/", "Party ledger page"),
    ("GET", "/products/", "Product list"),
    ("GET", "/production/", "Production list"),
    ("GET", "/production/{pk}/", "Production edit/detail"),
    ("GET", "/dispatch/", "Dispatch list"),
    ("GET", "/dispatch/{pk}/", "Dispatch detail"),
    ("GET", "/booking/", "Booking list"),
    ("GET", "/booking/{pk}/", "Booking detail"),
    ("GET", "/bills/", "Sales bills"),
    ("GET", "/purchases/", "Purchases"),
    ("GET", "/vouchers/{vtype}/", "Vouchers receipt|payment"),
    ("GET", "/banks/", "Banks"),
    ("GET", "/materials/", "Materials dashboard"),
    ("GET", "/packaging/", "Packaging types"),
    ("GET", "/reels/returns/", "Empty reel returns"),
    ("GET", "/gate/", "Gate scan page"),
    ("GET", "/expenses/", "Expense dashboard"),
    ("GET", "/expenses/ledger/", "Expense ledger"),
    ("GET", "/expenses/report/", "Expense report"),
    ("GET", "/expenses/summary/", "Expense category summary"),
    ("GET", "/expenses/electricity/", "Electricity bills"),
    ("GET", "/expenses/employees/", "Employees"),
    ("GET", "/expenses/salary/", "Salary dashboard"),
    ("GET", "/expenses/commission/", "Commission list"),
    ("GET", "/expenses/other/", "Other expenses"),
    ("GET", "/notifications/", "Notifications"),
    ("GET", "/settings/company/", "Company settings page"),
    ("GET", "/rate-card/", "Rate card"),
    ("GET", "/reports/sales/", "Sales book"),
    ("GET", "/reports/sales/invoice-register/", "Sales invoice register"),
    ("GET", "/reports/sales/product/", "Sales by product"),
    ("GET", "/reports/sales/party/", "Sales by party"),
    ("GET", "/reports/sales/party-product/", "Sales party×product"),
    ("GET", "/reports/sales/forms-due/", "Sales forms due"),
    ("GET", "/reports/sales/credit-book/", "Sales credit book"),
    ("GET", "/reports/sales/commission/", "Salesman commission"),
    ("GET", "/reports/sales/journal-debit/", "Sales journal debit"),
    ("GET", "/reports/purchase/", "Purchase book"),
    ("GET", "/reports/purchase/register/", "Purchase register"),
    ("GET", "/reports/purchase/product/", "Purchase by product"),
    ("GET", "/reports/purchase/party/", "Purchase by party"),
    ("GET", "/reports/purchase/party-product/", "Purchase party×product"),
    ("GET", "/reports/purchase/st2/", "Purchase ST2"),
    ("GET", "/reports/purchase/debit-book/", "Purchase debit book"),
    ("GET", "/reports/purchase/journal-credit/", "Purchase journal credit"),
    ("GET", "/reports/stock/", "Stock report"),
    ("GET", "/reports/stock-ledger/", "Stock ledger"),
    ("GET", "/reports/stock-summary/", "Stock summary"),
    ("GET", "/reports/stock-day-book/", "Stock day book"),
    ("GET", "/reports/stock-value/", "Stock value"),
    ("GET", "/reports/stock-under/", "Under-stock"),
    ("GET", "/reports/stock-over/", "Over-stock"),
    ("GET", "/reports/stock-aging/", "Stock aging"),
    ("GET", "/reports/negative-stock/", "Negative stock"),
    ("GET", "/reports/factory-stock/", "Factory stock"),
    ("GET", "/reports/reels/", "Reels report"),
    ("GET", "/reports/reels/party/{pk}/", "Reel statement"),
    ("GET", "/reports/reels/ledger/", "Reel ledger"),
    ("GET", "/reports/loss/", "Loss report"),
    ("GET", "/reports/cost-margin/", "Cost & margin"),
    ("GET", "/reports/gst/", "GST report"),
    ("GET", "/reports/pending-slips/", "Pending gate slips"),
    ("GET", "/reports/dispatch/", "Dispatch report"),
    ("GET", "/reports/booking-pnl/", "Booking P&L"),
    ("GET", "/reports/booking-ledger/", "Booking ledger. side=supplier for purchase orders; omit side for customers."),
    ("GET", "/reports/booking-product/", "Booking by product"),
    ("GET", "/reports/booking-age/", "Booking age"),
    ("GET", "/reports/customer-ledger/", "Customer ledger report"),
    ("GET", "/reports/unified-ledger/", "Unified customer ledger"),
    ("GET", "/reports/receivable-statement/", "Receivable statement"),
    ("GET", "/reports/receivable-summary/", "Receivable summary"),
    ("GET", "/reports/age-analysis/", "Customer age analysis"),
    ("GET", "/reports/invoice-outstanding/", "Invoice outstanding"),
    ("GET", "/reports/customer-grading/", "Customer grading"),
    ("GET", "/reports/customer-outstanding-days/", "Customer outstanding days"),
    ("GET", "/reports/customer-detailed/", "Customer detailed"),
    ("GET", "/reports/supplier-ledger/", "Supplier ledger report"),
    ("GET", "/reports/payable-statement/", "Payable statement"),
    ("GET", "/reports/payable-summary/", "Payable summary"),
    ("GET", "/reports/supplier-age-analysis/", "Supplier age analysis"),
    ("GET", "/reports/supplier-invoice-outstanding/", "Supplier invoice outstanding"),
    ("GET", "/reports/supplier-outstanding-days/", "Supplier outstanding days"),
    ("GET", "/reports/supplier-detailed/", "Supplier detailed"),
    ("GET", "/reports/backups/", "Backup report page"),
    ("GET", "/reports/ai/", "Chat usage report"),
)

EXCLUDED_SECURITY = (
    "/login/",
    "/logout/",
    "/login/2fa/",
    "/security/",
    "/settings/devices/",
    "/settings/users/",
    "/api/mobile/users/",
    "/api/mobile/devices/",
    "/chat/",
    "/admin/",
    "/choose/",
)


# Read reports served by report_engine.run_report (not as named api_* tools).
ENGINE_READ_TOOLS = frozenset({
    "api_mobile_production",
    "api_mobile_production_detail",
    "api_mobile_bills",
    "api_mobile_bill_detail",
    "api_mobile_purchases",
    "api_mobile_purchase_detail",
    "api_mobile_stock",
    "api_mobile_stock_detail",
    "api_mobile_parties",
    "api_mobile_party",
    "api_mobile_party_ledger",
    "api_mobile_party_bills",
    "api_mobile_bookings",
    "api_mobile_booking_detail",
    "api_mobile_vouchers",
    "api_mobile_voucher_detail",
    "api_mobile_dispatches",
    "api_mobile_dispatch_detail",
    "api_mobile_expenses",
    "api_mobile_products",
    "api_mobile_product_detail",
})

# Named api_* tools still shown to the model. Everything else is call_app / run_report.
CHAT_NAMED_API_TOOLS = frozenset({
    "api_gate_lookup",
    "api_gate_scan",
    "api_mobile_dispatch_save",
    "api_mobile_bill_save",
    "api_mobile_purchase_save",
    "api_booking_create",
    "api_mobile_expense_action",
})


def endpoint_uses_report_engine(name: str) -> bool:
    return name in ENGINE_READ_TOOLS


def endpoint_exposed_to_chat(name: str) -> bool:
    return name in CHAT_NAMED_API_TOOLS


def system_api_knowledge() -> str:
    """Compact routing map injected into the chat SYSTEM prompt."""
    lines = [
        "Prefer run_report / list_reports for live reads. Those return TOON text "
        "(compact key:value / tabular encoding), not JSON — read the text directly.",
        "Default run_report mode=summary. Use mode=rows only when you need individual "
        "rows; high-volume reports require narrowing filters.",
        "Call list_reports for report_ids and desktop /reports/... paths. Do not guess HTML paths.",
        "Named api_* tools are writes and gate only. Prefer them over call_app when one matches.",
        "Use call_app only when no named tool or run_report fits.",
        "Dates: pass ISO YYYY-MM-DD. run_report list filters use from/to/date; "
        "omit → last 90 days except party ledger (no silent default). "
        "Empty day is ok with entries=[].",
        "Never invent HTTP 400 for future dates — only report status/error from the tool result.",
        "Blocked forever: " + ", ".join(EXCLUDED_SECURITY),
        "Question shape to tool:",
        "- Stock on-hand / one SKU qty: stock_snapshot, or run_report mobile_stock / mobile_stock_detail.",
        "- Stock movements last N days, no product: run_report stock_day_book "
        "(from and to required, max 14 days). Prefer mode=summary.",
        "- Stock ledger one product: run_report stock_ledger "
        "(product_id + from/to required, max 90 days).",
        "- Open/pending bookings: run_report mobile_bookings status=open. "
        "open_count is current standing (confirmed+partial), not the 90-day window. "
        "fulfilled/cancelled are closed. Never say none open unless open_count is 0.",
        "- Production, bills, purchases, parties, bookings, vouchers, dispatches, expenses, products: run_report.",
        "- Never call bootstrap, company, lookups, notifications, or gate health for report questions.",
        "Engine report_ids (run_report):",
    ]
    try:
        from core.report_engine.registry import REPORTS

        for rid, spec in sorted(REPORTS.items()):
            lines.append(f"- {rid}: {spec.description}")
    except Exception:
        lines.append("- (registry unavailable)")
    return "\n".join(lines)


def _openai_params(ep: Endpoint) -> dict:
    props: dict = {}
    required: list[str] = []
    if len(ep.methods) > 1:
        props["method"] = {
            "type": "string",
            "enum": list(ep.methods),
            "description": f"HTTP method (default {ep.methods[0]})",
        }
    for key in ep.path_params:
        if key in {"pk", "party_id", "dispatch_id"}:
            props[key] = {"type": "integer", "description": f"Path {{{key}}}"}
        else:
            props[key] = {"type": "string", "description": f"Path {{{key}}}"}
        required.append(key)
    for key, desc in ep.query.items():
        props[key] = {"type": "string", "description": desc}
    if ep.query:
        props["query"] = {
            "type": "object",
            "description": "Extra query keys if needed",
        }
    if "POST" in ep.methods or "PUT" in ep.methods or "PATCH" in ep.methods or "DELETE" in ep.methods:
        props["body"] = {
            "type": "object",
            "description": ep.body or "JSON body for write methods",
        }
    return {
        "type": "object",
        "properties": props,
        "required": required,
    }


def openai_endpoint_tools() -> list[dict]:
    tools = []
    for ep in ENDPOINTS:
        if not endpoint_exposed_to_chat(ep.name):
            continue
        tools.append({
            "type": "function",
            "function": {
                "name": ep.name,
                "description": f"{ep.description} Path {'|'.join(ep.methods)} {ep.path}",
                "parameters": _openai_params(ep),
            },
        })
    return tools


def endpoint_by_name(name: str) -> Endpoint | None:
    for ep in ENDPOINTS:
        if ep.name == name:
            return ep
    return None


def fill_path(ep: Endpoint, args: dict) -> str | None:
    path = ep.path
    for key in ep.path_params:
        if key not in args or args[key] is None or args[key] == "":
            return None
        raw = args[key]
        if key in {"pk", "party_id", "dispatch_id"}:
            try:
                raw = int(raw)
            except (TypeError, ValueError):
                return None
        path = path.replace("{" + key + "}", str(raw))
    if "{" in path and "}" in path:
        return None
    return path


def collect_query(ep: Endpoint, args: dict) -> dict:
    query: dict = {}
    for key in ep.query:
        if key in args and args[key] is not None and args[key] != "":
            val = args[key]
            query[key] = val if isinstance(val, str) else str(val)
    extra = args.get("query")
    if isinstance(extra, dict):
        for key, val in extra.items():
            if val is None:
                continue
            query[str(key)] = val if isinstance(val, str) else str(val)
    return query
