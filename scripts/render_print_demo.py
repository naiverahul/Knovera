"""Write sample PDFs from the live print pipeline for layout review.

Run: ./.venv/bin/python manage.py shell < scripts/render_print_demo.py
Output: .print-demo/*.pdf (git-ignored)
"""

from pathlib import Path

from django.contrib.auth.models import User
from django.test import Client, override_settings

from core.models import (
    Bill, Dispatch, EmptyReturn, Party, PartyVoucher, ProductionEntry, Purchase,
)

OUT = Path(".print-demo").resolve()
OUT.mkdir(exist_ok=True)


def first(model):
    return model.objects.order_by("-pk").first()


pages = {
    "product_list": "/products/print/",
    "report_sales_book": "/reports/sales/",
    "report_gst": "/reports/gst/",
    "report_stock_landscape": "/reports/stock/?landscape=1",
}
if (obj := first(Dispatch)):
    pages["dispatch_slip"] = f"/dispatch/{obj.pk}/print/"
if (obj := first(Bill)):
    pages["bill"] = f"/bills/{obj.pk}/print/"
if (obj := first(Purchase)):
    pages["purchase"] = f"/purchases/{obj.pk}/print/"
if (obj := first(PartyVoucher)):
    pages["voucher"] = f"/vouchers/{obj.voucher_type}/{obj.pk}/print/"
if (obj := first(ProductionEntry)):
    pages["production"] = f"/production/{obj.pk}/print/"
if (obj := first(EmptyReturn)):
    pages["empty_return"] = f"/reels/returns/{obj.pk}/print/"
if (obj := Party.objects.filter(party_type__in=["customer", "both"]).first()):
    pages["customer_ledger"] = f"/parties/{obj.pk}/ledger/"

client = Client(HTTP_HOST="127.0.0.1")
client.force_login(User.objects.filter(is_superuser=True).first())

with override_settings(TWO_FACTOR_ENABLED=False):
    for name, url in pages.items():
        joiner = "&" if "?" in url else "?"
        resp = client.get(f"{url}{joiner}format=pdf")
        kind = resp.headers.get("Content-Type", "")
        if resp.status_code != 200 or kind != "application/pdf":
            print(f"{name}: HTTP {resp.status_code} {kind} ({url}) — skipped")
            continue
        (OUT / f"{name}.pdf").write_bytes(resp.content)
        print(f"{name}: {len(resp.content) // 1024} KB ({url})")
print(f"done → {OUT}")
