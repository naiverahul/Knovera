"""Per-user feature / report / notification grants.

Superusers skip the catalogue (full access). Everyone else needs a key on
UserAccess.keys. Screens are gated by AccessMiddleware from the URL name.
"""

from __future__ import annotations

from dataclasses import dataclass

from django.contrib import messages
from django.http import JsonResponse
from django.shortcuts import redirect
from django.urls import reverse

from .mobile_host import MOBILE, chosen_experience


KIND_FEATURE = "feature"
KIND_REPORT = "report"
KIND_NOTIF = "notification"


@dataclass(frozen=True)
class AccessItem:
    key: str
    label: str
    kind: str
    hint: str = ""


CATALOG: tuple[AccessItem, ...] = (
    AccessItem("dashboard", "Dashboard", KIND_FEATURE, "home cards and charts"),
    AccessItem("company", "Company information", KIND_FEATURE, "gstin address fy"),
    AccessItem("customers", "Customers", KIND_FEATURE, "party master"),
    AccessItem("suppliers", "Suppliers", KIND_FEATURE, "party master"),
    AccessItem("products", "Products", KIND_FEATURE, "bom prices stock"),
    AccessItem("units", "Units", KIND_FEATURE, "nos kg"),
    AccessItem("banks", "Banks", KIND_FEATURE, "accounts"),
    AccessItem("purchase_accounts", "Purchase accounts", KIND_FEATURE, "pur a/c"),
    AccessItem("purchase_charges", "Purchase other charges", KIND_FEATURE, "freight"),
    AccessItem("receipts", "Receipts", KIND_FEATURE, "voucher customer"),
    AccessItem("payments", "Payments", KIND_FEATURE, "voucher supplier"),
    AccessItem("purchases", "Purchases", KIND_FEATURE, "raw stock"),
    AccessItem("bills", "Sales / bills", KIND_FEATURE, "gst invoice"),
    AccessItem("dispatch", "Dispatch / challan", KIND_FEATURE, "slip qr"),
    AccessItem("production", "Production entry", KIND_FEATURE, "manual production voucher"),
    AccessItem("production_runs", "Production runs", KIND_FEATURE, "stage lot compound drawing extrusion coiling plan downtime wip"),
    AccessItem("production_masters", "Production masters", KIND_FEATURE, "machines workers scrap reasons"),
    AccessItem("production_costing", "Production costing", KIND_FEATURE, "conversion cost sheet"),
    AccessItem("bookings", "Bookings", KIND_FEATURE, "order hold reserve"),
    AccessItem("gate", "Gate scan", KIND_FEATURE, "qr stock out"),
    AccessItem("bill_formats", "Bill PDF formats", KIND_FEATURE, "a4 designer"),
    AccessItem("einvoice", "Bulk e-invoice JSON", KIND_FEATURE, "nic irp zip"),
    AccessItem("users", "User manager", KIND_FEATURE, "staff access"),
    AccessItem("devices", "Signed-in devices", KIND_FEATURE, "remote sign-out"),
    AccessItem("expenses", "Expenses", KIND_FEATURE, "ledger dashboard other expenses"),
    AccessItem("electricity", "Electricity bills", KIND_FEATURE, "power bills reminders"),
    AccessItem("employees", "Employees & salary", KIND_FEATURE, "payroll dihadi"),
    AccessItem("sales_persons", "Sales persons & commission", KIND_FEATURE, "commission"),
    AccessItem("report.customer_ledger", "Customer reports", KIND_REPORT, "ledger statement aging outstanding grading"),
    AccessItem("report.supplier_ledger", "Supplier reports", KIND_REPORT, "ledger statement aging outstanding"),
    AccessItem("report.sales", "Sales analysis", KIND_REPORT, "charts csv"),
    AccessItem("report.purchase", "Purchase analysis", KIND_REPORT, "book register product vendor"),
    AccessItem("report.stock", "Stock reports", KIND_REPORT, "summary ledger value aging"),
    AccessItem("report.negative_stock", "Negative stock", KIND_REPORT, "overdraw"),
    AccessItem("report.stock_ledger", "Stock ledger", KIND_REPORT, "movements"),
    AccessItem("report.loss", "Production loss", KIND_REPORT, "bom yield"),
    AccessItem("report.cost_margin", "Cost & margin", KIND_REPORT, "bom avg"),
    AccessItem("report.booking_pnl", "Booking profit / loss", KIND_REPORT, "booked vs billed"),
    AccessItem("report.dispatch", "Dispatch report", KIND_REPORT, "challan"),
    AccessItem("report.pending_slips", "Pending gate slips", KIND_REPORT, "ungated"),
    AccessItem("report.gst", "GST summary", KIND_REPORT, "tax rates"),
    AccessItem("report.backups", "Backup health", KIND_REPORT, "dump s3"),
    AccessItem("report.expenses", "Expense reports", KIND_REPORT, "ledger category summary"),
    AccessItem("report.ai", "AI usage", KIND_REPORT, "chat token budget company totals"),
    AccessItem("notif.entry", "Production entry alerts", KIND_NOTIF, "weigh line"),
    AccessItem("notif.dispatch", "Dispatch / gate alerts", KIND_NOTIF, "publish, gate, bill"),
    AccessItem("notif.backup", "Backup alerts", KIND_NOTIF, "dump run"),
    AccessItem("notif.stock", "Low stock alerts", KIND_NOTIF, "threshold"),
    AccessItem("notif.electricity", "Electricity bill alerts", KIND_NOTIF, "due overdue"),
    AccessItem("notif.salary", "Salary due alerts", KIND_NOTIF, "payroll"),
)

KIND_LABELS = {
    KIND_FEATURE: "Features",
    KIND_REPORT: "Reports",
    KIND_NOTIF: "Notifications",
}

ALL_KEYS = frozenset(item.key for item in CATALOG)
CATALOG_BY_KEY = {item.key: item for item in CATALOG}

# Office used to get entry / billing / reports, not company-owner screens.
OFFICE_KEYS = tuple(
    item.key
    for item in CATALOG
    if item.key not in {"company", "users", "bill_formats", "devices"}
)
GATE_KEYS = ("gate", "notif.dispatch")

OPEN_URLS = frozenset({
    "login", "logout", "sso-login", "erp-gate-api",
    "two-factor-verify", "two-factor-setup", "two-factor-disable", "recovery-codes",
    "security-home",
    "session-revoke", "session-revoke-others", "trusted-device-forget",
    "mobile-sw", "mobile-manifest", "mobile-css", "mobile-js",
    "experience-choose",
    "tutorial-picker",
})

# Any signed-in user may open the mobile shell. Per-tab APIs still check keys.
MOBILE_SHELL_URLS = frozenset({"mobile-app", "mobile-bootstrap"})

# Static map: url_name → access key. Dynamic names are handled in resolve_feature.
URL_FEATURES = {
    "dashboard": "dashboard",
    "product-list": "products",
    "product-new": "products",
    "product-edit": "products",
    "product-delete": "products",
    "product-price-history": "products",
    "product-price-add": "products",
    "product-print": "products",
    "unit-new": "units",
    "product-category-list": "products",
    "product-category-new": "products",
    "product-category-delete": "products",
    "product-category-goods-type": "products",
    "rate-sheet-design": "products",
    "rate-sheet-save": "products",
    "rate-card": "products",
    "bank-list": "banks",
    "bank-new": "banks",
    "bank-edit": "banks",
    "bank-delete": "banks",
    "purchase-list": "purchases",
    "purchase-new": "purchases",
    "purchase-edit": "purchases",
    "purchase-delete": "purchases",
    "purchase-print": "purchases",
    "purchase-accounts": "purchase_accounts",
    "purchase-charges": "purchase_charges",
    "production-list": "production",
    "production-new": "production",
    "production-edit": "production",
    "production-delete": "production",
    "production-print": "production",
    "production-profile": "production",
    "prod-run-list": "production_runs",
    "prod-run-new": "production_runs",
    "prod-run-edit": "production_runs",
    "prod-run-delete": "production_runs",
    "prod-run-print": "production_runs",
    "prod-bom-api": "production_runs",
    "prod-plan": "production_runs",
    "prod-wip": "production_runs",
    "prod-downtime-list": "production_runs",
    "prod-downtime-new": "production_runs",
    "prod-downtime-edit": "production_runs",
    "prod-downtime-delete": "production_runs",
    "prod-machine-list": "production_masters",
    "prod-machine-new": "production_masters",
    "prod-machine-edit": "production_masters",
    "prod-machine-delete": "production_masters",
    "prod-worker-list": "production_masters",
    "prod-worker-new": "production_masters",
    "prod-worker-edit": "production_masters",
    "prod-worker-delete": "production_masters",
    "prod-scrap-list": "production_masters",
    "prod-scrap-new": "production_masters",
    "prod-scrap-edit": "production_masters",
    "prod-scrap-delete": "production_masters",
    "prod-cost-settings": "production_costing",
    "prod-cost-sheet": "production_costing",
    "dispatch-list": "dispatch",
    "dispatch-new": "dispatch",
    "dispatch-detail": "dispatch",
    "dispatch-edit": "dispatch",
    "dispatch-print": "dispatch",
    "dispatch-cancel": "dispatch",
    "packaging-type-list": "products",
    "packaging-type-new": "products",
    "packaging-type-edit": "products",
    "packaging-type-delete": "products",
    "packaging-receive": "products",
    "empty-return-list": "dispatch",
    "empty-return-new": "dispatch",
    "empty-return-edit": "dispatch",
    "empty-return-delete": "dispatch",
    "empty-return-print": "dispatch",
    "dispatch-link-bill": "bills",
    "dispatch-make-bill": "bills",
    "booking-list": "bookings",
    "booking-new": "bookings",
    "booking-edit": "bookings",
    "booking-delete": "bookings",
    "booking-detail": "bookings",
    "booking-cancel": "bookings",
    "booking-to-dispatch": "bookings",
    "booking-confirm": "bookings",
    "booking-print": "bookings",
    "booking-sheet": "bookings",
    "material-dashboard": "bookings",
    "report-booking-ledger": "bookings",
    "report-booking-product": "bookings",
    "report-booking-age": "bookings",
    "booking-account-ledger": "bookings",
    "bill-list": "bills",
    "bill-new": "bills",
    "bill-edit": "bills",
    "bill-delete": "bills",
    "bill-print": "bills",
    "bill-party-rates": "bills",
    "gate-scan-page": "gate",
    "report-sales": "report.sales",
    "report-sales-invoice-register": "report.sales",
    "report-sales-product": "report.sales",
    "report-sales-party": "report.sales",
    "report-sales-party-product": "report.sales",
    "report-sales-forms-due": "report.sales",
    "report-sales-credit-book": "report.sales",
    "report-salesman-commission": "report.sales",
    "report-sales-journal-debit": "report.sales",
    "report-purchase": "report.purchase",
    "report-purchase-register": "report.purchase",
    "report-purchase-product": "report.purchase",
    "report-purchase-party": "report.purchase",
    "report-purchase-party-product": "report.purchase",
    "report-purchase-st2": "report.purchase",
    "report-purchase-debit-book": "report.purchase",
    "report-purchase-journal-credit": "report.purchase",
    "report-stock": "report.stock",
    "report-reels": "report.stock",
    "report-reel-ledger": "report.stock",
    "report-reel-statement": "report.stock",
    "report-stock-ledger": "report.stock_ledger",
    "report-negative-stock": "report.negative_stock",
    "report-stock-summary": "report.stock",
    "report-stock-day-book": "report.stock",
    "report-stock-value": "report.stock",
    "report-stock-under": "report.stock",
    "report-stock-over": "report.stock",
    "report-stock-aging": "report.stock",
    "factory-stock": "report.stock",
    "report-loss": "report.loss",
    "report-cost-margin": "report.cost_margin",
    "report-gst": "report.gst",
    "report-pending-slips": "report.pending_slips",
    "report-dispatch": "report.dispatch",
    "report-booking-pnl": "report.booking_pnl",
    "report-customer-ledger": "report.customer_ledger",
    "report-unified-ledger": "report.customer_ledger",
    "report-receivable-statement": "report.customer_ledger",
    "report-receivable-summary": "report.customer_ledger",
    "report-age-analysis": "report.customer_ledger",
    "report-invoice-outstanding": "report.customer_ledger",
    "report-customer-grading": "report.customer_ledger",
    "report-customer-outstanding-days": "report.customer_ledger",
    "report-customer-detailed": "report.customer_ledger",
    "report-supplier-ledger": "report.supplier_ledger",
    "report-payable-statement": "report.supplier_ledger",
    "report-payable-summary": "report.supplier_ledger",
    "report-supplier-age-analysis": "report.supplier_ledger",
    "report-supplier-invoice-outstanding": "report.supplier_ledger",
    "report-supplier-outstanding-days": "report.supplier_ledger",
    "report-supplier-detailed": "report.supplier_ledger",
    "report-backups": "report.backups",
    "company-settings": "company",
    "bill-format-list": "bill_formats",
    "bill-format-design": "bill_formats",
    "bill-format-save": "bill_formats",
    "bill-format-upload": "bill_formats",
    "bill-format-action": "bill_formats",
    "einvoice-bulk-json": "einvoice",
    "user-list": "users",
    "user-new": "users",
    "user-edit": "users",
    "user-delete": "users",
    "user-2fa-reset": "users",
    "device-list": "devices",
    "scale-print": "production",
    "gate-lookup": "gate",
    "gate-scan": "gate",
    "gate-pending-cache": "gate",
    "gate-health": "gate",
    "dispatch-to-bill": "bills",
    "backup-report": "report.backups",
    "raw-material-price-history": "products",
    "booking-default-rate": "bookings",
    "booking-standing": "bookings",
    "booking-material-balances": "bookings",
    "booking-options": "bookings",
    "booking-create": "bookings",
    "booking-api-detail": "bookings",
    "booking-reserve": "bookings",
    "expense-dashboard": "expenses",
    "expense-ledger": "expenses",
    "expense-report": "report.expenses",
    "expense-category-summary": "report.expenses",
    "electricity-list": "electricity",
    "electricity-new": "electricity",
    "electricity-edit": "electricity",
    "electricity-pay": "electricity",
    "electricity-cancel": "electricity",
    "employee-list": "employees",
    "employee-new": "employees",
    "employee-edit": "employees",
    "employee-leave": "employees",
    "salary-dashboard": "employees",
    "salary-list": "employees",
    "salary-new": "employees",
    "salary-edit": "employees",
    "salary-preview": "employees",
    "salary-pay": "employees",
    "salary-cancel": "employees",
    "salary-excel": "employees",
    "salary-generate": "employees",
    "dihadi-list": "employees",
    "dihadi-new": "employees",
    "dihadi-edit": "employees",
    "salesperson-list": "sales_persons",
    "salesperson-new": "sales_persons",
    "salesperson-edit": "sales_persons",
    "commission-list": "sales_persons",
    "commission-new": "sales_persons",
    "commission-edit": "sales_persons",
    "commission-pay": "sales_persons",
    "commission-cancel": "sales_persons",
    "other-expense-list": "expenses",
    "other-expense-new": "expenses",
    "other-expense-edit": "expenses",
    "other-expense-cancel": "expenses",
}

NOTIF_URLS = frozenset({"notifications", "notifications-mark-all", "notification-read"})
NOTIF_KEYS = frozenset(item.key for item in CATALOG if item.kind == KIND_NOTIF)
RATE_EVAL_KEYS = frozenset({"bills", "purchases", "products", "bookings"})


def grouped_catalog() -> list[tuple[str, str, list[AccessItem]]]:
    groups = []
    for kind, label in KIND_LABELS.items():
        items = [item for item in CATALOG if item.kind == kind]
        groups.append((kind, label, items))
    return groups


def granted_keys(user) -> frozenset[str]:
    cached = getattr(user, "_access_keys", None)
    if cached is not None:
        return cached
    if not getattr(user, "is_authenticated", False):
        return frozenset()
    if user.is_superuser:
        user._access_keys = ALL_KEYS
        return ALL_KEYS
    from .models import UserAccess

    try:
        keys = user.access_profile.keys or []
    except UserAccess.DoesNotExist:
        keys = []
    result = frozenset(k for k in keys if k in ALL_KEYS)
    user._access_keys = result
    return result


def has_access(user, key: str) -> bool:
    if not user or not getattr(user, "is_authenticated", False):
        return False
    if user.is_superuser:
        return True
    keys = granted_keys(user)
    if key == "notifications":
        return bool(keys & NOTIF_KEYS)
    return key in keys


def has_any(user, *keys: str) -> bool:
    return any(has_access(user, key) for key in keys)


def notification_kinds(user) -> frozenset[str]:
    """AppNotification.kind values this user may see."""
    if not user or not getattr(user, "is_authenticated", False):
        return frozenset()
    if user.is_superuser:
        return frozenset(k.split(".", 1)[1] for k in NOTIF_KEYS)
    return frozenset(
        key.split(".", 1)[1]
        for key in granted_keys(user)
        if key in NOTIF_KEYS
    )


def fallback_url_name(user) -> str:
    if has_access(user, "dashboard"):
        return "dashboard"
    if has_access(user, "gate"):
        return "gate-scan-page"
    return "security-home"


def _party_kind(request) -> str:
    kind = (request.GET.get("type") or request.POST.get("party_type") or "").strip()
    if kind in ("customer", "supplier"):
        return kind
    pk = (request.resolver_match.kwargs or {}).get("pk")
    if pk:
        from .models import Party

        party = Party.objects.filter(pk=pk).only("party_type").first()
        if party and party.party_type == "supplier":
            return "supplier"
    return "customer"


def resolve_feature(request) -> str | None:
    """Access key for this request, or None when the URL is open to any login."""
    match = getattr(request, "resolver_match", None)
    if match is None:
        return None
    name = match.url_name
    if not name or name in OPEN_URLS:
        return None
    if name in MOBILE_SHELL_URLS:
        return None
    if name == "mobile-home":
        return "__mobile_home__"
    if name == "mobile-analytics":
        return "__mobile_analytics__"
    if name == "mobile-reports":
        return "__mobile_reports__"
    if name in {"mobile-stock", "mobile-stock-detail"}:
        return "__mobile_stock__"
    if name == "mobile-search":
        return "__mobile_search__"
    if name in {"mobile-dispatches", "mobile-dispatch-detail", "mobile-dispatch-qr"}:
        return "__mobile_dispatch__"
    if name == "mobile-party":
        return "__mobile_party__"
    if name in {"mobile-parties", "mobile-party-save", "mobile-party-ledger", "mobile-party-bills"}:
        return "__mobile_party__"
    if name in {"mobile-products", "mobile-product-detail"}:
        return "__mobile_products__"
    if name in {"mobile-bills", "mobile-bill-detail"}:
        return "__mobile_bills__"
    if name == "mobile-bill-save":
        return "bills"
    if name in {"mobile-purchases", "mobile-purchase-detail"}:
        return "__mobile_purchases__"
    if name == "mobile-purchase-save":
        return "purchases"
    if name in {"mobile-bookings", "mobile-booking-detail", "mobile-booking-dispatch", "mobile-booking-action"}:
        return "bookings"
    if name in {"mobile-production", "mobile-production-detail"}:
        return "production"
    if name in {"mobile-vouchers", "mobile-voucher-detail"}:
        return "__mobile_vouchers__"
    if name in {"mobile-dispatch-save", "mobile-dispatch-cancel"}:
        return "dispatch"
    if name in {"mobile-expenses", "mobile-expense-action"}:
        return "__mobile_expenses__"
    if name == "mobile-lookups":
        return "__mobile_search__"
    if name in {"chat", "chat-api"}:
        return "__chat__"
    if name == "report-ai":
        return "__chat_usage__"
    if name == "mobile-company":
        return "company"
    if name == "mobile-users":
        return "users"
    if name == "mobile-devices":
        return "__mobile_devices__"
    if name == "mobile-materials":
        return "__mobile_materials__"
    if name in {
        "mobile-notif-list", "mobile-notif-read", "mobile-notif-read-all", "mobile-notif-prefs",
    }:
        return "notifications"
    if name in NOTIF_URLS:
        return "notifications"
    if name == "rate-eval":
        return "__rate_eval__"
    if name in {"booking-material-balances", "booking-options"}:
        return "__booking_balances__"
    if name in {
        "party-list", "party-new", "party-edit", "party-delete",
        "party-print", "party-check-code", "party-ledger",
    }:
        kind = _party_kind(request)
        if name == "party-ledger":
            return "report.supplier_ledger" if kind == "supplier" else "report.customer_ledger"
        return "suppliers" if kind == "supplier" else "customers"
    if name in {"voucher-list", "voucher-new", "voucher-edit", "voucher-delete", "voucher-print"}:
        vtype = (match.kwargs or {}).get("vtype") or "receipt"
        return "payments" if vtype == "payment" else "receipts"
    if name == "receipt-party-bills":
        return "receipts"
    return URL_FEATURES.get(name, "__unknown__")


def _allowed_for_request(user, feature: str) -> bool:
    if feature is None:
        return True
    if feature == "__unknown__":
        return user.is_superuser
    if feature == "__rate_eval__":
        return has_any(user, *RATE_EVAL_KEYS)
    if feature == "__booking_balances__":
        return has_any(user, "bookings", "bills", "purchases")
    if feature in {"customers", "report.customer_ledger"}:
        return has_any(user, "customers", "report.customer_ledger")
    if feature in {"suppliers", "report.supplier_ledger"}:
        return has_any(user, "suppliers", "report.supplier_ledger")
    if feature in {"dispatch", "report.dispatch"}:
        return has_any(user, "dispatch", "report.dispatch")
    if feature in {"expenses", "report.expenses"}:
        return has_any(user, "expenses", "report.expenses")
    if feature == "__mobile_home__":
        return has_any(user, "dashboard", "gate", "dispatch")
    if feature == "__mobile_analytics__":
        return has_any(
            user, "report.sales", "report.purchase", "report.stock",
            "report.cost_margin", "bills", "purchases", "products", "production",
        )
    if feature == "__mobile_reports__":
        return has_any(
            user, "report.sales", "report.purchase", "report.stock", "report.dispatch",
            "report.pending_slips", "report.loss", "report.cost_margin", "report.expenses",
            "report.customer_ledger", "report.supplier_ledger",
        )
    if feature == "__mobile_stock__":
        return has_any(user, "report.stock", "products")
    if feature == "__mobile_materials__":
        return has_any(user, "report.stock", "products", "production")
    if feature == "__mobile_search__":
        return has_any(
            user, "dashboard", "customers", "suppliers", "products", "dispatch",
            "gate", "bills", "purchases",
        )
    if feature == "__mobile_dispatch__":
        return has_any(user, "dispatch", "report.dispatch", "gate")
    if feature == "__mobile_bills__":
        return has_any(user, "bills", "report.sales")
    if feature == "__mobile_purchases__":
        return has_any(user, "purchases", "report.purchase")
    if feature == "__mobile_party__":
        return has_any(user, "customers", "suppliers", "report.customer_ledger", "report.supplier_ledger")
    if feature == "__mobile_products__":
        return has_any(user, "products", "report.stock", "dashboard")
    if feature == "__mobile_vouchers__":
        return has_any(user, "receipts", "payments")
    if feature == "__mobile_expenses__":
        return has_any(user, "expenses", "electricity", "employees", "sales_persons", "report.expenses")
    if feature == "__mobile_devices__":
        return True
    if feature in {"__chat__", "__chat_usage__"}:
        return True
    return has_access(user, feature)


def deny_response(request):
    if request.path.startswith("/api/"):
        return JsonResponse({"detail": "You do not have access to that."}, status=403)
    messages.error(request, "You do not have access to that screen.")
    if chosen_experience(request) == MOBILE or request.path.startswith("/app/"):
        return redirect(reverse("mobile-app"))
    return redirect(reverse(fallback_url_name(request.user)))
