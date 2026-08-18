"""Render logged-in pages to HTML for UI screenshots (no password handling).

Run: ./.venv/bin/python manage.py shell < scripts/render_pages.py
Writes /tmp/stockflow_pages/*.html with <base> pointing at the dev server
so /static/ assets (Chart.js) load when opened in a browser.
"""

from pathlib import Path

from django.contrib.auth.models import User
from django.test import Client

OUT = Path("/tmp/stockflow_pages")
OUT.mkdir(exist_ok=True)

PAGES = {
    "dashboard": "/",
    "parties": "/parties/?type=customer",
    "party_ledger": None,  # filled below
    "products": "/products/",
    "receipts": "/vouchers/receipt/",
    "voucher_form": "/vouchers/receipt/new/",
    "purchases": "/purchases/",
    "production": "/production/",
    "dispatch": "/dispatch/",
    "dispatch_form": "/dispatch/new/",
    "booking": "/booking/",
    "booking_form": "/booking/new/",
    "bills": "/bills/",
    "report_sales": "/reports/sales/",
    "report_stock": "/reports/stock/",
    "report_loss": "/reports/loss/",
    "report_gst": "/reports/gst/",
    "gate": "/gate/",
    "print_docs": None,
}

from core.models import Dispatch, Party

party = Party.objects.filter(party_type__in=["customer", "both"]).first()
if party:
    PAGES["party_ledger"] = f"/parties/{party.pk}/ledger/"
dispatch = Dispatch.objects.first()
if dispatch:
    PAGES["print_docs"] = f"/dispatch/{dispatch.pk}/print/"

client = Client(HTTP_HOST="127.0.0.1")
client.force_login(User.objects.get(username="admin"))

for name, url in PAGES.items():
    if not url:
        continue
    resp = client.get(url)
    if resp.status_code != 200:
        print(f"{name}: HTTP {resp.status_code} — skipped")
        continue
    html = resp.content.decode()
    # Inline Chart.js so the saved file works standalone (file:// pages cannot
    # load http:// scripts).
    chart_src = Path("core/static/core/chart.umd.js").read_text()
    for tag in (
        '<script src="/static/core/chart.umd.js"></script>',
    ):
        html = html.replace(tag, f"<script>{chart_src}</script>")
    (OUT / f"{name}.html").write_text(html)
    print(f"{name}: ok")
print("done")
