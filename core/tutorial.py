"""Company → Tutorial picker. Practice state stays in the browser."""

from urllib.parse import urlencode

from django.contrib.auth.decorators import login_required
from django.http import HttpResponse
from django.shortcuts import render
from django.urls import reverse

from .access import granted_keys


def write_blocked(request):
    """Second check. Cookie on: do not reach save or delete."""
    if request.COOKIES.get("knovera_tutorial") == "1" and request.method in (
        "POST", "PUT", "PATCH", "DELETE",
    ):
        return HttpResponse("Tutorial practice is not saved.", status=409)
    return None

# label, access keys (any one; empty = every signed-in user), url name, query
ROWS = (
    ("Company Information", ("company",), "company-settings", None),
    ("Bill PDF Formats", ("bill_formats",), "bill-format-list", None),
    ("User Manager", ("users",), "user-list", None),
    ("My Security (2FA)", (), "security-home", None),
    ("Mobile or Desktop", (), "experience-choose", None),
    ("Signed-in Devices", ("devices",), "device-list", None),
    ("Dashboard", ("dashboard",), "dashboard", None),
    ("Factory Stock Control", ("report.stock",), "factory-stock", None),
    ("Customer", ("customers", "report.customer_ledger"), "party-list", {"type": "customer"}),
    ("Supplier", ("suppliers", "report.supplier_ledger"), "party-list", {"type": "supplier"}),
    ("Product", ("products",), "product-list", None),
    ("Packing material", ("products",), "packaging-type-list", None),
    ("Add Unit", ("units",), "unit-new", None),
    ("Purchase Other Charges", ("purchase_charges",), "purchase-charges", None),
    ("Purchase Accounts (PUR A/c)", ("purchase_accounts",), "purchase-accounts", None),
    ("Bank", ("banks",), "bank-list", None),
    ("Sales Invoice", ("bills",), "bill-new", {"kind": "invoice", "source": "blank"}),
    ("Service Charges Invoice", ("bills",), "bill-new", {"kind": "service", "source": "blank"}),
    ("Credit Note", ("bills",), "bill-new", {"kind": "credit", "source": "blank"}),
    ("Credit Note Without Inventory", ("bills",), "bill-new", {"kind": "credit_no_inv", "source": "blank"}),
    ("Delivery Note", ("dispatch",), "dispatch-new", None),
    ("Export Invoice", ("bills",), "bill-new", {"kind": "export", "source": "blank"}),
    ("Journal Debit Note", ("bills",), "bill-new", {"kind": "debit", "source": "blank"}),
    ("Purchase Invoice", ("purchases",), "purchase-new", {"kind": "invoice"}),
    ("Service Charges Purchase", ("purchases",), "purchase-new", {"kind": "service"}),
    ("Debit Note", ("purchases",), "purchase-new", {"kind": "debit"}),
    ("Debit Note Without Inventory", ("purchases",), "purchase-new", {"kind": "debit_no_inv"}),
    ("Purchase Challan", ("purchases",), "purchase-new", {"kind": "challan"}),
    ("Journal Credit Note", ("purchases",), "purchase-new", {"kind": "journal_credit"}),
    ("Receipt", ("receipts",), "voucher-new", None),
    ("Payment", ("payments",), "voucher-new", None),
    ("Production (Entry)", ("production",), "production-new", None),
    ("Empty packing return", ("dispatch",), "empty-return-new", None),
    ("Book Order", ("bookings",), "booking-new", None),
    ("Other Expenses", ("expenses",), "other-expense-new", None),
    ("Customer Ledger", ("report.customer_ledger",), "report-customer-ledger", None),
)


def _row_url(name, query, label):
    if name == "voucher-new":
        kind = "receipt" if label == "Receipt" else "payment"
        return reverse(name, args=[kind])
    url = reverse(name)
    if query:
        return f"{url}?{urlencode(query)}"
    return url


@login_required
def picker(request):
    keys = granted_keys(request.user)
    rows = []
    for label, need, name, query in ROWS:
        if need and not any(key in keys for key in need):
            continue
        rows.append({"label": label, "url": _row_url(name, query, label)})
    return render(request, "core/tutorial_picker.html", {"rows": rows})
