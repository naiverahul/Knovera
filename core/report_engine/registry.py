"""Report registry for chatbot engine (audit proposed_filter_schema)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from core.report_engine import queries

QueryFn = Callable[[object, dict], dict]


@dataclass(frozen=True)
class ReportSpec:
    report_id: str
    chatbot_name: str
    description: str
    query: QueryFn
    summary: QueryFn | None
    filter_schema: dict
    row_key: str | None = None  # list key in rows payload; None = detail/single
    default_days: int | None = 90
    # Party ledger: invalid/omitted dates must NOT silently default
    silent_date_default: bool = True
    # mode=rows requires at least one of these filters (high-volume)
    rows_require_any: tuple[str, ...] = ()
    rows_require_message: str = ""
    detail: bool = False


def _schema_from_audit(fields: dict) -> dict:
    return fields


REPORTS: dict[str, ReportSpec] = {}


def _reg(spec: ReportSpec) -> None:
    REPORTS[spec.report_id] = spec


_reg(ReportSpec(
    report_id="production_entries",
    chatbot_name="api_mobile_production",
    description="Production entry list (document date = entry_date).",
    query=queries.production_entries,
    summary=queries.production_entries_summary,
    filter_schema=_schema_from_audit({
        "from": {"type": "date", "required": False, "field": "entry_date"},
        "to": {"type": "date", "required": False, "field": "entry_date"},
        "date": {"type": "date", "required": False, "field": "entry_date"},
        "q": {"type": "string", "required": False},
        "page": {"type": "int", "required": False, "notes": "default 30 max 80"},
        "limit": {"type": "int", "required": False, "notes": "max 80"},
        "product_id": {"type": "int", "required": False, "field": "lines__product_id"},
    }),
    row_key="entries",
    default_days=90,
))

_reg(ReportSpec(
    report_id="production_entry_detail",
    chatbot_name="api_mobile_production_detail",
    description="One production voucher with lines and BOM.",
    query=queries.production_entry_detail,
    summary=None,
    filter_schema={"pk": {"type": "int", "required": True, "field": "ProductionEntry.id"}},
    detail=True,
    default_days=None,
))

_reg(ReportSpec(
    report_id="mobile_bills",
    chatbot_name="api_mobile_bills",
    description="Sales invoice list.",
    query=queries.mobile_bills,
    summary=queries.mobile_bills_summary,
    filter_schema={
        "from": {"type": "date", "required": False, "field": "bill_date"},
        "to": {"type": "date", "required": False, "field": "bill_date"},
        "date": {"type": "date", "required": False, "field": "bill_date"},
        "q": {"type": "string", "required": False},
        "kind": {"type": "string", "required": False, "field": "doc_type / supply_type"},
        "party_id": {"type": "int", "required": False, "field": "party_id"},
        "page": {"type": "int", "required": False},
        "limit": {"type": "int", "required": False},
    },
    row_key="bills",
))

_reg(ReportSpec(
    report_id="mobile_bill_detail",
    chatbot_name="api_mobile_bill_detail",
    description="One sales bill with lines.",
    query=queries.mobile_bill_detail,
    summary=None,
    filter_schema={"pk": {"type": "int", "required": True}},
    detail=True,
    default_days=None,
))

_reg(ReportSpec(
    report_id="mobile_purchases",
    chatbot_name="api_mobile_purchases",
    description="Purchase bill list.",
    query=queries.mobile_purchases,
    summary=queries.mobile_purchases_summary,
    filter_schema={
        "from": {"type": "date", "required": False, "field": "purchase_date"},
        "to": {"type": "date", "required": False, "field": "purchase_date"},
        "date": {"type": "date", "required": False, "field": "purchase_date"},
        "q": {"type": "string", "required": False},
        "party_id": {"type": "int", "required": False, "field": "party_id"},
        "page": {"type": "int", "required": False},
        "limit": {"type": "int", "required": False},
    },
    row_key="purchases",
))

_reg(ReportSpec(
    report_id="mobile_purchase_detail",
    chatbot_name="api_mobile_purchase_detail",
    description="One purchase with lines.",
    query=queries.mobile_purchase_detail,
    summary=None,
    filter_schema={"pk": {"type": "int", "required": True}},
    detail=True,
    default_days=None,
))

_reg(ReportSpec(
    report_id="mobile_stock",
    chatbot_name="api_mobile_stock",
    description="On-hand stock (raw + finished). High volume without q/filter.",
    query=queries.mobile_stock,
    summary=queries.mobile_stock_summary,
    filter_schema={
        "q": {"type": "string", "required": False},
        "filter": {"type": "string", "required": False, "enum": ["low", ""]},
    },
    row_key="finished",  # engine flattens raw+finished for rows mode
    default_days=None,
    rows_require_any=("q", "filter"),
    rows_require_message=(
        "mobile_stock rows mode needs a narrowing filter: q (name/code) or filter=low. "
        "Use mode=summary for catalog totals, or stock_snapshot for one product."
    ),
))

_reg(ReportSpec(
    report_id="mobile_stock_detail",
    chatbot_name="api_mobile_stock_detail",
    description="One product stock detail + recent moves.",
    query=queries.mobile_stock_detail,
    summary=None,
    filter_schema={
        "pk": {"type": "int", "required": True},
        "date": {"type": "date", "required": False, "field": "stock doc date"},
    },
    detail=True,
    default_days=None,
))

_reg(ReportSpec(
    report_id="mobile_parties",
    chatbot_name="api_mobile_parties",
    description="Customer/supplier list.",
    query=queries.mobile_parties,
    summary=queries.mobile_parties_summary,
    filter_schema={
        "type": {"type": "string", "required": False, "enum": ["customer", "supplier"]},
        "q": {"type": "string", "required": False},
        "filter": {"type": "string", "required": False, "enum": ["all", "active", "inactive", "outstanding"]},
        "page": {"type": "int", "required": False},
        "limit": {"type": "int", "required": False},
    },
    row_key="parties",
    default_days=None,
    rows_require_any=("q", "filter"),
    rows_require_message=(
        "mobile_parties rows mode needs q or filter (active|inactive|outstanding). "
        "Use mode=summary for counts, or find_party for name lookup."
    ),
))

_reg(ReportSpec(
    report_id="mobile_party",
    chatbot_name="api_mobile_party",
    description="Party profile + balance.",
    query=queries.mobile_party,
    summary=None,
    filter_schema={"pk": {"type": "int", "required": True}},
    detail=True,
    default_days=None,
))

_reg(ReportSpec(
    report_id="mobile_party_ledger",
    chatbot_name="api_mobile_party_ledger",
    description="Party ledger lines. Invalid dates error (no silent default).",
    query=queries.mobile_party_ledger,
    summary=queries.mobile_party_ledger_summary,
    filter_schema={
        "pk": {"type": "int", "required": True},
        "from": {"type": "date", "required": False},
        "to": {"type": "date", "required": False},
        "page": {"type": "int", "required": False},
        "limit": {"type": "int", "required": False},
    },
    row_key="rows",
    default_days=None,
    silent_date_default=False,
    rows_require_any=("from", "to"),
    rows_require_message=(
        "mobile_party_ledger rows mode needs from and/or to (YYYY-MM-DD). "
        "Omitted dates dump the full ledger. Prefer party_ledger_summary for totals."
    ),
))

_reg(ReportSpec(
    report_id="mobile_party_bills",
    chatbot_name="api_mobile_party_bills",
    description="Bills for one party.",
    query=queries.mobile_party_bills,
    summary=queries.mobile_party_bills_summary,
    filter_schema={
        "pk": {"type": "int", "required": True},
        "page": {"type": "int", "required": False},
        "limit": {"type": "int", "required": False},
    },
    row_key="bills",
    default_days=None,
))

_reg(ReportSpec(
    report_id="mobile_bookings",
    chatbot_name="api_mobile_bookings",
    description=(
        "Booking list. status=open means confirmed+partial standing "
        "(no silent 90-day cut). Summary open_count is current standing."
    ),
    query=queries.mobile_bookings,
    summary=queries.mobile_bookings_summary,
    filter_schema={
        "from": {"type": "date", "required": False, "field": "booking_date"},
        "to": {"type": "date", "required": False, "field": "booking_date"},
        "date": {"type": "date", "required": False, "field": "booking_date"},
        "q": {"type": "string", "required": False},
        "status": {
            "type": "string",
            "required": False,
            "notes": "open|pending|standing = confirmed+partial; closed = fulfilled+cancelled",
        },
        "page": {"type": "int", "required": False},
        "limit": {"type": "int", "required": False},
    },
    row_key="bookings",
))

_reg(ReportSpec(
    report_id="mobile_booking_detail",
    chatbot_name="api_mobile_booking_detail",
    description="One booking with lines.",
    query=queries.mobile_booking_detail,
    summary=None,
    filter_schema={"pk": {"type": "int", "required": True}},
    detail=True,
    default_days=None,
))

_reg(ReportSpec(
    report_id="mobile_vouchers",
    chatbot_name="api_mobile_vouchers",
    description="Receipt/payment voucher list.",
    query=queries.mobile_vouchers,
    summary=queries.mobile_vouchers_summary,
    filter_schema={
        "vtype": {"type": "string", "required": False, "enum": ["receipt", "payment"]},
        "from": {"type": "date", "required": False, "field": "voucher_date"},
        "to": {"type": "date", "required": False, "field": "voucher_date"},
        "date": {"type": "date", "required": False, "field": "voucher_date"},
        "q": {"type": "string", "required": False},
        "page": {"type": "int", "required": False},
        "limit": {"type": "int", "required": False},
    },
    row_key="vouchers",
))

_reg(ReportSpec(
    report_id="mobile_voucher_detail",
    chatbot_name="api_mobile_voucher_detail",
    description="One voucher.",
    query=queries.mobile_voucher_detail,
    summary=None,
    filter_schema={"pk": {"type": "int", "required": True}},
    detail=True,
    default_days=None,
))

_reg(ReportSpec(
    report_id="mobile_dispatches",
    chatbot_name="api_mobile_dispatches",
    description="Dispatch slip list (hard-capped 80).",
    query=queries.mobile_dispatches,
    summary=queries.mobile_dispatches_summary,
    filter_schema={
        "filter": {"type": "string", "required": False, "enum": ["all", "pending", "unbilled", "today"]},
        "q": {"type": "string", "required": False},
        "from": {"type": "date", "required": False},
        "to": {"type": "date", "required": False},
    },
    row_key="dispatches",
    default_days=None,
    rows_require_any=("q", "filter", "from", "to"),
    rows_require_message=(
        "mobile_dispatches rows mode needs q, filter (pending|unbilled|today), or from/to. "
        "filter=all without other narrowing is rejected."
    ),
))

_reg(ReportSpec(
    report_id="mobile_dispatch_detail",
    chatbot_name="api_mobile_dispatch_detail",
    description="One dispatch slip.",
    query=queries.mobile_dispatch_detail,
    summary=None,
    filter_schema={"pk": {"type": "int", "required": True}},
    detail=True,
    default_days=None,
))

_reg(ReportSpec(
    report_id="mobile_expenses",
    chatbot_name="api_mobile_expenses",
    description="Expense KPIs (no kind) or kind list.",
    query=queries.mobile_expenses,
    summary=queries.mobile_expenses_summary,
    filter_schema={
        "kind": {
            "type": "string",
            "required": False,
            "enum": ["", "electricity", "salary", "dihadi", "commission", "other"],
        },
        "page": {"type": "int", "required": False},
        "limit": {"type": "int", "required": False},
        "from": {"type": "date", "required": False},
        "to": {"type": "date", "required": False},
        "date": {"type": "date", "required": False},
    },
    row_key="rows",
    default_days=90,
    rows_require_any=("kind", "from", "to", "date"),
    rows_require_message=(
        "mobile_expenses rows mode needs kind=electricity|salary|dihadi|commission|other "
        "AND a date window (from/to/date). Omit kind and use mode=summary for KPIs."
    ),
))

_reg(ReportSpec(
    report_id="mobile_products",
    chatbot_name="api_mobile_products",
    description="Product catalog list.",
    query=queries.mobile_products,
    summary=queries.mobile_products_summary,
    filter_schema={
        "q": {"type": "string", "required": False},
        "goods": {"type": "string", "required": False, "enum": ["raw", "finished"]},
        "active": {"type": "string", "required": False},
        "page": {"type": "int", "required": False},
        "limit": {"type": "int", "required": False},
    },
    row_key="products",
    default_days=None,
))

_reg(ReportSpec(
    report_id="mobile_product_detail",
    chatbot_name="api_mobile_product_detail",
    description="One product.",
    query=queries.mobile_product_detail,
    summary=None,
    filter_schema={"pk": {"type": "int", "required": True}},
    detail=True,
    default_days=None,
))

_reg(ReportSpec(
    report_id="stock_ledger",
    chatbot_name="stock_ledger",
    description="One-product stock ledger. product_id + from/to required (max 90 days).",
    query=queries.stock_ledger,
    summary=queries.stock_ledger_summary,
    filter_schema={
        "product_id": {"type": "int", "required": True},
        "pk": {"type": "int", "required": False, "notes": "alias of product_id"},
        "from": {"type": "date", "required": True, "field": "stock doc date"},
        "to": {"type": "date", "required": True, "field": "stock doc date"},
        "date": {"type": "date", "required": False, "field": "stock doc date"},
        "page": {"type": "int", "required": False},
        "limit": {"type": "int", "required": False},
    },
    row_key="rows",
    default_days=None,
    silent_date_default=False,
))

_reg(ReportSpec(
    report_id="stock_day_book",
    chatbot_name="stock_day_book",
    description="Stock movements in a date window (no product required). from/to required, max 14 days.",
    query=queries.stock_day_book,
    summary=queries.stock_day_book_summary,
    filter_schema={
        "from": {"type": "date", "required": True, "field": "stock doc date"},
        "to": {"type": "date", "required": True, "field": "stock doc date"},
        "date": {"type": "date", "required": False, "field": "stock doc date"},
        "category_id": {"type": "int", "required": False},
        "party_id": {"type": "int", "required": False},
        "page": {"type": "int", "required": False},
        "limit": {"type": "int", "required": False},
    },
    row_key="rows",
    default_days=None,
    silent_date_default=False,
))


# Map old api_* tool names → report_id for migration / aliases
CHATBOT_TO_REPORT = {spec.chatbot_name: rid for rid, spec in REPORTS.items()}

ENGINE_CHATBOT_NAMES = frozenset(CHATBOT_TO_REPORT.keys())


def get_report(report_id: str) -> ReportSpec | None:
    if report_id in REPORTS:
        return REPORTS[report_id]
    rid = CHATBOT_TO_REPORT.get(report_id)
    return REPORTS.get(rid) if rid else None
