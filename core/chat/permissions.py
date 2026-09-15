"""Same has_any keys as mobile / report UI. Model never decides access."""

from core.access import has_any

CUSTOMER_KEYS = ("customers", "report.customer_ledger")
SUPPLIER_KEYS = ("suppliers", "report.supplier_ledger")
STOCK_KEYS = ("products", "report.stock", "dashboard")
SALES_KEYS = ("bills", "report.sales")
PURCHASE_KEYS = ("purchases", "report.purchase")
DASH_KEYS = ("dashboard",)
EXPENSE_KEYS = ("expenses", "report.expenses")
AI_REPORT_KEYS = ("report.ai",)


def can_customers(user) -> bool:
    return has_any(user, *CUSTOMER_KEYS)


def can_suppliers(user) -> bool:
    return has_any(user, *SUPPLIER_KEYS)


def can_stock(user) -> bool:
    return has_any(user, *STOCK_KEYS)


def can_sales(user) -> bool:
    return has_any(user, *SALES_KEYS)


def can_purchase(user) -> bool:
    return has_any(user, *PURCHASE_KEYS)


def can_dashboard(user) -> bool:
    return has_any(user, *DASH_KEYS)


def can_expenses(user) -> bool:
    return has_any(user, *EXPENSE_KEYS)


def can_company_ai(user) -> bool:
    return has_any(user, *AI_REPORT_KEYS)


def can_see_party(user, party) -> bool:
    if party.is_customer and can_customers(user):
        return True
    if party.is_supplier and can_suppliers(user):
        return True
    return False


def find_party_allowed(user) -> bool:
    return can_customers(user) or can_suppliers(user)


def ar_ap_allowed(user) -> bool:
    return can_customers(user) or can_suppliers(user)


def dashboard_tool_allowed(user) -> bool:
    return can_dashboard(user) or can_expenses(user)
