"""Tests for the GST / e-invoice foundation.

Run: ./.venv/bin/python manage.py test core
These use a throwaway test database — they never touch the working data.
"""
from datetime import timedelta
from decimal import Decimal

from django.test import TestCase
from django.utils import timezone

from .einvoice import SCHEMA_VERSION, build_payload, preflight
from .models import (
    Bill, BillChargeLine, BillLine, CompanyProfile, Party, Product,
    PurchaseChargeAccount, Unit,
)


class LineTaxReconciliationTests(TestCase):
    """The portal checks every line and reconciles them against the header, so
    the split written on the lines must always add back up."""

    def setUp(self):
        Unit.ensure_standards()
        self.nos = Unit.objects.get(code="NOS")
        self.company = CompanyProfile.objects.create(
            name="ORFLAX", gstin="27AAAAA0000A1Z5", state_code="27",
        )
        self.local = Party.objects.create(name="Local Buyer", state_code="27", gstin="27BBBBB1111B1Z5")
        self.other = Party.objects.create(name="Far Buyer", state_code="07", gstin="07CCCCC2222C1Z5")
        self.product = Product.objects.create(
            name="Sheet", unit=self.nos, hsn_code="391810", gst_percent=Decimal("18"),
        )

    def bill_with(self, party, rows, **kwargs):
        bill = Bill.objects.create(party=party, **kwargs)
        for units, rate, gst in rows:
            BillLine.objects.create(
                bill=bill, product=self.product, description="Sheet",
                units=Decimal(units), rate=Decimal(rate), gst_percent=Decimal(gst),
            )
        bill.recompute_totals()
        bill.refresh_from_db()
        return bill

    def assert_reconciles(self, bill):
        lines = list(bill.lines.all())
        self.assertEqual(sum(l.taxable_amount for l in lines), bill.sub_total)
        self.assertEqual(sum(l.cgst_amount for l in lines), bill.cgst)
        self.assertEqual(sum(l.sgst_amount for l in lines), bill.sgst)
        self.assertEqual(sum(l.igst_amount for l in lines), bill.igst)
        self.assertEqual(bill.cgst + bill.sgst + bill.igst, bill.tax_amount)

    def test_local_sale_splits_into_cgst_and_sgst(self):
        bill = self.bill_with(self.local, [("2", "1000", "18")])
        line = bill.lines.get()
        self.assertEqual(line.taxable_amount, Decimal("2000.00"))
        self.assertEqual(line.cgst_amount, Decimal("180.00"))
        self.assertEqual(line.sgst_amount, Decimal("180.00"))
        self.assertEqual(line.igst_amount, Decimal("0.00"))
        self.assert_reconciles(bill)

    def test_interstate_sale_is_igst_only(self):
        bill = self.bill_with(self.other, [("2", "1000", "18")])
        line = bill.lines.get()
        self.assertEqual(line.igst_amount, Decimal("360.00"))
        self.assertEqual(line.cgst_amount + line.sgst_amount, Decimal("0.00"))
        self.assert_reconciles(bill)

    def test_mixed_rates_keep_their_own_tax(self):
        bill = self.bill_with(self.other, [("1", "1000", "18"), ("1", "1000", "5")])
        first, second = bill.lines.all()
        self.assertEqual(first.igst_amount, Decimal("180.00"))
        self.assertEqual(second.igst_amount, Decimal("50.00"))
        self.assert_reconciles(bill)

    def test_typed_tax_override_is_spread_across_lines(self):
        bill = self.bill_with(self.other, [("1", "1000", "18"), ("1", "3000", "18")])
        bill.recompute_totals(tax_override=Decimal("500"))
        bill.refresh_from_db()
        self.assertEqual(bill.tax_amount, Decimal("500.00"))
        self.assert_reconciles(bill)

    def test_odd_paise_split_still_adds_up(self):
        bill = self.bill_with(self.local, [("3", "333.33", "18"), ("7", "77.77", "12")])
        self.assert_reconciles(bill)

    def test_discount_reduces_the_taxable_value(self):
        bill = Bill.objects.create(party=self.local)
        BillLine.objects.create(
            bill=bill, product=self.product, description="Sheet",
            units=Decimal("1"), rate=Decimal("1000"), discount_percent=Decimal("10"),
            gst_percent=Decimal("18"),
        )
        bill.recompute_totals()
        bill.refresh_from_db()
        line = bill.lines.get()
        self.assertEqual(line.taxable_amount, Decimal("900.00"))
        self.assertEqual(line.cgst_amount + line.sgst_amount, Decimal("162.00"))
        self.assert_reconciles(bill)

    def test_tax_charge_row_is_absorbed_into_the_lines(self):
        account = PurchaseChargeAccount.objects.create(
            name="IGST 18%", percent=Decimal("18"), before_after="before",
            add_less="add", is_tax=True,
        )
        bill = self.bill_with(self.other, [("1", "1000", "0")])
        BillChargeLine.objects.create(
            bill=bill, charge_account=account, percent=Decimal("18"),
            before_after="before", add_less="add", amount=Decimal("180"),
        )
        bill.recompute_totals()
        bill.refresh_from_db()
        self.assertEqual(bill.tax_amount, Decimal("180.00"))
        self.assert_reconciles(bill)


class UqcTests(TestCase):
    def test_seeded_units_carry_government_codes(self):
        Unit.ensure_standards()
        self.assertEqual(Unit.objects.get(code="KG").uqc, "KGS")
        self.assertEqual(Unit.objects.get(code="ROLL").uqc, "ROL")
        self.assertEqual(Unit.objects.get(code="PAIR").uqc, "PRS")


class EinvoicePayloadTests(TestCase):
    """The portal's own validation rules, asserted here so we never send junk."""

    def setUp(self):
        Unit.ensure_standards()
        self.nos = Unit.objects.get(code="NOS")
        self.company = CompanyProfile.objects.create(
            name="ORFLAX (INDIA) PVT. LTD.", legal_name="ORFLAX INDIA PRIVATE LIMITED",
            gstin="27AAAAA0000A1Z5", state_code="27", address_line1="Plot 12, MIDC",
            city="Pune", pin="411018", phone="9876543210",
        )
        self.party = Party.objects.create(
            name="Far Buyer", state_code="07", gstin="07CCCCC2222C1Z5",
            address_line1="12 Main Road", city="Delhi", pin="110001",
        )
        self.product = Product.objects.create(
            name="Sheet", unit=self.nos, hsn_code="391810", gst_percent=Decimal("18"),
        )
        self.bill = Bill.objects.create(party=self.party)
        BillLine.objects.create(
            bill=self.bill, product=self.product, description="Sheet 4x8",
            units=Decimal("2"), rate=Decimal("1000"), gst_percent=Decimal("18"),
        )
        self.bill.recompute_totals()
        self.bill.refresh_from_db()

    def test_ready_bill_has_no_preflight_problems(self):
        self.assertEqual(preflight(self.bill), [])

    def test_payload_reconciles_with_the_items(self):
        data = build_payload(self.bill)
        items = data["ItemList"]
        vals = data["ValDtls"]
        self.assertAlmostEqual(vals["AssVal"], sum(i["AssAmt"] for i in items), places=2)
        self.assertAlmostEqual(vals["IgstVal"], sum(i["IgstAmt"] for i in items), places=2)
        total = vals["AssVal"] + vals["IgstVal"] + vals["CgstVal"] + vals["SgstVal"] \
            + vals["OthChrg"] + vals["RndOffAmt"]
        self.assertLess(abs(vals["TotInvVal"] - total), 1)

    def test_payload_shape(self):
        data = build_payload(self.bill)
        self.assertEqual(data["Version"], SCHEMA_VERSION)
        self.assertEqual(data["TranDtls"]["SupTyp"], "B2B")
        self.assertEqual(data["DocDtls"]["Typ"], "INV")
        self.assertRegex(data["DocDtls"]["Dt"], r"^\d{2}/\d{2}/\d{4}$")
        self.assertEqual(data["SellerDtls"]["LglNm"], "ORFLAX INDIA PRIVATE LIMITED")
        self.assertEqual(data["BuyerDtls"]["Pos"], "07")
        self.assertEqual(data["ItemList"][0]["Unit"], "NOS")
        self.assertEqual(data["ItemList"][0]["IgstAmt"], 360.0)

    def test_missing_hsn_and_pin_are_reported_in_plain_words(self):
        self.party.pin = ""
        self.party.save()
        self.product.hsn_code = ""  # the line refills its HSN from the product
        self.product.save()
        line = self.bill.lines.get()
        line.hsn_code = ""
        line.save()
        problems = preflight(self.bill)
        self.assertTrue(any("PIN" in p for p in problems), problems)
        self.assertTrue(any("HSN" in p for p in problems), problems)

    def test_unit_without_uqc_is_reported(self):
        coil = Unit.objects.create(code="COIL", name="Coil")
        self.product.unit = coil
        self.product.save()
        self.assertTrue(any("UQC" in p for p in preflight(self.bill)), preflight(self.bill))

    def test_bad_invoice_number_is_rejected_before_sending(self):
        self.bill.bill_no = "0INV#2026/0001-LONG"
        self.bill.save()
        problems = preflight(self.bill)
        self.assertTrue(any("portal-safe" in p for p in problems), problems)

    def test_credit_note_needs_the_original_invoice(self):
        self.bill.doc_type = Bill.DocType.CREDIT_NOTE
        self.bill.save()
        self.assertTrue(any("credit / debit note" in p for p in preflight(self.bill)))

        original = Bill.objects.create(party=self.party)
        self.bill.against_bill = original
        self.bill.save()
        data = build_payload(self.bill)
        self.assertEqual(data["DocDtls"]["Typ"], "CRN")
        self.assertEqual(data["RefDtls"]["PrecDocDtls"][0]["InvNo"], original.bill_no)

    def test_taxable_charge_becomes_its_own_line(self):
        freight = PurchaseChargeAccount.objects.create(
            name="Freight", before_after="after", add_less="add",
            einv_treatment=PurchaseChargeAccount.EinvTreatment.SERVICE_ITEM,
            einv_hsn="996511", einv_gst_percent=Decimal("18"),
        )
        BillChargeLine.objects.create(
            bill=self.bill, charge_account=freight, amount=Decimal("1000"),
            before_after="after", add_less="add",
        )
        self.bill.recompute_totals()
        self.bill.refresh_from_db()
        data = build_payload(self.bill)
        self.assertEqual(len(data["ItemList"]), 2)
        charge_item = data["ItemList"][1]
        self.assertEqual(charge_item["IsServc"], "Y")
        self.assertEqual(charge_item["HsnCd"], "996511")
        self.assertEqual(charge_item["IgstAmt"], 180.0)

    def test_plain_charge_stays_in_other_charges(self):
        packing = PurchaseChargeAccount.objects.create(
            name="Packing", before_after="after", add_less="add",
        )
        BillChargeLine.objects.create(
            bill=self.bill, charge_account=packing, amount=Decimal("250"),
            before_after="after", add_less="add",
        )
        self.bill.recompute_totals()
        self.bill.refresh_from_db()
        data = build_payload(self.bill)
        self.assertEqual(len(data["ItemList"]), 1)
        self.assertEqual(data["ValDtls"]["OthChrg"], 250.0)

    def test_export_invoice_uses_urp_and_carries_export_details(self):
        self.bill.supply_type = Bill.SupplyType.EXPWP
        self.bill.country_code = "AE"
        self.bill.foreign_currency = "USD"
        self.bill.port_code = "INNSA1"
        self.bill.save()
        data = build_payload(self.bill)
        self.assertEqual(data["BuyerDtls"]["Gstin"], "URP")
        self.assertEqual(data["BuyerDtls"]["Pos"], "96")
        self.assertEqual(data["ExpDtls"]["CntCode"], "AE")
        self.assertEqual(data["ExpDtls"]["RefClm"], "Y")

    def test_eway_details_ride_along_when_a_vehicle_is_known(self):
        self.bill.vehicle_number = "MH12AB1234"
        self.bill.transport_mode = "1"
        self.bill.distance_km = 120
        self.bill.save()
        data = build_payload(self.bill)
        self.assertEqual(data["EwbDtls"]["VehNo"], "MH12AB1234")
        self.assertEqual(data["EwbDtls"]["Distance"], 120)

    def test_cancel_window_closes_after_24_hours(self):
        self.assertFalse(self.bill.can_cancel_at_portal)
        self.bill.irn = "x" * 64
        self.bill.einv_status = Bill.EinvStatus.GENERATED
        self.bill.einv_reported_at = timezone.now()
        self.bill.save()
        self.assertTrue(self.bill.can_cancel_at_portal)
        self.bill.einv_reported_at = timezone.now() - timedelta(hours=25)
        self.bill.save()
        self.assertFalse(self.bill.can_cancel_at_portal)
