"""End-to-end smoke test. Run: ./.venv/bin/python manage.py shell < scripts/smoke_test.py"""

from decimal import Decimal

from core.models import (
    AppNotification, Bill, Booking, BookingLine, BomLine, CompanyProfile, Dispatch, DispatchLine,
    EntryBatch, Party, PartyVoucher, Product, Purchase, PurchaseChargeLine,
    PurchaseLine, StockLedger, Unit, WeighLine,
)

# Clean slate for repeat runs
for m in (BookingLine, Booking, StockLedger, WeighLine, EntryBatch, Bill,
          DispatchLine, Dispatch, PartyVoucher, PurchaseChargeLine, PurchaseLine,
          Purchase, BomLine, Product, Party, AppNotification):
    m.objects.all().delete()
CompanyProfile.objects.all().delete()
Unit.ensure_standards()
kg = Unit.objects.get(code="KG")
nos = Unit.objects.get(code="NOS")
company = CompanyProfile.objects.create(
    name="ORFLAX (INDIA) PVT. LTD.", gstin="27AAAAA0000A1Z5", state_code="27",
    address="Plot 12, MIDC, Pune", bank_details="HDFC Bank A/c 12345 IFSC HDFC0000123",
)

# Masters — stage-prefixed codes (RM-0001 …); customised products link to a party
resin = Product.objects.create(name="Resin", product_type="standard", stage="raw", unit=kg)
fiber = Product.objects.create(name="Fiber", product_type="standard", stage="raw", unit=kg)
sheet = Product.objects.create(
    name="Sheet 4x8", product_type="standard", stage="finished", unit=nos,
    unit_weight_kg=Decimal("4.0"), gst_percent=Decimal("18"),
)
assert resin.code == "RM-0001", resin.code
assert fiber.code == "RM-0002", fiber.code
assert sheet.code == "FW-0001", sheet.code
BomLine.objects.create(finished_product=sheet, raw_material=resin, qty_per_unit=Decimal("2.5"))
BomLine.objects.create(finished_product=sheet, raw_material=fiber, qty_per_unit=Decimal("1.2"))
# Delete blocked while used as raw material
assert any("raw material" in b.lower() for b in resin.delete_blockers()), resin.delete_blockers()
assert sheet.can_delete()  # no stock yet, not used as raw elsewhere
party = Party.objects.create(
    name="Sharma Traders", gstin="27ABCDE1234F1Z5", party_type="customer",
    opening_amount=Decimal("5000"), opening_side="Dr", city="Pune",
)
assert party.state_code == "27"  # auto-filled from GSTIN
supplier = Party.objects.create(
    name="Resin Suppliers Co", party_type="supplier", gstin="24XYZDE1234F1Z5", city="Surat",
)
interstate_party = Party.objects.create(
    name="Delhi Distributors", party_type="customer", gstin="07DLDLD1234F1Z5", city="Delhi",
)
# Customised product linked to customer
custom_sheet = Product.objects.create(
    name="Sheet 4x8 Special", product_type="customised", stage="finished", party=party,
    unit_weight_kg=Decimal("4.2"), gst_percent=Decimal("18"),
)
assert custom_sheet.code == "FW-0002", custom_sheet.code
# Customised product linked to supplier
custom_resin = Product.objects.create(
    name="Resin Grade-X", product_type="customised", stage="raw", party=supplier,
)
assert custom_resin.code == "RM-0003", custom_resin.code
print("PRODUCT TYPES OK:", resin.code, custom_sheet.code, "→", party.name, ";", custom_resin.code, "→", supplier.name)

# Purchase entry: stock in + supplier ledger credit (INTAC-style lines + discount)
from core.models import PurchaseAccount
PurchaseAccount.ensure_defaults()
pur_ac = PurchaseAccount.objects.get(name="GST PURCHASE LOCAL 18%")
pur = Purchase.objects.create(
    party=supplier, supplier_bill_no="RS/1041",
    purchase_account=pur_ac, gst_percent=Decimal("18"),
)
PurchaseLine.objects.create(purchase=pur, product=resin, qty=Decimal("500"),
                            rate=Decimal("80"), discount_percent=Decimal("0"))
PurchaseLine.objects.create(purchase=pur, product=fiber, qty=Decimal("300"),
                            rate=Decimal("60"), discount_percent=Decimal("0"))
pur.recompute_totals()
assert resin.stock_kg == Decimal("500"), resin.stock_kg
assert pur.sub_total == Decimal("58000.00"), pur.sub_total  # 40000 + 18000
assert pur.taxable == Decimal("58000.00"), pur.taxable
assert pur.tax_amount == Decimal("10440.00"), pur.tax_amount  # 18% of taxable
assert pur.grand_total == Decimal("68440.00"), pur.grand_total
print("PURCHASE OK:", pur.purchase_no, "PUR A/c", pur_ac.name, "tax", pur.tax_amount, "bill", pur.grand_total)

# Discount math: qty 199 × rate 12 × (1 - 10%) = 2149.20 (INTAC video demo)
demo = Purchase.objects.create(party=supplier, supplier_bill_no="DEMO/1", gst_percent=Decimal("0"))
demo_line = PurchaseLine.objects.create(
    purchase=demo, product=resin, qty=Decimal("199"), rate=Decimal("12"),
    discount_percent=Decimal("10"),
)
assert demo_line.amount == Decimal("2149.20"), demo_line.amount
demo.delete()  # reverse stock
print("PURCHASE DISCOUNT OK: 199×12×0.9 =", demo_line.amount)

# Entry: batch + two PRINTs of 10 units + remainder of 3
batch = EntryBatch.objects.create(product=sheet, station="weigh1")
WeighLine(batch=batch, units=10, weight_kg=Decimal("40.2")).save()
WeighLine(batch=batch, units=10, weight_kg=Decimal("39.8")).save()
WeighLine(batch=batch, units=3, weight_kg=Decimal("12.1"), is_remainder=True).save()
batch.close()

assert batch.total_units == 23, batch.total_units
assert sheet.stock_units == Decimal("23"), sheet.stock_units
assert resin.stock_kg == Decimal("500") - Decimal("57.5"), resin.stock_kg
assert fiber.stock_kg == Decimal("300") - Decimal("27.6"), fiber.stock_kg
print("ENTRY + BOM DEDUCTION OK:", sheet.stock_units, "units;", resin.stock_kg, "kg resin left")

# Booking reserve is overlay — ledger stays put until gate. Over-commit is allowed.
bk = Booking.create_reserved(
    party=party,
    lines=[{"product_id": sheet.pk, "qty": "5", "rate": "35"}],
)
assert bk.status == Booking.Status.CONFIRMED, bk.status
assert bk.booking_no.startswith("BK"), bk.booking_no
assert sheet.on_hand == Decimal("23"), sheet.on_hand
assert sheet.available_qty() == Decimal("18"), sheet.available_qty()
over = Booking.create_reserved(
    party=party,
    lines=[{"product_id": sheet.pk, "qty": "20", "rate": "35"}],
)
assert over.status == Booking.Status.CONFIRMED, over.status
assert sheet.available_qty() == Decimal("0"), sheet.available_qty()
over.cancel_booking()
bk.cancel_booking()
assert sheet.available_qty() == Decimal("23"), sheet.available_qty()
po = Booking.create_reserved(
    party=supplier, kind=Booking.Kind.PURCHASE,
    lines=[{"product_id": sheet.pk, "qty": "4", "rate": "12"}],
)
assert po.booking_no.startswith("PO"), po.booking_no
assert po.document_title == "Purchase Order"
po.cancel_booking()
print("BOOKING CONFIRM/OVERCOMMIT/CANCEL OK:", bk.booking_no, po.booking_no)

# Machine limit: >100 kg machine PRINT must be rejected
b2 = EntryBatch.objects.create(product=sheet, station="weigh2")
try:
    WeighLine(batch=b2, units=30, weight_kg=Decimal("120.5")).save()
    raise SystemExit("FAIL: >100 kg machine entry was accepted")
except Exception as e:
    print("MACHINE >100 KG BLOCKED OK:", type(e).__name__)
WeighLine(batch=b2, units=30, weight_kg=Decimal("120.5"), entry_mode="manual", manual_reason="over_100kg").save()
print("MANUAL >100 KG OK, tagged manual")
b2.close()

# Vehicle number validation
bad = Dispatch(party=party, transport_name="Om Logistics", vehicle_number="BADNUM")
try:
    bad.save()
    raise SystemExit("FAIL: bad vehicle number accepted")
except Exception as e:
    print("BAD VEHICLE BLOCKED OK:", type(e).__name__)

# Dispatch → gate scan → stock down
d = Dispatch(party=party, transport_name="Om Logistics", vehicle_number="mh 12 ab 1234")
d.save()
DispatchLine.objects.create(dispatch=d, product=sheet, units=Decimal("20"), weight_kg=Decimal("80"), rate=Decimal("500"))
assert d.status == "published", d.status
assert d.gated_at is None
gate_note = AppNotification.objects.get(kind="dispatch", entity_id=str(d.pk), action="CONFIRM_GATE")
bill_note = AppNotification.objects.get(kind="dispatch", entity_id=str(d.pk), action="CREATE_BILL")
assert d.slip_no in gate_note.title and not gate_note.is_read
assert d.slip_no in bill_note.title and not bill_note.is_read
before = sheet.stock_units
assert before == Decimal("53")  # 23 + 30 manual
d.gate_scan(confirm_method="qr")
gate_note.refresh_from_db()
bill_note.refresh_from_db()
assert gate_note.is_read
assert not bill_note.is_read
assert AppNotification.objects.filter(
    kind="dispatch", entity_id=str(d.pk), title__startswith="Gate confirmed",
).exists()
assert sheet.stock_units == before - Decimal("20"), sheet.stock_units
assert d.gate_scan() is False  # idempotent
d.refresh_from_db()
assert d.gate_confirm_method == "qr", d.gate_confirm_method
print("DISPATCH GATE SCAN OK: slip", d.slip_no, "vehicle", d.vehicle_number, "stock now", sheet.stock_units)

# Slip → bill: same-state party ⇒ CGST + SGST
bill = Bill.from_dispatch(d)
assert bill.sub_total == Decimal("10000.00"), bill.sub_total          # 20 * 500
assert bill.cgst == Decimal("900.00") and bill.sgst == Decimal("900.00") and bill.igst == 0
assert bill.grand_total == Decimal("11800.00"), bill.grand_total     # +18% GST
assert "Eleven Thousand Eight Hundred" in bill.amount_in_words, bill.amount_in_words
d.refresh_from_db()
assert d.status == "published" and d.is_billed, (d.status, d.is_billed)
bill_note.refresh_from_db()
assert bill_note.is_read
print("BILL OK:", bill.bill_no, bill.grand_total, "| CGST", bill.cgst, "SGST", bill.sgst)
print("IN WORDS:", bill.amount_in_words)

# Bill FIRST, gate LATER (print 'bill + slip together' before the truck leaves)
d2 = Dispatch(party=interstate_party, transport_name="Blue Dart", vehicle_number="DL1CAA1111")
d2.save()
DispatchLine.objects.create(dispatch=d2, product=sheet, units=Decimal("5"), rate=Decimal("500"))
bill2 = Bill.from_dispatch(d2)
assert d2.status == "published" and d2.is_billed
before2 = sheet.stock_units
assert d2.gate_scan() is True, "billed slip must still gate"
assert sheet.stock_units == before2 - Decimal("5"), sheet.stock_units
print("BILL-FIRST-THEN-GATE OK: slip", d2.slip_no)
# Interstate party (Delhi 07 vs company 27) ⇒ IGST
assert bill2.igst == Decimal("450.00") and bill2.cgst == 0, (bill2.igst, bill2.cgst)
print("INTERSTATE IGST OK:", bill2.igst)

# Receipt voucher + customer ledger with opening balance
rct = PartyVoucher.objects.create(
    voucher_type="receipt", party=party, amount=Decimal("6000"),
    mode="cheque", reference="123456", against=bill.bill_no,
)
rows = party.ledger_rows()
closing = rows[-1]["balance"]
# opening 5000 + bill 11800 - receipt 6000 = 10800
assert closing == Decimal("10800.00"), closing
print("CUSTOMER LEDGER OK:", rct.voucher_no, "closing balance", closing, "Dr")

# Payment voucher + supplier ledger
pmt = PartyVoucher.objects.create(
    voucher_type="payment", party=supplier, amount=Decimal("40000"), mode="neft", reference="UTR991",
)
srows = supplier.ledger_rows()
sclosing = srows[-1]["balance"]
# opening 0 - purchase 68440 + payment 40000 = -28440 (we owe them / Cr)
assert sclosing == Decimal("-28440.00"), sclosing
print("SUPPLIER LEDGER OK:", pmt.voucher_no, "closing balance", sclosing, "(Cr = we owe)")

print("\nALL SMOKE TESTS PASSED")
