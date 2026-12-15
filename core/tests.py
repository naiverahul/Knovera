"""Tests for the GST / e-invoice foundation.

Run: ./.venv/bin/python manage.py test core
These use a throwaway test database — they never touch the working data.
"""
from datetime import timedelta
from decimal import Decimal
import json
from pathlib import Path

from django.template.loader import render_to_string
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from .einvoice import SCHEMA_VERSION, build_payload, preflight
from . import rate_engine
from .models import (
    AppNotification, BankAccount, Bill, BillChargeLine, BillFormat, BillLine, BomLine, CompanyProfile, Dispatch,
    DispatchLine, EntryMode, Party, PartyVoucher,
    PartyVoucherBillAdjust, Product,
    ProductCategory, ProductRateValue, Purchase, PurchaseChargeAccount, PurchaseLine,
    RateCardEntry,
    RateFormula, RateVariable, StockLedger, Unit,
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


@override_settings(REQUIRE_OWNER_2FA=False)
class BulkEinvoiceJsonTests(TestCase):
    """Utility screen: ZIP of NIC INV-01 files for portal bulk upload."""

    def setUp(self):
        from django.contrib.auth.models import Group, User

        Unit.ensure_standards()
        self.nos = Unit.objects.get(code="NOS")
        CompanyProfile.objects.create(
            name="ORFLAX", legal_name="ORFLAX INDIA PRIVATE LIMITED",
            gstin="27AAAAA0000A1Z5", state_code="27", address_line1="Plot 12",
            city="Pune", pin="411018",
        )
        self.party = Party.objects.create(
            name="Far Buyer", state_code="07", gstin="07CCCCC2222C1Z5",
            address_line1="12 Main Road", city="Delhi", pin="110001",
        )
        product = Product.objects.create(
            name="Sheet", unit=self.nos, hsn_code="391810", gst_percent=Decimal("18"),
        )
        self.bill = Bill.objects.create(party=self.party)
        BillLine.objects.create(
            bill=self.bill, product=product, description="Sheet",
            units=Decimal("1"), rate=Decimal("1000"), gst_percent=Decimal("18"),
        )
        self.bill.recompute_totals()
        Group.objects.get_or_create(name="Owner")
        self.user = User.objects.create_user("owner", password="x")
        self.user.is_superuser = True
        self.user.save()
        self.client.force_login(self.user)

    def test_page_lists_ready_bill(self):
        r = self.client.get("/utility/einvoice-json/")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, self.bill.bill_no)
        self.assertContains(r, "Ready")

    def test_download_zip_contains_inv01(self):
        import io
        import zipfile

        r = self.client.post("/utility/einvoice-json/", {
            "action": "download",
            "from": "2020-01-01",
            "to": "2030-01-01",
            "bill_id": [str(self.bill.pk)],
        })
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r["Content-Type"], "application/zip")
        zf = zipfile.ZipFile(io.BytesIO(r.content))
        names = zf.namelist()
        self.assertEqual(len(names), 1)
        data = json.loads(zf.read(names[0]))
        self.assertEqual(data["Version"], "1.1")
        self.assertEqual(data["DocDtls"]["No"], self.bill.bill_no)


def _charak_category():
    """Category matching the charak ledger sheet: net weight + rod+drawing rate."""
    cat = ProductCategory.objects.create(name="Copper Charak", code="copper-charak")
    vs = [
        ("gross_weight", "Gross Weight", "line", "kg", "0", False),
        ("reels_sr", "Reels SR", "line", "nos", "0", False),
        ("reel_sr_wt", "SR Reel Wt", "constant", "kg", "0.150", False),
        ("rod_rate", "Rod Rate", "global", "₹/kg", "1382", True),
        ("drawing", "Drawing", "product", "₹/kg", "28", True),
    ]
    for i, (code, name, scope, unit, dv, show) in enumerate(vs):
        RateVariable.objects.create(
            category=cat, code=code, name=name, scope=scope, unit=unit,
            default_value=Decimal(dv), show_on_bill=show, sort_order=i,
        )
    RateCardEntry.objects.create(code="rod_rate", name="Rod Rate", value=Decimal("1382"))
    fs = [
        ("reels_weight", "Reels Weight", "reels_sr * reel_sr_wt", "kg", False, False),
        ("net_weight", "Net Weight", "gross_weight - reels_weight", "kg", False, True),
        ("rate", "Rate / kg", "rod_rate + drawing", "₹/kg", True, False),
    ]
    for i, (code, name, expr, unit, is_rate, is_qty) in enumerate(fs):
        RateFormula.objects.create(
            category=cat, code=code, name=name, expression=expr, unit=unit,
            is_rate=is_rate, is_qty=is_qty, sort_order=i,
        )
    return cat


class RateEngineTests(TestCase):
    """The named formula engine that replaces the Excel price sheets."""

    def setUp(self):
        Unit.ensure_standards()
        self.cat = _charak_category()

    def test_charak_sheet_numbers_reproduce(self):
        # From the ledger screenshot: 75.100 gross, 17 SR reels →
        # net 72.550, rate 1382+28 = 1410, amount 102295.50.
        values, _meta = rate_engine.resolve_inputs(
            self.cat, overrides={"gross_weight": "75.100", "reels_sr": "17"},
        )
        results, errors = rate_engine.evaluate(self.cat, values)
        self.assertEqual(errors, {})
        by_code = {r["code"]: r["value"] for r in results}
        self.assertAlmostEqual(by_code["net_weight"], 72.550, places=3)
        self.assertEqual(by_code["rate"], 1410.0)
        self.assertAlmostEqual(by_code["net_weight"] * by_code["rate"], 102295.5, places=2)
        self.assertEqual(
            {r["code"]: r["expression"] for r in results}["rate"],
            "rod_rate + drawing",
        )

    def test_global_scope_reads_rate_card(self):
        RateCardEntry.objects.filter(code="rod_rate").update(value=Decimal("1500"))
        payload = rate_engine.full_eval(self.cat)
        self.assertEqual(payload["rate"], 1528.0)  # 1500 + 28

    def test_product_scope_reads_product_value(self):
        product = Product.objects.create(name="8.3 Wire", category=self.cat)
        var = self.cat.variables.get(code="drawing")
        ProductRateValue.objects.create(product=product, variable=var, value=Decimal("26"))
        payload = rate_engine.full_eval(self.cat, product=product)
        self.assertEqual(payload["rate"], 1408.0)  # 1382 + 26

    def test_power_operator_and_functions(self):
        cat = ProductCategory.objects.create(name="P", code="p")
        RateVariable.objects.create(category=cat, code="gauge", name="G", scope="product",
                                    default_value=Decimal("0.5"))
        RateFormula.objects.create(category=cat, code="w", name="W",
                                   expression="ROUND(gauge^2 * 1.25, 4)", sort_order=0)
        results, errors = rate_engine.evaluate(cat, {"gauge": 0.5})
        self.assertEqual(errors, {})
        self.assertEqual(results[0]["value"], 0.3125)

    def test_percent_postfix_operator(self):
        cat = ProductCategory.objects.create(name="Pct", code="pct")
        RateVariable.objects.create(category=cat, code="cost", name="Cost", scope="product",
                                    default_value=Decimal("200"))
        RateVariable.objects.create(category=cat, code="margin_pct", name="Margin %", scope="product",
                                    unit="%", default_value=Decimal("6"))
        # cost * margin_pct% -> 200 * 0.06; literal 25% -> 0.25; a / b% -> a / (b/100).
        RateFormula.objects.create(category=cat, code="margin", name="Margin",
                                   expression="cost * margin_pct%", sort_order=0)
        RateFormula.objects.create(category=cat, code="lit", name="Lit",
                                   expression="cost * 25%", sort_order=1)
        RateFormula.objects.create(category=cat, code="div", name="Div",
                                   expression="cost / 50%", sort_order=2)
        results, errors = rate_engine.evaluate(
            cat, {"cost": 200.0, "margin_pct": 6.0})
        self.assertEqual(errors, {})
        by_code = {r["code"]: r["value"] for r in results}
        self.assertEqual(by_code["margin"], 12.0)
        self.assertEqual(by_code["lit"], 50.0)
        self.assertEqual(by_code["div"], 400.0)

    def test_validate_catches_cycles_and_unknowns(self):
        errors = rate_engine.validate_definition(
            [{"code": "a", "default_value": 1}],
            [
                {"code": "b", "expression": "c + 1"},
                {"code": "c", "expression": "b + missing"},
            ],
        )
        text = " ".join(errors)
        self.assertIn("missing", text)
        self.assertIn("loop", text)

    def test_formula_display_order_follows_sort_order_not_dependency(self):
        # net_weight depends on reels_weight; show net_weight first anyway.
        self.cat.formulas.filter(code="net_weight").update(sort_order=0)
        self.cat.formulas.filter(code="reels_weight").update(sort_order=1)
        self.cat.formulas.filter(code="rate").update(sort_order=2)
        values, _meta = rate_engine.resolve_inputs(
            self.cat, overrides={"gross_weight": "75.100", "reels_sr": "17"},
        )
        results, errors = rate_engine.evaluate(self.cat, values)
        self.assertEqual(errors, {})
        self.assertEqual([r["code"] for r in results], ["net_weight", "reels_weight", "rate"])
        by_code = {r["code"]: r["value"] for r in results}
        self.assertAlmostEqual(by_code["net_weight"], 72.550, places=3)

    def test_input_order_follows_sort_order(self):
        reversed_codes = list(reversed(
            list(self.cat.variables.order_by("sort_order", "id").values_list("code", flat=True))
        ))
        for i, code in enumerate(reversed_codes):
            self.cat.variables.filter(code=code).update(sort_order=i)
        _values, meta = rate_engine.resolve_inputs(self.cat)
        self.assertEqual([m["code"] for m in meta], reversed_codes)

    def test_bill_breakdown_follows_sheet_row_order(self):
        self.cat.variables.filter(code="drawing").update(sort_order=0)
        self.cat.variables.filter(code="rod_rate").update(sort_order=1)
        self.cat.formulas.filter(code="net_weight").update(sort_order=0)
        self.cat.formulas.filter(code="reels_weight").update(sort_order=1)
        self.cat.formulas.filter(code="rate").update(sort_order=2)
        party = Party.objects.create(name="Buyer order", state_code="27")
        product = Product.objects.create(name="8.3 Wire O", category=self.cat)
        bill = Bill.objects.create(party=party)
        line = BillLine.objects.create(
            bill=bill, product=product, description="8.3 Wire O",
            units=Decimal("72.550"), rate=Decimal("0"),
            rate_calc={
                "category": self.cat.pk,
                "inputs": {"gross_weight": 75.1, "reels_sr": 17},
                "show": {"drawing": True, "rod_rate": True, "net_weight": True},
            },
        )
        line.refresh_from_db()
        printed = [r["code"] for r in line.rate_calc_rows]
        self.assertEqual(set(printed), {"drawing", "rod_rate", "net_weight"})
        sheet = [r["code"] for r in line.rate_calc["results"]]
        self.assertEqual(printed, [c for c in sheet if c in {"drawing", "rod_rate", "net_weight"}])

    def test_validate_rejects_bad_codes_and_double_rate(self):
        errors = rate_engine.validate_definition(
            [{"code": "Bad Code", "default_value": 0}],
            [
                {"code": "r1", "expression": "1", "is_rate": True},
                {"code": "r2", "expression": "2", "is_rate": True},
            ],
        )
        text = " ".join(errors)
        self.assertIn("invalid", text)
        self.assertIn("Only one formula", text)
        qty_errors = rate_engine.validate_definition(
            [{"code": "x", "default_value": 0}],
            [
                {"code": "q1", "expression": "1", "is_qty": True},
                {"code": "q2", "expression": "2", "is_qty": True},
            ],
        )
        self.assertIn("quantity", " ".join(qty_errors).lower())

    def test_bill_line_snapshot_sets_rate_and_survives_rate_card_change(self):
        party = Party.objects.create(name="Buyer", state_code="27")
        product = Product.objects.create(name="8.3 Wire", category=self.cat)
        bill = Bill.objects.create(party=party)
        line = BillLine.objects.create(
            bill=bill, product=product, description="8.3 Wire",
            units=Decimal("72.550"), rate=Decimal("0"),
            rate_calc={
                "category": self.cat.pk,
                "inputs": {"gross_weight": 75.1, "reels_sr": 17},
                "show": {"rod_rate": True, "net_weight": True},
            },
        )
        line.refresh_from_db()
        self.assertEqual(line.rate, Decimal("1410.00"))
        codes = {r["code"] for r in line.rate_calc["results"]}
        self.assertIn("net_weight", codes)
        labels = [r["code"] for r in line.rate_calc_rows]
        self.assertEqual(set(labels), {"rod_rate", "net_weight"})
        self.assertNotIn("reels_weight", labels)
        # Rate card moves later — saved bill keeps its numbers on re-read.
        RateCardEntry.objects.filter(code="rod_rate").update(value=Decimal("9999"))
        line.refresh_from_db()
        self.assertEqual(line.rate, Decimal("1410.00"))

    def test_snapshot_keeps_print_map(self):
        party = Party.objects.create(name="Buyer keep ticks", state_code="27")
        product = Product.objects.create(name="8.3 Wire K", category=self.cat)
        bill = Bill.objects.create(party=party)
        line = BillLine.objects.create(
            bill=bill, product=product, description="8.3 Wire K",
            units=Decimal("72.550"), rate=Decimal("0"),
            rate_calc={
                "category": self.cat.pk,
                "inputs": {"gross_weight": 75.1, "reels_sr": 17},
                "show": {"rod_rate": True, "drawing": False, "net_weight": True},
            },
        )
        line.refresh_from_db()
        self.assertEqual(
            line.rate_calc["show"],
            {"rod_rate": True, "drawing": False, "net_weight": True},
        )
        self.assertEqual(set(r["code"] for r in line.rate_calc_rows), {"rod_rate", "net_weight"})

    def test_snapshot_omits_print_map_and_prints_formula_rows(self):
        party = Party.objects.create(name="Buyer ticks", state_code="27")
        product = Product.objects.create(name="8.3 Wire T", category=self.cat)
        bill = Bill.objects.create(party=party)
        line = BillLine.objects.create(
            bill=bill, product=product, description="8.3 Wire T",
            units=Decimal("72.550"), rate=Decimal("0"),
            rate_calc={
                "category": self.cat.pk,
                "inputs": {"gross_weight": 75.1, "reels_sr": 17},
            },
        )
        line.refresh_from_db()
        self.assertNotIn("show", line.rate_calc)
        labels = [r["code"] for r in line.rate_calc_rows]
        self.assertEqual(set(labels), {"reels_weight", "net_weight", "rate"})
        self.assertNotIn("rod_rate", labels)

    def test_qty_flag_fills_blank_units_keeps_posted(self):
        party = Party.objects.create(name="Buyer qty", state_code="27")
        product = Product.objects.create(name="8.3 Wire Q", category=self.cat)
        bill = Bill.objects.create(party=party)
        filled = BillLine.objects.create(
            bill=bill, product=product, description="blank qty",
            units=Decimal("0"), rate=Decimal("0"),
            rate_calc={
                "category": self.cat.pk,
                "inputs": {"gross_weight": 75.1, "reels_sr": 17},
            },
        )
        filled.refresh_from_db()
        self.assertEqual(filled.units, Decimal("72.550"))
        self.assertEqual(filled.rate, Decimal("1410.00"))
        kept = BillLine.objects.create(
            bill=bill, product=product, description="posted qty",
            units=Decimal("10"), rate=Decimal("0"),
            rate_calc={
                "category": self.cat.pk,
                "inputs": {"gross_weight": 75.1, "reels_sr": 17},
            },
        )
        kept.refresh_from_db()
        self.assertEqual(kept.units, Decimal("10.000"))

    def test_full_eval_returns_qty(self):
        payload = rate_engine.full_eval(
            self.cat, overrides={"gross_weight": "75.100", "reels_sr": "17"},
        )
        self.assertAlmostEqual(payload["qty"], 72.550, places=3)
        self.assertEqual(payload["rate"], 1410.0)

    def test_bill_body_prints_selected_breakdown_as_table(self):
        party = Party.objects.create(name="Buyer print", state_code="27")
        product = Product.objects.create(name="8.3 Wire", category=self.cat)
        bill = Bill.objects.create(party=party)
        BillLine.objects.create(
            bill=bill, product=product, description="8.3 Wire",
            units=Decimal("72.550"), rate=Decimal("0"),
            rate_calc={
                "category": self.cat.pk,
                "inputs": {"gross_weight": 75.1, "reels_sr": 17},
                "show": {"rod_rate": True, "net_weight": True, "drawing": False},
            },
        )
        html = render_to_string("core/_bill_body.html", {"bill": bill})
        self.assertIn('class="rp-row"', html)
        self.assertIn("Net Weight", html)
        self.assertIn("Rod Rate", html)
        self.assertNotIn("Rate / kg", html)
        self.assertNotIn("Drawing", html)
        # Qty-flagged net weight in Qty; ticked rod_rate in Rate.
        self.assertRegex(html, r'colq">72\.55')
        self.assertRegex(html, r'colr">1,382\.00')

    def test_bill_body_non_gst_format_drops_gstin_meta_and_gst_column(self):
        party = Party.objects.create(name="Buyer estimate", state_code="27", gstin="27ABCDE1234F1Z5")
        bill = Bill.objects.create(party=party, transporter="Local", banker="SBI")
        fmt = BillFormat.objects.create(name="Non GST A4", non_gst=True)
        html = render_to_string("core/_bill_body.html", {"bill": bill, "fmt": fmt})
        for absent in ("GSTIN", "Transporter", "Banker", "G/R No.", "CD %", "GST%", "GST Amount"):
            self.assertNotIn(absent, html)
        self.assertIn("Amount :", html)
        self.assertIn("Total Invoice Value", html)

    def test_purchase_line_snapshot_sets_rate_without_writing_product(self):
        supplier = Party.objects.create(name="Rod Co", party_type="supplier", state_code="27")
        product = Product.objects.create(name="8.3 Wire P", category=self.cat)
        var = self.cat.variables.get(code="drawing")
        ProductRateValue.objects.create(product=product, variable=var, value=Decimal("26"))
        pur = Purchase.objects.create(party=supplier)
        line = PurchaseLine.objects.create(
            purchase=pur, product=product, qty=Decimal("10"), rate=Decimal("0"),
            rate_calc={
                "category": self.cat.pk,
                "inputs": {"gross_weight": 75.1, "reels_sr": 17, "drawing": 31},
            },
        )
        line.refresh_from_db()
        self.assertEqual(line.rate, Decimal("1413.00"))  # 1382 + vendor drawing 31
        codes = {r["code"] for r in line.rate_calc["results"]}
        self.assertIn("net_weight", codes)
        # Vendor drawing override applies to this buy only — sale sheet stays 26.
        pv = ProductRateValue.objects.get(product=product, variable=var)
        self.assertEqual(pv.value, Decimal("26"))
        RateCardEntry.objects.filter(code="rod_rate").update(value=Decimal("9999"))
        line.refresh_from_db()
        self.assertEqual(line.rate, Decimal("1413.00"))

    def test_legacy_components_still_drive_rate(self):
        party = Party.objects.create(name="Buyer2", state_code="27")
        bill = Bill.objects.create(party=party)
        line = BillLine.objects.create(
            bill=bill, description="Manual", units=Decimal("1"), rate=Decimal("0"),
            components=[{"factor": 1.814, "rate": 410}],
        )
        line.refresh_from_db()
        self.assertEqual(line.rate, Decimal("743.74"))

    def test_billing_writes_product_scope_values_back_to_master(self):
        party = Party.objects.create(name="Buyer3", state_code="27")
        product = Product.objects.create(name="8.3 Wire B", category=self.cat)
        var = self.cat.variables.get(code="drawing")  # product scope
        ProductRateValue.objects.create(product=product, variable=var, value=Decimal("26"))
        bill = Bill.objects.create(party=party)
        BillLine.objects.create(
            bill=bill, product=product, description="8.3 Wire B",
            units=Decimal("1"), rate=Decimal("0"),
            rate_calc={
                "category": self.cat.pk,
                "inputs": {"gross_weight": 75.1, "reels_sr": 17, "drawing": 31},
                "show": {},
            },
        )
        # Billed drawing cost becomes the product's new default…
        pv = ProductRateValue.objects.get(product=product, variable=var)
        self.assertEqual(pv.value, Decimal("31.0000"))
        # …and the next eval picks it up without overrides.
        payload = rate_engine.full_eval(self.cat, product=product)
        by_code = {r["code"]: r["value"] for r in payload["inputs"]}
        self.assertEqual(by_code["drawing"], 31.0)
        # Global rate-card values are NOT written back by billing.
        self.assertEqual(
            RateCardEntry.objects.get(code="rod_rate").value, Decimal("1382.0000"),
        )

    def test_from_dispatch_seeds_rate_engine_from_product_defaults(self):
        from .models import Dispatch, DispatchLine

        party = Party.objects.create(name="VKS GRG", state_code="27")
        product = Product.objects.create(
            name="Copper 215/8.5", category=self.cat, sale_rate=Decimal("0"),
        )
        var = self.cat.variables.get(code="drawing")
        ProductRateValue.objects.create(product=product, variable=var, value=Decimal("26"))
        slip = Dispatch.objects.create(party=party)
        DispatchLine.objects.create(dispatch=slip, product=product, units=Decimal("167.05"))

        bill = Bill.from_dispatch(slip)
        line = bill.lines.get()
        self.assertEqual(line.product_id, product.pk)
        self.assertEqual(line.units, Decimal("167.05"))
        self.assertEqual(line.rate, Decimal("1408.00"))  # 1382 + product drawing 26
        self.assertIsNotNone(line.rate_calc)
        codes = {r["code"] for r in line.rate_calc["results"]}
        self.assertIn("drawing", codes)
        self.assertIn("rate", codes)
        self.assertEqual(line.rate_calc["inputs"]["drawing"], 26.0)

    def test_from_dispatch_seeds_last_billed_line_inputs(self):
        from .models import Dispatch, DispatchLine

        party = Party.objects.create(name="VKS last", state_code="27")
        product = Product.objects.create(name="8.3 Wire D", category=self.cat)
        prior = Bill.objects.create(party=party)
        BillLine.objects.create(
            bill=prior, product=product, description="8.3 Wire D",
            units=Decimal("1"), rate=Decimal("0"),
            rate_calc={
                "category": self.cat.pk,
                "inputs": {"gross_weight": 75.1, "reels_sr": 17, "drawing": 31},
                "show": {"net_weight": True, "rod_rate": True},
            },
        )
        slip = Dispatch.objects.create(party=party)
        DispatchLine.objects.create(dispatch=slip, product=product, units=Decimal("10"))

        bill = Bill.from_dispatch(slip)
        line = bill.lines.get()
        self.assertEqual(line.rate, Decimal("1413.00"))  # 1382 + last billed drawing 31
        self.assertEqual(line.rate_calc["inputs"]["gross_weight"], 75.1)
        self.assertEqual(line.rate_calc["inputs"]["reels_sr"], 17.0)

    def test_from_dispatch_prefers_fifo_booked_rod_rate(self):
        from .models import BomLine, Booking, Dispatch, DispatchLine

        party = Party.objects.create(name="VKS booked", state_code="27")
        copper = Product.objects.create(name="Copper 16", unit=Unit.objects.get(code="KG"))
        product = Product.objects.create(name="8.3 Wire B", category=self.cat)
        BomLine.objects.create(
            finished_product=product, raw_material=copper, qty_per_unit=Decimal("1"),
        )
        Booking.create_reserved(
            party=party, mode=Booking.Mode.CUST_FULL, lines=[],
            materials=[{"product_id": copper.pk, "qty": "200", "rate": "1478"}],
        )
        prior = Bill.objects.create(party=party)
        BillLine.objects.create(
            bill=prior, product=product, description="8.3 Wire B",
            units=Decimal("1"), rate=Decimal("0"),
            rate_calc={
                "category": self.cat.pk,
                "inputs": {"drawing": 31, "rod_rate": 1528},
                "show": {"rod_rate": True},
            },
        )
        slip = Dispatch.objects.create(party=party)
        DispatchLine.objects.create(dispatch=slip, product=product, units=Decimal("10"))

        bill = Bill.from_dispatch(slip)
        line = bill.lines.get()
        self.assertEqual(line.rate_calc["inputs"]["rod_rate"], 1478.0)
        self.assertEqual(line.rate, Decimal("1509.00"))  # 1478 + last billed drawing 31

    def test_from_dispatch_keeps_explicit_dispatch_rate_without_engine(self):
        from .models import Dispatch, DispatchLine

        nos = Unit.objects.get(code="NOS")
        party = Party.objects.create(name="Plain buyer", state_code="27")
        product = Product.objects.create(name="Sheet", unit=nos, sale_rate=Decimal("100"))
        slip = Dispatch.objects.create(party=party)
        DispatchLine.objects.create(
            dispatch=slip, product=product, units=Decimal("20"), rate=Decimal("500"),
        )
        bill = Bill.from_dispatch(slip)
        line = bill.lines.get()
        self.assertEqual(line.rate, Decimal("500.00"))
        self.assertIsNone(line.rate_calc)

    def test_from_dispatch_uses_sale_rate_when_dispatch_rate_blank(self):
        from .models import Dispatch, DispatchLine

        nos = Unit.objects.get(code="NOS")
        party = Party.objects.create(name="Sale-rate buyer", state_code="27")
        product = Product.objects.create(name="Tape", unit=nos, sale_rate=Decimal("99"))
        slip = Dispatch.objects.create(party=party)
        DispatchLine.objects.create(dispatch=slip, product=product, units=Decimal("3"))
        bill = Bill.from_dispatch(slip)
        line = bill.lines.get()
        self.assertEqual(line.rate, Decimal("99.00"))
        self.assertIsNone(line.rate_calc)


@override_settings(REQUIRE_OWNER_2FA=False)
class RateEngineViewTests(TestCase):
    def setUp(self):
        from django.contrib.auth.models import User

        Unit.ensure_standards()
        self.cat = _charak_category()
        self.user = User.objects.create_user("owner2", password="x")
        self.user.is_superuser = True
        self.user.save()
        self.client.force_login(self.user)

    def test_eval_endpoint_with_category_and_overrides(self):
        r = self.client.post("/rate/eval/", json.dumps({
            "category": self.cat.pk,
            "overrides": {"gross_weight": 77.4, "reels_sr": 16},
        }), content_type="application/json")
        self.assertEqual(r.status_code, 200)
        data = r.json()
        by_code = {x["code"]: x["value"] for x in data["results"]}
        self.assertAlmostEqual(by_code["net_weight"], 75.0, places=3)
        self.assertEqual(data["rate"], 1410.0)
        self.assertEqual(
            {x["code"]: x["expression"] for x in data["results"]}["net_weight"],
            "gross_weight - reels_weight",
        )

    def test_eval_endpoint_caches_identical_payload(self):
        from django.core.cache import cache
        from core import rate_eval_cache

        cache.clear()
        payload = {
            "category": self.cat.pk,
            "overrides": {"gross_weight": 77.4, "reels_sr": 16},
        }
        body = json.dumps(payload)
        r1 = self.client.post("/rate/eval/", body, content_type="application/json")
        self.assertEqual(r1.status_code, 200)
        key = rate_eval_cache.make_key(
            category_id=self.cat.pk, product=None, overrides=payload["overrides"],
        )
        self.assertIsNotNone(rate_eval_cache.get_result(key))
        r2 = self.client.post("/rate/eval/", body, content_type="application/json")
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(r1.json(), r2.json())

    def test_eval_cache_busts_after_category_bump(self):
        from django.core.cache import cache
        from core import rate_eval_cache

        cache.clear()
        payload = {
            "category": self.cat.pk,
            "overrides": {"gross_weight": 10, "reels_sr": 1},
        }
        body = json.dumps(payload)
        self.client.post("/rate/eval/", body, content_type="application/json")
        key_before = rate_eval_cache.make_key(
            category_id=self.cat.pk, product=None, overrides=payload["overrides"],
        )
        self.assertIsNotNone(rate_eval_cache.get_result(key_before))
        rate_eval_cache.bump_category(self.cat.pk)
        key_after = rate_eval_cache.make_key(
            category_id=self.cat.pk, product=None, overrides=payload["overrides"],
        )
        self.assertNotEqual(key_before, key_after)
        self.assertIsNone(rate_eval_cache.get_result(key_after))

    def test_eval_endpoint_second_hit_skips_orm(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        from django.core.cache import cache

        cache.clear()
        product = Product.objects.create(name="Eval Cache Wire", category=self.cat)
        payload = {
            "product": product.pk,
            "overrides": {"gross_weight": 77.4, "reels_sr": 16},
        }
        body = json.dumps(payload)
        r1 = self.client.post("/rate/eval/", body, content_type="application/json")
        self.assertEqual(r1.status_code, 200)
        with CaptureQueriesContext(connection) as ctx:
            r2 = self.client.post("/rate/eval/", body, content_type="application/json")
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(r1.json(), r2.json())
        sql = " ".join(q["sql"].lower() for q in ctx.captured_queries)
        self.assertNotIn("core_productcategory", sql)
        self.assertNotIn("core_productratevalue", sql)
        self.assertNotIn("core_ratevariable", sql)
        self.assertNotIn("core_rateformula", sql)

    def test_eval_cache_busts_after_product_rate_value_change(self):
        from django.core.cache import cache
        from core import rate_eval_cache

        cache.clear()
        product = Product.objects.create(name="Eval Bust Wire", category=self.cat)
        var = self.cat.variables.get(code="drawing")
        payload = {
            "product": product.pk,
            "overrides": {"gross_weight": 10, "reels_sr": 1},
        }
        body = json.dumps(payload)
        self.client.post("/rate/eval/", body, content_type="application/json")
        key_before = rate_eval_cache.make_key(
            category_id=self.cat.pk, product_id=product.pk, overrides=payload["overrides"],
        )
        ProductRateValue.objects.create(product=product, variable=var, value=Decimal("26"))
        key_after = rate_eval_cache.make_key(
            category_id=self.cat.pk, product_id=product.pk, overrides=payload["overrides"],
        )
        self.assertNotEqual(key_before, key_after)
        self.assertIsNone(rate_eval_cache.get_result(key_after))

    def test_product_and_bill_forms_drop_rate_sheet(self):
        r = self.client.get("/products/new/")
        self.assertContains(r, "Stage")
        self.assertContains(r, "Raw material (copper rod, aluminium)")
        self.assertContains(r, "Finished wire / cable")
        self.assertNotContains(r, ">Formula</th>")
        self.assertNotContains(r, "Masters → Product Categories")
        r = self.client.get("/bills/new/?source=blank")
        html = r.content.decode()
        self.assertIn("core/entry.css", html)
        self.assertIn('class="rp-mill"', html)
        self.assertIn('millTh("P.WT", "Packing Weight (kg) — reduced from Gross Weight"', html)
        self.assertIn("function applyPackingNet", html)
        self.assertIn("gw - packTotalKg()", html)
        self.assertNotIn("tick to print on bill", html)
        self.assertNotIn(">Formula</th>", html)
        self.assertNotContains(r, "Product Categories")
        r = self.client.get("/purchases/new/")
        self.assertNotContains(r, "Category (optional)")
        self.assertNotContains(r, ">Formula</th>")

    def test_bill_form_nets_packing_from_gross(self):
        html = self.client.get("/bills/new/?source=blank").content.decode()
        self.assertIn("function applyPackingNet", html)
        self.assertIn("gw - packTotalKg()", html)

    def test_entry_screens_include_bold_amount_styles(self):
        urls = [
            "/bills/new/?source=blank",
            "/purchases/new/",
            "/production/new/",
            "/dispatch/new/",
            "/booking/new/",
            "/booking/new/?kind=purchase",
            "/vouchers/receipt/new/",
            "/vouchers/payment/new/",
            "/expenses/salary/new/",
            "/expenses/electricity/new/",
            "/expenses/commission/new/",
            "/expenses/other/new/",
            "/products/new/",
        ]
        for url in urls:
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 200, url)
            self.assertContains(resp, "core/entry.css", msg_prefix=url)

    def test_product_form_raw_material_opens_search_pane(self):
        kg = Unit.objects.get(code="KG")
        Product.objects.create(name="Copper rod", unit=kg, hsn_code="740811")
        r = self.client.get("/products/new/")
        self.assertContains(r, "core/lookup.js")
        self.assertContains(r, 'title: "Raw material"')
        self.assertContains(r, "name / code / HSN / unit")
        self.assertContains(r, "Copper rod")
        self.assertContains(r, "— search product —")

    def test_dispatch_form_product_opens_search_pane(self):
        kg = Unit.objects.get(code="KG")
        Product.objects.create(name="Copper 16 No.", unit=kg, hsn_code="740811")
        r = self.client.get("/dispatch/new/")
        self.assertContains(r, "core/lookup.js")
        self.assertContains(r, 'title: "Product"')
        self.assertContains(r, "name / code / HSN")
        self.assertContains(r, "Copper 16 No.")
        self.assertContains(r, "— Select product —")
        self.assertContains(r, "type name or code")

    def test_bill_form_product_opens_search_pane(self):
        r = self.client.get("/bills/new/?source=blank")
        html = r.content.decode()
        self.assertIn("core/lookup.js", html)
        self.assertIn('title: "Product"', html)
        self.assertIn('title: "Customer"', html)
        self.assertIn("name / code / HSN", html)
        self.assertIn("attachLookups();", html)
        start = html.find('getElementById("eProduct")?.addEventListener("change"')
        end = html.find('getElementById("btnAddComp")', start)
        self.assertGreater(start, -1)
        self.assertGreater(end, start)
        self.assertRegex(
            html[start:end],
            r"renderMaterialBalances\(\);\s*await refreshBookingColumn\(\);[^}]*\}\);",
        )

    def test_purchase_form_has_no_rate_sheet(self):
        r = self.client.get("/purchases/new/")
        self.assertEqual(r.status_code, 200)
        self.assertNotContains(r, "Category (optional)")
        self.assertNotContains(r, ">Formula</th>")
        self.assertNotContains(r, "This supplier's ordered copper")
        self.assertNotContains(r, "Standing bookings")
        self.assertNotContains(r, 'id="bookedCopperHint"')
        self.assertContains(r, 'id="eLineKind"')
        self.assertContains(r, ">Packing material</option>")
        self.assertNotContains(r, "— all products —")
        self.assertContains(r, "core/purchase_form.js")
        js = (Path(__file__).resolve().parent / "static" / "core" / "purchase_form.js").read_text()
        self.assertIn("fifoOrderedRate(MATERIAL_BALANCES", js)

    def test_purchase_form_posts_rate_calc_snapshot(self):
        from .models import PurchaseLine

        supplier = Party.objects.create(name="Vendor", party_type="supplier", state_code="27")
        product = Product.objects.create(name="Wire P", category=self.cat)
        r = self.client.post("/purchases/new/", {
            "party": supplier.pk,
            "purchase_date": "2026-08-30",
            "gst_percent": "0",
            "tax_amount": "0",
            "lines-TOTAL_FORMS": "1",
            "lines-INITIAL_FORMS": "0",
            "lines-MIN_NUM_FORMS": "0",
            "lines-MAX_NUM_FORMS": "1000",
            "lines-0-product": str(product.pk),
            "lines-0-qty": "10",
            "lines-0-rate": "0",
            "lines-0-discount_percent": "0",
            "lines-0-gst_percent": "0",
            "lines-0-rate_calc": json.dumps({
                "category": self.cat.pk,
                "inputs": {"gross_weight": 75.1, "reels_sr": 17},
            }),
            "charges-TOTAL_FORMS": "0",
            "charges-INITIAL_FORMS": "0",
            "charges-MIN_NUM_FORMS": "0",
            "charges-MAX_NUM_FORMS": "1000",
        })
        self.assertEqual(r.status_code, 302, r.content[:500])
        line = PurchaseLine.objects.get()
        self.assertEqual(line.rate, Decimal("1410.00"))
        self.assertEqual(line.rate_calc["inputs"]["gross_weight"], 75.1)

    def test_purchase_form_still_saves_plain_line_without_rate_sheet(self):
        from .models import PurchaseLine

        supplier = Party.objects.create(name="Vendor2", party_type="supplier", state_code="27")
        product = Product.objects.create(name="Resin bag")
        r = self.client.post("/purchases/new/", {
            "party": supplier.pk,
            "purchase_date": "2026-08-30",
            "gst_percent": "0",
            "tax_amount": "0",
            "lines-TOTAL_FORMS": "1",
            "lines-INITIAL_FORMS": "0",
            "lines-MIN_NUM_FORMS": "0",
            "lines-MAX_NUM_FORMS": "1000",
            "lines-0-product": str(product.pk),
            "lines-0-qty": "5",
            "lines-0-rate": "12.50",
            "lines-0-discount_percent": "0",
            "lines-0-gst_percent": "0",
            "lines-0-rate_calc": "",
            "charges-TOTAL_FORMS": "0",
            "charges-INITIAL_FORMS": "0",
            "charges-MIN_NUM_FORMS": "0",
            "charges-MAX_NUM_FORMS": "1000",
        })
        self.assertEqual(r.status_code, 302, r.content[:500])
        line = PurchaseLine.objects.get()
        self.assertEqual(line.rate, Decimal("12.50"))
        self.assertIsNone(line.rate_calc)

    def test_eval_endpoint_with_draft_definition(self):
        r = self.client.post("/rate/eval/", json.dumps({
            "definition": {
                "variables": [{"code": "x", "name": "X", "scope": "line", "default_value": 2}],
                "formulas": [{"code": "y", "name": "Y", "expression": "x * 10", "is_rate": True}],
            },
            "overrides": {"x": 3},
        }), content_type="application/json")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["rate"], 30.0)
        self.assertIsNone(r.json()["qty"])

    def test_eval_endpoint_returns_qty(self):
        r = self.client.post("/rate/eval/", json.dumps({
            "definition": {
                "variables": [{"code": "x", "name": "X", "scope": "line", "default_value": 2}],
                "formulas": [
                    {"code": "y", "name": "Y", "expression": "x * 10", "is_rate": True},
                    {"code": "q", "name": "Q", "expression": "x + 1", "is_qty": True},
                ],
            },
            "overrides": {"x": 3},
        }), content_type="application/json")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["rate"], 30.0)
        self.assertEqual(r.json()["qty"], 4.0)

    def test_rate_sheet_pages_redirect_to_products(self):
        for url in (
            "/categories/",
            "/categories/new/",
            f"/categories/{self.cat.pk}/sheet/",
            "/rate-card/",
        ):
            r = self.client.get(url)
            self.assertEqual(r.status_code, 302, url)
            self.assertEqual(r["Location"], "/products/")

    def test_rate_sheet_save_is_retired(self):
        before = self.cat.variables.count()
        r = self.client.post(f"/categories/{self.cat.pk}/sheet/save/", json.dumps({
            "variables": [],
            "formulas": [],
        }), content_type="application/json")
        self.assertEqual(r.status_code, 302)
        self.assertEqual(r["Location"], "/products/")
        self.assertEqual(self.cat.variables.count(), before)

    def test_rate_sheet_designer_is_retired(self):
        r = self.client.get(f"/categories/{self.cat.pk}/sheet/")
        self.assertEqual(r.status_code, 302)
        self.assertEqual(r["Location"], "/products/")

    def test_seed_command_idempotent(self):
        from django.core.management import call_command

        call_command("seed_rate_categories", verbosity=0)
        n = ProductCategory.objects.count()
        call_command("seed_rate_categories", verbosity=0)
        self.assertEqual(ProductCategory.objects.count(), n)
        evo = ProductCategory.objects.get(code="copper-cable-evo")
        # 0.75 MM M/S WIRE row from the EVO sheet: rate 520.4612
        payload = rate_engine.full_eval(evo, overrides={
            "strands": 10, "total_weight": 1, "gauge": 0.1, "length": 100, "box_cost": 18,
        })
        self.assertAlmostEqual(payload["rate"], 520.4612, places=4)

    def test_product_saves_goods_type(self):
        unit = Unit.get_nos()
        prod = Product.objects.create(
            name="Copper Rod", unit=unit, goods_type=Product.GoodsType.RAW_MATERIAL,
        )
        self.assertEqual(prod.effective_goods_type(), Product.GoodsType.RAW_MATERIAL)
        self.assertEqual(prod.goods_type_label(), "Raw Material")
        finished = Product.objects.create(
            name="EVO Wire", unit=unit, goods_type=Product.GoodsType.FINISHED_GOODS,
        )
        self.assertEqual(finished.goods_type_label(), "Finished Goods")
        r = self.client.get("/products/new/")
        self.assertContains(r, "Stage")
        self.assertContains(r, "Raw material (copper rod, aluminium)")
        self.assertContains(r, "Finished wire / cable")

    def test_eval_payload_exposes_goods_type_without_changing_rate(self):
        self.cat.goods_type = ProductCategory.GoodsType.RAW_MATERIAL
        self.cat.save(update_fields=["goods_type"])
        r = self.client.post("/rate/eval/", json.dumps({
            "category": self.cat.pk,
            "overrides": {"gross_weight": 77.4, "reels_sr": 16},
        }), content_type="application/json")
        data = r.json()
        self.assertEqual(data["rate"], 1410.0)
        self.assertEqual(data["category"]["goods_type"], "raw_material")
        self.assertEqual(data["category"]["id"], self.cat.pk)

    def test_proposed_goods_type_is_conservative(self):
        self.assertEqual(ProductCategory.proposed_goods_type("COPER"), "raw_material")
        self.assertEqual(ProductCategory.proposed_goods_type("Copper"), "raw_material")
        self.assertEqual(ProductCategory.proposed_goods_type("COPPER FINISHED"), "finished_goods")
        self.assertEqual(ProductCategory.proposed_goods_type("Copper Charak Finished"), "finished_goods")
        self.assertEqual(ProductCategory.proposed_goods_type("Copper Cable (EVO)"), "")
        self.assertEqual(ProductCategory.proposed_goods_type("PVC Compound"), "")
        self.assertEqual(ProductCategory.proposed_goods_type("Copper Charak"), "")

    def test_products_queryable_by_goods_type(self):
        product = Product.objects.create(
            name="Rod", goods_type=Product.GoodsType.RAW_MATERIAL,
        )
        qs = Product.objects.filter(Product.goods_type_q(Product.GoodsType.RAW_MATERIAL))
        self.assertIn(product, qs)
        self.assertFalse(
            Product.objects.filter(Product.goods_type_q(Product.GoodsType.FINISHED_GOODS)).exists()
        )

    def test_booking_quote_exposes_category_goods_type(self):
        from . import costing

        self.cat.goods_type = ProductCategory.GoodsType.RAW_MATERIAL
        self.cat.save(update_fields=["goods_type"])
        product = Product.objects.create(name="Quote Wire", category=self.cat)
        q = costing.booking_quote(product)
        self.assertEqual(q["goods_type"], "raw_material")
        self.assertEqual(q["category_id"], self.cat.pk)
        self.assertEqual(q["category"], self.cat.name)


@override_settings(REQUIRE_OWNER_2FA=False)
class BillPartyRatesTests(TestCase):
    """Latest-billed-rate endpoint that feeds voucher rate defaults."""

    def setUp(self):
        from django.contrib.auth.models import User

        Unit.ensure_standards()
        CompanyProfile.objects.create(name="ORFLAX", gstin="27AAAAA0000A1Z5", state_code="27")
        self.a = Party.objects.create(name="A Traders", state_code="27")
        self.b = Party.objects.create(name="B Traders", state_code="27")
        self.p = Product.objects.create(name="Wire", gst_percent=Decimal("18"))
        self.q = Product.objects.create(name="Rod", gst_percent=Decimal("18"))
        user = User.objects.create_user("owner3", password="x", is_superuser=True)
        self.client.force_login(user)

    def _bill(self, party, date, rows):
        bill = Bill.objects.create(party=party, bill_date=date)
        for product, rate in rows:
            BillLine.objects.create(
                bill=bill, product=product, description=product.name,
                units=Decimal("1"), rate=Decimal(rate),
            )
        return bill

    def test_latest_rate_per_product_scoped_to_party(self):
        import datetime as dt

        self._bill(self.a, dt.date(2026, 1, 1), [(self.p, "100")])
        newest = self._bill(self.a, dt.date(2026, 2, 1), [(self.p, "150"), (self.q, "60")])
        self._bill(self.b, dt.date(2026, 3, 1), [(self.p, "999")])  # other customer

        r = self.client.get(f"/bills/party-rates/{self.a.pk}/")
        self.assertEqual(r.status_code, 200)
        rates = r.json()["rates"]
        self.assertEqual(rates[str(self.p.pk)]["rate"], 150.0)
        self.assertEqual(rates[str(self.p.pk)]["bill_no"], newest.bill_no)
        self.assertEqual(rates[str(self.q.pk)]["rate"], 60.0)

        # Editing the newest bill itself: exclude it, previous rate surfaces.
        r = self.client.get(f"/bills/party-rates/{self.a.pk}/?exclude_bill={newest.pk}")
        rates = r.json()["rates"]
        self.assertEqual(rates[str(self.p.pk)]["rate"], 100.0)
        self.assertNotIn(str(self.q.pk), rates)

    def test_empty_for_party_without_bills(self):
        r = self.client.get(f"/bills/party-rates/{self.b.pk}/")
        self.assertEqual(r.json()["rates"], {})

    def test_rate_calc_inputs_seed_line_and_product_scopes_only(self):
        cat = ProductCategory.objects.create(name="Job", code="job")
        RateVariable.objects.create(category=cat, code="rod_rate", name="Rod Rate",
                                    scope="product", default_value=Decimal("1400"))
        RateVariable.objects.create(category=cat, code="copper", name="Copper",
                                    scope="global", default_value=Decimal("900"))
        RateFormula.objects.create(category=cat, code="rate", name="Rate",
                                   expression="rod_rate + copper", is_rate=True)
        cable = Product.objects.create(name="Cable", category=cat)
        bill = Bill.objects.create(party=self.a)
        BillLine.objects.create(
            bill=bill, product=cable, description="Cable", units=Decimal("1"),
            rate=Decimal("0"),
            rate_calc={"category": cat.pk, "inputs": {"rod_rate": 1500},
                       "show": {"rod_rate": True}},
        )

        r = self.client.get(f"/bills/party-rates/{self.a.pk}/")
        entry = r.json()["rates"][str(cable.pk)]
        self.assertEqual(entry["rate"], 2400.0)  # 1500 + today's copper 900
        self.assertEqual(entry["inputs"], {"rod_rate": 1500.0})  # global copper NOT pinned
        self.assertEqual(entry["show"], {"rod_rate": True})


@override_settings(REQUIRE_OWNER_2FA=False)
class RawMaterialPriceBookTests(TestCase):
    """Purchase lines write price history; weighted average + low-stock notify."""

    def setUp(self):
        Unit.ensure_standards()
        self.kg = Unit.objects.get(code="KG")
        self.nos = Unit.objects.get(code="NOS")
        self.company = CompanyProfile.objects.create(
            name="ORFLAX", gstin="27AAAAA0000A1Z5", state_code="27",
            low_stock_threshold=Decimal("100"),
        )
        self.supplier = Party.objects.create(
            name="Raw Co", party_type="supplier", state_code="27", gstin="27DDDDD3333D1Z5",
        )
        self.resin = Product.objects.create(name="Resin", unit=self.kg)
        self.sheet = Product.objects.create(
            name="Sheet", unit=self.nos, sale_rate=Decimal("500"),
        )
        BomLine.objects.create(
            finished_product=self.sheet, raw_material=self.resin, qty_per_unit=Decimal("2"),
        )

    def _buy(self, qty, rate):
        from .models import Purchase, PurchaseLine

        pur = Purchase.objects.create(party=self.supplier)
        return PurchaseLine.objects.create(
            purchase=pur, product=self.resin, qty=Decimal(qty), rate=Decimal(rate),
        )

    def test_weighted_average_from_two_purchases(self):
        from .costing import average_raw_cost, unit_cost

        self._buy("100", "10")
        self._buy("300", "20")
        # (100*10 + 300*20) / 400 = 17.5
        self.assertEqual(average_raw_cost(self.resin), Decimal("17.5000"))
        # Sheet BOM: 2 kg resin → unit cost 35
        self.assertEqual(unit_cost(self.sheet), Decimal("35.0000"))
        self.assertEqual(
            (Decimal("500") - unit_cost(self.sheet)).quantize(Decimal("0.01")),
            Decimal("465.00"),
        )

    def test_purchase_line_upserts_single_price_row(self):
        from .models import PurchaseLine, RawMaterialPrice

        line = self._buy("50", "12")
        self.assertEqual(RawMaterialPrice.objects.filter(product=self.resin).count(), 1)
        line.rate = Decimal("15")
        line.save()
        self.assertEqual(RawMaterialPrice.objects.filter(product=self.resin).count(), 1)
        self.assertEqual(RawMaterialPrice.objects.get(purchase_line=line).rate, Decimal("15.0000"))

    def test_latest_purchase_rate_follows_invoice_not_stale_price_book(self):
        from .costing import latest_purchase, latest_purchase_rate
        from .models import RawMaterialPrice

        old = self._buy("10", "100")
        old.purchase.purchase_date = timezone.localdate() - timedelta(days=20)
        old.purchase.save(update_fields=["purchase_date"])
        RawMaterialPrice.objects.filter(purchase_line=old).update(
            effective_from=timezone.localdate() - timedelta(days=20),
        )
        new = self._buy("5", "1374")
        RawMaterialPrice.objects.filter(purchase_line=new).delete()
        RawMaterialPrice.objects.create(
            product=self.resin,
            effective_from=timezone.localdate(),
            qty=Decimal("1"),
            rate=Decimal("9999.0000"),
            source=RawMaterialPrice.Source.MARKET,
        )
        self.assertEqual(latest_purchase_rate(self.resin), Decimal("1374.0000"))
        rate, when = latest_purchase(self.resin)
        self.assertEqual(rate, Decimal("1374.0000"))
        self.assertEqual(when, timezone.localdate())

    def test_latest_purchase_rate_same_day_uses_newer_voucher(self):
        from .costing import latest_purchase_rate

        self._buy("1", "10")
        self._buy("1", "22")
        self.assertEqual(latest_purchase_rate(self.resin), Decimal("22.0000"))

    def test_latest_purchase_map_matches_per_sku(self):
        from .costing import latest_purchase_map
        from .models import RawMaterialPrice

        self._buy("1", "10")
        kg = self.resin.unit
        market_only = Product.objects.create(name="Market resin", unit=kg)
        RawMaterialPrice.objects.create(
            product=market_only,
            effective_from=timezone.localdate(),
            qty=Decimal("1"),
            rate=Decimal("88.0000"),
            source=RawMaterialPrice.Source.MARKET,
        )
        bulk = latest_purchase_map([self.resin.pk, market_only.pk])
        self.assertEqual(bulk[self.resin.pk], (Decimal("10.0000"), timezone.localdate()))
        self.assertEqual(bulk[market_only.pk], (Decimal("88.0000"), timezone.localdate()))

    def test_low_stock_notification(self):
        from .models import AppNotification, StockLedger, EntryMode

        # Stock in then out below threshold
        StockLedger.objects.create(
            product=self.resin, delta_kg=Decimal("150"), delta_units=Decimal("0"),
            reason=StockLedger.Reason.RAW_PURCHASE, entry_mode=EntryMode.MANUAL,
        )
        StockLedger.objects.create(
            product=self.resin, delta_kg=Decimal("-80"), delta_units=Decimal("0"),
            reason=StockLedger.Reason.RAW_CONSUMPTION, entry_mode=EntryMode.MANUAL,
        )
        # on_hand = 70 < 100
        self.assertEqual(self.resin.on_hand, Decimal("70.000"))
        notes = AppNotification.objects.filter(kind=AppNotification.Kind.STOCK)
        self.assertEqual(notes.count(), 1)
        self.assertIn(self.resin.code, notes.get().title)
        # Second stock-out while unread → no duplicate
        StockLedger.objects.create(
            product=self.resin, delta_kg=Decimal("-10"), delta_units=Decimal("0"),
            reason=StockLedger.Reason.RAW_CONSUMPTION, entry_mode=EntryMode.MANUAL,
        )
        self.assertEqual(AppNotification.objects.filter(kind=AppNotification.Kind.STOCK).count(), 1)


@override_settings(REQUIRE_OWNER_2FA=False)
class BookingReserveTests(TestCase):
    """Booking holds available stock without touching StockLedger until gate."""

    def setUp(self):
        from django.contrib.auth.models import User

        Unit.ensure_standards()
        self.nos = Unit.objects.get(code="NOS")
        CompanyProfile.objects.create(name="ORFLAX", gstin="27AAAAA0000A1Z5", state_code="27")
        self.customer = Party.objects.create(
            name="Buyer", party_type="customer", state_code="27", gstin="27EEEEE4444E1Z5",
        )
        self.sheet = Product.objects.create(name="Sheet", unit=self.nos, sale_rate=Decimal("100"))
        StockLedger.objects.create(
            product=self.sheet, delta_units=Decimal("10"), delta_kg=Decimal("0"),
            reason=StockLedger.Reason.PRODUCTION, entry_mode=EntryMode.MANUAL,
        )
        self.user = User.objects.create_user("office", password="x", is_superuser=True)

    def test_reserve_ok_and_second_booking_can_overcommit(self):
        from .models import Booking

        b = Booking.create_reserved(
            party=self.customer,
            lines=[{"product_id": self.sheet.pk, "qty": "6", "rate": "35"}],
            user=self.user,
        )
        self.assertEqual(b.status, Booking.Status.CONFIRMED)
        self.assertEqual(self.sheet.available_qty(), Decimal("4"))
        self.assertEqual(self.sheet.on_hand, Decimal("10"))  # ledger unchanged
        b2 = Booking.create_reserved(
            party=self.customer,
            lines=[{"product_id": self.sheet.pk, "qty": "5", "rate": "35"}],
        )
        self.assertEqual(b2.status, Booking.Status.CONFIRMED)
        self.assertEqual(self.sheet.available_qty(), Decimal("0"))
        self.assertEqual(self.sheet.reserved_qty(), Decimal("11"))

    def test_cancel_releases_hold(self):
        from .models import Booking

        b = Booking.create_reserved(
            party=self.customer,
            lines=[{"product_id": self.sheet.pk, "qty": "8", "rate": "40"}],
        )
        b.cancel_booking()
        self.assertEqual(self.sheet.available_qty(), Decimal("10"))

    def test_gate_fulfills_and_releases_overlay(self):
        from .models import Booking

        b = Booking.create_reserved(
            party=self.customer,
            lines=[{"product_id": self.sheet.pk, "qty": "3", "rate": "35"}],
        )
        slip = b.to_dispatch(user=self.user)
        self.assertEqual(self.sheet.available_qty(), Decimal("7"))  # still reserved until gate
        slip.gate_scan(user=self.user)
        b.refresh_from_db()
        self.assertEqual(b.status, Booking.Status.FULFILLED)
        self.assertEqual(self.sheet.on_hand, Decimal("7"))
        self.assertEqual(self.sheet.available_qty(), Decimal("7"))

    def test_pages_and_api_shortfall(self):
        from django.urls import reverse
        from .models import Booking

        self.client.force_login(self.user)
        form = self.client.get(reverse("booking-new"))
        self.assertEqual(form.status_code, 200)
        self.assertContains(form, "Copper Booking")
        self.assertContains(form, "Add processing cost")
        self.assertContains(form, "Raw copper rod")
        self.assertContains(form, "This customer's booked copper")
        self.assertContains(form, "Last booked")
        self.assertContains(form, "Qty left")
        self.assertContains(form, 'id="booking_date"')
        self.assertContains(form, 'class="ibar save"')
        self.assertNotContains(form, "Who is being booked?")
        self.assertNotContains(form, "Book with raw material")
        self.assertNotContains(form, "Raw material required")
        self.assertNotContains(form, 'class="p-in"')
        po_form = self.client.get(reverse("booking-new"), {"kind": "purchase"})
        self.assertContains(po_form, "Purchase Order")
        self.assertContains(po_form, "Add processing cost")
        self.assertContains(po_form, "This supplier's open orders")
        self.assertContains(po_form, "Last ordered")
        self.assertContains(po_form, "Qty left")
        self.assertContains(po_form, "Pick a supplier")
        listing = self.client.get(reverse("booking-list"))
        self.assertEqual(listing.status_code, 200)
        self.assertContains(listing, "Material shortage")
        self.assertContains(listing, "Ledger")
        self.assertContains(listing, "core/lookup.js")
        self.assertContains(listing, 'id="id_party"')
        dash = self.client.get(reverse("material-dashboard"))
        self.assertEqual(dash.status_code, 200)
        self.assertContains(dash, "Pick any product")

        quote = self.client.get(reverse("booking-default-rate"), {"product_id": self.sheet.pk})
        self.assertEqual(quote.status_code, 200)
        self.assertTrue(quote.json()["ok"])
        self.assertEqual(Decimal(quote.json()["available"]), Decimal("10"))

        payload = {
            "party_id": self.customer.pk,
            "lines": [{"product_id": self.sheet.pk, "qty": "6", "rate": "35"}],
        }
        created = self.client.post(
            reverse("booking-create"),
            data=json.dumps(payload),
            content_type="application/json",
        )
        self.assertEqual(created.status_code, 201, created.content)
        body = created.json()
        self.assertTrue(body["ok"])
        self.assertEqual(body["status"], Booking.Status.CONFIRMED)

        conflict = self.client.post(
            reverse("booking-create"),
            data=json.dumps({
                "party_id": self.customer.pk,
                "lines": [{"product_id": self.sheet.pk, "qty": "5", "rate": "35"}],
            }),
            content_type="application/json",
        )
        self.assertEqual(conflict.status_code, 201, conflict.content)
        self.assertTrue(conflict.json().get("ok"))
        self.assertEqual(self.sheet.available_qty(), Decimal("0"))

    def test_supplier_booking_skips_stock_hold(self):
        from django.core.exceptions import ValidationError
        from .models import Booking

        supplier = Party.objects.create(
            name="Mill", party_type="supplier", state_code="27", gstin="27FFFFF5555F1Z5",
        )
        b = Booking.create_reserved(
            party=supplier, kind=Booking.Kind.PURCHASE,
            lines=[{"product_id": self.sheet.pk, "qty": "50", "rate": "12"}],
        )
        self.assertEqual(b.kind, Booking.Kind.PURCHASE)
        self.assertEqual(self.sheet.available_qty(), Decimal("10"))  # overlay unchanged
        line = b.lines.get()
        self.assertEqual(line.remaining_qty(), Decimal("50"))
        with self.assertRaises(ValidationError):
            b.to_dispatch(user=self.user)

    def test_sale_draw_down_and_standing_api(self):
        from django.core.exceptions import ValidationError
        from django.urls import reverse
        from .models import Booking, Bill, BillLine

        b = Booking.create_reserved(
            party=self.customer,
            lines=[{"product_id": self.sheet.pk, "qty": "6", "rate": "35"}],
        )
        bl = b.lines.get()
        self.assertEqual(self.sheet.available_qty(), Decimal("4"))

        bill = Bill.objects.create(party=self.customer)
        BillLine.objects.create(
            bill=bill, product=self.sheet, description="Sheet",
            units=Decimal("2"), rate=Decimal("40"), booking_line=bl,
        )
        Booking.refresh_status_ids([b.pk])
        b.refresh_from_db()
        self.assertEqual(bl.remaining_qty(), Decimal("4"))
        self.assertEqual(self.sheet.available_qty(), Decimal("6"))  # overlay dropped by 2
        self.assertEqual(b.status, Booking.Status.PARTIAL)

        with self.assertRaises(ValidationError):
            Booking.validate_draws(
                party=self.customer, kind=Booking.Kind.SALE,
                items=[(bl, self.sheet, Decimal("5"))],
                exclude_bill_id=None,
            )
        Booking.validate_draws(
            party=self.customer, kind=Booking.Kind.SALE,
            items=[(bl, self.sheet, Decimal("4"))],
            exclude_bill_id=None,
        )

        BillLine.objects.create(
            bill=Bill.objects.create(party=self.customer),
            product=self.sheet, description="Sheet",
            units=Decimal("4"), rate=Decimal("40"), booking_line=bl,
        )
        Booking.refresh_status_ids([b.pk])
        b.refresh_from_db()
        self.assertEqual(bl.remaining_qty(), Decimal("0"))
        self.assertEqual(b.status, Booking.Status.FULFILLED)
        self.assertEqual(self.sheet.available_qty(), Decimal("10"))

        self.client.force_login(self.user)
        standing = self.client.get(
            reverse("booking-standing"),
            {"party_id": self.customer.pk, "kind": "sale"},
        )
        self.assertEqual(standing.status_code, 200)
        self.assertEqual(standing.json()["bookings"], [])

    def test_full_sale_draw_down_and_standing_api(self):
        from django.urls import reverse
        from .models import Booking, Bill, BillLine

        b = Booking.create_reserved(
            party=self.customer, mode=Booking.Mode.CUST_FULL,
            lines=[{"product_id": self.sheet.pk, "qty": "6", "rate": "35"}],
        )
        bl = b.lines.get()
        self.assertEqual(self.sheet.reserved_qty(), Decimal("0"))

        self.client.force_login(self.user)
        standing = self.client.get(
            reverse("booking-standing"),
            {"party_id": self.customer.pk, "kind": "sale"},
        )
        self.assertEqual(standing.status_code, 200)
        rows = standing.json()["bookings"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(Decimal(rows[0]["lines"][0]["remaining"]), Decimal("6"))

        Booking.validate_draws(
            party=self.customer, kind=Booking.Kind.SALE,
            items=[(bl, self.sheet, Decimal("2"))],
            exclude_bill_id=None,
        )
        bill = Bill.objects.create(party=self.customer)
        BillLine.objects.create(
            bill=bill, product=self.sheet, description="Sheet",
            units=Decimal("2"), rate=Decimal("40"), booking_line=bl,
        )
        Booking.refresh_status_ids([b.pk])
        b.refresh_from_db()
        self.assertEqual(bl.remaining_qty(), Decimal("4"))
        self.assertEqual(b.status, Booking.Status.PARTIAL)

        page = self.client.get("/bills/new/?source=blank")
        self.assertContains(page, "apply-bk")
        self.assertContains(page, "applyFifoRate")

    def test_purchase_draw_down_remaining(self):
        from django.urls import reverse
        from .models import Booking, Purchase, PurchaseLine

        supplier = Party.objects.create(
            name="Mill", party_type="supplier", state_code="27", gstin="27GGGGG6666G1Z5",
        )
        b = Booking.create_reserved(
            party=supplier, kind=Booking.Kind.PURCHASE,
            lines=[{"product_id": self.sheet.pk, "qty": "20", "rate": "12"}],
        )
        bl = b.lines.get()
        pur = Purchase.objects.create(party=supplier)
        PurchaseLine.objects.create(
            purchase=pur, product=self.sheet, qty=Decimal("8"), rate=Decimal("12"),
            booking_line=bl,
        )
        Booking.refresh_status_ids([b.pk])
        b.refresh_from_db()
        self.assertEqual(bl.remaining_qty(), Decimal("12"))
        self.assertEqual(b.status, Booking.Status.PARTIAL)

        self.client.force_login(self.user)
        standing = self.client.get(
            reverse("booking-standing"),
            {"party_id": supplier.pk, "kind": "purchase"},
        )
        self.assertEqual(standing.status_code, 200)
        rows = standing.json()["bookings"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(Decimal(rows[0]["lines"][0]["remaining"]), Decimal("12"))

        balance = Booking.supplier_material_balances(
            supplier.pk, [self.sheet.pk],
        )[self.sheet.pk]
        self.assertEqual(balance["remaining"], Decimal("12.000"))
        self.assertEqual(balance["last_rate"], Decimal("12.00"))
        self.assertEqual(balance["average_rate"], Decimal("12.00"))
        self.assertEqual(balance["fifo_rate"], Decimal("12.00"))
        self.assertEqual(balance["fifo_qty"], Decimal("12.000"))

        bal_api = self.client.get(reverse("booking-material-balances"), {
            "party_id": supplier.pk, "kind": "purchase", "product_id": self.sheet.pk,
        })
        self.assertEqual(bal_api.status_code, 200, bal_api.content)
        row = next(
            r for r in bal_api.json()["materials"]
            if int(r["product_id"]) == self.sheet.pk
        )
        self.assertEqual(Decimal(row["remaining"]), Decimal("12.000"))
        self.assertEqual(Decimal(row["last_rate"]), Decimal("12.00"))

        pur.delete()
        b.refresh_from_db()
        self.assertEqual(bl.remaining_qty(), Decimal("20"))
        self.assertEqual(b.status, Booking.Status.CONFIRMED)

    def test_purchase_invoice_draws_booking_without_apply(self):
        """A purchase bill reduces the open PO even when the line has no booking link.

        Sales invoices draw the oldest leftover on save. Purchase used to leave
        the booking untouched unless the user clicked Apply.
        """
        from django.db.models import Sum
        from .models import Booking, PurchaseLine, StockLedger

        supplier = Party.objects.create(
            name="AMT 16", party_type="supplier", state_code="07",
        )
        b = Booking.create_reserved(
            party=supplier, kind=Booking.Kind.PURCHASE,
            lines=[{"product_id": self.sheet.pk, "qty": "629.800", "rate": "1469"}],
        )
        bl = b.lines.get()
        self.client.force_login(self.user)
        r = self.client.post("/purchases/new/", {
            "party": supplier.pk,
            "purchase_date": "2026-09-20",
            "supplier_bill_no": "11",
            "gst_percent": "0",
            "tax_amount": "0",
            "lines-TOTAL_FORMS": "1",
            "lines-INITIAL_FORMS": "0",
            "lines-MIN_NUM_FORMS": "0",
            "lines-MAX_NUM_FORMS": "1000",
            "lines-0-product": str(self.sheet.pk),
            "lines-0-qty": "319.800",
            "lines-0-rate": "1469",
            "lines-0-discount_percent": "0",
            "lines-0-gst_percent": "0",
            "lines-0-booking_line": "",
            "charges-TOTAL_FORMS": "0",
            "charges-INITIAL_FORMS": "0",
            "charges-MIN_NUM_FORMS": "0",
            "charges-MAX_NUM_FORMS": "1000",
        })
        self.assertEqual(r.status_code, 302, r.content[:800])
        bl.refresh_from_db()
        self.assertEqual(bl.remaining_qty(), Decimal("310.000"))
        line = PurchaseLine.objects.get()
        self.assertEqual(line.booking_line_id, bl.pk)
        b.refresh_from_db()
        self.assertEqual(b.status, Booking.Status.PARTIAL)
        bought = StockLedger.objects.filter(
            product=self.sheet, reason=StockLedger.Reason.RAW_PURCHASE,
        ).aggregate(s=Sum("delta_units"))["s"]
        self.assertEqual(bought, Decimal("319.800"))

    def test_purchase_invoice_splits_across_open_bookings(self):
        from django.db.models import Sum
        from .models import Booking, PurchaseLine, StockLedger

        supplier = Party.objects.create(
            name="Mill Split", party_type="supplier", state_code="07",
        )
        first = Booking.create_reserved(
            party=supplier, kind=Booking.Kind.PURCHASE,
            lines=[{"product_id": self.sheet.pk, "qty": "400", "rate": "10"}],
        )
        second = Booking.create_reserved(
            party=supplier, kind=Booking.Kind.PURCHASE,
            lines=[{"product_id": self.sheet.pk, "qty": "500", "rate": "11"}],
        )
        self.client.force_login(self.user)
        r = self.client.post("/purchases/new/", {
            "party": supplier.pk,
            "purchase_date": "2026-09-20",
            "gst_percent": "0",
            "tax_amount": "0",
            "lines-TOTAL_FORMS": "1",
            "lines-INITIAL_FORMS": "0",
            "lines-MIN_NUM_FORMS": "0",
            "lines-MAX_NUM_FORMS": "1000",
            "lines-0-product": str(self.sheet.pk),
            "lines-0-qty": "900",
            "lines-0-rate": "10",
            "lines-0-discount_percent": "0",
            "lines-0-gst_percent": "0",
            "charges-TOTAL_FORMS": "0",
            "charges-INITIAL_FORMS": "0",
            "charges-MIN_NUM_FORMS": "0",
            "charges-MAX_NUM_FORMS": "1000",
        })
        self.assertEqual(r.status_code, 302, r.content[:800])
        lines = list(PurchaseLine.objects.order_by("id"))
        self.assertEqual([ln.qty for ln in lines], [
            Decimal("400.000"), Decimal("500.000"),
        ])
        self.assertEqual(lines[0].booking_line_id, first.lines.get().pk)
        self.assertEqual(lines[1].booking_line_id, second.lines.get().pk)
        self.assertEqual(first.lines.get().remaining_qty(), Decimal("0"))
        self.assertEqual(second.lines.get().remaining_qty(), Decimal("0"))
        first.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual(first.status, Booking.Status.FULFILLED)
        self.assertEqual(second.status, Booking.Status.FULFILLED)
        # setUp already posted 10 NOS of production. Split must not double the buy.
        net = StockLedger.objects.filter(product=self.sheet).aggregate(
            s=Sum("delta_units"),
        )["s"]
        self.assertEqual(net, Decimal("910.000"))

    def test_purchase_invoice_spot_past_booking_refuses_when_none_open(self):
        from .models import Booking, Purchase, PurchaseLine

        supplier = Party.objects.create(
            name="Mill Cap", party_type="supplier", state_code="07",
        )
        Booking.create_reserved(
            party=supplier, kind=Booking.Kind.PURCHASE,
            lines=[{"product_id": self.sheet.pk, "qty": "100", "rate": "10"}],
        )
        self.client.force_login(self.user)

        def post(qty):
            return self.client.post("/purchases/new/", {
                "party": supplier.pk,
                "purchase_date": "2026-09-20",
                "gst_percent": "0",
                "tax_amount": "0",
                "lines-TOTAL_FORMS": "1",
                "lines-INITIAL_FORMS": "0",
                "lines-MIN_NUM_FORMS": "0",
                "lines-MAX_NUM_FORMS": "1000",
                "lines-0-product": str(self.sheet.pk),
                "lines-0-qty": qty,
                "lines-0-rate": "10",
                "lines-0-discount_percent": "0",
                "lines-0-gst_percent": "0",
                "charges-TOTAL_FORMS": "0",
                "charges-INITIAL_FORMS": "0",
                "charges-MIN_NUM_FORMS": "0",
                "charges-MAX_NUM_FORMS": "1000",
            })

        # Short booking: 100 draws the PO, the extra 50 saves as a spot line.
        self.assertEqual(post("150").status_code, 302)
        lines = list(PurchaseLine.objects.order_by("id"))
        self.assertEqual([ln.qty for ln in lines], [Decimal("100.000"), Decimal("50.000")])
        self.assertIsNotNone(lines[0].booking_line_id)
        self.assertIsNone(lines[1].booking_line_id)
        r = post("1")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "no open purchase booking left")
        self.assertEqual(Purchase.objects.count(), 1)

    def test_purchase_invoice_modify_after_booking_fulfilled(self):
        from .models import Booking, Purchase, PurchaseLine

        supplier = Party.objects.create(
            name="Mill Edit", party_type="supplier", state_code="07",
        )
        booking = Booking.create_reserved(
            party=supplier, kind=Booking.Kind.PURCHASE,
            lines=[{"product_id": self.sheet.pk, "qty": "100", "rate": "10"}],
        )
        self.client.force_login(self.user)
        base = {
            "party": supplier.pk,
            "purchase_date": "2026-09-20",
            "gst_percent": "0",
            "tax_amount": "0",
            "lines-TOTAL_FORMS": "1",
            "lines-MIN_NUM_FORMS": "0",
            "lines-MAX_NUM_FORMS": "1000",
            "lines-0-product": str(self.sheet.pk),
            "lines-0-qty": "100",
            "lines-0-rate": "10",
            "lines-0-discount_percent": "0",
            "lines-0-gst_percent": "0",
            "charges-TOTAL_FORMS": "0",
            "charges-INITIAL_FORMS": "0",
            "charges-MIN_NUM_FORMS": "0",
            "charges-MAX_NUM_FORMS": "1000",
        }
        r = self.client.post("/purchases/new/", {**base, "lines-INITIAL_FORMS": "0"})
        self.assertEqual(r.status_code, 302)
        booking.refresh_from_db()
        self.assertEqual(booking.status, Booking.Status.FULFILLED)
        purchase = Purchase.objects.get()
        line = PurchaseLine.objects.get()
        r = self.client.post(f"/purchases/{purchase.pk}/?mode=edit", {
            **base,
            "lines-INITIAL_FORMS": "1",
            "lines-0-id": str(line.pk),
            "lines-0-booking_line": str(line.booking_line_id),
            "lines-0-rate": "11",
        })
        self.assertEqual(r.status_code, 302, r.content[:800])
        line.refresh_from_db()
        self.assertEqual(line.rate, Decimal("11.00"))
        self.assertEqual(booking.lines.get().remaining_qty(), Decimal("0"))
        booking.refresh_from_db()
        self.assertEqual(booking.status, Booking.Status.FULFILLED)

    def test_voucher_past_booking_grows_booking_only_when_agreed(self):
        import json
        from .models import Bill, Booking, Purchase

        cases = [
            ("purchase", Booking.Kind.PURCHASE, Party.Type.SUPPLIER, "/purchases/", Purchase),
            ("sale", Booking.Kind.SALE, Party.Type.CUSTOMER, "/bills/", Bill),
        ]
        self.client.force_login(self.user)
        for side, kind, ptype, root, model in cases:
            with self.subTest(side=side):
                party = Party.objects.create(
                    name=f"Grow {side}", party_type=ptype, state_code="07",
                )
                booking = Booking.create_reserved(
                    party=party, kind=kind,
                    lines=[{"product_id": self.sheet.pk, "qty": "100", "rate": "10"}],
                )
                bl = booking.lines.get()
                r = self._note_post(
                    f"{root}new/?kind=invoice", party, self.sheet, "100", "10", bl.pk,
                    kind="invoice", side=side,
                    extra={"sale": Bill.SALE_FINISHED} if side == "sale" else None,
                )
                self.assertEqual(r.status_code, 302, r.content[:800])
                voucher = model.objects.filter(party=party).get()
                line = voucher.lines.get()
                url = f"{root}{voucher.pk}/?mode=edit"

                r = self._note_post(
                    url, party, self.sheet, "105", "10", bl.pk,
                    kind="invoice", side=side, line_id=str(line.pk),
                )
                self.assertEqual(r.status_code, 200)
                self.assertContains(r, "exceeds remaining")
                bl.refresh_from_db()
                self.assertEqual(bl.qty, Decimal("100.000"))

                r = self._note_post(
                    url, party, self.sheet, "105", "10", bl.pk,
                    kind="invoice", side=side, line_id=str(line.pk),
                    extra={"booking_extend": json.dumps({str(bl.pk): "50"})},
                )
                self.assertEqual(r.status_code, 302, r.content[:800])
                bl.refresh_from_db()
                self.assertEqual(bl.qty, Decimal("105.000"))
                self.assertEqual(bl.remaining_qty(), Decimal("0"))

                r = self._note_post(
                    url, party, self.sheet, "105", "10", bl.pk,
                    kind="invoice", side=side, line_id=str(line.pk),
                    extra={"booking_extend": json.dumps({str(bl.pk): "5"})},
                )
                self.assertEqual(r.status_code, 302, r.content[:800])
                bl.refresh_from_db()
                self.assertEqual(bl.qty, Decimal("105.000"))

    def test_standing_lists_fulfilled_booking_as_extend_target(self):
        from django.urls import reverse
        from .models import Booking

        supplier = Party.objects.create(
            name="Mill Target", party_type="supplier", state_code="07",
        )
        booking = Booking.create_reserved(
            party=supplier, kind=Booking.Kind.PURCHASE,
            lines=[{"product_id": self.sheet.pk, "qty": "100", "rate": "10"}],
        )
        bl = booking.lines.get()
        self.client.force_login(self.user)
        r = self._note_post(
            "/purchases/new/?kind=invoice", supplier, self.sheet, "100", "10", bl.pk,
            kind="invoice", side="purchase",
        )
        self.assertEqual(r.status_code, 302, r.content[:800])
        data = self.client.get(reverse("booking-standing"), {
            "party_id": supplier.pk, "kind": "purchase",
        }).json()
        self.assertEqual(data["bookings"], [])
        target = data["targets"][0]
        self.assertEqual(target["id"], bl.pk)
        self.assertTrue(target["newest"])
        self.assertEqual(Decimal(str(target["remaining"])), Decimal("0"))

    def test_supplier_balances_keep_last_rate_after_cancel(self):
        from .models import Booking

        supplier = Party.objects.create(
            name="Mill Cancel", party_type="supplier",
            state_code="27", gstin="27HHHHH7777H1Z7",
        )
        b = Booking.create_reserved(
            party=supplier, kind=Booking.Kind.PURCHASE,
            lines=[{"product_id": self.sheet.pk, "qty": "40", "rate": "18.50"}],
        )
        b.cancel_booking()
        balance = Booking.supplier_material_balances(
            supplier.pk, [self.sheet.pk],
        )[self.sheet.pk]
        self.assertEqual(balance["remaining"], Decimal("0.000"))
        self.assertEqual(balance["last_rate"], Decimal("18.50"))
        self.assertEqual(balance["average_rate"], Decimal("18.50"))

    def test_booking_ids_print_and_ledger(self):
        from django.urls import reverse
        from .models import Booking

        sale = Booking.create_reserved(
            party=self.customer,
            lines=[{"product_id": self.sheet.pk, "qty": "2", "rate": "35"}],
        )
        self.assertRegex(sale.booking_no, r"^BK\d{8}$")
        self.assertEqual(sale.document_title, "Booking Order")
        self.assertEqual(sale.id_label, "Booking ID")
        sale2 = Booking.create_reserved(
            party=self.customer,
            lines=[{"product_id": self.sheet.pk, "qty": "1", "rate": "35"}],
        )
        self.assertEqual(int(sale2.booking_no[-4:]), int(sale.booking_no[-4:]) + 1)

        supplier = Party.objects.create(
            name="Mill2", party_type="supplier", state_code="27", gstin="27HHHHH7777H1Z5",
        )
        po = Booking.create_reserved(
            party=supplier, kind=Booking.Kind.PURCHASE,
            lines=[{"product_id": self.sheet.pk, "qty": "9", "rate": "12"}],
        )
        self.assertRegex(po.booking_no, r"^PO\d{8}$")
        self.assertEqual(po.document_title, "Purchase Order")
        self.assertEqual(po.id_label, "Order ID")
        self.assertEqual(po.lines.get().amount, Decimal("108.00"))
        self.assertNotEqual(sale.booking_no[:2], po.booking_no[:2])

        self.client.force_login(self.user)
        start = self.client.get(reverse("booking-new"))
        self.assertContains(start, "Booking ID")
        self.assertContains(start, Booking.next_booking_no(Booking.Kind.SALE))
        self.assertNotContains(start, "Who is being booked?")
        sup_form = self.client.get(reverse("booking-new"), {"kind": "purchase"})
        self.assertContains(sup_form, "Order ID")
        self.assertContains(sup_form, Booking.next_booking_no(Booking.Kind.PURCHASE))

        sale_print = self.client.get(reverse("booking-print", args=[sale.pk]))
        self.assertEqual(sale_print.status_code, 200)
        self.assertContains(sale_print, "BOOKING ORDER")
        self.assertContains(sale_print, sale.booking_no)
        self.assertContains(sale_print, "Customer")

        po_print = self.client.get(reverse("booking-print", args=[po.pk]))
        self.assertContains(po_print, "PURCHASE ORDER")
        self.assertContains(po_print, po.booking_no)

        ledger = self.client.get(reverse("report-booking-ledger"))
        self.assertEqual(ledger.status_code, 200)
        self.assertContains(ledger, "Party Wise")
        self.assertContains(ledger, "Product Wise")
        self.assertContains(ledger, "Age Analysis")
        csv_resp = self.client.get(reverse("report-booking-ledger"), {"csv": "1"})
        self.assertEqual(csv_resp.status_code, 200)
        self.assertIn("left", csv_resp.content.decode())
        product_page = self.client.get(reverse("report-booking-product"))
        self.assertEqual(product_page.status_code, 200)
        age_page = self.client.get(reverse("report-booking-age"))
        self.assertEqual(age_page.status_code, 200)

    def test_supplier_booking_ledger_lists_purchase_orders(self):
        from datetime import date
        from django.urls import reverse

        from .models import Booking

        supplier = Party.objects.create(
            name="AMT 16 NO.", party_type="supplier", state_code="07",
        )
        po = Booking.create_reserved(
            party=supplier, kind=Booking.Kind.PURCHASE,
            lines=[{"product_id": self.sheet.pk, "qty": "500", "rate": "1495"}],
        )
        bl = po.lines.get()
        purchase = Purchase.objects.create(
            party=supplier, purchase_date=date(2026, 9, 20), supplier_bill_no="11",
        )
        PurchaseLine.objects.create(
            purchase=purchase, product=self.sheet, qty=Decimal("200"),
            rate=Decimal("1495"), booking_line=bl,
        )
        note = Purchase.objects.create(
            party=supplier, purchase_date=date(2026, 9, 21),
            doc_type=Purchase.DocType.DEBIT_NOTE, supplier_bill_no="DN",
        )
        PurchaseLine.objects.create(
            purchase=note, product=self.sheet, qty=Decimal("40"),
            rate=Decimal("1495"), booking_line=bl,
        )
        self.client.force_login(self.user)
        page = self.client.get(reverse("report-booking-ledger"), {
            "side": "supplier", "party": supplier.pk, "all": "1",
        })
        self.assertEqual(page.status_code, 200)
        body = page.content.decode()
        self.assertIn("Supplier Party Wise", body)
        self.assertIn(po.booking_no, body)
        self.assertIn("500.000", body)
        self.assertIn("200.000", body)
        self.assertIn("300.000", body)
        self.assertIn("Purchase 11", body)
        self.assertNotIn("Purchase DN", body)
        customer = self.client.get(reverse("report-booking-ledger"), {"all": "1"})
        self.assertNotIn(po.booking_no, customer.content.decode())

    def _note_post(self, url, party, product, qty, rate, booking_line_id, *, kind, side, line_id="", extra=None):
        """POST a debit or credit note that tries to name a booking line."""
        if side == "purchase":
            data = {
                "kind": kind,
                "party": party.pk,
                "purchase_date": "2026-10-02",
                "gst_percent": "0",
                "tax_amount": "0",
                "lines-TOTAL_FORMS": "1",
                "lines-INITIAL_FORMS": "1" if line_id else "0",
                "lines-MIN_NUM_FORMS": "0",
                "lines-MAX_NUM_FORMS": "1000",
                "lines-0-id": line_id,
                "lines-0-product": str(product.pk),
                "lines-0-qty": str(qty),
                "lines-0-rate": str(rate),
                "lines-0-discount_percent": "0",
                "lines-0-gst_percent": "0",
                "lines-0-booking_line": str(booking_line_id),
                "charges-TOTAL_FORMS": "0",
                "charges-INITIAL_FORMS": "0",
                "charges-MIN_NUM_FORMS": "0",
                "charges-MAX_NUM_FORMS": "1000",
            }
        else:
            data = {
                "kind": kind,
                "party": str(party.pk),
                "bill_date": "2026-10-02",
                "bill_no": "",
                "tax_amount": "0",
                "doc_type": Bill.kind_to_doc_type(kind),
                "sales_account": Bill.default_sales_account(kind),
                "apply_round_off": "on",
                "declared_amount": "0",
                "supply_type": "B2B",
                "lines-TOTAL_FORMS": "1",
                "lines-INITIAL_FORMS": "1" if line_id else "0",
                "lines-MIN_NUM_FORMS": "0",
                "lines-MAX_NUM_FORMS": "1000",
                "lines-0-id": line_id,
                "lines-0-description": product.name,
                "lines-0-product": str(product.pk),
                "lines-0-units": str(qty),
                "lines-0-unit_label": "NOS",
                "lines-0-rate": str(rate),
                "lines-0-discount_percent": "0",
                "lines-0-gst_percent": "0",
                "lines-0-hsn_code": "",
                "lines-0-sort_order": "0",
                "lines-0-components": "[]",
                "lines-0-rate_calc": "",
                "lines-0-booking_line": str(booking_line_id),
                "charges-TOTAL_FORMS": "0",
                "charges-INITIAL_FORMS": "0",
                "charges-MIN_NUM_FORMS": "0",
                "charges-MAX_NUM_FORMS": "1000",
            }
        if extra:
            data.update(extra)
        return self.client.post(url, data)

    def test_debit_note_does_not_touch_booking_ledger(self):
        """Debit note adjusts stock and the supplier ledger, never the PO."""
        from django.db.models import Sum
        from .models import Booking, Purchase, PurchaseLine, StockLedger

        supplier = Party.objects.create(
            name="AMT 16 NO.", party_type="supplier", state_code="07",
        )
        b = Booking.create_reserved(
            party=supplier, kind=Booking.Kind.PURCHASE,
            lines=[{"product_id": self.sheet.pk, "qty": "500", "rate": "1495"}],
        )
        bl = b.lines.get()
        before = self.sheet.on_hand
        self.client.force_login(self.user)
        page = self.client.get("/purchases/new/?kind=debit")
        self.assertContains(page, "const LINKS_BOOKINGS = false")
        r = self._note_post(
            "/purchases/new/?kind=debit", supplier, self.sheet, "40", "1495", bl.pk,
            kind="debit", side="purchase",
        )
        self.assertEqual(r.status_code, 302, r.content[:800])
        note = Purchase.objects.get()
        self.assertEqual(note.doc_type, Purchase.DocType.DEBIT_NOTE)
        line = note.lines.get()
        self.assertIsNone(line.booking_line_id)
        bl.refresh_from_db()
        b.refresh_from_db()
        self.assertEqual(bl.remaining_qty(), Decimal("500"))
        self.assertEqual(b.status, Booking.Status.CONFIRMED)
        self.assertEqual(self.sheet.on_hand, before - Decimal("40"))
        self.assertTrue(
            StockLedger.objects.filter(reason=StockLedger.Reason.PURCHASE_RETURN).exists()
        )
        self.assertTrue(any(row["debit"] == note.grand_total for row in supplier.ledger_rows()))

        # Edit and delete must leave the booking where it was.
        edit = self._note_post(
            f"/purchases/{note.pk}/?mode=edit", supplier, self.sheet, "40", "1495", bl.pk,
            kind="debit", side="purchase", line_id=str(line.pk),
        )
        self.assertEqual(edit.status_code, 302, edit.content[:800])
        self.assertEqual(PurchaseLine.objects.get().booking_line_id, None)
        bl.refresh_from_db()
        b.refresh_from_db()
        self.assertEqual(bl.remaining_qty(), Decimal("500"))
        self.assertEqual(b.status, Booking.Status.CONFIRMED)
        note.delete()
        bl.refresh_from_db()
        b.refresh_from_db()
        self.assertEqual(bl.remaining_qty(), Decimal("500"))
        self.assertEqual(b.status, Booking.Status.CONFIRMED)
        self.assertEqual(
            StockLedger.objects.filter(product=self.sheet).aggregate(s=Sum("delta_units"))["s"],
            before,
        )

    def test_debit_note_against_purchase_returns_qty_to_booking(self):
        """Debit note against a purchase puts qty back on the lot that purchase drew."""
        from django.urls import reverse
        from .models import Booking, Purchase, PurchaseLine

        supplier = Party.objects.create(
            name="PNDY 16 NO.", party_type="supplier", state_code="07",
        )
        b = Booking.create_reserved(
            party=supplier, kind=Booking.Kind.PURCHASE,
            lines=[{"product_id": self.sheet.pk, "qty": "100", "rate": "1495"}],
        )
        bl = b.lines.get()
        invoice = Purchase.objects.create(party=supplier, supplier_bill_no="INV1")
        PurchaseLine.objects.create(
            purchase=invoice, product=self.sheet, qty=Decimal("100"),
            rate=Decimal("1495"), booking_line=bl,
        )
        Booking.refresh_status_ids([b.pk])
        b.refresh_from_db()
        self.assertEqual(b.status, Booking.Status.FULFILLED)

        self.client.force_login(self.user)
        r = self._note_post(
            "/purchases/new/?kind=debit", supplier, self.sheet, "30", "1500", "",
            kind="debit", side="purchase",
            extra={"against_purchase": str(invoice.pk), "supplier_bill_no": "DN1"},
        )
        self.assertEqual(r.status_code, 302, r.content[:800])
        note = Purchase.objects.get(doc_type=Purchase.DocType.DEBIT_NOTE)
        line = note.lines.get()
        self.assertEqual(line.booking_line_id, bl.pk)
        self.assertEqual(line.rate, Decimal("1500"))  # typed rate kept
        self.assertEqual(bl.remaining_qty(), Decimal("30"))
        self.assertEqual(Booking.purchase_drawn_map([self.sheet.pk])[self.sheet.pk], Decimal("70"))
        b.refresh_from_db()
        self.assertEqual(b.status, Booking.Status.PARTIAL)

        page = self.client.get(reverse("report-booking-ledger"), {
            "side": "supplier", "party": supplier.pk, "all": "1",
        })
        self.assertContains(page, "Debit Note DN1")
        self.assertContains(page, "-30.000")

        # Second note past what the invoice drew: only 70 goes back, 10 stays loose.
        r = self._note_post(
            "/purchases/new/?kind=debit", supplier, self.sheet, "80", "1500", "",
            kind="debit", side="purchase",
            extra={"against_purchase": str(invoice.pk), "supplier_bill_no": "DN2"},
        )
        self.assertEqual(r.status_code, 302, r.content[:800])
        second = Purchase.objects.get(supplier_bill_no="DN2")
        self.assertEqual(
            sorted((ln.qty, ln.booking_line_id) for ln in second.lines.all()),
            [(Decimal("10"), None), (Decimal("70"), bl.pk)],
        )
        self.assertEqual(bl.remaining_qty(), Decimal("100"))
        b.refresh_from_db()
        self.assertEqual(b.status, Booking.Status.CONFIRMED)

        note.delete()
        self.assertEqual(bl.remaining_qty(), Decimal("70"))
        b.refresh_from_db()
        self.assertEqual(b.status, Booking.Status.PARTIAL)

    def test_credit_note_does_not_touch_booking_ledger(self):
        """Credit note returns stock and credits the customer. Booking qty stays."""
        from .models import Bill, Booking, StockLedger

        b = Booking.create_reserved(
            party=self.customer, kind=Booking.Kind.SALE,
            lines=[{"product_id": self.sheet.pk, "qty": "6", "rate": "100"}],
        )
        bl = b.lines.get()
        before = self.sheet.on_hand
        self.client.force_login(self.user)
        page = self.client.get("/bills/new/?kind=credit&source=blank")
        self.assertContains(page, "const LINKS_BOOKINGS = false")
        r = self._note_post(
            "/bills/new/?kind=credit&source=blank", self.customer, self.sheet, "2", "100", bl.pk,
            kind="credit", side="sale",
        )
        self.assertEqual(r.status_code, 302, r.content[:800])
        note = Bill.objects.get()
        self.assertEqual(note.doc_type, Bill.DocType.CREDIT_NOTE)
        self.assertIsNone(note.lines.get().booking_line_id)
        bl.refresh_from_db()
        b.refresh_from_db()
        self.assertEqual(bl.remaining_qty(), Decimal("6"))
        self.assertEqual(b.status, Booking.Status.CONFIRMED)
        self.assertEqual(self.sheet.on_hand, before + Decimal("2"))
        self.assertTrue(
            StockLedger.objects.filter(bill=note, reason=StockLedger.Reason.SALES_RETURN).exists()
        )
        self.assertTrue(any(row["credit"] == note.grand_total for row in self.customer.ledger_rows()))
        note.delete()
        bl.refresh_from_db()
        b.refresh_from_db()
        self.assertEqual(bl.remaining_qty(), Decimal("6"))
        self.assertEqual(b.status, Booking.Status.CONFIRMED)
        self.assertEqual(self.sheet.on_hand, before)

    def test_full_credit_note_restores_booking_at_booked_rate(self):
        """Full return puts qty back on the booking the original bill drew."""
        from .models import Bill, BillLine, Booking

        b = Booking.create_reserved(
            party=self.customer, kind=Booking.Kind.SALE,
            lines=[{"product_id": self.sheet.pk, "qty": "6", "rate": "125"}],
        )
        bl = b.lines.get()
        inv = Bill.objects.create(party=self.customer, doc_type=Bill.DocType.INVOICE)
        BillLine.objects.create(
            bill=inv, product=self.sheet, description=self.sheet.name,
            units=Decimal("2"), rate=Decimal("80"), booking_line=bl,
        )
        self.assertEqual(bl.remaining_qty(), Decimal("4"))
        before = self.sheet.on_hand
        self.client.force_login(self.user)
        over = self._note_post(
            "/bills/new/?kind=credit&source=blank", self.customer, self.sheet, "5", "10", "",
            kind="credit", side="sale",
            extra={"against_bill": str(inv.pk), "reel_return": "full"},
        )
        self.assertEqual(over.status_code, 200, over.content[:800])
        self.assertContains(over, "exceeds")
        self.assertEqual(bl.remaining_qty(), Decimal("4"))
        self.assertEqual(self.sheet.on_hand, before)

        empty = self._note_post(
            "/bills/new/?kind=credit&source=blank", self.customer, self.sheet, "2", "10", bl.pk,
            kind="credit", side="sale",
            extra={"against_bill": str(inv.pk), "reel_return": "empty"},
        )
        self.assertEqual(empty.status_code, 200, empty.content[:800])
        self.assertContains(empty, "empty reel")
        self.assertEqual(bl.remaining_qty(), Decimal("4"))
        self.assertEqual(self.sheet.on_hand, before)

        r = self._note_post(
            "/bills/new/?kind=credit&source=blank", self.customer, self.sheet, "2", "10", "",
            kind="credit", side="sale",
            extra={"against_bill": str(inv.pk), "reel_return": "full"},
        )
        self.assertEqual(r.status_code, 302, r.content[:800])
        note = Bill.objects.get(doc_type=Bill.DocType.CREDIT_NOTE)
        line = note.lines.get()
        self.assertEqual(line.booking_line_id, bl.pk)
        self.assertEqual(line.rate, Decimal("125"))
        self.assertEqual(line.product_id, self.sheet.pk)
        bl.refresh_from_db()
        self.assertEqual(bl.remaining_qty(), Decimal("6"))
        self.assertEqual(self.sheet.on_hand, before + Decimal("2"))
        note.delete()
        self.assertEqual(bl.remaining_qty(), Decimal("4"))
        self.assertEqual(self.sheet.on_hand, before)

    def test_credit_note_save_uses_bill_rate_when_panel_rate_is_zero(self):
        """A zero mill snapshot must not roll the credit note back.

        The rate panel posts rod/drawing/bunching at 0. That used to replace
        the bill rate, the voucher total became zero, and Save discarded the note.
        """
        import json

        from .models import Bill, BillLine

        inv = Bill.objects.create(party=self.customer, doc_type=Bill.DocType.INVOICE)
        BillLine.objects.create(
            bill=inv, product=self.sheet, description=self.sheet.name,
            units=Decimal("3"), rate=Decimal("1401"),
        )
        self.client.force_login(self.user)
        page = self.client.get("/bills/new/?kind=credit&source=blank")
        self.assertContains(page, "1401")
        r = self._note_post(
            "/bills/new/?kind=credit&source=blank", self.customer, self.sheet, "2", "0", "",
            kind="credit", side="sale",
            extra={
                "against_bill": str(inv.pk),
                "reel_return": "full",
                "lines-0-rate_calc": json.dumps({
                    "inputs": {
                        "rod_rate": 0, "drawing": 0, "bunching": 0,
                        "gross_weight": 2, "net_weight": 2,
                    },
                    "results": [
                        {"code": "rod_rate", "kind": "input", "value": 0},
                        {"code": "drawing", "kind": "input", "value": 0},
                        {"code": "bunching", "kind": "input", "value": 0},
                        {"code": "rate", "kind": "result", "is_rate": True, "value": 0},
                    ],
                }),
            },
        )
        self.assertEqual(r.status_code, 302, r.content[:800])
        note = Bill.objects.get(doc_type=Bill.DocType.CREDIT_NOTE)
        line = note.lines.get()
        self.assertEqual(line.rate, Decimal("1401"))
        self.assertEqual(note.grand_total, Decimal("2802"))
        self.assertEqual(line.rate_calc["inputs"]["rod_rate"], 1401.0)

    def test_sales_debit_note_does_not_touch_booking_ledger(self):
        from .models import Bill, Booking

        b = Booking.create_reserved(
            party=self.customer, kind=Booking.Kind.SALE,
            lines=[{"product_id": self.sheet.pk, "qty": "4", "rate": "80"}],
        )
        bl = b.lines.get()
        before = self.sheet.on_hand
        self.client.force_login(self.user)
        r = self._note_post(
            "/bills/new/?kind=debit&source=blank", self.customer, self.sheet, "1", "80", bl.pk,
            kind="debit", side="sale",
        )
        self.assertEqual(r.status_code, 302, r.content[:800])
        note = Bill.objects.get()
        self.assertEqual(note.doc_type, Bill.DocType.DEBIT_NOTE)
        self.assertIsNone(note.lines.get().booking_line_id)
        bl.refresh_from_db()
        b.refresh_from_db()
        self.assertEqual(bl.remaining_qty(), Decimal("4"))
        self.assertEqual(b.status, Booking.Status.CONFIRMED)
        self.assertEqual(self.sheet.on_hand, before)
        self.assertTrue(any(row["debit"] == note.grand_total for row in self.customer.ledger_rows()))

    def test_stale_note_link_does_not_reduce_booking_and_detach_clears_it(self):
        """A booking_line forced onto a note (bypassing save) still does not draw."""
        from .models import Booking, Purchase, PurchaseLine

        supplier = Party.objects.create(name="Mill", party_type="supplier", state_code="07")
        b = Booking.create_reserved(
            party=supplier, kind=Booking.Kind.PURCHASE,
            lines=[{"product_id": self.sheet.pk, "qty": "100", "rate": "10"}],
        )
        bl = b.lines.get()
        note = Purchase.objects.create(
            party=supplier, doc_type=Purchase.DocType.DEBIT_NOTE,
        )
        line = PurchaseLine.objects.create(
            purchase=note, product=self.sheet, qty=Decimal("100"), rate=Decimal("10"),
            booking_line=bl,
        )
        line.refresh_from_db()
        self.assertIsNone(line.booking_line_id)
        PurchaseLine.objects.filter(pk=line.pk).update(booking_line_id=bl.pk)
        b.status = Booking.Status.FULFILLED
        b.save(update_fields=["status"])
        self.assertEqual(bl.remaining_qty(), Decimal("100"))
        Booking.detach_note_draws()
        line.refresh_from_db()
        b.refresh_from_db()
        self.assertIsNone(line.booking_line_id)
        self.assertEqual(bl.remaining_qty(), Decimal("100"))
        self.assertEqual(b.status, Booking.Status.CONFIRMED)


@override_settings(REQUIRE_OWNER_2FA=False)
class CustomBookingWorkflowTests(TestCase):
    """Mode marker, optional raw-material/processing capture, conditional print."""

    def setUp(self):
        from django.contrib.auth.models import User
        from .models import StockLedger, EntryMode

        Unit.ensure_standards()
        self.nos = Unit.objects.get(code="NOS")
        CompanyProfile.objects.create(name="ORFLAX", gstin="27AAAAA0000A1Z5", state_code="27")
        self.customer = Party.objects.create(
            name="Acme Retail", party_type="customer", state_code="27", gstin="27EEEEE4444E1Z5",
        )
        self.supplier = Party.objects.create(
            name="Mill Co", party_type="supplier", state_code="27", gstin="27HHHHH7777H1Z5",
        )
        self.fg = Product.objects.create(name="Carton", unit=self.nos, sale_rate=Decimal("100"))
        self.raw = Product.objects.create(name="Kraft Paper", unit=self.nos, sale_rate=Decimal("0"))
        StockLedger.objects.create(
            product=self.fg, delta_units=Decimal("50"), delta_kg=Decimal("0"),
            reason=StockLedger.Reason.PRODUCTION, entry_mode=EntryMode.MANUAL,
        )
        self.user = User.objects.create_user("office", password="x", is_superuser=True)

    def test_customer_fg_only_has_no_optional_capture(self):
        from .models import Booking

        b = Booking.create_reserved(
            party=self.customer, mode=Booking.Mode.CUST_FG,
            lines=[{"product_id": self.fg.pk, "qty": "5", "rate": "120"}],
            # materials/processing supplied but must be ignored for this mode:
            materials=[{"product_id": self.raw.pk, "qty": "9", "rate": "4"}],
            processing={"description": "Lam", "cost": "50"},
        )
        self.assertEqual(b.kind, Booking.Kind.SALE)
        self.assertEqual(b.mode, Booking.Mode.CUST_FG)
        self.assertFalse(b.materials.exists())
        self.assertFalse(b.show_raw_material)
        self.assertTrue(b.show_processing)
        self.assertEqual(b.processing_cost, Decimal("50.00"))
        self.assertEqual(b.print_total, Decimal("650.00"))

    def test_customer_full_captures_material_and_processing(self):
        from .models import Booking

        b = Booking.create_reserved(
            party=self.customer, mode=Booking.Mode.CUST_FULL,
            lines=[{"product_id": self.fg.pk, "qty": "10", "rate": "100"}],
            materials=[{"product_id": self.raw.pk, "qty": "20", "rate": "5"}],
            processing={"description": "Lamination", "qty": "10", "rate": "3", "cost": "0"},
        )
        self.assertTrue(b.show_raw_material)
        self.assertEqual(b.raw_material_cost, Decimal("100.00"))
        self.assertTrue(b.show_processing)
        # cost auto-derived from qty*rate when 0 was posted
        self.assertEqual(b.processing_cost, Decimal("30.00"))
        self.assertEqual(b.internal_total_cost, Decimal("130.00"))
        self.assertEqual(b.grand_total, Decimal("1000.00"))
        self.assertEqual(b.expected_margin, Decimal("870.00"))
        # Raw-material capture must NOT leak into the sale overlay.
        self.assertEqual(self.raw.reserved_qty(), Decimal("0"))

    def test_customer_full_blank_optional_rows_are_skipped(self):
        from .models import Booking

        b = Booking.create_reserved(
            party=self.customer, mode=Booking.Mode.CUST_FULL,
            lines=[{"product_id": self.fg.pk, "qty": "2", "rate": "100"}],
            materials=[{"product_id": self.raw.pk, "qty": "0", "rate": "5"}],
            processing={"description": "", "qty": "0", "rate": "0", "cost": "0"},
        )
        self.assertFalse(b.show_raw_material)
        self.assertFalse(b.show_processing)

    def test_customer_raw_only_booking_and_weighted_remaining_average(self):
        from .models import Bill, BillLine, BomLine, Booking

        BomLine.objects.create(
            finished_product=self.fg, raw_material=self.raw, qty_per_unit=Decimal("1"),
        )
        first = Booking.create_reserved(
            party=self.customer, mode=Booking.Mode.CUST_FULL, lines=[],
            materials=[{"product_id": self.raw.pk, "qty": "100", "rate": "10"}],
        )
        self.assertFalse(first.lines.exists())

        bill = Bill.objects.create(party=self.customer)
        line = BillLine.objects.create(
            bill=bill, product=self.fg, description=self.fg.name,
            units=Decimal("90"), rate=Decimal("100"),
        )
        bill.sync_customer_material_usage()
        balance = Booking.customer_material_balances(
            self.customer.pk, [self.raw.pk],
        )[self.raw.pk]
        self.assertEqual(balance["remaining"], Decimal("10.000"))
        self.assertEqual(balance["average_rate"], Decimal("10.00"))
        self.assertEqual(balance["fifo_rate"], Decimal("10.00"))
        self.assertEqual(balance["fifo_qty"], Decimal("10.000"))

        Booking.create_reserved(
            party=self.customer, mode=Booking.Mode.CUST_FULL, lines=[],
            materials=[{"product_id": self.raw.pk, "qty": "100", "rate": "20"}],
        )
        balance = Booking.customer_material_balances(
            self.customer.pk, [self.raw.pk],
        )[self.raw.pk]
        self.assertEqual(balance["remaining"], Decimal("110.000"))
        self.assertEqual(balance["average_rate"], Decimal("19.09"))
        self.assertEqual(balance["last_rate"], Decimal("20.00"))
        self.assertEqual(balance["fifo_rate"], Decimal("10.00"))
        self.assertEqual(balance["fifo_qty"], Decimal("10.000"))

        line.units = Decimal("220")
        line.save()
        bill.sync_customer_material_usage()
        balance = Booking.customer_material_balances(
            self.customer.pk, [self.raw.pk],
        )[self.raw.pk]
        self.assertEqual(balance["remaining"], Decimal("-20.000"))
        # 220 against 200 leaves no leftover lot. Next FIFO is empty until
        # another booking is added (and that new lot is then drawn by the
        # same tight-averaging replay).
        self.assertEqual(balance["fifo_rate"], Decimal("0.00"))
        self.assertEqual(balance["fifo_qty"], Decimal("0.000"))

        Booking.create_reserved(
            party=self.customer, mode=Booking.Mode.CUST_FULL, lines=[],
            materials=[{"product_id": self.raw.pk, "qty": "10", "rate": "30"}],
        )
        balance = Booking.customer_material_balances(
            self.customer.pk, [self.raw.pk],
        )[self.raw.pk]
        self.assertEqual(balance["remaining"], Decimal("-10.000"))
        self.assertEqual(balance["average_rate"], Decimal("30.00"))

        bill.delete()
        balance = Booking.customer_material_balances(
            self.customer.pk, [self.raw.pk],
        )[self.raw.pk]
        self.assertEqual(balance["remaining"], Decimal("210.000"))
        self.assertEqual(balance["fifo_rate"], Decimal("10.00"))
        self.assertEqual(balance["fifo_qty"], Decimal("100.000"))

    def test_fifo_pools_same_rate_then_advances(self):
        from .models import Bill, BillLine, BomLine, Booking

        BomLine.objects.create(
            finished_product=self.fg, raw_material=self.raw, qty_per_unit=Decimal("1"),
        )
        for qty, rate in (("100", "1478"), ("50", "1478"), ("80", "1485")):
            Booking.create_reserved(
                party=self.customer, mode=Booking.Mode.CUST_FULL, lines=[],
                materials=[{"product_id": self.raw.pk, "qty": qty, "rate": rate}],
            )
        balance = Booking.customer_material_balances(
            self.customer.pk, [self.raw.pk],
        )[self.raw.pk]
        self.assertEqual(balance["remaining"], Decimal("230.000"))
        self.assertEqual(balance["fifo_rate"], Decimal("1478.00"))
        self.assertEqual(balance["fifo_qty"], Decimal("150.000"))
        self.assertEqual(balance["last_rate"], Decimal("1485.00"))

        bill = Bill.objects.create(party=self.customer)
        BillLine.objects.create(
            bill=bill, product=self.fg, description=self.fg.name,
            units=Decimal("160"), rate=Decimal("100"),
        )
        bill.sync_customer_material_usage()
        balance = Booking.customer_material_balances(
            self.customer.pk, [self.raw.pk],
        )[self.raw.pk]
        self.assertEqual(balance["remaining"], Decimal("70.000"))
        self.assertEqual(balance["fifo_rate"], Decimal("1485.00"))
        self.assertEqual(balance["fifo_qty"], Decimal("70.000"))

    def test_booking_report_running_columns_after_book_and_bill(self):
        from datetime import date

        from . import booking_reports
        from .models import Bill, BillLine, BomLine, Booking

        BomLine.objects.create(
            finished_product=self.fg, raw_material=self.raw, qty_per_unit=Decimal("1"),
        )
        first = Booking.create_reserved(
            party=self.customer, mode=Booking.Mode.CUST_FULL, lines=[],
            materials=[{"product_id": self.raw.pk, "qty": "100", "rate": "10"}],
        )
        Booking.create_reserved(
            party=self.customer, mode=Booking.Mode.CUST_FULL, lines=[],
            materials=[{"product_id": self.raw.pk, "qty": "100", "rate": "20"}],
        )
        bill = Bill.objects.create(party=self.customer)
        BillLine.objects.create(
            bill=bill, product=self.fg, description=self.fg.name,
            units=Decimal("90"), rate=Decimal("100"),
        )
        bill.sync_customer_material_usage()
        groups = booking_reports.party_groups(
            date(2000, 1, 1), date(2099, 12, 31), party_id=self.customer.pk,
        )
        self.assertEqual(len(groups), 1)
        stmts = groups[0]["statements"]
        self.assertEqual(len(stmts), 2)
        self.assertEqual(stmts[0]["doc"], first.booking_no)
        self.assertEqual(stmts[0]["qty"], Decimal("100.000"))
        self.assertEqual(stmts[0]["rate"], Decimal("10.00"))
        self.assertEqual(len(stmts[0]["draws"]), 1)
        self.assertEqual(stmts[0]["draws"][0]["qty"], Decimal("90.000"))
        self.assertEqual(stmts[0]["draws"][0]["remaining"], Decimal("10.000"))
        self.assertEqual(stmts[1]["qty"], Decimal("100.000"))
        self.assertEqual(stmts[1]["rate"], Decimal("20.00"))
        self.assertEqual(stmts[1]["draws"], [])
        self.assertEqual(stmts[1]["remaining"], Decimal("100.000"))
        self.assertEqual(groups[0]["closing"]["remaining"], Decimal("110.000"))

        from django.urls import reverse
        self.client.force_login(self.user)
        page = self.client.get(reverse("report-booking-ledger"), {
            "party": self.customer.pk, "all": "1",
        })
        self.assertContains(
            page,
            f"<b>{first.booking_no}</b></a> {first.booking_date.strftime('%d/%m/%Y')}",
            html=False,
        )

        labels, age, *_rest = booking_reports.age_rows(
            date(2099, 12, 31), (7, 14, 21, 28), party_id=self.customer.pk,
        )
        self.assertEqual(labels, ["1 - 7", "8 - 14", "15 - 21", "22 - 28", "Or More"])
        self.assertEqual(age[0]["total"], Decimal("110.000"))
        self.assertEqual(age[0]["last_qty"], Decimal("100.000"))
        self.assertEqual(age[0]["cells"][-1], Decimal("110.000"))

    def test_overdraw_replay_consumes_later_booking_and_stays_on_one_engine(self):
        """Tight averaging: a bill that overdrew the then-open lot still
        consumes the next booking once that booking exists. Ledger, balances,
        and standing lots must all show the same leftover — this is the
        1486-is-over / ledger-still-shows-1000 bug."""
        from datetime import date

        from . import booking_reports
        from .models import Bill, BillLine, BomLine, Booking

        BomLine.objects.create(
            finished_product=self.fg, raw_material=self.raw, qty_per_unit=Decimal("1"),
        )
        first = Booking.create_reserved(
            party=self.customer, mode=Booking.Mode.CUST_FULL, lines=[],
            materials=[{"product_id": self.raw.pk, "qty": "100", "rate": "10"}],
        )
        bill = Bill.objects.create(party=self.customer)
        BillLine.objects.create(
            bill=bill, product=self.fg, description=self.fg.name,
            units=Decimal("150"), rate=Decimal("100"),
        )
        bill.sync_customer_material_usage()

        balance = Booking.customer_material_balances(
            self.customer.pk, [self.raw.pk],
        )[self.raw.pk]
        self.assertEqual(balance["remaining"], Decimal("-50.000"))
        self.assertEqual(balance["fifo_qty"], Decimal("0.000"))

        second = Booking.create_reserved(
            party=self.customer, mode=Booking.Mode.CUST_FULL, lines=[],
            materials=[{"product_id": self.raw.pk, "qty": "80", "rate": "20"}],
        )
        balance = Booking.customer_material_balances(
            self.customer.pk, [self.raw.pk],
        )[self.raw.pk]
        self.assertEqual(balance["remaining"], Decimal("30.000"))
        self.assertEqual(balance["fifo_qty"], Decimal("30.000"))
        self.assertEqual(balance["fifo_rate"], Decimal("20.00"))

        lots = Booking.remaining_material_lots(self.customer.pk)
        self.assertEqual(len(lots), 1)
        self.assertEqual(lots[0]["booking_no"], second.booking_no)
        self.assertEqual(lots[0]["remaining"], Decimal("30.000"))
        self.assertEqual(lots[0]["booked_rate"], Decimal("20.00"))

        groups = booking_reports.party_groups(
            date(2000, 1, 1), date(2099, 12, 31), party_id=self.customer.pk,
        )
        stmts = groups[0]["statements"]
        first_stmt = next(s for s in stmts if s["doc"] == first.booking_no)
        second_stmt = next(s for s in stmts if s["doc"] == second.booking_no)
        self.assertEqual(first_stmt["remaining"], Decimal("0.000"))
        self.assertEqual(first_stmt["draws"][0]["qty"], Decimal("100.000"))
        self.assertEqual(second_stmt["qty"], Decimal("80.000"))
        self.assertEqual(second_stmt["remaining"], Decimal("30.000"))
        self.assertEqual(len(second_stmt["draws"]), 1)
        self.assertEqual(second_stmt["draws"][0]["doc"], bill.bill_no)
        self.assertEqual(second_stmt["draws"][0]["qty"], Decimal("50.000"))

        bill2 = Bill.objects.create(party=self.customer)
        BillLine.objects.create(
            bill=bill2, product=self.fg, description=self.fg.name,
            units=Decimal("30"), rate=Decimal("100"),
        )
        bill2.sync_customer_material_usage()
        groups = booking_reports.party_groups(
            date(2000, 1, 1), date(2099, 12, 31), party_id=self.customer.pk,
        )
        second_stmt = next(
            s for s in groups[0]["statements"] if s["doc"] == second.booking_no
        )
        self.assertEqual(second_stmt["remaining"], Decimal("0.000"))
        self.assertEqual(
            [d["doc"] for d in second_stmt["draws"]],
            [bill.bill_no, bill2.bill_no],
        )
        self.assertEqual(second_stmt["draws"][1]["qty"], Decimal("30.000"))

    def test_early_bill_draws_later_booking_like_1486_to_1481(self):
        """Bill dated before the next copper booking still consumes that
        booking (tight averaging). Ledger must list the bill under 1486/1481
        instead of leaving those lots untouched."""
        from datetime import date, timedelta

        from . import booking_reports
        from .models import Bill, BillLine, BomLine, Booking

        BomLine.objects.create(
            finished_product=self.fg, raw_material=self.raw, qty_per_unit=Decimal("1"),
        )
        day = timezone.localdate()
        Booking.create_reserved(
            party=self.customer, mode=Booking.Mode.CUST_FULL, lines=[],
            materials=[{"product_id": self.raw.pk, "qty": "189.070", "rate": "1469"}],
            booking_date=day - timedelta(days=10),
        )
        later_1486 = Booking.create_reserved(
            party=self.customer, mode=Booking.Mode.CUST_FULL, lines=[],
            materials=[{"product_id": self.raw.pk, "qty": "1000", "rate": "1486"}],
            booking_date=day - timedelta(days=3),
        )
        later_1481 = Booking.create_reserved(
            party=self.customer, mode=Booking.Mode.CUST_FULL, lines=[],
            materials=[{"product_id": self.raw.pk, "qty": "500", "rate": "1481"}],
            booking_date=day,
        )
        bill = Bill.objects.create(party=self.customer, bill_date=day - timedelta(days=7))
        BillLine.objects.create(
            bill=bill, product=self.fg, description=self.fg.name,
            units=Decimal("1351.160"), rate=Decimal("100"),
        )
        bill.sync_customer_material_usage()

        balance = Booking.customer_material_balances(
            self.customer.pk, [self.raw.pk],
        )[self.raw.pk]
        self.assertEqual(balance["remaining"], Decimal("337.910"))
        self.assertEqual(balance["fifo_rate"], Decimal("1481.00"))
        self.assertEqual(balance["fifo_qty"], Decimal("337.910"))

        lots = Booking.remaining_material_lots(self.customer.pk)
        self.assertEqual(lots[0]["booking_no"], later_1481.booking_no)
        self.assertEqual(lots[0]["remaining"], Decimal("337.910"))
        self.assertEqual(lots[0]["booked_rate"], Decimal("1481.00"))

        groups = booking_reports.party_groups(
            date(2000, 1, 1), date(2099, 12, 31), party_id=self.customer.pk,
        )
        stmts = {s["doc"]: s for s in groups[0]["statements"]}
        self.assertEqual(stmts[later_1486.booking_no]["remaining"], Decimal("0.000"))
        self.assertEqual(stmts[later_1486.booking_no]["draws"][0]["qty"], Decimal("1000.000"))
        self.assertEqual(stmts[later_1481.booking_no]["remaining"], Decimal("337.910"))
        self.assertEqual(stmts[later_1481.booking_no]["draws"][0]["qty"], Decimal("162.090"))

    def test_raw_only_print_list_ledger_show_qty_cost_and_rates(self):
        from django.urls import reverse
        from .models import Booking

        b = Booking.create_reserved(
            party=self.customer, mode=Booking.Mode.CUST_FULL, lines=[],
            materials=[{"product_id": self.raw.pk, "qty": "500", "rate": "10"}],
        )
        self.assertEqual(b.print_qty, Decimal("500.000"))
        self.assertEqual(b.print_total, Decimal("5000.00"))
        self.assertEqual(b.product_label, "Kraft Paper")
        self.assertIn("Five Thousand", b.amount_in_words)

        self.client.force_login(self.user)
        slip = self.client.get(reverse("booking-print", args=[b.pk]))
        self.assertEqual(slip.status_code, 200)
        self.assertContains(slip, "Made Using Orflax ERP")
        self.assertContains(slip, "Kraft Paper")
        self.assertContains(slip, "500.000")
        self.assertContains(slip, "10.00")
        self.assertContains(slip, "5000.00")
        self.assertNotContains(slip, "No lines.")

        listing = self.client.get(reverse("booking-list"))
        self.assertContains(listing, "Kraft Paper")
        self.assertContains(listing, "Qty (kg)")
        self.assertContains(listing, "Rate ₹")
        self.assertContains(listing, "500")
        self.assertContains(listing, "10.00")
        self.assertContains(listing, "5000.00")

        ledger = self.client.get(reverse("report-booking-ledger"), {"party": self.customer.pk, "all": "1"})
        self.assertContains(ledger, b.booking_no)
        self.assertContains(ledger, "500")
        self.assertContains(ledger, "@ ₹10.00")
        self.assertContains(ledger, "Qty @ Rate")
        self.assertContains(ledger, ">Left<")
        self.assertNotContains(ledger, "Customer raw-material bookings")
        product_page = self.client.get(reverse("report-booking-product"), {"all": "1"})
        self.assertContains(product_page, "Kraft Paper")
        self.assertContains(product_page, b.booking_no)
        age = self.client.get(reverse("report-booking-age"))
        self.assertContains(age, "Age Analysis")
        self.assertContains(age, "Weekly days")
        self.assertContains(age, "1 - 7")
        self.assertContains(age, "8 - 14")
        self.assertContains(age, "Kraft Paper")

        bal = self.client.get(reverse("booking-material-balances"), {
            "party_id": self.customer.pk, "product_id": self.raw.pk,
        })
        self.assertEqual(bal.status_code, 200)
        row = next(r for r in bal.json()["materials"] if int(r["product_id"]) == self.raw.pk)
        self.assertEqual(Decimal(row["last_rate"]), Decimal("10.00"))
        self.assertEqual(Decimal(row["average_rate"]), Decimal("10.00"))
        self.assertEqual(Decimal(row["remaining"]), Decimal("500.000"))

    def test_cancelled_booking_still_exposes_last_rate(self):
        from .models import Booking

        b = Booking.create_reserved(
            party=self.customer, mode=Booking.Mode.CUST_FULL, lines=[],
            materials=[{"product_id": self.raw.pk, "qty": "500", "rate": "14"}],
        )
        b.cancel_booking()
        balance = Booking.customer_material_balances(
            self.customer.pk, [self.raw.pk],
        )[self.raw.pk]
        self.assertEqual(balance["remaining"], Decimal("0.000"))
        self.assertEqual(balance["last_rate"], Decimal("14.00"))
        self.assertEqual(balance["average_rate"], Decimal("14.00"))

    @override_settings(REQUIRE_OWNER_2FA=False)
    def test_staff_with_bills_can_read_booked_copper(self):
        from django.contrib.auth.models import User
        from django.urls import reverse
        from .models import Booking, UserAccess

        Booking.create_reserved(
            party=self.customer, mode=Booking.Mode.CUST_FULL, lines=[],
            materials=[{"product_id": self.raw.pk, "qty": "500", "rate": "12.50"}],
        )
        clerk = User.objects.create_user("bill-clerk", password="x")
        UserAccess.objects.create(user=clerk, keys=["bills"])
        self.client.force_login(clerk)
        bill = self.client.get("/bills/new/?source=blank")
        self.assertEqual(bill.status_code, 200)
        # The floating booked-copper panel is gone; the Booking column replaces it.
        self.assertNotContains(bill, "This customer's booked copper")
        self.assertNotContains(bill, 'id="bookedCopperHint"')
        self.assertNotContains(bill, 'id="materialBalanceBox"')
        self.assertContains(bill, 'id="eBooking"')
        self.assertContains(bill, 'id="rpBookedCopper"')

        bal = self.client.get(reverse("booking-material-balances"), {
            "party_id": self.customer.pk,
        })
        self.assertEqual(bal.status_code, 200, bal.content)
        row = next(r for r in bal.json()["materials"] if int(r["product_id"]) == self.raw.pk)
        self.assertEqual(Decimal(row["last_rate"]), Decimal("12.50"))
        self.assertEqual(Decimal(row["fifo_rate"]), Decimal("12.50"))
        self.assertEqual(Decimal(row["fifo_qty"]), Decimal("500.000"))
        self.assertEqual(Decimal(row["remaining"]), Decimal("500.000"))

        other = User.objects.create_user("stock-only", password="x")
        UserAccess.objects.create(user=other, keys=["products"])
        self.client.force_login(other)
        denied = self.client.get(reverse("booking-material-balances"), {
            "party_id": self.customer.pk,
        })
        self.assertEqual(denied.status_code, 403)

    def test_standing_lists_remaining_copper_lots(self):
        from django.urls import reverse
        from .models import Bill, BillLine, Booking

        Booking.create_reserved(
            party=self.customer, mode=Booking.Mode.CUST_FULL, lines=[],
            materials=[{"product_id": self.raw.pk, "qty": "80", "rate": "14.50"}],
        )
        self.client.force_login(self.user)
        standing = self.client.get(
            reverse("booking-standing"),
            {"party_id": self.customer.pk, "kind": "sale"},
        )
        self.assertEqual(standing.status_code, 200)
        rows = standing.json()["bookings"]
        self.assertEqual(len(rows), 1)
        lot = rows[0]["lines"][0]
        self.assertEqual(lot["source"], "material")
        self.assertEqual(int(lot["product_id"]), self.raw.pk)
        self.assertEqual(Decimal(lot["remaining"]), Decimal("80"))
        self.assertEqual(Decimal(lot["booked_rate"]), Decimal("14.50"))

        page = self.client.get("/bills/new/?source=blank")
        self.assertContains(page, "apply-mat")
        self.assertContains(page, "applyFifoRate")
        self.assertContains(page, "fifoCopperDraws")

        bal = self.client.get(reverse("booking-material-balances"), {
            "party_id": self.customer.pk,
        })
        row = bal.json()["materials"][0]
        self.assertEqual(Decimal(row["remaining"]), Decimal("80"))

        bill = Bill.objects.create(party=self.customer)
        BillLine.objects.create(
            bill=bill, product=self.raw, description=self.raw.name,
            units=Decimal("30"), rate=Decimal("14.50"),
        )
        bill.sync_customer_material_usage()
        balance = Booking.customer_material_balances(
            self.customer.pk, [self.raw.pk],
        )[self.raw.pk]
        self.assertEqual(balance["remaining"], Decimal("50.000"))

    def test_bill_form_material_balance_is_the_total_not_just_the_oldest_lot(self):
        """Two open bookings on the same raw material: the bill form's 'Qty
        left' must be their sum, not the oldest lot's leftover alone — this
        regressed once (Qty left showed one lot while the true total, and
        every later invoice, ran thousands of kg ahead)."""
        from django.urls import reverse
        from .models import Booking

        Booking.create_reserved(
            party=self.customer, mode=Booking.Mode.CUST_FULL, lines=[],
            materials=[{"product_id": self.raw.pk, "qty": "80", "rate": "14.50"}],
            booking_date=timezone.localdate() - timedelta(days=10),
        )
        Booking.create_reserved(
            party=self.customer, mode=Booking.Mode.CUST_FULL, lines=[],
            materials=[{"product_id": self.raw.pk, "qty": "120", "rate": "16.00"}],
        )
        self.client.force_login(self.user)
        bal = self.client.get(reverse("booking-material-balances"), {
            "party_id": self.customer.pk,
        })
        row = bal.json()["materials"][0]
        self.assertEqual(Decimal(row["remaining"]), Decimal("200"))
        # The oldest lot still backs Apply / the FIFO rate hint — untouched.
        self.assertEqual(Decimal(row["fifo_qty"]), Decimal("80"))
        self.assertEqual(Decimal(row["fifo_rate"]), Decimal("14.50"))

    def test_unsaved_finished_good_reduces_booked_copper_qty_left(self):
        """Qty left on the bill form drops when a no-BOM finished good is
        added, before save. Same FIFO draw as material_need_for_lines."""
        import json
        import subprocess
        from pathlib import Path

        src = Path("core/templates/core/bill_form.html").read_text()
        start = src.index("function materialLotsSnapshot")
        end = src.index("function standingVisibleRows")
        script = """
        function bomRawId(raw){ return String((raw && (raw.raw_id || raw.product_id)) || ""); }
        let STANDING = [{lines: [
          {source: "material", product_id: 1, remaining: 337.91, booked_rate: 1481},
          {source: "material", product_id: 1, remaining: 3662.09, booked_rate: 1500},
        ]}];
        let PRODUCTS = [
          {id: 2, stage: "bare", bom: []},
          {id: 3, bom: [{product_id: 1, qty_per_unit: "1"}]},
          {id: 4, stage: "finished", bom: []},
        ];
        let MATERIAL_BALANCES = {"1": {remaining: 4000, fifo_qty: 337.91, fifo_rate: 1481}};
        let lines = [{DELETE: false, product: 2, units: "337.910"}];
        %s
        const noBom = {
          used: localCopperUsed(1),
          headQty: liveFifoHead(1).qty,
          headRate: liveFifoHead(1).rate,
        };
        lines = [{DELETE: false, product: 3, units: "10"}];
        const bom = localCopperUsed(1);
        lines = [{DELETE: true, product: 2, units: "337.910"}];
        const deleted = localCopperUsed(1);
        lines = [{DELETE: false, product: 4, units: "80"}];
        const finished = localCopperUsed(1);
        console.log(JSON.stringify({noBom, bom, deleted, finished}));
        """ % src[start:end]
        proc = subprocess.run(
            ["node", "-e", script],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        got = json.loads(proc.stdout)
        self.assertAlmostEqual(got["noBom"]["used"], 337.91, places=3)
        self.assertAlmostEqual(got["noBom"]["headQty"], 3662.09, places=2)
        self.assertEqual(got["noBom"]["headRate"], 1500)
        self.assertAlmostEqual(got["bom"], 10, places=3)
        self.assertEqual(got["deleted"], 0)
        self.assertEqual(got["finished"], 0)

    def test_copper_split_snapshot_keeps_slice_weights(self):
        """Each FIFO copper slice must store its own GW/NW, not a null calc."""
        import json
        import subprocess
        from pathlib import Path

        src = Path("core/templates/core/bill_form.html").read_text()
        start = src.index("function sliceMillCalc")
        end = src.index("\nfunction ", start + 1)
        script = """
        const MILL_GW = ["gross_weight", "gross_wt", "gross"];
        const MILL_NW = ["net_weight", "net_wt", "net"];
        function millWeightRows(values){
          return [
            {code: "gross_weight", name: "Gross Weight", kind: "input", value: values.gross_weight},
            {code: "net_weight", name: "Net Weight", kind: "result", is_qty: true, value: values.net_weight},
          ];
        }
        let rp = {
          values: {drawing: 25, bunching: 0, rod_rate: 1520, gross_weight: 200},
          rows: millWeightRows({gross_weight: 200, net_weight: 190}),
        };
        %s
        const a = sliceMillCalc(82.66, [{weight: 9.15}], 1531);
        const b = sliceMillCalc(9.54, [], 1520);
        console.log(JSON.stringify({
          a: {gw: a.inputs.gross_weight, nw: a.inputs.net_weight, rod: a.inputs.rod_rate, draw: a.inputs.drawing},
          b: {gw: b.inputs.gross_weight, nw: b.inputs.net_weight, rod: b.inputs.rod_rate},
        }));
        """ % src[start:end]
        proc = subprocess.run(
            ["node", "-e", script],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        got = json.loads(proc.stdout)
        self.assertAlmostEqual(got["a"]["gw"], 91.81, places=3)
        self.assertAlmostEqual(got["a"]["nw"], 82.66, places=3)
        self.assertEqual(got["a"]["rod"], 1531)
        self.assertEqual(got["a"]["draw"], 25)
        self.assertAlmostEqual(got["b"]["gw"], 9.54, places=3)
        self.assertAlmostEqual(got["b"]["nw"], 9.54, places=3)
        self.assertEqual(got["b"]["rod"], 1520)

    def test_blank_gross_weight_does_not_zero_net(self):
        """Empty GW must not Number('')==0 then subtract packing → NW 0."""
        import json
        import subprocess
        from pathlib import Path

        src = Path("core/templates/core/bill_form.html").read_text()
        start = src.index("function applyPackingNet")
        end = src.index("\nfunction ", start + 1)
        script = """
        const MILL_GW = ["gross_weight"];
        const MILL_NW = ["net_weight"];
        function millRowByCodes(codes){ return {code: codes[0]}; }
        function packTotalKg(){ return 9.15; }
        const rp = {
          values: {gross_weight: "", net_weight: ""},
          rows: [{code: "net_weight", is_qty: true, value: ""}],
        };
        %s
        const out = applyPackingNet();
        console.log(JSON.stringify({
          out,
          nw: rp.values.net_weight,
          qty: rp.qty == null ? null : rp.qty,
        }));
        """ % src[start:end]
        proc = subprocess.run(
            ["node", "-e", script],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        got = json.loads(proc.stdout)
        self.assertIsNone(got["out"])
        self.assertEqual(got["nw"], "")
        self.assertIsNone(got["qty"])

    def test_invoice_zero_leftover_still_needs_a_booking(self):
        """Billing more than what remains booked is fine (the excess bills at
        the typed spot rate — see test_invoice_can_bill_more_than_booked_copper_as_spot).
        What still blocks: once a tracked lot is fully drawn to zero, billing
        that same raw material again with nothing left needs a fresh booking
        first — a picked-the-wrong-product signal, not a split case."""
        from django.urls import reverse
        from .models import Bill, BillLine, BomLine, Booking

        BomLine.objects.create(
            finished_product=self.fg, raw_material=self.raw, qty_per_unit=Decimal("1"),
        )
        Booking.create_reserved(
            party=self.customer, mode=Booking.Mode.CUST_FULL, lines=[],
            materials=[{"product_id": self.raw.pk, "qty": "500", "rate": "1478"}],
        )
        self.client.force_login(self.user)
        data = {
            "party": str(self.customer.pk),
            "bill_date": timezone.localdate().isoformat(),
            "bill_no": "",
            "tax_amount": "0",
            "doc_type": Bill.DocType.INVOICE,
            "kind": "invoice",
            "sales_account": "SALE A/C",
            "apply_round_off": "on",
            "declared_amount": "0",
            "supply_type": "B2B",
            "lines-TOTAL_FORMS": "1",
            "lines-INITIAL_FORMS": "0",
            "lines-MIN_NUM_FORMS": "0",
            "lines-MAX_NUM_FORMS": "1000",
            "charges-TOTAL_FORMS": "0",
            "charges-INITIAL_FORMS": "0",
            "charges-MIN_NUM_FORMS": "0",
            "charges-MAX_NUM_FORMS": "1000",
            "lines-0-description": self.fg.name,
            "lines-0-product": str(self.fg.pk),
            "lines-0-units": "300",
            "lines-0-unit_label": "NOS",
            "lines-0-rate": "1478",
            "lines-0-discount_percent": "0",
            "lines-0-gst_percent": "0",
            "lines-0-hsn_code": "",
            "lines-0-sort_order": "0",
            "lines-0-components": "[]",
            "lines-0-rate_calc": "",
        }
        ok = self.client.post("/bills/new/?kind=invoice&source=blank", data)
        self.assertEqual(ok.status_code, 302, ok.content[:400])
        bill = Bill.objects.get()
        self.assertEqual(bill.lines.get().units, Decimal("300"))
        self.assertEqual(
            Booking.customer_material_balances(self.customer.pk, [self.raw.pk])[self.raw.pk]["remaining"],
            Decimal("200.000"),
        )

        rest = self.client.post("/bills/new/?kind=invoice&source=blank", {
            **data, "lines-0-units": "200",
        })
        self.assertEqual(rest.status_code, 302, rest.content[:400])
        self.assertEqual(
            Booking.customer_material_balances(self.customer.pk, [self.raw.pk])[self.raw.pk]["remaining"],
            Decimal("0.000"),
        )

        gone = self.client.post("/bills/new/?kind=invoice&source=blank", {
            **data, "lines-0-units": "1",
        })
        self.assertEqual(gone.status_code, 200)
        self.assertContains(gone, "Book new raw material")

    def test_invoice_can_bill_more_than_booked_copper_as_spot(self):
        """120 kg booked, bill 200 kg: the 120 draws at the booked rate, the
        remaining 80 bills at whatever rate was typed — no reject, no clamp."""
        from .models import Bill, BomLine, Booking, CustomerMaterialUsage

        BomLine.objects.create(
            finished_product=self.fg, raw_material=self.raw, qty_per_unit=Decimal("1"),
        )
        Booking.create_reserved(
            party=self.customer, mode=Booking.Mode.CUST_FULL, lines=[],
            materials=[{"product_id": self.raw.pk, "qty": "120", "rate": "1441"}],
        )
        self.client.force_login(self.user)
        data = {
            "party": str(self.customer.pk),
            "bill_date": timezone.localdate().isoformat(),
            "bill_no": "",
            "tax_amount": "0",
            "doc_type": Bill.DocType.INVOICE,
            "kind": "invoice",
            "sales_account": "SALE A/C",
            "apply_round_off": "on",
            "declared_amount": "0",
            "supply_type": "B2B",
            "lines-TOTAL_FORMS": "1",
            "lines-INITIAL_FORMS": "0",
            "lines-MIN_NUM_FORMS": "0",
            "lines-MAX_NUM_FORMS": "1000",
            "charges-TOTAL_FORMS": "0",
            "charges-INITIAL_FORMS": "0",
            "charges-MIN_NUM_FORMS": "0",
            "charges-MAX_NUM_FORMS": "1000",
            "lines-0-description": self.fg.name,
            "lines-0-product": str(self.fg.pk),
            "lines-0-units": "200",
            "lines-0-unit_label": "NOS",
            "lines-0-rate": "1600",
            "lines-0-discount_percent": "0",
            "lines-0-gst_percent": "0",
            "lines-0-hsn_code": "",
            "lines-0-sort_order": "0",
            "lines-0-components": "[]",
            "lines-0-rate_calc": "",
        }
        r = self.client.post("/bills/new/?kind=invoice&source=blank", data)
        self.assertEqual(r.status_code, 302, r.content[:400])
        bill = Bill.objects.get()
        self.assertEqual(bill.lines.get().units, Decimal("200"))
        # 120 came from the booked lot; the other 80 has nothing behind it —
        # remaining goes negative on purpose, a visible over-consumption
        # signal rather than a silently floored zero.
        self.assertEqual(
            Booking.customer_material_balances(self.customer.pk, [self.raw.pk])[self.raw.pk]["remaining"],
            Decimal("-80.000"),
        )
        used = CustomerMaterialUsage.objects.filter(bill_line__bill=bill)
        self.assertEqual(sum((u.qty for u in used), Decimal("0")), Decimal("200.0000"))

    def test_copper_invoice_fulfills_booking_when_qty_is_finished(self):
        from .models import Booking

        done = Booking.create_reserved(
            party=self.customer, mode=Booking.Mode.CUST_FULL, lines=[],
            materials=[{"product_id": self.raw.pk, "qty": "120", "rate": "1441"}],
        )
        partial = Booking.create_reserved(
            party=self.customer, mode=Booking.Mode.CUST_FULL, lines=[],
            materials=[{"product_id": self.raw.pk, "qty": "80", "rate": "1500"}],
        )
        self.client.force_login(self.user)

        def post(qty):
            return self.client.post("/bills/new/?kind=invoice&source=blank", {
                "party": str(self.customer.pk),
                "bill_date": timezone.localdate().isoformat(),
                "bill_no": "",
                "tax_amount": "0",
                "doc_type": "INV",
                "kind": "invoice",
                "sales_account": "SALE A/C",
                "apply_round_off": "on",
                "declared_amount": "0",
                "supply_type": "B2B",
                "lines-TOTAL_FORMS": "1",
                "lines-INITIAL_FORMS": "0",
                "lines-MIN_NUM_FORMS": "0",
                "lines-MAX_NUM_FORMS": "1000",
                "charges-TOTAL_FORMS": "0",
                "charges-INITIAL_FORMS": "0",
                "charges-MIN_NUM_FORMS": "0",
                "charges-MAX_NUM_FORMS": "1000",
                "lines-0-description": self.raw.name,
                "lines-0-product": str(self.raw.pk),
                "lines-0-units": str(qty),
                "lines-0-unit_label": "KG",
                "lines-0-rate": "1441",
                "lines-0-discount_percent": "0",
                "lines-0-gst_percent": "0",
                "lines-0-hsn_code": "",
                "lines-0-sort_order": "0",
                "lines-0-components": "[]",
                "lines-0-rate_calc": "",
                "lines-0-booking_line": "",
            })

        # FIFO takes the older 120 first. Billing 120 finishes that booking
        # and leaves the 80 open.
        full = post(120)
        self.assertEqual(full.status_code, 302, full.content[:400])
        done.refresh_from_db()
        partial.refresh_from_db()
        self.assertEqual(done.status, Booking.Status.FULFILLED)
        self.assertEqual(partial.status, Booking.Status.CONFIRMED)

        half = post(30)
        self.assertEqual(half.status_code, 302, half.content[:400])
        partial.refresh_from_db()
        self.assertEqual(partial.status, Booking.Status.PARTIAL)

    def test_invoice_caps_fifo_copper_when_fg_has_no_bom(self):
        from .models import Bill, Booking

        Booking.create_reserved(
            party=self.customer, mode=Booking.Mode.CUST_FULL, lines=[],
            materials=[{"product_id": self.raw.pk, "qty": "500", "rate": "1478"}],
        )
        self.fg.stage = "bare"
        self.fg.metal = "copper"
        self.fg.save()
        self.client.force_login(self.user)
        data = {
            "party": str(self.customer.pk),
            "bill_date": timezone.localdate().isoformat(),
            "bill_no": "",
            "tax_amount": "0",
            "doc_type": Bill.DocType.INVOICE,
            "kind": "invoice",
            "sales_account": "SALE A/C",
            "apply_round_off": "on",
            "declared_amount": "0",
            "supply_type": "B2B",
            "lines-TOTAL_FORMS": "1",
            "lines-INITIAL_FORMS": "0",
            "lines-MIN_NUM_FORMS": "0",
            "lines-MAX_NUM_FORMS": "1000",
            "charges-TOTAL_FORMS": "0",
            "charges-INITIAL_FORMS": "0",
            "charges-MIN_NUM_FORMS": "0",
            "charges-MAX_NUM_FORMS": "1000",
            "lines-0-description": self.fg.name,
            "lines-0-product": str(self.fg.pk),
            "lines-0-units": "700",
            "lines-0-unit_label": "KG",
            "lines-0-rate": "1478",
            "lines-0-discount_percent": "0",
            "lines-0-gst_percent": "0",
            "lines-0-hsn_code": "",
            "lines-0-sort_order": "0",
            "lines-0-components": "[]",
            "lines-0-rate_calc": "",
        }
        # 700 needed, only 500 booked: bills anyway. 500 draws against the
        # booked lot; the other 200 is a spot draw with nothing behind it —
        # no reject.
        r = self.client.post("/bills/new/?kind=invoice&source=blank", data)
        self.assertEqual(r.status_code, 302, r.content[:400])
        self.assertEqual(
            Booking.customer_material_balances(self.customer.pk, [self.raw.pk])[self.raw.pk]["remaining"],
            Decimal("0.000"),
        )

    @override_settings(REQUIRE_OWNER_2FA=False)
    def test_staff_with_purchases_can_read_ordered_copper(self):
        from django.contrib.auth.models import User
        from django.urls import reverse
        from .models import Booking, UserAccess

        supplier = Party.objects.create(
            name="Mill FIFO", party_type="supplier",
            state_code="27", gstin="27JJJJJ9999J1Z9",
        )
        Booking.create_reserved(
            party=supplier, kind=Booking.Kind.PURCHASE,
            lines=[{"product_id": self.raw.pk, "qty": "200", "rate": "11.25"}],
        )
        clerk = User.objects.create_user("pur-clerk", password="x")
        UserAccess.objects.create(user=clerk, keys=["purchases"])
        self.client.force_login(clerk)
        form = self.client.get("/purchases/new/")
        self.assertEqual(form.status_code, 200)
        self.assertNotContains(form, "This supplier's ordered copper")
        bal = self.client.get(reverse("booking-material-balances"), {
            "party_id": supplier.pk, "kind": "purchase",
        })
        self.assertEqual(bal.status_code, 200, bal.content)
        row = next(r for r in bal.json()["materials"] if int(r["product_id"]) == self.raw.pk)
        self.assertEqual(Decimal(row["fifo_rate"]), Decimal("11.25"))
        self.assertEqual(Decimal(row["remaining"]), Decimal("200.000"))

    def test_supplier_optional_processing(self):
        from .models import Booking

        off = Booking.create_reserved(
            party=self.supplier, mode=Booking.Mode.SUPPLIER,
            lines=[{"product_id": self.raw.pk, "qty": "100", "rate": "5"}],
        )
        self.assertEqual(off.kind, Booking.Kind.PURCHASE)
        self.assertFalse(off.show_processing)
        on = Booking.create_reserved(
            party=self.supplier, mode=Booking.Mode.SUPPLIER,
            lines=[{"product_id": self.raw.pk, "qty": "100", "rate": "5"}],
            processing={"description": "Slitting", "qty": "100", "rate": "1", "cost": "100"},
        )
        self.assertTrue(on.show_processing)
        self.assertEqual(on.processing_cost, Decimal("100.00"))
        # Supplier never captures BookingMaterial rows.
        self.assertFalse(on.show_raw_material)

    def test_conditional_print_customer_slip(self):
        from django.urls import reverse
        from .models import Booking

        self.client.force_login(self.user)
        fg = Booking.create_reserved(
            party=self.customer, mode=Booking.Mode.CUST_FG,
            lines=[{"product_id": self.fg.pk, "qty": "3", "rate": "100"}],
        )
        slip = self.client.get(reverse("booking-print", args=[fg.pk]))
        self.assertContains(slip, "Made Using Orflax ERP")
        self.assertNotContains(slip, "Raw material")
        self.assertNotContains(slip, "Processing")

        full = Booking.create_reserved(
            party=self.customer, mode=Booking.Mode.CUST_FULL,
            lines=[{"product_id": self.fg.pk, "qty": "3", "rate": "100"}],
            materials=[{"product_id": self.raw.pk, "qty": "6", "rate": "5"}],
            processing={"description": "Lamination", "cost": "40"},
        )
        slip2 = self.client.get(reverse("booking-print", args=[full.pk]))
        self.assertContains(slip2, "Raw material")
        self.assertContains(slip2, "Processing")
        self.assertContains(slip2, "Kraft Paper")
        # Customer slip hides internal costing/margin.
        self.assertNotContains(slip2, "Expected margin")
        self.assertNotContains(slip2, "Unit cost")

    def test_internal_sheet_shows_costing(self):
        from django.urls import reverse
        from .models import Booking

        self.client.force_login(self.user)
        full = Booking.create_reserved(
            party=self.customer, mode=Booking.Mode.CUST_FULL,
            lines=[{"product_id": self.fg.pk, "qty": "10", "rate": "100"}],
            materials=[{"product_id": self.raw.pk, "qty": "20", "rate": "5"}],
            processing={"description": "Lamination", "cost": "30"},
        )
        sheet = self.client.get(reverse("booking-sheet", args=[full.pk]))
        self.assertEqual(sheet.status_code, 200)
        self.assertContains(sheet, "INTERNAL BOOKING SHEET")
        self.assertContains(sheet, "Expected margin")
        self.assertContains(sheet, "Availability")
        self.assertContains(sheet, "Made Using Orflax ERP")

    def test_sale_processing_prints_on_order_and_edit_delete(self):
        from datetime import date
        from django.urls import reverse
        from .models import Booking

        self.client.force_login(self.user)
        b = Booking.create_reserved(
            party=self.customer,
            lines=[{"product_id": self.fg.pk, "qty": "10", "rate": "100"}],
            processing={"description": "Drawing", "qty": "10", "rate": "12", "cost": "0"},
            booking_date=date(2026, 1, 15),
        )
        self.assertEqual(b.booking_date, date(2026, 1, 15))
        self.assertEqual(b.processing_cost, Decimal("120.00"))
        self.assertEqual(b.print_total, Decimal("1120.00"))

        slip = self.client.get(reverse("booking-print", args=[b.pk]))
        self.assertContains(slip, "BOOKING ORDER")
        self.assertContains(slip, "Processing — Drawing")
        self.assertContains(slip, "120")

        edit = self.client.get(reverse("booking-edit", args=[b.pk]))
        self.assertEqual(edit.status_code, 200)
        self.assertContains(edit, 'class="ibar save"')
        self.assertContains(edit, 'id="booking_date"')
        self.assertContains(edit, "core/booking_form.js")
        js = (Path(__file__).resolve().parent / "static" / "core" / "booking_form.js").read_text()
        self.assertIn("bookingNamedUrl(BOOKING_EDIT_TPL", js)
        self.assertNotIn("location.href = `/booking/${d.id}/edit/`", js)

        listing = self.client.get(reverse("booking-list"))
        self.assertContains(listing, b.booking_no)
        self.assertContains(listing, reverse("booking-edit", args=[b.pk]))
        self.assertContains(listing, reverse("booking-print", args=[b.pk]))

        updated = self.client.put(
            reverse("booking-api-detail", args=[b.pk]),
            data=json.dumps({
                "party_id": self.customer.pk,
                "lines": [{"product_id": self.fg.pk, "qty": "8", "rate": "110"}],
                "booking_date": "2026-02-01",
                "processing": {"description": "Drawing", "qty": "8", "rate": "10", "cost": "80"},
            }),
            content_type="application/json",
        )
        self.assertEqual(updated.status_code, 200, updated.content)
        b.refresh_from_db()
        self.assertEqual(b.booking_date, date(2026, 2, 1))
        self.assertEqual(b.lines.get().qty, Decimal("8"))
        self.assertEqual(b.processing_cost, Decimal("80.00"))
        self.assertEqual(b.print_total, Decimal("960.00"))

        deleted = self.client.post(reverse("booking-delete", args=[b.pk]))
        self.assertEqual(deleted.status_code, 302)
        self.assertFalse(Booking.objects.filter(pk=b.pk).exists())


@override_settings(REQUIRE_OWNER_2FA=False)
class BookingPositionTests(TestCase):
    """FG-first allocation, BomLine explode, rate snapshot, draft overlay."""

    def setUp(self):
        from django.contrib.auth.models import User

        Unit.ensure_standards()
        self.kg = Unit.objects.get(code="KG")
        CompanyProfile.objects.create(name="ORFLAX", gstin="27AAAAA0000A1Z5", state_code="27")
        self.customer = Party.objects.create(
            name="Buyer", party_type="customer", state_code="27", gstin="27EEEEE4444E1Z5",
        )
        self.customer_b = Party.objects.create(
            name="Other", party_type="customer", state_code="27", gstin="27FFFFF5555F1Z5",
        )
        self.fg_cat = ProductCategory.objects.create(
            name="Copper Finished", code="copper-finished",
            goods_type=ProductCategory.GoodsType.FINISHED_GOODS,
        )
        RateVariable.objects.create(
            category=self.fg_cat, code="rod_rate", name="Rod Rate",
            scope=RateVariable.Scope.LINE, default_value=Decimal("800"),
        )
        RateFormula.objects.create(
            category=self.fg_cat, code="net_price", name="Net Price",
            expression="rod_rate", is_rate=True,
        )
        self.rod = Product.objects.create(name="16 mm Copper Rod", unit=self.kg)
        self.wire = Product.objects.create(
            name="Fine Copper Wire", unit=self.kg, category=self.fg_cat, sale_rate=Decimal("50"),
        )
        BomLine.objects.create(
            finished_product=self.wire, raw_material=self.rod, qty_per_unit=Decimal("1.1"),
        )
        StockLedger.objects.create(
            product=self.wire, delta_kg=Decimal("7000"), delta_units=Decimal("0"),
            reason=StockLedger.Reason.PRODUCTION, entry_mode=EntryMode.MANUAL,
        )
        StockLedger.objects.create(
            product=self.rod, delta_kg=Decimal("8000"), delta_units=Decimal("0"),
            reason=StockLedger.Reason.RAW_PURCHASE, entry_mode=EntryMode.MANUAL,
        )
        self.user = User.objects.create_user("office", password="x", is_superuser=True)

    def test_draft_does_not_hold_stock(self):
        from .models import Booking

        Booking.create_reserved(
            party=self.customer,
            lines=[{"product_id": self.wire.pk, "qty": "3000", "rate": "900"}],
            status=Booking.Status.DRAFT,
        )
        self.assertEqual(self.wire.available_qty(), Decimal("7000"))
        self.assertEqual(self.wire.reserved_qty(), Decimal("0"))

    def test_fg_first_then_bom_requirement(self):
        from . import booking_position
        from .models import Booking

        Booking.create_reserved(
            party=self.customer,
            lines=[{"product_id": self.wire.pk, "qty": "10000", "rate": "900"}],
            required_date=timezone.localdate(),
        )
        pos = booking_position.product_state(self.wire)
        self.assertEqual(pos["on_hand"], Decimal("7000"))
        self.assertEqual(pos["committed"], Decimal("10000"))
        self.assertEqual(pos["available"], Decimal("0"))
        self.assertEqual(pos["shortage_fg"], Decimal("3000"))
        alloc = pos["allocations"][0]
        self.assertEqual(alloc["from_stock"], Decimal("7000"))
        self.assertEqual(alloc["to_manufacture"], Decimal("3000"))
        mat = booking_position.materials_for(self.wire, Decimal("3000"))[0]
        self.assertEqual(mat["product_id"], self.rod.pk)
        self.assertEqual(mat["required"], Decimal("3300.0"))
        self.assertEqual(mat["shortage"], Decimal("0"))  # 8000 rod on hand

    def test_competing_bookings_fifo_and_shortage(self):
        from . import booking_position
        from .models import Booking

        today = timezone.localdate()
        Booking.create_reserved(
            party=self.customer,
            lines=[{"product_id": self.wire.pk, "qty": "5000", "rate": "900"}],
            required_date=today,
        )
        Booking.create_reserved(
            party=self.customer_b,
            lines=[{"product_id": self.wire.pk, "qty": "4000", "rate": "910"}],
            required_date=today + timedelta(days=5),
        )
        pos = booking_position.product_state(self.wire)
        self.assertEqual(pos["committed"], Decimal("9000"))
        self.assertEqual(pos["shortage_fg"], Decimal("2000"))
        a, b = pos["allocations"]
        self.assertEqual(a["from_stock"], Decimal("5000"))
        self.assertEqual(a["to_manufacture"], Decimal("0"))
        self.assertEqual(b["from_stock"], Decimal("2000"))
        self.assertEqual(b["to_manufacture"], Decimal("2000"))
        mat = booking_position.materials_for(self.wire, Decimal("2000"))[0]
        self.assertEqual(mat["required"], Decimal("2200.0"))

    def test_rate_snapshot_survives_formula_change(self):
        from .models import Booking

        b = Booking.create_reserved(
            party=self.customer,
            lines=[{
                "product_id": self.wire.pk, "qty": "10", "rate": "0",
                "rate_calc": {"category": self.fg_cat.pk, "inputs": {"rod_rate": 820}},
            }],
        )
        line = b.lines.get()
        self.assertEqual(line.booked_rate, Decimal("820.00"))
        self.assertEqual(line.rate_calc["inputs"]["rod_rate"], 820)
        self.assertEqual(line.category_id, self.fg_cat.pk)
        self.assertEqual(line.goods_type, ProductCategory.GoodsType.FINISHED_GOODS)
        self.fg_cat.formulas.update(expression="rod_rate * 2")
        line.refresh_from_db()
        self.assertEqual(line.booked_rate, Decimal("820.00"))
        self.assertEqual(line.rate_calc["inputs"]["rod_rate"], 820)

    def test_quote_prefers_rate_sheet_not_unit_cost(self):
        from . import costing

        q = costing.booking_quote(self.wire, qty="10000")
        self.assertEqual(q["default_rate"], Decimal("800.00"))
        self.assertEqual(q["to_manufacture"], Decimal("3000"))
        self.assertTrue(q["needs_material"])

    def test_confirm_draft_via_api(self):
        from django.urls import reverse
        from .models import Booking

        b = Booking.create_reserved(
            party=self.customer,
            lines=[{"product_id": self.wire.pk, "qty": "100", "rate": "800"}],
            status=Booking.Status.DRAFT,
        )
        self.assertEqual(self.wire.reserved_qty(), Decimal("0"))
        self.client.force_login(self.user)
        r = self.client.post(reverse("booking-reserve", args=[b.pk]))
        self.assertEqual(r.status_code, 200, r.content)
        b.refresh_from_db()
        self.assertEqual(b.status, Booking.Status.CONFIRMED)
        self.assertEqual(self.wire.reserved_qty(), Decimal("100"))


@override_settings(TWO_FACTOR_ENABLED=True, REQUIRE_OWNER_2FA=True)
class TwoFactorTests(TestCase):
    """Google Authenticator login, remembered computers, device list."""

    def setUp(self):
        from django.contrib.auth.models import Group, User

        from . import security, totp
        from .models import TwoFactorDevice

        self.totp = totp
        self.security = security
        Group.objects.get_or_create(name="Owner")
        Group.objects.get_or_create(name="Office")
        self.owner = User.objects.create_user("owner2fa", password="pw-secret-123")
        self.owner.is_superuser = True
        self.owner.save()
        self.device = TwoFactorDevice.objects.create(
            user=self.owner, secret=totp.random_secret(), confirmed_at=timezone.now()
        )

    def current_code(self):
        return self.totp.code_at(self.device.secret, self.totp.current_counter())

    def login_password(self):
        return self.client.post(
            "/login/", {"username": "owner2fa", "password": "pw-secret-123"}
        )

    def test_password_alone_does_not_sign_in(self):
        r = self.login_password()
        self.assertRedirects(r, "/login/2fa/", fetch_redirect_response=False)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_code_completes_login_and_records_device(self):
        from .models import UserSession

        self.login_password()
        r = self.client.post("/login/2fa/", {"code": self.current_code()})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(int(self.client.session["_auth_user_id"]), self.owner.pk)
        self.assertEqual(UserSession.objects.filter(user=self.owner).count(), 1)

    def test_wrong_code_keeps_user_out(self):
        self.login_password()
        r = self.client.post("/login/2fa/", {"code": "000000"})
        self.assertEqual(r.status_code, 200)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_code_cannot_be_replayed(self):
        code = self.current_code()
        self.login_password()
        self.client.post("/login/2fa/", {"code": code})
        self.client.post("/logout/")
        self.login_password()
        r = self.client.post("/login/2fa/", {"code": code})
        self.assertEqual(r.status_code, 200)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_remember_computer_skips_code_next_time(self):
        from .models import TrustedDevice

        self.login_password()
        self.client.post("/login/2fa/", {"code": self.current_code(), "remember": "1"})
        self.assertEqual(TrustedDevice.objects.filter(user=self.owner).count(), 1)
        self.assertIn(self.security.TRUST_COOKIE, self.client.cookies)

        self.client.post("/logout/")
        r = self.login_password()
        self.assertRedirects(r, "/choose/", fetch_redirect_response=False)
        self.assertEqual(int(self.client.session["_auth_user_id"]), self.owner.pk)

    def test_forgetting_computer_brings_the_code_back(self):
        from .models import TrustedDevice

        self.login_password()
        self.client.post("/login/2fa/", {"code": self.current_code(), "remember": "1"})
        trusted = TrustedDevice.objects.get(user=self.owner)
        self.client.post(f"/security/trusted/{trusted.pk}/forget/")
        self.client.post("/logout/")
        r = self.login_password()
        self.assertRedirects(r, "/login/2fa/", fetch_redirect_response=False)

    def test_recovery_code_works_once(self):
        codes = self.security.generate_recovery_codes(self.owner)
        self.login_password()
        r = self.client.post("/login/2fa/", {"code": codes[0]})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.security.unused_recovery_count(self.owner), 9)

        self.client.post("/logout/")
        self.login_password()
        r = self.client.post("/login/2fa/", {"code": codes[0]})
        self.assertEqual(r.status_code, 200)

    def test_owner_without_2fa_is_pushed_into_setup(self):
        from django.contrib.auth.models import User

        fresh = User.objects.create_user("owner-new", password="pw-secret-123")
        fresh.is_superuser = True
        fresh.save()
        self.client.force_login(fresh)
        r = self.client.get("/parties/")
        self.assertRedirects(r, "/security/2fa/setup/", fetch_redirect_response=False)

    def test_setup_confirms_and_issues_recovery_codes(self):
        from django.contrib.auth.models import User

        from .models import RecoveryCode, TwoFactorDevice

        fresh = User.objects.create_user("office-user", password="pw-secret-123")
        self.client.force_login(fresh)
        self.assertEqual(self.client.get("/security/2fa/setup/").status_code, 200)
        pending = TwoFactorDevice.objects.get(user=fresh)
        code = self.totp.code_at(pending.secret, self.totp.current_counter())
        r = self.client.post("/security/2fa/setup/", {"code": code})
        self.assertEqual(r.status_code, 200)
        pending.refresh_from_db()
        self.assertIsNotNone(pending.confirmed_at)
        self.assertEqual(RecoveryCode.objects.filter(user=fresh).count(), 10)

    def test_owner_sees_all_company_devices_and_can_sign_them_out(self):
        from django.contrib.auth.models import Group, User
        from django.test import Client

        from .models import UserSession

        clerk = User.objects.create_user("clerk", password="pw-secret-123")
        clerk.groups.add(Group.objects.get(name="Office"))
        other = Client(HTTP_USER_AGENT="Mozilla/5.0 (Windows NT 10.0) Chrome/120")
        other.post("/login/", {"username": "clerk", "password": "pw-secret-123"})
        self.assertEqual(int(other.session["_auth_user_id"]), clerk.pk)

        self.login_password()
        self.client.post("/login/2fa/", {"code": self.current_code()})
        page = self.client.get("/settings/devices/")
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "clerk")
        self.assertContains(page, "Chrome on Windows")

        record = UserSession.objects.get(user=clerk)
        self.client.post(f"/security/sessions/{record.pk}/revoke/")
        self.assertFalse(UserSession.objects.filter(pk=record.pk).exists())
        self.assertNotIn("_auth_user_id", other.session)

    def test_office_user_cannot_open_company_device_list(self):
        from django.contrib.auth.models import Group, User

        clerk = User.objects.create_user("clerk2", password="pw-secret-123")
        clerk.groups.add(Group.objects.get(name="Office"))
        self.client.force_login(clerk)
        r = self.client.get("/settings/devices/")
        self.assertEqual(r.status_code, 302)
        self.assertNotEqual(r.url, "/settings/devices/")


@override_settings(REQUIRE_OWNER_2FA=False)
class UserAccessGrantTests(TestCase):
    """User Manager grants features / reports / notifications instead of a role."""

    def setUp(self):
        from django.contrib.auth.models import User

        from .models import UserAccess

        self.owner = User.objects.create_user("boss", password="x", is_superuser=True)
        self.staff = User.objects.create_user("clerk3", password="x")
        UserAccess.objects.create(
            user=self.staff, keys=["customers", "report.stock", "notif.stock"],
        )

    def test_granted_feature_opens(self):
        self.client.force_login(self.staff)
        r = self.client.get("/parties/?type=customer")
        self.assertEqual(r.status_code, 200)

    def test_denied_feature_is_blocked(self):
        self.client.force_login(self.staff)
        r = self.client.get("/products/")
        self.assertEqual(r.status_code, 302)

    def test_chrome_hides_ungranted_menus(self):
        self.client.force_login(self.staff)
        r = self.client.get("/parties/?type=customer")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Masters ▾")
        self.assertContains(r, "Report ▾")
        self.assertNotContains(r, "Voucher ▾")
        self.assertContains(r, "Stock ▾")
        self.assertNotContains(r, "Vouchers ▾")
        self.assertNotContains(r, "Transactions ▾")
        self.assertNotContains(r, "Reports ▾")
        self.assertNotContains(r, "Production ▾")
        self.assertNotContains(r, "Sales Voucher")
        self.assertNotContains(r, 'href="/bills/new/"')
        self.assertNotContains(r, 'href="/products/"')
        self.assertNotContains(r, "User Manager")
        self.assertNotContains(r, "Gate Scan")
        self.assertContains(r, "Stock Reports")

    def test_dashboard_hides_ungranted_actions(self):
        from django.contrib.auth.models import User

        from .models import UserAccess

        clerk = User.objects.create_user("dash-only", password="x")
        UserAccess.objects.create(user=clerk, keys=["dashboard"])
        self.client.force_login(clerk)
        r = self.client.get("/")
        self.assertEqual(r.status_code, 200)
        self.assertNotContains(r, "+ Book order")
        self.assertNotContains(r, "+ Dispatch slip")
        self.assertNotContains(r, "+ Bill")
        self.assertNotContains(r, "+ Receipt")
        self.assertNotContains(r, "+ Production entry")
        self.assertNotContains(r, "Accounts ▾")
        self.assertNotContains(r, "full report")
        self.assertNotContains(r, 'href="/settings/company/"')

    def test_tutorial_welcome_card_and_write_lock(self):
        from .models import Party

        self.client.force_login(self.owner)
        page = self.client.get("/")
        self.assertContains(page, 'id="tutorialWelcome"')
        self.assertContains(page, 'id="tutorialLaunch"')
        self.assertContains(page, "Start tutorial")
        self.assertContains(page, 'id="tutorialExit"')
        self.assertLess(page.content.decode().index("tutorialLaunch"), page.content.decode().index("<h1>Dashboard</h1>"))
        self.assertContains(page, "Company → Tutorial")
        self.assertContains(page, "Company → Exit / Logout")
        body = page.content.decode()
        self.assertLess(body.index(">Tutorial</a>"), body.index("Company Information"))
        self.assertContains(page, "tutorial.js")

        picker = self.client.get("/tutorial/")
        self.assertEqual(picker.status_code, 200)
        self.assertContains(picker, "Customer")
        self.assertContains(picker, 'data-tutorial-exit')
        self.assertNotContains(picker, "knovera_tutorial=1")

        before = Party.objects.count()
        self.client.cookies["knovera_tutorial"] = "1"
        blocked = self.client.post(
            "/parties/new/?type=customer",
            {"name": "Tutorial Customer", "state_code": "27", "party_type": "customer"},
        )
        self.assertEqual(blocked.status_code, 409)
        self.assertIn(b"Tutorial practice is not saved.", blocked.content)
        self.assertEqual(Party.objects.count(), before)

        del self.client.cookies["knovera_tutorial"]
        saved = self.client.post(
            "/parties/new/?type=customer",
            {"name": "Real Customer", "state_code": "27", "party_type": "customer"},
        )
        self.assertNotEqual(saved.status_code, 409)
        self.assertTrue(Party.objects.filter(name="REAL CUSTOMER").exists())

        from django.contrib.auth.models import User

        from .models import UserAccess

        bare = User.objects.create_user("dash-tut", password="x")
        UserAccess.objects.create(user=bare, keys=["dashboard"])
        self.client.force_login(bare)
        home = self.client.get("/")
        self.assertContains(home, ">Tutorial</a>")
        self.assertContains(home, 'id="tutorialLaunch"')
        limited = self.client.get("/tutorial/")
        self.assertContains(limited, "Dashboard")
        self.assertNotContains(limited, ">Customer</a>")

    def test_phase_1_customer_practice_is_not_a_party(self):
        from .models import Party

        self.client.force_login(self.owner)
        page = self.client.get("/parties/?type=customer")
        self.assertContains(page, 'data-phase="1"')
        self.assertContains(page, 'data-page="list"')
        self.assertContains(page, "phase-1.json")
        self.assertContains(page, 'id="partyNew"')
        self.assertContains(page, 'id="toolbarCustomer"')
        form = self.client.get("/parties/new/?type=customer")
        self.assertContains(form, 'data-page="form"')
        self.assertContains(form, 'id="id_name"')
        self.assertContains(form, 'id="id_state_code"')
        self.assertNotContains(self.client.get("/parties/?type=supplier"), 'data-phase="1"')

        self.client.cookies["knovera_tutorial"] = "1"
        blocked = self.client.post(
            "/parties/new/?type=customer",
            {"name": "Tutorial Customer", "state_code": "27", "party_type": "customer"},
        )
        self.assertEqual(blocked.status_code, 409)
        self.assertFalse(Party.objects.filter(name__iexact="Tutorial Customer").exists())

        party = Party.objects.create(name="KEEP ME", state_code="27")
        denied = self.client.post(f"/parties/{party.pk}/delete/")
        self.assertEqual(denied.status_code, 409)
        self.assertTrue(Party.objects.filter(pk=party.pk).exists())

    def test_phase_2_supplier_practice_is_not_a_party(self):
        from .models import Party

        self.client.force_login(self.owner)
        page = self.client.get("/parties/?type=supplier")
        self.assertContains(page, 'data-phase="2"')
        self.assertContains(page, "phase-2.json")
        self.assertContains(page, 'id="toolbarSupplier"')
        form = self.client.get("/parties/new/?type=supplier")
        self.assertContains(form, 'data-page="form"')
        self.assertContains(form, "phase-2.json")
        self.assertContains(form, 'data-next="/products/"')
        customer = self.client.get("/parties/new/?type=customer")
        self.assertContains(customer, 'data-next="/parties/?type=supplier"')
        from pathlib import Path
        for name in ("phase-1.json", "phase-2.json"):
            body = Path("core/static/core/tutorial", name).read_text()
            self.assertNotIn("F2", body)
            self.assertNotIn("F3", body)
            self.assertNotIn("F4", body)
            self.assertNotIn("F5", body)
            self.assertNotIn("F6", body)
            self.assertNotIn("Esc", body)

        self.client.cookies["knovera_tutorial"] = "1"
        blocked = self.client.post(
            "/parties/new/?type=supplier",
            {"name": "Tutorial Supplier", "party_type": "supplier"},
        )
        self.assertEqual(blocked.status_code, 409)
        self.assertFalse(Party.objects.filter(name__iexact="Tutorial Supplier").exists())

    def test_phase_3_product_practice_is_not_a_product(self):
        from pathlib import Path

        from .models import Product, RawMaterialPrice

        self.client.force_login(self.owner)
        page = self.client.get("/products/")
        self.assertContains(page, 'data-phase="3"')
        self.assertContains(page, "phase-3.json")
        self.assertContains(page, 'id="productNew"')
        form = self.client.get("/products/new/")
        self.assertContains(form, 'data-page="form"')
        self.assertContains(form, 'id="id_name"')
        self.assertContains(form, 'id="id_unit"')
        supplier = self.client.get("/parties/new/?type=supplier")
        self.assertContains(supplier, 'data-next="/products/"')
        body = Path("core/static/core/tutorial/phase-3.json").read_text()
        self.assertNotIn("F2", body)
        self.assertNotIn("Esc", body)
        self.assertIn("Tutorial RM", Path("core/static/core/tutorial.js").read_text())

        self.client.cookies["knovera_tutorial"] = "1"
        blocked = self.client.post("/products/new/", {"name": "Tutorial FG"})
        self.assertEqual(blocked.status_code, 409)
        self.assertFalse(Product.objects.filter(name__iexact="Tutorial FG").exists())

        before = RawMaterialPrice.objects.count()
        denied = self.client.post("/products/1/prices/add/", {"qty": "1", "rate": "10"})
        self.assertEqual(denied.status_code, 409)
        self.assertEqual(RawMaterialPrice.objects.count(), before)

    def test_phase_4_packing_practice_is_not_a_material(self):
        from pathlib import Path

        from .models import PackingMaterial, PackingTransaction

        self.client.force_login(self.owner)
        page = self.client.get("/packaging/")
        self.assertContains(page, 'data-phase="4"')
        self.assertContains(page, "phase-4.json")
        self.assertContains(page, 'id="packNew"')
        self.assertContains(page, 'id="packGrid"')
        self.assertContains(page, 'id="packEdit"')
        self.assertContains(page, 'id="packDelete"')
        self.assertContains(page, 'id="packReceive"')
        form = self.client.get("/packaging/new/")
        self.assertContains(form, 'data-page="form"')
        self.assertContains(form, 'id="id_name"')
        self.assertContains(form, 'id="id_code"')
        self.assertContains(form, 'id="packSave"')
        product = self.client.get("/products/new/")
        self.assertContains(product, 'data-next="/packaging/"')
        body = Path("core/static/core/tutorial/phase-4.json").read_text()
        self.assertIn("Tutorial reel", body)
        self.assertNotIn("F2", body)
        self.assertNotIn("Esc", body)
        self.assertIn("Tutorial reel", Path("core/static/core/tutorial.js").read_text())

        self.client.cookies["knovera_tutorial"] = "1"
        before = PackingMaterial.objects.count()
        tx_before = PackingTransaction.objects.count()
        blocked = self.client.post("/packaging/new/", {
            "code": "tutorial-reel", "name": "Tutorial reel", "sort_order": "0",
        })
        self.assertEqual(blocked.status_code, 409)
        self.assertEqual(PackingMaterial.objects.count(), before)
        self.assertFalse(PackingMaterial.objects.filter(name__iexact="Tutorial reel").exists())

        material = PackingMaterial.objects.create(code="keep-reel", name="Keep Reel")
        denied = self.client.post(f"/packaging/{material.pk}/delete/")
        self.assertEqual(denied.status_code, 409)
        self.assertTrue(PackingMaterial.objects.filter(pk=material.pk).exists())

        edited = self.client.post(f"/packaging/{material.pk}/", {
            "code": "keep-reel", "name": "Tutorial reel", "sort_order": "0",
        })
        self.assertEqual(edited.status_code, 409)
        material.refresh_from_db()
        self.assertEqual(material.name, "Keep Reel")

        receive = self.client.post("/packaging/receive/", {
            "kind": "opening", "type": str(material.pk), "qty": "1", "weight": "0",
        })
        self.assertEqual(receive.status_code, 409)
        self.assertEqual(PackingTransaction.objects.count(), tx_before)

        del self.client.cookies["knovera_tutorial"]
        saved = self.client.post("/packaging/new/", {
            "code": "reel-check", "name": "Reel Check", "sort_order": "40",
        })
        self.assertNotEqual(saved.status_code, 409)
        self.assertTrue(PackingMaterial.objects.filter(code="reel-check").exists())

    def test_phase_5_purchase_practice_is_not_a_purchase(self):
        from pathlib import Path

        from django.utils import timezone

        from .models import Party, Product, Purchase, Unit

        self.client.force_login(self.owner)
        page = self.client.get("/purchases/?kind=invoice")
        self.assertContains(page, 'data-phase="5"')
        self.assertContains(page, "phase-5.json")
        self.assertContains(page, 'id="purchaseNew"')
        self.assertContains(page, 'id="pGrid"')
        form = self.client.get("/purchases/new/?kind=invoice")
        self.assertContains(form, 'data-page="form"')
        self.assertContains(form, 'id="btnDetails"')
        self.assertContains(form, 'id="btnProfile"')
        self.assertContains(form, 'id="btnSavePrint"')
        self.assertContains(form, 'id="id_party"')
        self.assertContains(form, 'id="id_purchase_account"')
        self.assertContains(form, 'id="eProduct"')
        self.assertContains(form, 'id="eQty"')
        self.assertContains(form, 'id="eRate"')
        self.assertContains(form, 'id="purCash"')
        self.assertContains(form, 'id="purOrders"')
        self.assertContains(form, 'id="purChallans"')
        self.assertContains(form, 'data-next="/banks/"')
        packing = self.client.get("/packaging/new/")
        self.assertContains(packing, 'data-next="/purchases/new/?kind=invoice"')
        self.assertNotContains(self.client.get("/purchases/new/?kind=service"), "phase-5.json")
        body = Path("core/static/core/tutorial/phase-5.json").read_text()
        self.assertIn("Tutorial RM", body)
        self.assertIn("TUT-P-1", body)
        self.assertNotIn("F2", body)
        self.assertNotIn("Esc", body)
        self.assertIn("TUT-P-1", Path("core/static/core/tutorial.js").read_text())

        Unit.ensure_standards()
        kg = Unit.objects.get(code="KG")
        supplier = Party.objects.create(name="Keep Supplier", party_type="supplier", state_code="27")
        product = Product.objects.create(name="Keep RM", unit=kg)
        payload = {
            "party": str(supplier.pk),
            "purchase_date": timezone.localdate().isoformat(),
            "kind": "invoice",
            "gst_percent": "0",
            "tax_amount": "0",
            "lines-TOTAL_FORMS": "1",
            "lines-INITIAL_FORMS": "0",
            "lines-MIN_NUM_FORMS": "0",
            "lines-MAX_NUM_FORMS": "1000",
            "charges-TOTAL_FORMS": "0",
            "charges-INITIAL_FORMS": "0",
            "charges-MIN_NUM_FORMS": "0",
            "charges-MAX_NUM_FORMS": "1000",
            "lines-0-product": str(product.pk),
            "lines-0-qty": "25",
            "lines-0-rate": "80",
            "lines-0-discount_percent": "0",
            "lines-0-gst_percent": "0",
        }

        self.client.cookies["knovera_tutorial"] = "1"
        before = Purchase.objects.count()
        blocked = self.client.post("/purchases/new/?kind=invoice", payload)
        self.assertEqual(blocked.status_code, 409)
        self.assertEqual(Purchase.objects.count(), before)
        self.assertFalse(Purchase.objects.filter(purchase_no__iexact="TUT-P-1").exists())

        kept = Purchase.objects.create(party=supplier, purchase_date=timezone.localdate())
        denied = self.client.post(f"/purchases/{kept.pk}/delete/")
        self.assertEqual(denied.status_code, 409)
        self.assertTrue(Purchase.objects.filter(pk=kept.pk).exists())

        del self.client.cookies["knovera_tutorial"]
        saved = self.client.post("/purchases/new/?kind=invoice", payload)
        self.assertNotEqual(saved.status_code, 409)
        self.assertTrue(Purchase.objects.exclude(pk=kept.pk).exists())

    def test_phase_6_bank_practice_is_not_a_bank(self):
        from pathlib import Path

        from .models import BankAccount

        self.client.force_login(self.owner)
        page = self.client.get("/banks/")
        self.assertContains(page, 'data-phase="6"')
        self.assertContains(page, "phase-6.json")
        self.assertContains(page, 'id="bankNew"')
        self.assertContains(page, 'id="bankGrid"')
        form = self.client.get("/banks/new/")
        self.assertContains(form, 'data-page="form"')
        self.assertContains(form, 'id="id_name"')
        self.assertContains(form, 'id="id_bank_name"')
        self.assertContains(form, 'id="bankForm"')
        self.assertContains(form, 'id="btnBankDelete"')
        self.assertContains(form, 'data-next="/bills/new/?source=blank"')
        purchase = self.client.get("/purchases/new/?kind=invoice")
        self.assertContains(purchase, 'data-next="/banks/"')
        body = Path("core/static/core/tutorial/phase-6.json").read_text()
        self.assertIn("Tutorial Bank", body)
        self.assertNotIn("F2", body)
        self.assertNotIn("Esc", body)
        self.assertIn("Tutorial Bank", Path("core/static/core/tutorial.js").read_text())

        payload = {
            "name": "Tutorial Bank",
            "bank_name": "Tutorial Bank",
            "sort_order": "0",
        }
        self.client.cookies["knovera_tutorial"] = "1"
        before = BankAccount.objects.count()
        blocked = self.client.post("/banks/new/", payload)
        self.assertEqual(blocked.status_code, 409)
        self.assertEqual(BankAccount.objects.count(), before)
        self.assertFalse(BankAccount.objects.filter(name__iexact="Tutorial Bank").exists())

        kept = BankAccount.objects.create(name="Keep Bank", bank_name="Keep Bank")
        denied = self.client.post(f"/banks/{kept.pk}/delete/")
        self.assertEqual(denied.status_code, 409)
        self.assertTrue(BankAccount.objects.filter(pk=kept.pk).exists())

        edited = self.client.post(f"/banks/{kept.pk}/", {
            "name": "Tutorial Bank", "bank_name": "Keep Bank", "sort_order": "0",
        })
        self.assertEqual(edited.status_code, 409)
        kept.refresh_from_db()
        self.assertEqual(kept.name, "Keep Bank")

        del self.client.cookies["knovera_tutorial"]
        saved = self.client.post("/banks/new/", {
            "name": "Bank Check", "bank_name": "Check Bank", "sort_order": "0",
        })
        self.assertNotEqual(saved.status_code, 409)
        self.assertTrue(BankAccount.objects.filter(name="Bank Check").exists())

    def test_phase_7_sales_invoice_practice_is_not_a_bill(self):
        from pathlib import Path

        from django.utils import timezone

        from .models import Bill, Party, Product, Unit

        self.client.force_login(self.owner)
        page = self.client.get("/bills/?kind=invoice")
        self.assertContains(page, 'data-phase="7"')
        self.assertContains(page, "phase-7.json")
        self.assertContains(page, 'id="billNew"')
        self.assertContains(page, 'id="bGrid"')
        form = self.client.get("/bills/new/?kind=invoice&source=blank")
        self.assertContains(form, 'data-page="form"')
        self.assertContains(form, 'id="btnDetails"')
        self.assertContains(form, 'id="btnProfile"')
        self.assertContains(form, 'id="btnSavePrint"')
        self.assertContains(form, 'id="id_party"')
        self.assertContains(form, 'id="eProduct"')
        self.assertContains(form, 'id="eQty"')
        self.assertContains(form, 'id="eRate"')
        self.assertContains(form, 'id="billCash"')
        self.assertContains(form, 'id="salesForm"')
        self.assertContains(form, 'data-next="/bills/new/?kind=service&amp;source=blank"')
        bank = self.client.get("/banks/new/")
        self.assertContains(bank, 'data-next="/bills/new/?source=blank"')
        self.assertNotContains(self.client.get("/bills/new/?kind=service&source=blank"), "phase-7.json")
        self.assertNotContains(self.client.get("/bills/new/"), "phase-7.json")
        picker = self.client.get("/tutorial/")
        self.assertContains(picker, "/bills/new/?kind=invoice&amp;source=blank")
        body = Path("core/static/core/tutorial/phase-7.json").read_text()
        self.assertIn("Tutorial FG", body)
        self.assertIn("TUT-S-1", body)
        self.assertIn("Save+Print", body)
        self.assertNotIn("F2", body)
        self.assertNotIn("Esc", body)
        self.assertIn("TUT-S-1", Path("core/static/core/tutorial.js").read_text())

        Unit.ensure_standards()
        kg = Unit.objects.get(code="KG")
        customer = Party.objects.create(name="Keep Customer", party_type="customer", state_code="27")
        product = Product.objects.create(name="Keep FG", unit=kg)
        payload = {
            "party": str(customer.pk),
            "bill_date": timezone.localdate().isoformat(),
            "bill_no": "",
            "tax_amount": "0",
            "doc_type": Bill.DocType.INVOICE,
            "kind": "invoice",
            "sales_account": "SALE A/C",
            "apply_round_off": "on",
            "declared_amount": "0",
            "supply_type": "B2B",
            "lines-TOTAL_FORMS": "1",
            "lines-INITIAL_FORMS": "0",
            "lines-MIN_NUM_FORMS": "0",
            "lines-MAX_NUM_FORMS": "1000",
            "charges-TOTAL_FORMS": "0",
            "charges-INITIAL_FORMS": "0",
            "charges-MIN_NUM_FORMS": "0",
            "charges-MAX_NUM_FORMS": "1000",
            "lines-0-description": product.name,
            "lines-0-product": str(product.pk),
            "lines-0-units": "10",
            "lines-0-unit_label": "KG",
            "lines-0-rate": "100",
            "lines-0-discount_percent": "0",
            "lines-0-gst_percent": "0",
            "lines-0-hsn_code": "",
            "lines-0-sort_order": "0",
            "lines-0-components": "[]",
            "lines-0-rate_calc": "",
        }

        self.client.cookies["knovera_tutorial"] = "1"
        before = Bill.objects.count()
        blocked = self.client.post("/bills/new/?kind=invoice&source=blank", payload)
        self.assertEqual(blocked.status_code, 409)
        self.assertEqual(Bill.objects.count(), before)
        self.assertFalse(Bill.objects.filter(bill_no__iexact="TUT-S-1").exists())

        kept = Bill.objects.create(party=customer)
        denied = self.client.post(f"/bills/{kept.pk}/delete/")
        self.assertEqual(denied.status_code, 409)
        self.assertTrue(Bill.objects.filter(pk=kept.pk).exists())

        edited = self.client.post(f"/bills/{kept.pk}/?mode=edit", payload)
        self.assertEqual(edited.status_code, 409)
        kept.refresh_from_db()
        self.assertEqual(kept.party_id, customer.pk)

        del self.client.cookies["knovera_tutorial"]
        saved = self.client.post("/bills/new/?kind=invoice&source=blank", payload)
        self.assertNotEqual(saved.status_code, 409)
        self.assertTrue(Bill.objects.exclude(pk=kept.pk).exists())

    def test_phase_8_service_invoice_practice_is_not_a_bill(self):
        from pathlib import Path

        from django.utils import timezone

        from .models import Bill, Party

        self.client.force_login(self.owner)
        page = self.client.get("/bills/?kind=service")
        self.assertContains(page, 'data-phase="8"')
        self.assertContains(page, "phase-8.json")
        self.assertContains(page, 'id="billNew"')
        self.assertContains(page, 'id="bGrid"')
        self.assertNotContains(page, "phase-7.json")
        form = self.client.get("/bills/new/?kind=service&source=blank")
        self.assertContains(form, 'data-page="form"')
        self.assertContains(form, 'data-role="service"')
        self.assertContains(form, 'id="btnDetails"')
        self.assertContains(form, 'id="btnProfile"')
        self.assertContains(form, 'id="btnSavePrint"')
        self.assertContains(form, 'id="id_party"')
        self.assertContains(form, 'id="entryStrip"')
        self.assertContains(form, 'id="eDesc"')
        self.assertContains(form, 'id="eAmt"')
        self.assertContains(form, 'id="billCash"')
        self.assertContains(form, 'id="salesForm"')
        self.assertContains(form, 'data-next="/bills/new/?kind=credit&amp;source=blank"')
        invoice = self.client.get("/bills/new/?kind=invoice&source=blank")
        self.assertContains(invoice, 'data-next="/bills/new/?kind=service&amp;source=blank"')
        self.assertNotContains(form, "phase-7.json")
        self.assertNotContains(self.client.get("/bills/new/?kind=credit&source=blank"), "phase-8.json")
        picker = self.client.get("/tutorial/")
        self.assertContains(picker, "/bills/new/?kind=service&amp;source=blank")
        body = Path("core/static/core/tutorial/phase-8.json").read_text()
        self.assertIn("500", body)
        self.assertIn("does not move stock", body)
        self.assertNotIn("F2", body)
        self.assertNotIn("Esc", body)
        self.assertIn("serviceBills", Path("core/static/core/tutorial.js").read_text())

        customer = Party.objects.create(name="Keep Service Customer", party_type="customer", state_code="27")
        payload = {
            "party": str(customer.pk),
            "bill_date": timezone.localdate().isoformat(),
            "bill_no": "",
            "tax_amount": "0",
            "doc_type": Bill.DocType.SERVICE,
            "kind": "service",
            "sales_account": Bill.default_sales_account("service"),
            "apply_round_off": "on",
            "declared_amount": "0",
            "supply_type": "B2B",
            "lines-TOTAL_FORMS": "1",
            "lines-INITIAL_FORMS": "0",
            "lines-MIN_NUM_FORMS": "0",
            "lines-MAX_NUM_FORMS": "1000",
            "charges-TOTAL_FORMS": "0",
            "charges-INITIAL_FORMS": "0",
            "charges-MIN_NUM_FORMS": "0",
            "charges-MAX_NUM_FORMS": "1000",
            "lines-0-description": "Testing charges",
            "lines-0-product": "",
            "lines-0-units": "1",
            "lines-0-unit_label": "",
            "lines-0-rate": "500",
            "lines-0-discount_percent": "0",
            "lines-0-gst_percent": "0",
            "lines-0-hsn_code": "",
            "lines-0-sort_order": "0",
            "lines-0-components": "[]",
            "lines-0-rate_calc": "",
        }

        self.client.cookies["knovera_tutorial"] = "1"
        before = Bill.objects.count()
        blocked = self.client.post("/bills/new/?kind=service&source=blank", payload)
        self.assertEqual(blocked.status_code, 409)
        self.assertEqual(Bill.objects.count(), before)
        self.assertFalse(Bill.objects.filter(doc_type=Bill.DocType.SERVICE).exists())

        kept = Bill.objects.create(party=customer, doc_type=Bill.DocType.SERVICE)
        denied = self.client.post(f"/bills/{kept.pk}/delete/")
        self.assertEqual(denied.status_code, 409)
        self.assertTrue(Bill.objects.filter(pk=kept.pk).exists())

        edited = self.client.post(f"/bills/{kept.pk}/?mode=edit", payload)
        self.assertEqual(edited.status_code, 409)
        kept.refresh_from_db()
        self.assertEqual(kept.party_id, customer.pk)

        del self.client.cookies["knovera_tutorial"]
        saved = self.client.post("/bills/new/?kind=service&source=blank", payload)
        self.assertNotEqual(saved.status_code, 409)
        self.assertTrue(
            Bill.objects.exclude(pk=kept.pk).filter(doc_type=Bill.DocType.SERVICE).exists()
        )

    def test_phase_9_credit_note_practice_is_not_a_bill(self):
        from pathlib import Path

        from django.utils import timezone

        from .models import Bill, Party, Product, Unit

        self.client.force_login(self.owner)
        page = self.client.get("/bills/?kind=credit")
        self.assertContains(page, 'data-phase="9"')
        self.assertContains(page, "phase-9.json")
        self.assertContains(page, 'id="billNew"')
        self.assertContains(page, 'id="bGrid"')
        self.assertNotContains(page, "phase-8.json")
        form = self.client.get("/bills/new/?kind=credit&source=blank")
        self.assertContains(form, 'data-page="form"')
        self.assertContains(form, 'data-role="credit"')
        self.assertContains(form, 'id="billAgainst"')
        self.assertContains(form, "id_against_bill")
        self.assertContains(form, "id_against_bill_no")
        self.assertContains(form, 'id="btnDetails"')
        self.assertContains(form, 'id="btnProfile"')
        self.assertContains(form, 'id="btnSavePrint"')
        self.assertContains(form, 'id="id_party"')
        self.assertContains(form, 'id="eProduct"')
        self.assertContains(form, 'id="eQty"')
        self.assertContains(form, 'id="entryStrip"')
        self.assertContains(form, 'id="billCash"')
        self.assertContains(form, 'id="salesForm"')
        self.assertContains(form, 'data-next="/bills/new/?kind=credit_no_inv&amp;source=blank"')
        service = self.client.get("/bills/new/?kind=service&source=blank")
        self.assertContains(service, 'data-next="/bills/new/?kind=credit&amp;source=blank"')
        self.assertNotContains(form, "phase-8.json")
        self.assertNotContains(
            self.client.get("/bills/new/?kind=credit_no_inv&source=blank"), "phase-9.json"
        )
        picker = self.client.get("/tutorial/")
        self.assertContains(picker, "/bills/new/?kind=credit&amp;source=blank")
        body = Path("core/static/core/tutorial/phase-9.json").read_text()
        self.assertIn("TUT-S-1", body)
        self.assertIn("Tutorial FG", body)
        self.assertIn("puts stock back", body)
        self.assertNotIn("F2", body)
        self.assertNotIn("Esc", body)
        self.assertIn("creditNotes", Path("core/static/core/tutorial.js").read_text())

        Unit.ensure_standards()
        kg = Unit.objects.get(code="KG")
        customer = Party.objects.create(name="Keep Credit Customer", party_type="customer", state_code="27")
        product = Product.objects.create(name="Keep FG", unit=kg)
        invoice_payload = {
            "party": str(customer.pk),
            "bill_date": timezone.localdate().isoformat(),
            "bill_no": "",
            "tax_amount": "0",
            "doc_type": Bill.DocType.INVOICE,
            "kind": "invoice",
            "sales_account": "SALE A/C",
            "apply_round_off": "on",
            "declared_amount": "0",
            "supply_type": "B2B",
            "lines-TOTAL_FORMS": "1",
            "lines-INITIAL_FORMS": "0",
            "lines-MIN_NUM_FORMS": "0",
            "lines-MAX_NUM_FORMS": "1000",
            "charges-TOTAL_FORMS": "0",
            "charges-INITIAL_FORMS": "0",
            "charges-MIN_NUM_FORMS": "0",
            "charges-MAX_NUM_FORMS": "1000",
            "lines-0-description": product.name,
            "lines-0-product": str(product.pk),
            "lines-0-units": "10",
            "lines-0-unit_label": "KG",
            "lines-0-rate": "100",
            "lines-0-discount_percent": "0",
            "lines-0-gst_percent": "0",
            "lines-0-hsn_code": "",
            "lines-0-sort_order": "0",
            "lines-0-components": "[]",
            "lines-0-rate_calc": "",
        }
        credit_payload = {
            **invoice_payload,
            "doc_type": Bill.DocType.CREDIT_NOTE,
            "kind": "credit",
            "sales_account": Bill.default_sales_account("credit"),
            "lines-0-units": "2",
        }

        self.client.cookies["knovera_tutorial"] = "1"
        before = Bill.objects.count()
        blocked = self.client.post("/bills/new/?kind=credit&source=blank", credit_payload)
        self.assertEqual(blocked.status_code, 409)
        self.assertEqual(Bill.objects.count(), before)
        self.assertFalse(Bill.objects.filter(doc_type=Bill.DocType.CREDIT_NOTE).exists())

        kept = Bill.objects.create(party=customer, doc_type=Bill.DocType.CREDIT_NOTE)
        denied = self.client.post(f"/bills/{kept.pk}/delete/")
        self.assertEqual(denied.status_code, 409)
        self.assertTrue(Bill.objects.filter(pk=kept.pk).exists())

        edited = self.client.post(f"/bills/{kept.pk}/?mode=edit", credit_payload)
        self.assertEqual(edited.status_code, 409)
        kept.refresh_from_db()
        self.assertEqual(kept.party_id, customer.pk)

        del self.client.cookies["knovera_tutorial"]
        sold = self.client.post("/bills/new/?kind=invoice&source=blank", invoice_payload)
        self.assertNotEqual(sold.status_code, 409)
        invoice = Bill.objects.exclude(pk=kept.pk).get()
        credit_payload["against_bill"] = str(invoice.pk)
        saved = self.client.post("/bills/new/?kind=credit&source=blank", credit_payload)
        self.assertNotEqual(saved.status_code, 409)
        self.assertTrue(
            Bill.objects.exclude(pk=kept.pk).filter(doc_type=Bill.DocType.CREDIT_NOTE).exists()
        )

    def test_phase_10_credit_note_no_inv_practice_is_not_a_bill(self):
        from pathlib import Path

        from django.utils import timezone

        from .models import Bill, Party

        self.client.force_login(self.owner)
        page = self.client.get("/bills/?kind=credit_no_inv")
        self.assertContains(page, 'data-phase="10"')
        self.assertContains(page, "phase-10.json")
        self.assertContains(page, 'id="billNew"')
        self.assertContains(page, 'id="bGrid"')
        self.assertNotContains(page, "phase-9.json")
        form = self.client.get("/bills/new/?kind=credit_no_inv&source=blank")
        self.assertContains(form, 'data-page="form"')
        self.assertContains(form, 'data-role="credit_no_inv"')
        self.assertContains(form, 'id="billAgainst"')
        self.assertContains(form, 'id="billAmount"')
        self.assertContains(form, "id_declared_amount")
        self.assertContains(form, 'id="btnDetails"')
        self.assertContains(form, 'id="btnProfile"')
        self.assertContains(form, 'id="btnSavePrint"')
        self.assertContains(form, 'id="id_party"')
        self.assertContains(form, 'id="billCash"')
        self.assertContains(form, 'id="salesForm"')
        self.assertNotContains(form, 'id="entryStrip"')
        self.assertContains(form, 'data-next="/dispatch/new/"')
        credit = self.client.get("/bills/new/?kind=credit&source=blank")
        self.assertContains(credit, 'data-next="/bills/new/?kind=credit_no_inv&amp;source=blank"')
        self.assertNotContains(form, "phase-9.json")
        self.assertNotContains(self.client.get("/dispatch/new/"), "phase-10.json")
        picker = self.client.get("/tutorial/")
        self.assertContains(picker, "/bills/new/?kind=credit_no_inv&amp;source=blank")
        body = Path("core/static/core/tutorial/phase-10.json").read_text()
        self.assertIn("100", body)
        self.assertIn("Money only", body)
        self.assertIn("Stock stays where it is", body)
        self.assertIn("optional", body)
        self.assertNotIn("F2", body)
        self.assertNotIn("Esc", body)
        self.assertIn("creditNoInv", Path("core/static/core/tutorial.js").read_text())

        customer = Party.objects.create(name="Keep CRX Customer", party_type="customer", state_code="27")
        payload = {
            "party": str(customer.pk),
            "bill_date": timezone.localdate().isoformat(),
            "bill_no": "",
            "tax_amount": "0",
            "doc_type": Bill.DocType.CREDIT_NO_INV,
            "kind": "credit_no_inv",
            "sales_account": Bill.default_sales_account("credit_no_inv"),
            "apply_round_off": "on",
            "declared_amount": "100",
            "supply_type": "B2B",
            "lines-TOTAL_FORMS": "0",
            "lines-INITIAL_FORMS": "0",
            "lines-MIN_NUM_FORMS": "0",
            "lines-MAX_NUM_FORMS": "1000",
            "charges-TOTAL_FORMS": "0",
            "charges-INITIAL_FORMS": "0",
            "charges-MIN_NUM_FORMS": "0",
            "charges-MAX_NUM_FORMS": "1000",
        }

        self.client.cookies["knovera_tutorial"] = "1"
        before = Bill.objects.count()
        blocked = self.client.post("/bills/new/?kind=credit_no_inv&source=blank", payload)
        self.assertEqual(blocked.status_code, 409)
        self.assertEqual(Bill.objects.count(), before)
        self.assertFalse(Bill.objects.filter(doc_type=Bill.DocType.CREDIT_NO_INV).exists())

        kept = Bill.objects.create(party=customer, doc_type=Bill.DocType.CREDIT_NO_INV)
        denied = self.client.post(f"/bills/{kept.pk}/delete/")
        self.assertEqual(denied.status_code, 409)
        self.assertTrue(Bill.objects.filter(pk=kept.pk).exists())

        edited = self.client.post(f"/bills/{kept.pk}/?mode=edit", payload)
        self.assertEqual(edited.status_code, 409)
        kept.refresh_from_db()
        self.assertEqual(kept.party_id, customer.pk)

        del self.client.cookies["knovera_tutorial"]
        saved = self.client.post("/bills/new/?kind=credit_no_inv&source=blank", payload)
        self.assertNotEqual(saved.status_code, 409)
        self.assertTrue(
            Bill.objects.exclude(pk=kept.pk).filter(doc_type=Bill.DocType.CREDIT_NO_INV).exists()
        )

    def test_phase_11_delivery_note_practice_is_not_a_dispatch(self):
        from pathlib import Path

        from .models import Dispatch, PackingMaterial, Party, Product, Unit

        self.client.force_login(self.owner)
        page = self.client.get("/reports/dispatch/")
        self.assertContains(page, 'data-phase="11"')
        self.assertContains(page, "phase-11.json")
        self.assertContains(page, 'id="dispatchNew"')
        self.assertContains(page, 'id="dispatchReport"')
        self.assertNotContains(page, "phase-10.json")
        form = self.client.get("/dispatch/new/")
        self.assertContains(form, 'data-page="form"')
        self.assertContains(form, 'data-role="dispatch"')
        self.assertContains(form, 'id="dispatchForm"')
        self.assertContains(form, 'id="dispatchSave"')
        self.assertContains(form, 'id="dispatchCancel"')
        self.assertContains(form, 'id="dispatchVehicle"')
        self.assertContains(form, 'id="dispatchLines"')
        self.assertContains(form, 'id="dispatchMakeBill"')
        self.assertContains(form, 'id="id_party"')
        self.assertContains(form, "id_vehicle_number")
        self.assertContains(form, "id_lines-0-product")
        self.assertContains(form, 'data-next="/bills/new/?kind=export&amp;source=blank"')
        credit = self.client.get("/bills/new/?kind=credit_no_inv&source=blank")
        self.assertContains(credit, 'data-next="/dispatch/new/"')
        self.assertNotContains(form, "phase-10.json")
        self.assertNotContains(self.client.get("/bills/new/?kind=export&source=blank"), "phase-11.json")
        picker = self.client.get("/tutorial/")
        self.assertContains(picker, "/dispatch/new/")
        body = Path("core/static/core/tutorial/phase-11.json").read_text()
        self.assertIn("Tutorial FG", body)
        self.assertIn("Tutorial reel", body)
        self.assertIn("Make Bill", body)
        self.assertIn("not a tax invoice", body)
        self.assertIn("gate scans", body)
        self.assertNotIn("F2", body)
        self.assertNotIn("Esc", body)
        self.assertIn("dispatches", Path("core/static/core/tutorial.js").read_text())

        Unit.ensure_standards()
        PackingMaterial.ensure_defaults()
        nos = Unit.objects.get(code="NOS")
        customer = Party.objects.create(name="Keep Dispatch Customer", party_type="customer", state_code="27")
        product = Product.objects.create(name="Keep Sheet", unit=nos)
        payload = {
            "party": str(customer.pk),
            "transport_name": "Self",
            "vehicle_number": "MH12AB1234",
            "notes": "",
            "lines-TOTAL_FORMS": "1",
            "lines-INITIAL_FORMS": "0",
            "lines-MIN_NUM_FORMS": "0",
            "lines-MAX_NUM_FORMS": "1000",
            "lines-0-product": str(product.pk),
            "lines-0-units": "10",
        }

        self.client.cookies["knovera_tutorial"] = "1"
        before = Dispatch.objects.count()
        blocked = self.client.post("/dispatch/new/", payload)
        self.assertEqual(blocked.status_code, 409)
        self.assertEqual(Dispatch.objects.count(), before)

        kept = Dispatch.objects.create(party=customer, vehicle_number="MH12AB1234")
        denied = self.client.post(f"/dispatch/{kept.pk}/cancel/")
        self.assertEqual(denied.status_code, 409)
        kept.refresh_from_db()
        self.assertNotEqual(kept.status, Dispatch.Status.CANCELLED)

        edited = self.client.post(f"/dispatch/{kept.pk}/edit/", payload)
        self.assertEqual(edited.status_code, 409)
        kept.refresh_from_db()
        self.assertEqual(kept.party_id, customer.pk)

        del self.client.cookies["knovera_tutorial"]
        saved = self.client.post("/dispatch/new/", payload)
        self.assertNotEqual(saved.status_code, 409)
        self.assertTrue(Dispatch.objects.exclude(pk=kept.pk).exists())

    def test_phase_12_export_invoice_practice_is_not_a_bill(self):
        from pathlib import Path

        from django.utils import timezone

        from .models import Bill, Party, Product, Unit

        self.client.force_login(self.owner)
        page = self.client.get("/bills/?kind=export")
        self.assertContains(page, 'data-phase="12"')
        self.assertContains(page, "phase-12.json")
        self.assertContains(page, 'id="billNew"')
        self.assertContains(page, 'id="bGrid"')
        self.assertNotContains(page, "phase-11.json")
        form = self.client.get("/bills/new/?kind=export&source=blank")
        self.assertContains(form, 'data-page="form"')
        self.assertContains(form, 'data-role="export"')
        self.assertContains(form, 'id="billSupply"')
        self.assertContains(form, "id_supply_type")
        self.assertContains(form, 'id="btnDetails"')
        self.assertContains(form, 'id="btnProfile"')
        self.assertContains(form, 'id="btnSavePrint"')
        self.assertContains(form, 'id="id_party"')
        self.assertContains(form, 'id="eProduct"')
        self.assertContains(form, 'id="eQty"')
        self.assertContains(form, 'id="eRate"')
        self.assertContains(form, 'id="billCash"')
        self.assertContains(form, 'id="salesForm"')
        self.assertContains(form, 'id="entryStrip"')
        self.assertContains(form, "EXPWP")
        self.assertContains(form, "EXPWOP")
        self.assertContains(form, "DEXP")
        self.assertContains(form, 'data-next="/bills/new/?kind=debit&amp;source=blank"')
        dispatch = self.client.get("/dispatch/new/")
        self.assertContains(dispatch, 'data-next="/bills/new/?kind=export&amp;source=blank"')
        self.assertNotContains(form, "phase-11.json")
        self.assertNotContains(self.client.get("/bills/new/?kind=debit&source=blank"), "phase-12.json")
        debit = self.client.get("/bills/new/?kind=debit&source=blank")
        self.assertContains(debit, 'id="billAmount"')
        self.assertContains(debit, "id_declared_amount")
        self.assertContains(debit, 'id="id_party"')
        self.assertNotContains(debit, 'id="entryStrip"')
        self.assertNotContains(debit, "phase-12.json")
        picker = self.client.get("/tutorial/")
        self.assertContains(picker, "/bills/new/?kind=export&amp;source=blank")
        body = Path("core/static/core/tutorial/phase-12.json").read_text()
        self.assertIn("Tutorial FG", body)
        self.assertIn("qty 1", body)
        self.assertIn("rate 100", body)
        self.assertIn("EXPWP", body)
        self.assertIn("Export supply type is what changes", body)
        self.assertIn("Stock behaviour matches a sales invoice", body)
        self.assertNotIn("F2", body)
        self.assertNotIn("Esc", body)
        self.assertIn("exportBills", Path("core/static/core/tutorial.js").read_text())

        Unit.ensure_standards()
        kg = Unit.objects.get(code="KG")
        customer = Party.objects.create(name="Keep Export Customer", party_type="customer", state_code="27")
        product = Product.objects.create(name="Keep Export FG", unit=kg)
        payload = {
            "party": str(customer.pk),
            "bill_date": timezone.localdate().isoformat(),
            "bill_no": "",
            "tax_amount": "0",
            "doc_type": Bill.DocType.INVOICE,
            "kind": "export",
            "sales_account": Bill.default_sales_account("export"),
            "apply_round_off": "on",
            "declared_amount": "0",
            "supply_type": "EXPWP",
            "lines-TOTAL_FORMS": "1",
            "lines-INITIAL_FORMS": "0",
            "lines-MIN_NUM_FORMS": "0",
            "lines-MAX_NUM_FORMS": "1000",
            "charges-TOTAL_FORMS": "0",
            "charges-INITIAL_FORMS": "0",
            "charges-MIN_NUM_FORMS": "0",
            "charges-MAX_NUM_FORMS": "1000",
            "lines-0-description": product.name,
            "lines-0-product": str(product.pk),
            "lines-0-units": "1",
            "lines-0-unit_label": "KG",
            "lines-0-rate": "100",
            "lines-0-discount_percent": "0",
            "lines-0-gst_percent": "0",
            "lines-0-hsn_code": "",
            "lines-0-sort_order": "0",
            "lines-0-components": "[]",
            "lines-0-rate_calc": "",
        }

        self.client.cookies["knovera_tutorial"] = "1"
        before = Bill.objects.count()
        blocked = self.client.post("/bills/new/?kind=export&source=blank", payload)
        self.assertEqual(blocked.status_code, 409)
        self.assertEqual(Bill.objects.count(), before)
        self.assertFalse(
            Bill.objects.filter(supply_type__in=Bill.EXPORT_SUPPLY).exists()
        )

        kept = Bill.objects.create(
            party=customer, supply_type=Bill.SupplyType.EXPWP,
        )
        denied = self.client.post(f"/bills/{kept.pk}/delete/")
        self.assertEqual(denied.status_code, 409)
        self.assertTrue(Bill.objects.filter(pk=kept.pk).exists())

        edited = self.client.post(f"/bills/{kept.pk}/?mode=edit", payload)
        self.assertEqual(edited.status_code, 409)
        kept.refresh_from_db()
        self.assertEqual(kept.party_id, customer.pk)

        del self.client.cookies["knovera_tutorial"]
        saved = self.client.post("/bills/new/?kind=export&source=blank", payload)
        self.assertNotEqual(saved.status_code, 409)
        self.assertTrue(
            Bill.objects.exclude(pk=kept.pk).filter(supply_type=Bill.SupplyType.EXPWP).exists()
        )

    def test_phase_13_journal_debit_note_practice_is_not_a_bill(self):
        from pathlib import Path

        from django.utils import timezone

        from .models import Bill, Party

        self.client.force_login(self.owner)
        page = self.client.get("/bills/?kind=debit")
        self.assertContains(page, 'data-phase="13"')
        self.assertContains(page, "phase-13.json")
        self.assertContains(page, 'id="billNew"')
        self.assertContains(page, 'id="bGrid"')
        self.assertNotContains(page, "phase-12.json")
        form = self.client.get("/bills/new/?kind=debit&source=blank")
        self.assertContains(form, 'data-page="form"')
        self.assertContains(form, 'data-role="debit"')
        self.assertContains(form, 'id="billAgainst"')
        self.assertContains(form, 'id="billAmount"')
        self.assertContains(form, "id_declared_amount")
        self.assertContains(form, 'id="btnDetails"')
        self.assertContains(form, 'id="btnProfile"')
        self.assertContains(form, 'id="btnSavePrint"')
        self.assertContains(form, 'id="id_party"')
        self.assertContains(form, 'id="billCash"')
        self.assertContains(form, 'id="salesForm"')
        self.assertNotContains(form, 'id="entryStrip"')
        self.assertContains(form, 'data-next="/purchases/new/?kind=service"')
        export = self.client.get("/bills/new/?kind=export&source=blank")
        self.assertContains(export, 'data-next="/bills/new/?kind=debit&amp;source=blank"')
        self.assertNotContains(form, "phase-12.json")
        self.assertNotContains(self.client.get("/purchases/new/?kind=service"), "phase-13.json")
        service = self.client.get("/purchases/new/?kind=service")
        self.assertContains(service, 'id="purchaseAmount"')
        self.assertContains(service, "id_declared_amount")
        self.assertContains(service, 'id="id_party"')
        self.assertNotContains(service, 'id="entryStrip"')
        self.assertContains(service, "phase-14.json")
        picker = self.client.get("/tutorial/")
        self.assertContains(picker, "/bills/new/?kind=debit&amp;source=blank")
        body = Path("core/static/core/tutorial/phase-13.json").read_text()
        self.assertIn("100", body)
        self.assertIn("Extra customer debit", body)
        self.assertIn("No stock", body)
        self.assertIn("optional", body)
        self.assertNotIn("F2", body)
        self.assertNotIn("Esc", body)
        self.assertIn("debitNotes", Path("core/static/core/tutorial.js").read_text())

        customer = Party.objects.create(name="Keep Debit Customer", party_type="customer", state_code="27")
        payload = {
            "party": str(customer.pk),
            "bill_date": timezone.localdate().isoformat(),
            "bill_no": "",
            "tax_amount": "0",
            "doc_type": Bill.DocType.DEBIT_NOTE,
            "kind": "debit",
            "sales_account": Bill.default_sales_account("debit"),
            "apply_round_off": "on",
            "declared_amount": "100",
            "supply_type": "B2B",
            "lines-TOTAL_FORMS": "0",
            "lines-INITIAL_FORMS": "0",
            "lines-MIN_NUM_FORMS": "0",
            "lines-MAX_NUM_FORMS": "1000",
            "charges-TOTAL_FORMS": "0",
            "charges-INITIAL_FORMS": "0",
            "charges-MIN_NUM_FORMS": "0",
            "charges-MAX_NUM_FORMS": "1000",
        }

        self.client.cookies["knovera_tutorial"] = "1"
        before = Bill.objects.count()
        blocked = self.client.post("/bills/new/?kind=debit&source=blank", payload)
        self.assertEqual(blocked.status_code, 409)
        self.assertEqual(Bill.objects.count(), before)
        self.assertFalse(Bill.objects.filter(doc_type=Bill.DocType.DEBIT_NOTE).exists())

        kept = Bill.objects.create(party=customer, doc_type=Bill.DocType.DEBIT_NOTE)
        denied = self.client.post(f"/bills/{kept.pk}/delete/")
        self.assertEqual(denied.status_code, 409)
        self.assertTrue(Bill.objects.filter(pk=kept.pk).exists())

        edited = self.client.post(f"/bills/{kept.pk}/?mode=edit", payload)
        self.assertEqual(edited.status_code, 409)
        kept.refresh_from_db()
        self.assertEqual(kept.party_id, customer.pk)

        del self.client.cookies["knovera_tutorial"]
        saved = self.client.post("/bills/new/?kind=debit&source=blank", payload)
        self.assertNotEqual(saved.status_code, 409)
        self.assertTrue(
            Bill.objects.exclude(pk=kept.pk).filter(doc_type=Bill.DocType.DEBIT_NOTE).exists()
        )

    def test_phase_14_service_purchase_practice_is_not_a_purchase(self):
        from pathlib import Path

        from django.utils import timezone

        from .models import Party, Purchase

        self.client.force_login(self.owner)
        page = self.client.get("/purchases/?kind=service")
        self.assertContains(page, 'data-phase="14"')
        self.assertContains(page, "phase-14.json")
        self.assertContains(page, 'id="purchaseNew"')
        self.assertContains(page, 'id="pGrid"')
        self.assertNotContains(page, "phase-13.json")
        form = self.client.get("/purchases/new/?kind=service")
        self.assertContains(form, 'data-page="form"')
        self.assertContains(form, 'data-role="purchase_service"')
        self.assertContains(form, 'id="purchaseAmount"')
        self.assertContains(form, "id_declared_amount")
        self.assertContains(form, 'id="btnDetails"')
        self.assertContains(form, 'id="btnProfile"')
        self.assertContains(form, 'id="btnSavePrint"')
        self.assertContains(form, 'id="id_party"')
        self.assertContains(form, 'id="purCash"')
        self.assertContains(form, 'id="purchaseForm"')
        self.assertNotContains(form, 'id="entryStrip"')
        self.assertNotContains(form, 'id="purOrders"')
        self.assertContains(form, 'data-next="/purchases/new/?kind=debit"')
        debit_note = self.client.get("/bills/new/?kind=debit&source=blank")
        self.assertContains(debit_note, 'data-next="/purchases/new/?kind=service"')
        self.assertNotContains(form, "phase-13.json")
        self.assertNotContains(self.client.get("/purchases/new/?kind=debit"), "phase-14.json")
        debit = self.client.get("/purchases/new/?kind=debit")
        self.assertContains(debit, "phase-15.json")
        self.assertContains(debit, 'data-role="purchase_debit"')
        self.assertContains(debit, 'id="purchaseAgainst"')
        self.assertContains(debit, "id_against_purchase")
        self.assertContains(debit, 'id="entryStrip"')
        self.assertContains(debit, 'id="eProduct"')
        self.assertContains(debit, 'id="eQty"')
        self.assertContains(debit, 'id="id_party"')
        picker = self.client.get("/tutorial/")
        self.assertContains(picker, "/purchases/new/?kind=service")
        body = Path("core/static/core/tutorial/phase-14.json").read_text()
        self.assertIn("500", body)
        self.assertIn("No stock", body)
        self.assertIn("no inventory line", body)
        self.assertNotIn("F2", body)
        self.assertNotIn("Esc", body)
        self.assertIn("servicePurchases", Path("core/static/core/tutorial.js").read_text())

        supplier = Party.objects.create(name="Keep Service Supplier", party_type="supplier", state_code="27")
        payload = {
            "party": str(supplier.pk),
            "purchase_date": timezone.localdate().isoformat(),
            "kind": "service",
            "gst_percent": "0",
            "tax_amount": "0",
            "declared_amount": "500",
            "lines-TOTAL_FORMS": "0",
            "lines-INITIAL_FORMS": "0",
            "lines-MIN_NUM_FORMS": "0",
            "lines-MAX_NUM_FORMS": "1000",
            "charges-TOTAL_FORMS": "0",
            "charges-INITIAL_FORMS": "0",
            "charges-MIN_NUM_FORMS": "0",
            "charges-MAX_NUM_FORMS": "1000",
        }

        self.client.cookies["knovera_tutorial"] = "1"
        before = Purchase.objects.count()
        blocked = self.client.post("/purchases/new/?kind=service", payload)
        self.assertEqual(blocked.status_code, 409)
        self.assertEqual(Purchase.objects.count(), before)
        self.assertFalse(Purchase.objects.filter(doc_type=Purchase.DocType.SERVICE).exists())

        kept = Purchase.objects.create(
            party=supplier, purchase_date=timezone.localdate(), doc_type=Purchase.DocType.SERVICE,
        )
        denied = self.client.post(f"/purchases/{kept.pk}/delete/")
        self.assertEqual(denied.status_code, 409)
        self.assertTrue(Purchase.objects.filter(pk=kept.pk).exists())

        edited = self.client.post(f"/purchases/{kept.pk}/?mode=edit", payload)
        self.assertEqual(edited.status_code, 409)
        kept.refresh_from_db()
        self.assertEqual(kept.party_id, supplier.pk)

        del self.client.cookies["knovera_tutorial"]
        saved = self.client.post("/purchases/new/?kind=service", payload)
        self.assertNotEqual(saved.status_code, 409)
        self.assertTrue(
            Purchase.objects.exclude(pk=kept.pk).filter(doc_type=Purchase.DocType.SERVICE).exists()
        )

    def test_phase_15_debit_note_practice_is_not_a_purchase(self):
        from pathlib import Path

        from django.utils import timezone

        from .models import Party, Product, Purchase, Unit

        self.client.force_login(self.owner)
        page = self.client.get("/purchases/?kind=debit")
        self.assertContains(page, 'data-phase="15"')
        self.assertContains(page, "phase-15.json")
        self.assertContains(page, 'id="purchaseNew"')
        self.assertContains(page, 'id="pGrid"')
        self.assertNotContains(page, "phase-14.json")
        form = self.client.get("/purchases/new/?kind=debit")
        self.assertContains(form, 'data-page="form"')
        self.assertContains(form, 'data-role="purchase_debit"')
        self.assertContains(form, 'id="purchaseAgainst"')
        self.assertContains(form, "id_against_purchase")
        self.assertContains(form, 'id="btnDetails"')
        self.assertContains(form, 'id="btnProfile"')
        self.assertContains(form, 'id="btnSavePrint"')
        self.assertContains(form, 'id="id_party"')
        self.assertContains(form, 'id="eProduct"')
        self.assertContains(form, 'id="eQty"')
        self.assertContains(form, 'id="entryStrip"')
        self.assertContains(form, 'id="purCash"')
        self.assertContains(form, 'id="purchaseForm"')
        self.assertNotContains(form, 'id="purOrders"')
        self.assertContains(form, 'data-next="/purchases/new/?kind=debit_no_inv"')
        service = self.client.get("/purchases/new/?kind=service")
        self.assertContains(service, 'data-next="/purchases/new/?kind=debit"')
        self.assertNotContains(form, "phase-14.json")
        self.assertNotContains(self.client.get("/purchases/new/?kind=debit_no_inv"), "phase-15.json")
        debit_no_inv = self.client.get("/purchases/new/?kind=debit_no_inv")
        self.assertContains(debit_no_inv, "phase-16.json")
        self.assertContains(debit_no_inv, 'data-role="purchase_debit_no_inv"')
        self.assertContains(debit_no_inv, 'id="purchaseAmount"')
        self.assertContains(debit_no_inv, "id_declared_amount")
        self.assertContains(debit_no_inv, 'id="purchaseAgainst"')
        self.assertContains(debit_no_inv, "id_against_purchase")
        self.assertContains(debit_no_inv, 'id="id_party"')
        self.assertContains(debit_no_inv, 'id="purCash"')
        self.assertNotContains(debit_no_inv, 'id="entryStrip"')
        picker = self.client.get("/tutorial/")
        self.assertContains(picker, "/purchases/new/?kind=debit")
        body = Path("core/static/core/tutorial/phase-15.json").read_text()
        self.assertIn("TUT-P-1", body)
        self.assertIn("Tutorial RM", body)
        self.assertIn("sends stock back out", body)
        self.assertIn("reduces that purchase", body)
        self.assertNotIn("F2", body)
        self.assertNotIn("Esc", body)
        self.assertIn("purchaseDebitNotes", Path("core/static/core/tutorial.js").read_text())

        Unit.ensure_standards()
        kg = Unit.objects.get(code="KG")
        supplier = Party.objects.create(name="Keep Debit Supplier", party_type="supplier", state_code="27")
        product = Product.objects.create(name="Keep RM", unit=kg)
        invoice_payload = {
            "party": str(supplier.pk),
            "purchase_date": timezone.localdate().isoformat(),
            "kind": "invoice",
            "gst_percent": "0",
            "tax_amount": "0",
            "lines-TOTAL_FORMS": "1",
            "lines-INITIAL_FORMS": "0",
            "lines-MIN_NUM_FORMS": "0",
            "lines-MAX_NUM_FORMS": "1000",
            "charges-TOTAL_FORMS": "0",
            "charges-INITIAL_FORMS": "0",
            "charges-MIN_NUM_FORMS": "0",
            "charges-MAX_NUM_FORMS": "1000",
            "lines-0-product": str(product.pk),
            "lines-0-qty": "25",
            "lines-0-rate": "80",
            "lines-0-discount_percent": "0",
            "lines-0-gst_percent": "0",
        }
        debit_payload = {
            **invoice_payload,
            "kind": "debit",
            "lines-0-qty": "5",
        }

        self.client.cookies["knovera_tutorial"] = "1"
        before = Purchase.objects.count()
        blocked = self.client.post("/purchases/new/?kind=debit", debit_payload)
        self.assertEqual(blocked.status_code, 409)
        self.assertEqual(Purchase.objects.count(), before)
        self.assertFalse(Purchase.objects.filter(doc_type=Purchase.DocType.DEBIT_NOTE).exists())

        kept = Purchase.objects.create(
            party=supplier, purchase_date=timezone.localdate(), doc_type=Purchase.DocType.DEBIT_NOTE,
        )
        denied = self.client.post(f"/purchases/{kept.pk}/delete/")
        self.assertEqual(denied.status_code, 409)
        self.assertTrue(Purchase.objects.filter(pk=kept.pk).exists())

        edited = self.client.post(f"/purchases/{kept.pk}/?mode=edit", debit_payload)
        self.assertEqual(edited.status_code, 409)
        kept.refresh_from_db()
        self.assertEqual(kept.party_id, supplier.pk)

        del self.client.cookies["knovera_tutorial"]
        bought = self.client.post("/purchases/new/?kind=invoice", invoice_payload)
        self.assertNotEqual(bought.status_code, 409)
        invoice = Purchase.objects.exclude(pk=kept.pk).get()
        debit_payload["against_purchase"] = str(invoice.pk)
        saved = self.client.post("/purchases/new/?kind=debit", debit_payload)
        self.assertNotEqual(saved.status_code, 409)
        self.assertTrue(
            Purchase.objects.exclude(pk=kept.pk).filter(doc_type=Purchase.DocType.DEBIT_NOTE).exists()
        )

    def test_phase_16_debit_note_no_inv_practice_is_not_a_purchase(self):
        from pathlib import Path

        from django.utils import timezone

        from .models import Party, Purchase

        self.client.force_login(self.owner)
        page = self.client.get("/purchases/?kind=debit_no_inv")
        self.assertContains(page, 'data-phase="16"')
        self.assertContains(page, "phase-16.json")
        self.assertContains(page, 'id="purchaseNew"')
        self.assertContains(page, 'id="pGrid"')
        self.assertNotContains(page, "phase-15.json")
        form = self.client.get("/purchases/new/?kind=debit_no_inv")
        self.assertContains(form, 'data-page="form"')
        self.assertContains(form, 'data-role="purchase_debit_no_inv"')
        self.assertContains(form, 'id="purchaseAmount"')
        self.assertContains(form, "id_declared_amount")
        self.assertContains(form, 'id="purchaseAgainst"')
        self.assertContains(form, "id_against_purchase")
        self.assertContains(form, 'id="btnDetails"')
        self.assertContains(form, 'id="btnProfile"')
        self.assertContains(form, 'id="btnSavePrint"')
        self.assertContains(form, 'id="id_party"')
        self.assertContains(form, 'id="purCash"')
        self.assertContains(form, 'id="purchaseForm"')
        self.assertNotContains(form, 'id="entryStrip"')
        self.assertNotContains(form, 'id="purOrders"')
        self.assertContains(form, 'data-next="/purchases/new/?kind=challan"')
        debit = self.client.get("/purchases/new/?kind=debit")
        self.assertContains(debit, 'data-next="/purchases/new/?kind=debit_no_inv"')
        self.assertNotContains(form, "phase-15.json")
        self.assertNotContains(self.client.get("/purchases/new/?kind=challan"), "phase-16.json")
        challan = self.client.get("/purchases/new/?kind=challan")
        self.assertContains(challan, "phase-17.json")
        self.assertContains(challan, 'data-role="purchase_challan"')
        self.assertContains(challan, 'id="entryStrip"')
        self.assertContains(challan, 'id="eProduct"')
        self.assertContains(challan, 'id="eQty"')
        self.assertContains(challan, 'id="id_party"')
        self.assertContains(challan, 'id="purchasePrintRate"')
        self.assertContains(challan, "id_print_with_rate")
        self.assertContains(challan, "Print Challan with Rate")
        self.assertContains(challan, 'id="btnDetails"')
        self.assertContains(challan, 'id="btnProfile"')
        self.assertNotContains(challan, 'id="purCash"')
        self.assertNotContains(challan, 'id="purchaseAmount"')
        picker = self.client.get("/tutorial/")
        self.assertContains(picker, "/purchases/new/?kind=debit_no_inv")
        body = Path("core/static/core/tutorial/phase-16.json").read_text()
        self.assertIn("100", body)
        self.assertIn("Money only", body)
        self.assertIn("optional", body)
        self.assertNotIn("F2", body)
        self.assertNotIn("Esc", body)
        self.assertIn("purchaseDebitNoInv", Path("core/static/core/tutorial.js").read_text())

        supplier = Party.objects.create(name="Keep Debit No Inv Supplier", party_type="supplier", state_code="27")
        payload = {
            "party": str(supplier.pk),
            "purchase_date": timezone.localdate().isoformat(),
            "kind": "debit_no_inv",
            "gst_percent": "0",
            "tax_amount": "0",
            "declared_amount": "100",
            "lines-TOTAL_FORMS": "0",
            "lines-INITIAL_FORMS": "0",
            "lines-MIN_NUM_FORMS": "0",
            "lines-MAX_NUM_FORMS": "1000",
            "charges-TOTAL_FORMS": "0",
            "charges-INITIAL_FORMS": "0",
            "charges-MIN_NUM_FORMS": "0",
            "charges-MAX_NUM_FORMS": "1000",
        }

        self.client.cookies["knovera_tutorial"] = "1"
        before = Purchase.objects.count()
        blocked = self.client.post("/purchases/new/?kind=debit_no_inv", payload)
        self.assertEqual(blocked.status_code, 409)
        self.assertEqual(Purchase.objects.count(), before)
        self.assertFalse(Purchase.objects.filter(doc_type=Purchase.DocType.DEBIT_NO_INV).exists())

        kept = Purchase.objects.create(
            party=supplier, purchase_date=timezone.localdate(), doc_type=Purchase.DocType.DEBIT_NO_INV,
        )
        denied = self.client.post(f"/purchases/{kept.pk}/delete/")
        self.assertEqual(denied.status_code, 409)
        self.assertTrue(Purchase.objects.filter(pk=kept.pk).exists())

        edited = self.client.post(f"/purchases/{kept.pk}/?mode=edit", payload)
        self.assertEqual(edited.status_code, 409)
        kept.refresh_from_db()
        self.assertEqual(kept.party_id, supplier.pk)

        del self.client.cookies["knovera_tutorial"]
        saved = self.client.post("/purchases/new/?kind=debit_no_inv", payload)
        self.assertNotEqual(saved.status_code, 409)
        self.assertTrue(
            Purchase.objects.exclude(pk=kept.pk).filter(doc_type=Purchase.DocType.DEBIT_NO_INV).exists()
        )

    def test_phase_17_challan_practice_is_not_a_purchase(self):
        from pathlib import Path

        from django.utils import timezone

        from .models import Party, Product, Purchase, Unit

        self.client.force_login(self.owner)
        page = self.client.get("/purchases/?kind=challan")
        self.assertContains(page, 'data-phase="17"')
        self.assertContains(page, "phase-17.json")
        self.assertContains(page, 'id="purchaseNew"')
        self.assertContains(page, 'id="pGrid"')
        self.assertNotContains(page, "phase-16.json")
        form = self.client.get("/purchases/new/?kind=challan")
        self.assertContains(form, 'data-page="form"')
        self.assertContains(form, 'data-role="purchase_challan"')
        self.assertContains(form, 'id="purchasePrintRate"')
        self.assertContains(form, "id_print_with_rate")
        self.assertContains(form, "Print Challan with Rate")
        self.assertContains(form, 'id="btnDetails"')
        self.assertContains(form, 'id="btnProfile"')
        self.assertContains(form, 'id="btnSavePrint"')
        self.assertContains(form, 'id="id_party"')
        self.assertContains(form, 'id="eProduct"')
        self.assertContains(form, 'id="eQty"')
        self.assertContains(form, 'id="entryStrip"')
        self.assertContains(form, 'id="purchaseForm"')
        self.assertNotContains(form, 'id="purCash"')
        self.assertNotContains(form, 'id="purchaseAmount"')
        self.assertNotContains(form, 'id="purchaseAgainst"')
        self.assertNotContains(form, 'id="purOrders"')
        self.assertContains(form, 'data-next="/purchases/new/?kind=journal_credit"')
        debit_no_inv = self.client.get("/purchases/new/?kind=debit_no_inv")
        self.assertContains(debit_no_inv, 'data-next="/purchases/new/?kind=challan"')
        self.assertNotContains(form, "phase-16.json")
        self.assertNotContains(self.client.get("/purchases/new/?kind=journal_credit"), "phase-17.json")
        journal_credit = self.client.get("/purchases/new/?kind=journal_credit")
        self.assertContains(journal_credit, "phase-18.json")
        self.assertContains(journal_credit, 'data-role="purchase_journal_credit"')
        self.assertContains(journal_credit, 'id="purchaseAmount"')
        self.assertContains(journal_credit, "id_declared_amount")
        self.assertContains(journal_credit, 'id="id_party"')
        self.assertContains(journal_credit, 'id="purCash"')
        self.assertContains(journal_credit, 'id="btnDetails"')
        self.assertContains(journal_credit, 'id="btnProfile"')
        self.assertNotContains(journal_credit, 'id="entryStrip"')
        self.assertNotContains(journal_credit, 'id="purchasePrintRate"')
        self.assertNotContains(journal_credit, 'id="purchaseAgainst"')
        picker = self.client.get("/tutorial/")
        self.assertContains(picker, "/purchases/new/?kind=challan")
        body = Path("core/static/core/tutorial/phase-17.json").read_text()
        self.assertIn("Tutorial RM", body)
        self.assertIn("qty 10", body)
        self.assertIn("Print Challan with Rate stays off", body)
        self.assertIn("A challan is a paper", body)
        self.assertIn("does not create a payable", body)
        self.assertIn("does not move stock", body)
        self.assertNotIn("F2", body)
        self.assertNotIn("Esc", body)
        self.assertIn("purchaseChallans", Path("core/static/core/tutorial.js").read_text())

        Unit.ensure_standards()
        kg = Unit.objects.get(code="KG")
        supplier = Party.objects.create(name="Keep Challan Supplier", party_type="supplier", state_code="27")
        product = Product.objects.create(name="Keep RM", unit=kg)
        payload = {
            "party": str(supplier.pk),
            "purchase_date": timezone.localdate().isoformat(),
            "kind": "challan",
            "gst_percent": "0",
            "tax_amount": "0",
            "lines-TOTAL_FORMS": "1",
            "lines-INITIAL_FORMS": "0",
            "lines-MIN_NUM_FORMS": "0",
            "lines-MAX_NUM_FORMS": "1000",
            "charges-TOTAL_FORMS": "0",
            "charges-INITIAL_FORMS": "0",
            "charges-MIN_NUM_FORMS": "0",
            "charges-MAX_NUM_FORMS": "1000",
            "lines-0-product": str(product.pk),
            "lines-0-qty": "10",
            "lines-0-rate": "0",
            "lines-0-discount_percent": "0",
            "lines-0-gst_percent": "0",
        }

        self.client.cookies["knovera_tutorial"] = "1"
        before = Purchase.objects.count()
        blocked = self.client.post("/purchases/new/?kind=challan", payload)
        self.assertEqual(blocked.status_code, 409)
        self.assertEqual(Purchase.objects.count(), before)
        self.assertFalse(Purchase.objects.filter(doc_type=Purchase.DocType.CHALLAN).exists())

        kept = Purchase.objects.create(
            party=supplier, purchase_date=timezone.localdate(), doc_type=Purchase.DocType.CHALLAN,
        )
        denied = self.client.post(f"/purchases/{kept.pk}/delete/")
        self.assertEqual(denied.status_code, 409)
        self.assertTrue(Purchase.objects.filter(pk=kept.pk).exists())

        edited = self.client.post(f"/purchases/{kept.pk}/?mode=edit", payload)
        self.assertEqual(edited.status_code, 409)
        kept.refresh_from_db()
        self.assertEqual(kept.party_id, supplier.pk)

        del self.client.cookies["knovera_tutorial"]
        saved = self.client.post("/purchases/new/?kind=challan", payload)
        self.assertNotEqual(saved.status_code, 409)
        self.assertTrue(
            Purchase.objects.exclude(pk=kept.pk).filter(doc_type=Purchase.DocType.CHALLAN).exists()
        )

    def test_phase_18_journal_credit_practice_is_not_a_purchase(self):
        from pathlib import Path

        from django.utils import timezone

        from .models import Party, Purchase

        self.client.force_login(self.owner)
        page = self.client.get("/purchases/?kind=journal_credit")
        self.assertContains(page, 'data-phase="18"')
        self.assertContains(page, "phase-18.json")
        self.assertContains(page, 'id="purchaseNew"')
        self.assertContains(page, 'id="pGrid"')
        self.assertNotContains(page, "phase-17.json")
        form = self.client.get("/purchases/new/?kind=journal_credit")
        self.assertContains(form, 'data-page="form"')
        self.assertContains(form, 'data-role="purchase_journal_credit"')
        self.assertContains(form, 'id="purchaseAmount"')
        self.assertContains(form, "id_declared_amount")
        self.assertContains(form, 'id="btnDetails"')
        self.assertContains(form, 'id="btnProfile"')
        self.assertContains(form, 'id="btnSavePrint"')
        self.assertContains(form, 'id="id_party"')
        self.assertContains(form, 'id="purCash"')
        self.assertContains(form, 'id="purchaseForm"')
        self.assertNotContains(form, 'id="entryStrip"')
        self.assertNotContains(form, 'id="purchasePrintRate"')
        self.assertNotContains(form, 'id="purchaseAgainst"')
        self.assertNotContains(form, 'id="purOrders"')
        self.assertContains(form, 'data-next="/vouchers/receipt/new/"')
        challan = self.client.get("/purchases/new/?kind=challan")
        self.assertContains(challan, 'data-next="/purchases/new/?kind=journal_credit"')
        self.assertNotContains(form, "phase-17.json")
        self.assertNotContains(self.client.get("/vouchers/receipt/new/"), "phase-18.json")
        picker = self.client.get("/tutorial/")
        self.assertContains(picker, "/purchases/new/?kind=journal_credit")
        body = Path("core/static/core/tutorial/phase-18.json").read_text()
        self.assertIn("100", body)
        self.assertIn("Supplier credit", body)
        self.assertIn("No stock", body)
        self.assertNotIn("F2", body)
        self.assertNotIn("Esc", body)
        self.assertIn("purchaseJournalCredits", Path("core/static/core/tutorial.js").read_text())

        supplier = Party.objects.create(name="Keep Journal Credit Supplier", party_type="supplier", state_code="27")
        payload = {
            "party": str(supplier.pk),
            "purchase_date": timezone.localdate().isoformat(),
            "kind": "journal_credit",
            "gst_percent": "0",
            "tax_amount": "0",
            "declared_amount": "100",
            "lines-TOTAL_FORMS": "0",
            "lines-INITIAL_FORMS": "0",
            "lines-MIN_NUM_FORMS": "0",
            "lines-MAX_NUM_FORMS": "1000",
            "charges-TOTAL_FORMS": "0",
            "charges-INITIAL_FORMS": "0",
            "charges-MIN_NUM_FORMS": "0",
            "charges-MAX_NUM_FORMS": "1000",
        }

        self.client.cookies["knovera_tutorial"] = "1"
        before = Purchase.objects.count()
        blocked = self.client.post("/purchases/new/?kind=journal_credit", payload)
        self.assertEqual(blocked.status_code, 409)
        self.assertEqual(Purchase.objects.count(), before)
        self.assertFalse(Purchase.objects.filter(doc_type=Purchase.DocType.JOURNAL_CREDIT).exists())

        kept = Purchase.objects.create(
            party=supplier, purchase_date=timezone.localdate(), doc_type=Purchase.DocType.JOURNAL_CREDIT,
        )
        denied = self.client.post(f"/purchases/{kept.pk}/delete/")
        self.assertEqual(denied.status_code, 409)
        self.assertTrue(Purchase.objects.filter(pk=kept.pk).exists())

        edited = self.client.post(f"/purchases/{kept.pk}/?mode=edit", payload)
        self.assertEqual(edited.status_code, 409)
        kept.refresh_from_db()
        self.assertEqual(kept.party_id, supplier.pk)

        del self.client.cookies["knovera_tutorial"]
        saved = self.client.post("/purchases/new/?kind=journal_credit", payload)
        self.assertNotEqual(saved.status_code, 409)
        self.assertTrue(
            Purchase.objects.exclude(pk=kept.pk).filter(doc_type=Purchase.DocType.JOURNAL_CREDIT).exists()
        )

    def test_phase_19_receipt_practice_is_not_a_voucher(self):
        from pathlib import Path

        from django.utils import timezone

        from .models import Party, PartyVoucher

        self.client.force_login(self.owner)
        page = self.client.get("/vouchers/receipt/")
        self.assertContains(page, 'data-phase="19"')
        self.assertContains(page, "phase-19.json")
        self.assertContains(page, 'id="voucherNew"')
        self.assertContains(page, 'id="vGrid"')
        self.assertNotContains(page, "phase-18.json")
        form = self.client.get("/vouchers/receipt/new/")
        self.assertContains(form, 'data-page="form"')
        self.assertContains(form, 'data-role="receipt"')
        self.assertContains(form, 'id="voucherEntryForm"')
        self.assertContains(form, 'id="accountPick"')
        self.assertContains(form, 'id="entryAmount"')
        self.assertContains(form, 'id="id_note"')
        self.assertContains(form, 'id="id_bank"')
        self.assertContains(form, 'id="id_reference"')
        self.assertContains(form, 'id="linesGrid"')
        self.assertContains(form, 'id="billGrid"')
        self.assertContains(form, 'id="billEmpty"')
        self.assertContains(form, 'id="btnAddBank"')
        self.assertContains(form, 'id="btnAddLine"')
        self.assertContains(form, 'name="deposit"')
        self.assertContains(form, 'value="cash"')
        self.assertContains(form, 'value="bank"')
        self.assertContains(form, "F6 Print Voucher")
        self.assertContains(form, "F7 Print Receipt")
        self.assertContains(form, "Against bills")
        self.assertContains(form, 'data-next="/vouchers/payment/new/"')
        journal = self.client.get("/purchases/new/?kind=journal_credit")
        self.assertContains(journal, 'data-next="/vouchers/receipt/new/"')
        self.assertNotContains(form, "phase-18.json")
        self.assertNotContains(self.client.get("/vouchers/payment/new/"), "phase-19.json")
        picker = self.client.get("/tutorial/")
        self.assertContains(picker, "/vouchers/receipt/new/")
        body = Path("core/static/core/tutorial/phase-19.json").read_text()
        self.assertIn("1,000", body)
        self.assertIn("Tutorial receipt", body)
        self.assertIn("TUT-S-1", body)
        self.assertIn("Tutorial Bank", body)
        self.assertIn("UPI", body)
        self.assertIn("NEFT", body)
        self.assertIn("Cash posts to cash", body)
        self.assertIn("on account", body)
        self.assertNotIn("F2", body)
        self.assertNotIn("Esc", body)
        js = Path("core/static/core/tutorial.js").read_text()
        self.assertIn("saveReceipt", js)
        self.assertIn('key: "receipts"', js)

        customer = Party.objects.create(name="Keep Receipt Customer", party_type="customer", state_code="27")
        payload = {
            "party": str(customer.pk),
            "voucher_date": timezone.localdate().isoformat(),
            "amount": "1000",
            "deposit": "cash",
            "mode": "cash",
            "note": "Tutorial receipt",
            "lines-TOTAL_FORMS": "1",
            "lines-INITIAL_FORMS": "0",
            "lines-MIN_NUM_FORMS": "0",
            "lines-MAX_NUM_FORMS": "1000",
            "lines-0-account_key": f"party:{customer.pk}",
            "lines-0-amount": "1000",
            "lines-0-narration": "Tutorial receipt",
            "lines-0-sort_order": "0",
            "adjusts-TOTAL_FORMS": "0",
            "adjusts-INITIAL_FORMS": "0",
            "adjusts-MIN_NUM_FORMS": "0",
            "adjusts-MAX_NUM_FORMS": "1000",
        }

        self.client.cookies["knovera_tutorial"] = "1"
        before = PartyVoucher.objects.count()
        blocked = self.client.post("/vouchers/receipt/new/", payload)
        self.assertEqual(blocked.status_code, 409)
        self.assertEqual(PartyVoucher.objects.count(), before)
        self.assertFalse(PartyVoucher.objects.filter(voucher_type=PartyVoucher.Type.RECEIPT).exists())

        kept = PartyVoucher.objects.create(
            party=customer, voucher_type=PartyVoucher.Type.RECEIPT, amount=Decimal("10.00"),
        )
        denied = self.client.post(f"/vouchers/receipt/{kept.pk}/delete/")
        self.assertEqual(denied.status_code, 409)
        self.assertTrue(PartyVoucher.objects.filter(pk=kept.pk).exists())

        edited = self.client.post(f"/vouchers/receipt/{kept.pk}/?mode=edit", payload)
        self.assertEqual(edited.status_code, 409)
        kept.refresh_from_db()
        self.assertEqual(kept.party_id, customer.pk)

        del self.client.cookies["knovera_tutorial"]
        saved = self.client.post("/vouchers/receipt/new/", payload)
        self.assertNotEqual(saved.status_code, 409)
        self.assertTrue(
            PartyVoucher.objects.exclude(pk=kept.pk).filter(voucher_type=PartyVoucher.Type.RECEIPT).exists()
        )

    def test_phase_20_payment_practice_is_not_a_voucher(self):
        from pathlib import Path

        from django.utils import timezone

        from .models import Party, PartyVoucher

        self.client.force_login(self.owner)
        page = self.client.get("/vouchers/payment/")
        self.assertContains(page, 'data-phase="20"')
        self.assertContains(page, "phase-20.json")
        self.assertContains(page, 'id="voucherNew"')
        self.assertContains(page, 'id="vGrid"')
        self.assertNotContains(page, "phase-19.json")
        form = self.client.get("/vouchers/payment/new/")
        self.assertContains(form, 'data-page="form"')
        self.assertContains(form, 'data-role="payment"')
        self.assertContains(form, 'id="voucherEntryForm"')
        self.assertContains(form, 'id="accountPick"')
        self.assertContains(form, 'id="entryAmount"')
        self.assertContains(form, 'id="id_note"')
        self.assertContains(form, 'id="id_bank"')
        self.assertContains(form, 'id="id_reference"')
        self.assertContains(form, 'id="linesGrid"')
        self.assertContains(form, 'id="billGrid"')
        self.assertContains(form, 'id="billEmpty"')
        self.assertContains(form, 'id="btnAddBank"')
        self.assertContains(form, 'id="btnAddLine"')
        self.assertContains(form, 'name="deposit"')
        self.assertContains(form, 'value="cash"')
        self.assertContains(form, 'value="bank"')
        self.assertContains(form, "F6 Print Voucher")
        self.assertContains(form, "F7 Print Payment")
        self.assertContains(form, "Against bills")
        self.assertContains(form, 'data-next="/production/new/"')
        receipt = self.client.get("/vouchers/receipt/new/")
        self.assertContains(receipt, 'data-next="/vouchers/payment/new/"')
        self.assertNotContains(form, "phase-19.json")
        self.assertNotContains(self.client.get("/production/new/"), "phase-20.json")
        picker = self.client.get("/tutorial/")
        self.assertContains(picker, "/vouchers/payment/new/")
        body = Path("core/static/core/tutorial/phase-20.json").read_text()
        self.assertIn("2,000", body)
        self.assertIn("Tutorial Supplier", body)
        self.assertIn("TUT-P-1", body)
        self.assertIn("money out to the supplier", body)
        self.assertNotIn("F2", body)
        self.assertNotIn("Esc", body)
        js = Path("core/static/core/tutorial.js").read_text()
        self.assertIn("savePayment", js)
        self.assertIn('key: "payments"', js)

        supplier = Party.objects.create(name="Keep Payment Supplier", party_type="supplier", state_code="27")
        payload = {
            "party": str(supplier.pk),
            "voucher_date": timezone.localdate().isoformat(),
            "amount": "2000",
            "deposit": "cash",
            "mode": "cash",
            "note": "Tutorial payment",
            "lines-TOTAL_FORMS": "1",
            "lines-INITIAL_FORMS": "0",
            "lines-MIN_NUM_FORMS": "0",
            "lines-MAX_NUM_FORMS": "1000",
            "lines-0-account_key": f"party:{supplier.pk}",
            "lines-0-amount": "2000",
            "lines-0-narration": "Tutorial payment",
            "lines-0-sort_order": "0",
            "adjusts-TOTAL_FORMS": "0",
            "adjusts-INITIAL_FORMS": "0",
            "adjusts-MIN_NUM_FORMS": "0",
            "adjusts-MAX_NUM_FORMS": "1000",
        }

        self.client.cookies["knovera_tutorial"] = "1"
        before = PartyVoucher.objects.count()
        blocked = self.client.post("/vouchers/payment/new/", payload)
        self.assertEqual(blocked.status_code, 409)
        self.assertEqual(PartyVoucher.objects.count(), before)
        self.assertFalse(PartyVoucher.objects.filter(voucher_type=PartyVoucher.Type.PAYMENT).exists())

        kept = PartyVoucher.objects.create(
            party=supplier, voucher_type=PartyVoucher.Type.PAYMENT, amount=Decimal("10.00"),
        )
        denied = self.client.post(f"/vouchers/payment/{kept.pk}/delete/")
        self.assertEqual(denied.status_code, 409)
        self.assertTrue(PartyVoucher.objects.filter(pk=kept.pk).exists())

        edited = self.client.post(f"/vouchers/payment/{kept.pk}/?mode=edit", payload)
        self.assertEqual(edited.status_code, 409)
        kept.refresh_from_db()
        self.assertEqual(kept.party_id, supplier.pk)

        del self.client.cookies["knovera_tutorial"]
        saved = self.client.post("/vouchers/payment/new/", payload)
        self.assertNotEqual(saved.status_code, 409)
        self.assertTrue(
            PartyVoucher.objects.exclude(pk=kept.pk).filter(voucher_type=PartyVoucher.Type.PAYMENT).exists()
        )

    def test_phase_21_production_practice_is_not_an_entry(self):
        from pathlib import Path

        from django.utils import timezone

        from .models import Product, ProductionEntry, ProductionEntryLine, Unit

        self.client.force_login(self.owner)
        page = self.client.get("/production/")
        self.assertContains(page, 'data-phase="21"')
        self.assertContains(page, "phase-21.json")
        self.assertContains(page, 'id="productionNew"')
        self.assertContains(page, 'id="enGrid"')
        self.assertNotContains(page, "phase-20.json")
        form = self.client.get("/production/new/")
        self.assertContains(form, 'data-page="form"')
        self.assertContains(form, 'data-role="production"')
        self.assertContains(form, 'id="entryForm"')
        self.assertContains(form, 'id="eProduct"')
        self.assertContains(form, 'id="eQty"')
        self.assertContains(form, 'id="stockTable"')
        self.assertContains(form, 'id="entryStrip"')
        self.assertContains(form, 'id="btnAddLine"')
        self.assertContains(form, 'class="ibar new"')
        self.assertContains(form, 'class="ibar edit"')
        self.assertContains(form, 'class="ibar save"')
        self.assertContains(form, 'class="ibar print')
        self.assertContains(form, 'class="ibar exit"')
        self.assertContains(form, "Add product")
        self.assertContains(form, 'data-next="/reels/returns/new/"')
        self.assertNotContains(form, "F4 Delete")
        self.assertNotContains(form, "ibar del")
        self.assertNotContains(form, "phase-20.json")
        payment = self.client.get("/vouchers/payment/new/")
        self.assertContains(payment, 'data-next="/production/new/"')
        self.assertRedirects(
            self.client.get("/reels/returns/new/"),
            "/bills/new/?kind=credit&source=blank",
        )
        picker = self.client.get("/tutorial/")
        self.assertContains(picker, "/production/new/")
        body = Path("core/static/core/tutorial/phase-21.json").read_text()
        self.assertIn("Tutorial FG", body)
        self.assertIn("qty 10", body)
        self.assertIn("adds finished goods to stock", body)
        self.assertNotIn("F2", body)
        self.assertNotIn("Esc", body)
        self.assertNotIn("Delete", body)
        js = Path("core/static/core/tutorial.js").read_text()
        self.assertIn("saveProduction", js)
        self.assertIn('key: "productions"', js)

        Unit.ensure_standards()
        nos = Unit.objects.get(code="NOS")
        product = Product.objects.create(name="Keep FG", unit=nos)
        payload = {
            "doc_no": "21",
            "entry_date": timezone.localdate().isoformat(),
            "remarks": "Tutorial production",
            "lines-TOTAL_FORMS": "1",
            "lines-INITIAL_FORMS": "0",
            "lines-MIN_NUM_FORMS": "0",
            "lines-MAX_NUM_FORMS": "1000",
            "lines-0-product": str(product.pk),
            "lines-0-qty": "10",
            "lines-0-sort_order": "0",
        }

        self.client.cookies["knovera_tutorial"] = "1"
        before = ProductionEntry.objects.count()
        blocked = self.client.post("/production/new/", payload)
        self.assertEqual(blocked.status_code, 409)
        self.assertEqual(ProductionEntry.objects.count(), before)

        kept = ProductionEntry.objects.create(doc_no=1, remarks="keep")
        ProductionEntryLine.objects.create(entry=kept, product=product, qty=Decimal("1"))
        denied = self.client.post(f"/production/{kept.pk}/delete/")
        self.assertEqual(denied.status_code, 409)
        self.assertTrue(ProductionEntry.objects.filter(pk=kept.pk).exists())

        edited = self.client.post(f"/production/{kept.pk}/?mode=edit", payload)
        self.assertEqual(edited.status_code, 409)
        kept.refresh_from_db()
        self.assertEqual(kept.remarks, "keep")

        del self.client.cookies["knovera_tutorial"]
        saved = self.client.post("/production/new/", payload)
        self.assertNotEqual(saved.status_code, 409)
        self.assertTrue(ProductionEntry.objects.exclude(pk=kept.pk).exists())

    def test_phase_22_empty_return_practice_is_not_a_return(self):
        from pathlib import Path

        from django.utils import timezone

        from .models import EmptyReturn, EmptyReturnLine, PackingMaterial, PackingTransaction, Party

        self.client.force_login(self.owner)
        page = self.client.get("/reels/returns/")
        self.assertContains(page, 'data-phase="22"')
        self.assertContains(page, "phase-22.json")
        self.assertContains(page, 'id="emptyReturnNew"')
        self.assertContains(page, 'id="emptyReturnGrid"')
        self.assertNotContains(page, "phase-21.json")
        form = self.client.get("/reels/returns/new/")
        self.assertRedirects(form, "/bills/new/?kind=credit&source=blank")
        note = self.client.get("/bills/new/?kind=credit&source=blank")
        self.assertContains(note, 'id="reelReturnSwitch"')
        self.assertContains(note, 'value="empty"')
        self.assertContains(note, 'value="full"')
        self.assertNotContains(note, 'id="emptyReelBox"')
        production = self.client.get("/production/new/")
        self.assertContains(production, 'data-next="/reels/returns/new/"')
        self.assertNotContains(self.client.get("/booking/new/"), "phase-22.json")
        book = self.client.get("/booking/new/")
        self.assertContains(book, 'id="bookingForm"')
        self.assertContains(book, 'class="ibar new"')
        self.assertContains(book, 'id="btnSave"')
        self.assertContains(book, 'id="btnSavePrint"')
        self.assertContains(book, 'class="ibar exit"')
        self.assertContains(book, 'id="party"')
        self.assertContains(book, 'id="lineGrid"')
        self.assertContains(book, 'id="addProcessing"')
        self.assertContains(book, "Add processing cost")
        self.assertContains(book, "Customer")
        books = self.client.get("/booking/")
        self.assertContains(books, "+ Book order")
        picker = self.client.get("/tutorial/")
        self.assertContains(picker, "/reels/returns/new/")
        body = Path("core/static/core/tutorial/phase-22.json").read_text()
        self.assertIn("Tutorial Customer", body)
        self.assertIn("Tutorial reel", body)
        self.assertIn("qty 1", body)
        self.assertIn("with customer", body)
        self.assertIn("dispatch sent the reel out", body.lower())
        self.assertNotIn("F2", body)
        self.assertNotIn("Esc", body)
        self.assertNotIn("Delete", body)
        js = Path("core/static/core/tutorial.js").read_text()
        self.assertIn("saveEmptyReturn", js)
        self.assertIn('key: "emptyReturns"', js)

        PackingMaterial.ensure_defaults()
        material = PackingMaterial.objects.get(code="white")
        customer = Party.objects.create(name="Keep Return Customer", party_type="customer", state_code="27")
        PackingTransaction.objects.create(
            packing_material=material,
            party=customer,
            quantity=Decimal("-5"),
            actual_weight_kg=Decimal("0"),
            transaction_type=PackingTransaction.TransactionType.DISPATCH_ISSUE,
        )
        payload = {
            "party": str(customer.pk),
            "return_date": timezone.localdate().isoformat(),
            "notes": "Tutorial empty return",
            "lines-TOTAL_FORMS": "1",
            "lines-INITIAL_FORMS": "0",
            "lines-MIN_NUM_FORMS": "0",
            "lines-MAX_NUM_FORMS": "1000",
            "lines-0-packaging_type": str(material.pk),
            "lines-0-qty": "1",
            "lines-0-actual_weight_kg": "0",
        }

        self.client.cookies["knovera_tutorial"] = "1"
        before = EmptyReturn.objects.count()
        blocked = self.client.post("/reels/returns/new/", payload)
        self.assertEqual(blocked.status_code, 409)
        self.assertEqual(EmptyReturn.objects.count(), before)

        kept = EmptyReturn.objects.create(party=customer, notes="keep")
        EmptyReturnLine.objects.create(empty_return=kept, packaging_type=material, qty=Decimal("1"))
        edited = self.client.post(f"/reels/returns/{kept.pk}/", payload)
        self.assertEqual(edited.status_code, 409)
        kept.refresh_from_db()
        self.assertEqual(kept.notes, "keep")

        del self.client.cookies["knovera_tutorial"]
        saved = self.client.post("/reels/returns/new/", payload)
        self.assertEqual(saved.status_code, 302)
        self.assertFalse(EmptyReturn.objects.exclude(pk=kept.pk).exists())

    def test_phase_23_booking_practice_is_not_an_order(self):
        from pathlib import Path

        from .models import Booking, Party, Product, Unit

        self.client.force_login(self.owner)
        page = self.client.get("/booking/")
        self.assertContains(page, 'data-phase="23"')
        self.assertContains(page, "phase-23.json")
        self.assertContains(page, 'id="bookingNew"')
        self.assertContains(page, 'id="bkGrid"')
        self.assertNotContains(page, "phase-22.json")
        form = self.client.get("/booking/new/")
        self.assertContains(form, 'data-page="form"')
        self.assertContains(form, 'data-role="booking"')
        self.assertContains(form, 'id="bookingForm"')
        self.assertContains(form, 'id="party"')
        self.assertContains(form, 'id="lineGrid"')
        self.assertContains(form, 'id="addProcessing"')
        self.assertContains(form, 'id="btnSave"')
        self.assertContains(form, 'id="btnSavePrint"')
        self.assertContains(form, 'id="bookingConfirm"')
        self.assertContains(form, 'id="bookingDispatch"')
        self.assertContains(form, 'class="ibar new"')
        self.assertContains(form, 'class="ibar edit"')
        self.assertContains(form, 'class="ibar del')
        self.assertContains(form, 'class="ibar save"')
        self.assertContains(form, 'class="ibar print"')
        self.assertContains(form, 'class="ibar exit"')
        self.assertContains(form, "Add processing cost")
        self.assertContains(form, "Customer")
        self.assertContains(form, 'data-next="/expenses/other/new/"')
        self.assertNotContains(form, "phase-22.json")
        empty = self.client.get("/reels/returns/new/")
        self.assertRedirects(empty, "/bills/new/?kind=credit&source=blank")
        self.assertNotContains(self.client.get("/expenses/other/new/"), "phase-23.json")
        expense = self.client.get("/expenses/other/new/")
        self.assertContains(expense, "New other expense")
        self.assertContains(expense, 'id="id_amount"')
        self.assertContains(expense, 'id="id_detail"')
        self.assertContains(expense, ">Save<")
        self.assertContains(expense, "Dashboard")
        self.assertContains(expense, "Ledger")
        self.assertContains(expense, "Electricity")
        self.assertContains(expense, "Employees")
        self.assertContains(expense, "Salary")
        self.assertContains(expense, "Dihadi")
        self.assertContains(expense, "Sales persons")
        self.assertContains(expense, "Commission")
        picker = self.client.get("/tutorial/")
        self.assertContains(picker, "/booking/new/")
        body = Path("core/static/core/tutorial/phase-23.json").read_text()
        self.assertIn("Tutorial Customer", body)
        self.assertIn("Tutorial FG", body)
        self.assertIn("qty 10", body)
        self.assertIn("rate 100", body)
        self.assertIn("Add processing cost", body)
        self.assertIn("reserves quantity", body)
        self.assertIn("blocked while the cookie is set", body)
        self.assertNotIn("F2", body)
        self.assertNotIn("Esc", body)
        js = Path("core/static/core/tutorial.js").read_text()
        self.assertIn("saveBooking", js)
        self.assertIn('key: "bookings"', js)

        Unit.ensure_standards()
        nos = Unit.objects.get(code="NOS")
        product = Product.objects.create(name="Keep Book FG", unit=nos)
        customer = Party.objects.create(
            name="Keep Book Customer", party_type="customer", state_code="27",
        )
        payload = {
            "party_id": customer.pk,
            "lines": [{"product_id": product.pk, "qty": "10", "rate": "100"}],
        }

        self.client.cookies["knovera_tutorial"] = "1"
        quote = self.client.get("/api/booking/default-rate/", {"product_id": product.pk})
        self.assertEqual(quote.status_code, 200)
        before = Booking.objects.count()
        blocked = self.client.post(
            "/api/booking/", json.dumps(payload), content_type="application/json",
        )
        self.assertEqual(blocked.status_code, 409)
        self.assertEqual(Booking.objects.count(), before)

        kept = Booking.create_reserved(
            party=customer,
            lines=[{"product_id": product.pk, "qty": "1", "rate": "10"}],
            status=Booking.Status.DRAFT,
            user=self.owner,
        )
        denied = self.client.post(f"/booking/{kept.pk}/confirm/")
        self.assertEqual(denied.status_code, 409)
        kept.refresh_from_db()
        self.assertEqual(kept.status, Booking.Status.DRAFT)

        updated = self.client.put(
            f"/api/booking/{kept.pk}/",
            json.dumps(payload),
            content_type="application/json",
        )
        self.assertEqual(updated.status_code, 409)

        confirmed = Booking.create_reserved(
            party=customer,
            lines=[{"product_id": product.pk, "qty": "1", "rate": "10"}],
            user=self.owner,
        )
        slipped = self.client.post(f"/booking/{confirmed.pk}/dispatch/")
        self.assertEqual(slipped.status_code, 409)
        confirmed.refresh_from_db()
        self.assertFalse(confirmed.dispatch_id)

        wiped = self.client.post(f"/booking/{kept.pk}/delete/")
        self.assertEqual(wiped.status_code, 409)
        self.assertTrue(Booking.objects.filter(pk=kept.pk).exists())

        del self.client.cookies["knovera_tutorial"]
        saved = self.client.post(
            "/api/booking/", json.dumps(payload), content_type="application/json",
        )
        self.assertNotEqual(saved.status_code, 409)
        self.assertTrue(Booking.objects.exclude(pk__in=[kept.pk, confirmed.pk]).exists())

    def test_phase_24_other_expense_practice_is_not_an_entry(self):
        from pathlib import Path

        from django.utils import timezone

        from .expense_models import OtherExpense, PaymentStatus

        self.client.force_login(self.owner)
        page = self.client.get("/expenses/other/")
        self.assertContains(page, 'data-phase="24"')
        self.assertContains(page, "phase-24.json")
        self.assertContains(page, 'id="otherExpenseNew"')
        self.assertContains(page, 'id="otherExpenseGrid"')
        self.assertNotContains(page, "phase-23.json")
        form = self.client.get("/expenses/other/new/")
        self.assertContains(form, 'data-page="form"')
        self.assertContains(form, 'data-role="other_expense"')
        self.assertContains(form, 'id="otherExpenseForm"')
        self.assertContains(form, 'id="id_amount"')
        self.assertContains(form, 'id="id_detail"')
        self.assertContains(form, 'id="otherExpenseSave"')
        self.assertContains(form, 'id="expenseNav"')
        self.assertContains(form, 'id="expenseNavDashboard"')
        self.assertContains(form, 'id="expenseNavLedger"')
        self.assertContains(form, 'id="expenseNavElectricity"')
        self.assertContains(form, 'id="expenseNavEmployees"')
        self.assertContains(form, 'id="expenseNavSalary"')
        self.assertContains(form, 'id="expenseNavDihadi"')
        self.assertContains(form, 'id="expenseNavSalespersons"')
        self.assertContains(form, 'id="expenseNavCommission"')
        self.assertContains(form, 'id="expensePay"')
        self.assertContains(form, 'id="expenseCancel"')
        self.assertContains(form, 'data-next="/reports/customer-ledger/"')
        self.assertNotContains(form, "phase-23.json")
        book = self.client.get("/booking/new/")
        self.assertContains(book, 'data-next="/expenses/other/new/"')
        self.assertNotContains(self.client.get("/reports/customer-ledger/"), "phase-24.json")
        ledger = self.client.get("/reports/customer-ledger/")
        self.assertContains(ledger, "Customer Ledger")
        self.assertContains(ledger, 'id="id_party"')
        self.assertContains(ledger, 'id="ledgerShow"')
        self.assertContains(ledger, "A/c Name")
        picker = self.client.get("/tutorial/")
        self.assertContains(picker, "/expenses/other/new/")
        body = Path("core/static/core/tutorial/phase-24.json").read_text()
        self.assertIn("Tutorial expense", body)
        self.assertIn("Amount 100", body)
        self.assertIn("Dashboard", body)
        self.assertIn("Pay would move money", body)
        self.assertIn("Cancel would move money", body)
        self.assertNotIn("F2", body)
        self.assertNotIn("Esc", body)
        js = Path("core/static/core/tutorial.js").read_text()
        self.assertIn("saveExpense", js)
        self.assertIn('key: "otherExpenses"', js)

        payload = {
            "detail": "Tutorial expense",
            "amount": "100",
            "amount_paid": "0",
            "paid_to_name": "Keep payee",
            "category": "other_operating",
            "expense_date": timezone.localdate().isoformat(),
        }

        self.client.cookies["knovera_tutorial"] = "1"
        before = OtherExpense.objects.count()
        blocked = self.client.post("/expenses/other/new/", payload)
        self.assertEqual(blocked.status_code, 409)
        self.assertEqual(OtherExpense.objects.count(), before)

        kept = OtherExpense.objects.create(
            detail="keep", amount="10", paid_to_name="Keep",
            category="other_operating",
        )
        edited = self.client.post(f"/expenses/other/{kept.pk}/", payload)
        self.assertEqual(edited.status_code, 409)
        kept.refresh_from_db()
        self.assertEqual(kept.detail, "keep")

        denied = self.client.post(f"/expenses/other/{kept.pk}/cancel/")
        self.assertEqual(denied.status_code, 409)
        kept.refresh_from_db()
        self.assertNotEqual(kept.payment_status, PaymentStatus.CANCELLED)

        pay = self.client.post("/expenses/electricity/1/pay/")
        self.assertEqual(pay.status_code, 409)

        del self.client.cookies["knovera_tutorial"]
        saved = self.client.post("/expenses/other/new/", payload)
        self.assertNotEqual(saved.status_code, 409)
        self.assertTrue(OtherExpense.objects.exclude(pk=kept.pk).exists())

    def test_phase_25_customer_ledger_practice_is_not_in_the_live_report(self):
        from pathlib import Path

        from django.utils import timezone

        from .expense_models import OtherExpense

        self.client.force_login(self.owner)
        page = self.client.get("/reports/customer-ledger/")
        self.assertContains(page, 'data-phase="25"')
        self.assertContains(page, "phase-25.json")
        self.assertContains(page, 'data-page="report"')
        self.assertContains(page, 'data-role="customer_ledger"')
        self.assertContains(page, 'data-finish="1"')
        self.assertContains(page, 'id="id_party"')
        self.assertContains(page, 'id="ledgerShow"')
        self.assertContains(page, 'id="liveLedgerGrid"')
        self.assertContains(page, 'id="tutorialPracticeLedger"')
        self.assertContains(page, 'id="tutorialFinish"')
        self.assertContains(page, "A/c Name")
        self.assertContains(page, ">Finish<")
        self.assertNotContains(page, "phase-24.json")
        self.assertNotContains(page, 'id="otherExpenseSave"')
        expense = self.client.get("/expenses/other/new/")
        self.assertContains(expense, 'data-next="/reports/customer-ledger/"')
        self.assertNotContains(self.client.get("/reports/supplier-ledger/"), "phase-25.json")
        picker = self.client.get("/tutorial/")
        self.assertContains(picker, "/reports/customer-ledger/")
        body = Path("core/static/core/tutorial/phase-25.json").read_text()
        self.assertIn("Tutorial Customer", body)
        self.assertIn("TUT-S-1", body)
        self.assertIn("the receipt", body)
        self.assertIn("the credit notes", body)
        self.assertIn("Finish clears the cookie", body)
        self.assertNotIn("F2", body)
        self.assertNotIn("Esc", body)
        js = Path("core/static/core/tutorial.js").read_text()
        self.assertIn("paintCustomerLedger", js)
        self.assertIn("tutorialFinish", js)
        self.assertIn("markDone", js)
        self.assertIn("function cookiePath()", js)

        payload = {
            "detail": "Keep after ledger",
            "amount": "10",
            "amount_paid": "0",
            "paid_to_name": "Keep payee",
            "category": "other_operating",
            "expense_date": timezone.localdate().isoformat(),
        }
        self.client.cookies["knovera_tutorial"] = "1"
        shown = self.client.get("/reports/customer-ledger/")
        self.assertEqual(shown.status_code, 200)
        before = OtherExpense.objects.count()
        blocked = self.client.post("/expenses/other/new/", payload)
        self.assertEqual(blocked.status_code, 409)
        self.assertEqual(OtherExpense.objects.count(), before)

        del self.client.cookies["knovera_tutorial"]
        saved = self.client.post("/expenses/other/new/", payload)
        self.assertNotEqual(saved.status_code, 409)
        self.assertTrue(OtherExpense.objects.filter(detail="Keep after ledger").exists())

    def test_gate_chrome_hides_empty_menus(self):
        from django.contrib.auth.models import User

        from .models import UserAccess

        gate = User.objects.create_user("gate-ui", password="x")
        UserAccess.objects.create(user=gate, keys=["dashboard", "report.stock", "notif.dispatch"])
        self.client.force_login(gate)
        r = self.client.get("/")
        self.assertEqual(r.status_code, 200)
        self.assertNotContains(r, "Masters ▾")
        self.assertNotContains(r, "Accounts ▾")
        self.assertNotContains(r, "Production ▾")
        self.assertContains(r, "Stock ▾")
        self.assertNotContains(r, "Gate Scan")
        self.assertContains(r, "Utility ▾")

    def test_report_grant_is_separate(self):
        self.client.force_login(self.staff)
        self.assertEqual(self.client.get("/reports/stock/").status_code, 200)
        self.assertEqual(self.client.get("/reports/stock-summary/").status_code, 200)
        self.assertEqual(self.client.get("/reports/stock-value/").status_code, 200)
        self.assertEqual(self.client.get("/reports/reels/ledger/").status_code, 200)
        self.assertEqual(self.client.get("/reports/stock-ledger/").status_code, 302)
        self.assertEqual(self.client.get("/reports/negative-stock/").status_code, 302)
        self.assertEqual(self.client.get("/reports/sales/").status_code, 302)

    def test_office_packing_urls_use_products_and_stock_grants(self):
        from django.contrib.auth.models import User

        from .models import UserAccess

        clerk = User.objects.create_user("packing-office", password="x")
        UserAccess.objects.create(user=clerk, keys=["products", "report.stock"])
        self.client.force_login(clerk)
        ledger = self.client.get("/reports/reels/ledger/")
        self.assertEqual(ledger.status_code, 200)
        receive = self.client.get("/packaging/receive/")
        self.assertNotEqual(receive.status_code, 403)
        self.assertEqual(receive.status_code, 302)
        self.assertEqual(receive.url, "/packaging/")

        denied = User.objects.create_user("packing-denied", password="x")
        UserAccess.objects.create(user=denied, keys=["dashboard"])
        self.client.force_login(denied)
        blocked_ledger = self.client.get("/reports/reels/ledger/")
        self.assertNotEqual(blocked_ledger.status_code, 200)
        self.assertNotEqual(blocked_ledger.status_code, 403)
        blocked_receive = self.client.get("/packaging/receive/")
        self.assertNotEqual(blocked_receive.status_code, 403)
        self.assertEqual(blocked_receive.status_code, 302)
        self.assertNotEqual(blocked_receive.url, "/packaging/")

    def test_notifications_only_show_granted_kinds(self):
        from .models import AppNotification

        AppNotification.objects.create(kind="stock", title="Low copper")
        AppNotification.objects.create(kind="entry", title="Weigh line")
        self.client.force_login(self.staff)
        r = self.client.get("/notifications/")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Low copper")
        self.assertNotContains(r, "Weigh line")

    def test_toolbar_pane_opens_lists_not_blank_forms(self):
        self.client.force_login(self.owner)
        r = self.client.get("/parties/?type=customer")
        self.assertEqual(r.status_code, 200)
        for href in (
            "/parties/?type=customer",
            "/parties/?type=supplier",
            "/products/",
            "/purchases/",
            "/bills/",
            "/vouchers/receipt/",
            "/vouchers/payment/",
            "/dispatch/",
            "/production/",
        ):
            self.assertContains(r, f'data-morph-src href="{href}"')
        self.assertNotContains(r, 'data-morph-src href="/booking/"')
        for href in (
            "/purchases/new/",
            "/bills/new/",
            "/vouchers/receipt/new/",
            "/vouchers/payment/new/",
            "/dispatch/new/",
            "/booking/new/",
            "/production/new/",
        ):
            self.assertNotContains(r, f'class="tbtn" data-morph-src href="{href}"')

    def test_new_user_form_has_searchable_access_pane_not_role(self):
        self.client.force_login(self.owner)
        r = self.client.get("/settings/users/new/")
        self.assertEqual(r.status_code, 200)
        self.assertNotContains(r, ">Role</label>")
        self.assertContains(r, "Search features, reports, notifications")
        self.assertContains(r, "Customers")
        self.assertContains(r, "Sales analysis")
        self.assertContains(r, "Purchase analysis")
        self.assertContains(r, "Low stock alerts")

    def test_save_writes_grants_not_superuser(self):
        from django.contrib.auth.models import User

        from .models import UserAccess

        self.client.force_login(self.owner)
        r = self.client.post("/settings/users/new/", {
            "username": "gate1",
            "password": "secret12",
            "is_active": "on",
            "access": ["gate", "notif.dispatch"],
        })
        self.assertRedirects(r, "/settings/users/")
        created = User.objects.get(username="gate1")
        self.assertFalse(created.is_superuser)
        self.assertEqual(set(UserAccess.objects.get(user=created).keys), {"gate", "notif.dispatch"})

    def test_list_has_delete_for_other_users_not_self(self):
        self.client.force_login(self.owner)
        r = self.client.get("/settings/users/")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, f'action="/settings/users/{self.staff.pk}/delete/"')
        self.assertNotContains(r, f'action="/settings/users/{self.owner.pk}/delete/"')

    def test_owner_can_delete_staff_user(self):
        from django.contrib.auth.models import User

        self.client.force_login(self.owner)
        r = self.client.post(f"/settings/users/{self.staff.pk}/delete/")
        self.assertRedirects(r, "/settings/users/")
        self.assertFalse(User.objects.filter(pk=self.staff.pk).exists())

    def test_cannot_delete_self(self):
        from django.contrib.auth.models import User

        self.client.force_login(self.owner)
        r = self.client.post(f"/settings/users/{self.owner.pk}/delete/")
        self.assertRedirects(r, "/settings/users/")
        self.assertTrue(User.objects.filter(pk=self.owner.pk).exists())

    def test_cannot_delete_last_owner(self):
        from django.contrib.auth.models import User

        from .models import UserAccess

        clerk = User.objects.create_user("usermgr", password="x")
        UserAccess.objects.create(user=clerk, keys=["users", "dashboard"])
        self.client.force_login(clerk)
        r = self.client.post(f"/settings/users/{self.owner.pk}/delete/")
        self.assertRedirects(r, "/settings/users/")
        self.assertTrue(User.objects.filter(pk=self.owner.pk).exists())

    def test_owner_can_delete_another_owner(self):
        from django.contrib.auth.models import User

        other = User.objects.create_user("boss2", password="x", is_superuser=True)
        self.client.force_login(self.owner)
        r = self.client.post(f"/settings/users/{other.pk}/delete/")
        self.assertRedirects(r, "/settings/users/")
        self.assertFalse(User.objects.filter(pk=other.pk).exists())

    def test_office_user_cannot_delete(self):
        self.client.force_login(self.staff)
        r = self.client.post(f"/settings/users/{self.owner.pk}/delete/")
        self.assertEqual(r.status_code, 302)
        self.assertNotEqual(r.url, "/settings/users/")


@override_settings(REQUIRE_OWNER_2FA=False)
class ApiAuthHardeningTests(TestCase):
    """HTTP Basic must not open a CSRF-free path into the state-changing APIs."""

    def setUp(self):
        from django.contrib.auth.models import User

        self.user = User.objects.create_user("gate-bot", password="pw-secret-123", is_superuser=True)
        Unit.ensure_standards()
        self.party = Party.objects.create(name="Buyer", state_code="27")
        self.product = Product.objects.create(name="Cable", unit=Unit.objects.get(code="NOS"))
        from .models import Dispatch, DispatchLine

        self.dispatch = Dispatch.objects.create(party=self.party)
        DispatchLine.objects.create(dispatch=self.dispatch, product=self.product, units=Decimal("5"))

    def _basic(self) -> str:
        import base64

        raw = base64.b64encode(b"gate-bot:pw-secret-123").decode()
        return f"Basic {raw}"

    def test_basic_auth_cannot_gate_a_slip(self):
        r = self.client.post(
            "/api/gate/scan/",
            {"slip_no": self.dispatch.slip_no},
            HTTP_AUTHORIZATION=self._basic(),
        )
        self.assertEqual(r.status_code, 403)
        self.dispatch.refresh_from_db()
        self.assertIsNone(self.dispatch.gated_at)

    def test_basic_auth_cannot_read_a_slip(self):
        r = self.client.get(
            "/api/gate/lookup/",
            {"slip_no": self.dispatch.slip_no},
            HTTP_AUTHORIZATION=self._basic(),
        )
        self.assertEqual(r.status_code, 403)

    def test_session_login_still_gates(self):
        self.client.force_login(self.user)
        r = self.client.post("/api/gate/scan/", {"slip_no": self.dispatch.slip_no})
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["stock_reduced"])


class CsrfTrustedOriginsTests(SimpleTestCase):
    def test_ip_hosts_trust_https_origin(self):
        import os
        from unittest.mock import patch

        from stockflow.settings import _csrf_trusted_origins

        with patch.dict(os.environ, {"STOCKFLOW_CSRF_TRUSTED_ORIGINS": ""}, clear=False):
            origins = _csrf_trusted_origins([
                "13.233.158.116", "localhost", "app.voltxresources.com", ".skip.com", "*",
            ])
        self.assertEqual(set(origins), {
            "https://13.233.158.116", "http://13.233.158.116",
            "https://localhost", "http://localhost",
            "https://app.voltxresources.com", "http://app.voltxresources.com",
        })


class SecurityHeaderTests(TestCase):
    def test_login_page_carries_a_csp(self):
        r = self.client.get("/login/")
        self.assertIn("Content-Security-Policy", r.headers)
        self.assertIn("default-src 'self'", r.headers["Content-Security-Policy"])
        self.assertIn("frame-ancestors 'none'", r.headers["Content-Security-Policy"])
        self.assertIn("wasm-unsafe-eval", r.headers["Content-Security-Policy"])
        self.assertIn("worker-src 'self'", r.headers["Content-Security-Policy"])

    def test_login_page_has_show_password_toggle(self):
        r = self.client.get("/login/")
        self.assertContains(r, 'name="password"')
        self.assertContains(r, 'class="password-toggle"')
        self.assertContains(r, "Show")


@override_settings(
    LOGIN_MAX_ATTEMPTS=3,
    LOGIN_LOCKOUT_SECONDS=600,
    CACHES={"default": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "login-throttle-tests",
    }},
)
class LoginThrottleTests(TestCase):
    def setUp(self):
        from django.contrib.auth.models import User
        from django.core.cache import cache

        cache.clear()
        User.objects.create_user("clerk9", password="pw-secret-123")

    def _try(self, password):
        return self.client.post("/login/", {"username": "clerk9", "password": password})

    def test_repeated_misses_lock_the_account_out(self):
        for _ in range(3):
            self.assertEqual(self._try("wrong-one").status_code, 200)
        locked = self._try("wrong-one")
        self.assertEqual(locked.status_code, 429)
        self.assertContains(locked, "Too many failed sign-ins", status_code=429)

    def test_lockout_also_blocks_the_right_password(self):
        for _ in range(3):
            self._try("wrong-one")
        r = self._try("pw-secret-123")
        self.assertEqual(r.status_code, 429)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_a_good_password_clears_the_counter(self):
        self._try("wrong-one")
        self._try("wrong-one")
        self.assertEqual(self._try("pw-secret-123").status_code, 302)

        from django.core.cache import cache
        from django.test import RequestFactory

        from . import security

        request = RequestFactory().post("/login/")
        self.assertIsNone(cache.get(security._login_attempt_key(request, "clerk9")))


@override_settings(REQUIRE_OWNER_2FA=False)
class PartyDeleteTests(TestCase):
    """Party delete must never 500, and GET /parties/<id>/delete/ is not a page."""

    def setUp(self):
        from django.contrib.auth.models import User

        Unit.ensure_standards()
        self.user = User.objects.create_user("owner-del", password="x", is_superuser=True)
        self.client.force_login(self.user)
        self.party = Party.objects.create(name="Temp Buyer", state_code="27")

    def test_get_delete_url_redirects_and_does_not_delete(self):
        r = self.client.get(f"/parties/{self.party.pk}/delete/")
        self.assertEqual(r.status_code, 302)
        self.assertTrue(Party.objects.filter(pk=self.party.pk).exists())
        self.assertNotIn("/delete/", r.url)

    def test_unused_party_deletes_on_post(self):
        r = self.client.post(f"/parties/{self.party.pk}/delete/")
        self.assertEqual(r.status_code, 302)
        self.assertFalse(Party.objects.filter(pk=self.party.pk).exists())
        self.assertIn("/parties/", r.url)
        self.assertNotIn("/delete/", r.url)

    def test_party_with_purchase_does_not_500(self):
        # Purchases PROTECT the party. Zero-balance + no draft slip used to
        # skip blockers and then 500 on party.delete().
        Purchase.objects.create(party=self.party, purchase_date=timezone.localdate())
        r = self.client.post(f"/parties/{self.party.pk}/delete/")
        self.assertEqual(r.status_code, 302, getattr(r, "content", b"")[:500])
        self.assertTrue(Party.objects.filter(pk=self.party.pk).exists())
        follow = self.client.get(r.url)
        self.assertEqual(follow.status_code, 200)
        self.assertContains(follow, "Cannot delete")

    def test_delete_blockers_include_related_bills(self):
        Bill.objects.create(party=self.party, bill_date=timezone.localdate())
        blockers = self.party.delete_blockers()
        self.assertTrue(any("bill" in b.lower() for b in blockers), blockers)

    def test_toolbar_posts_delete_instead_of_linking(self):
        r = self.client.get(f"/parties/{self.party.pk}/edit/?mode=view")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, f'action="/parties/{self.party.pk}/delete/"')
        self.assertNotContains(r, f'href="/parties/{self.party.pk}/delete/"')

    def test_party_form_exit_returns_to_list_without_ls_button(self):
        r = self.client.get(f"/parties/{self.party.pk}/edit/?mode=view")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, 'href="/parties/?type=customer"')
        self.assertContains(r, ">EX</span>Exit")
        self.assertNotContains(r, ">LS</span>View")
        self.assertNotContains(r, 'href="/" title="Exit"')

    def test_supplier_with_purchase_does_not_500(self):
        supplier = Party.objects.create(
            name="Temp Vendor", party_type=Party.Type.SUPPLIER, state_code="27",
        )
        Purchase.objects.create(party=supplier, purchase_date=timezone.localdate())
        r = self.client.post(f"/parties/{supplier.pk}/delete/")
        self.assertEqual(r.status_code, 302, getattr(r, "content", b"")[:500])
        self.assertTrue(Party.objects.filter(pk=supplier.pk).exists())
        self.assertIn("type=supplier", r.url)


@override_settings(REQUIRE_OWNER_2FA=False)
class MasterDeleteTests(TestCase):
    """Same ProtectedError 500 as party delete, on every other master/voucher."""

    def setUp(self):
        from django.contrib.auth.models import User

        Unit.ensure_standards()
        self.user = User.objects.create_user("owner-mdel", password="x", is_superuser=True)
        self.client.force_login(self.user)
        self.party = Party.objects.create(name="Del Buyer", state_code="27")
        self.nos = Unit.get_nos()

    def test_get_delete_urls_redirect(self):
        product = Product.objects.create(name="Loose SKU", unit=self.nos)
        bank = BankAccount.objects.create(name="Loose Bank")
        purchase = Purchase.objects.create(party=self.party, purchase_date=timezone.localdate())
        bill = Bill.objects.create(party=self.party, bill_date=timezone.localdate())
        voucher = PartyVoucher.objects.create(
            party=self.party, voucher_type=PartyVoucher.Type.RECEIPT, amount=Decimal("10.00"),
        )
        cases = [
            f"/products/{product.pk}/delete/",
            f"/banks/{bank.pk}/delete/",
            f"/purchases/{purchase.pk}/delete/",
            f"/bills/{bill.pk}/delete/",
            f"/vouchers/receipt/{voucher.pk}/delete/",
        ]
        for url in cases:
            with self.subTest(url=url):
                r = self.client.get(url)
                self.assertEqual(r.status_code, 302, url)
                self.assertNotIn("/delete/", r.url)

    def test_unused_product_deletes_on_post(self):
        product = Product.objects.create(name="Loose SKU", unit=self.nos)
        r = self.client.post(f"/products/{product.pk}/delete/")
        self.assertEqual(r.status_code, 302, getattr(r, "content", b"")[:500])
        self.assertFalse(Product.objects.filter(pk=product.pk).exists())
        self.assertIn("/products/", r.url)
        self.assertNotIn("/delete/", r.url)

    def test_product_with_zero_stock_history_does_not_500(self):
        product = Product.objects.create(name="Moved SKU", unit=self.nos)
        StockLedger.objects.create(
            product=product, delta_units=Decimal("1"), reason=StockLedger.Reason.ADJUSTMENT,
        )
        StockLedger.objects.create(
            product=product, delta_units=Decimal("-1"), reason=StockLedger.Reason.ADJUSTMENT,
        )
        self.assertEqual(product.stock_units, 0)
        r = self.client.post(f"/products/{product.pk}/delete/")
        self.assertEqual(r.status_code, 302, getattr(r, "content", b"")[:500])
        self.assertFalse(Product.objects.filter(pk=product.pk).exists())

    def test_product_with_dispatch_refuses_delete_and_keeps_toolbar_live(self):
        product = Product.objects.create(name="Shipped SKU", unit=self.nos)
        slip = Dispatch.objects.create(party=self.party)
        DispatchLine.objects.create(dispatch=slip, product=product, units=Decimal("2"))
        page = self.client.get(f"/products/{product.pk}/edit/?mode=edit")
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "btnProductDelete")
        self.assertContains(page, "Cannot delete yet")
        self.assertContains(page, "dispatch line")
        self.assertContains(page, f'action="/products/{product.pk}/delete/"')
        self.assertNotContains(page, "ibar del disabled")
        r = self.client.post(f"/products/{product.pk}/delete/")
        self.assertEqual(r.status_code, 302, getattr(r, "content", b"")[:500])
        self.assertTrue(Product.objects.filter(pk=product.pk).exists())
        follow = self.client.get(r.url)
        self.assertEqual(follow.status_code, 200)
        self.assertContains(follow, "Cannot delete")

    def test_bank_used_on_voucher_does_not_500(self):
        bank = BankAccount.objects.create(name="Used Bank")
        PartyVoucher.objects.create(
            party=self.party, bank=bank, voucher_type=PartyVoucher.Type.RECEIPT,
            amount=Decimal("10.00"), deposit=PartyVoucher.Deposit.BANK,
        )
        r = self.client.post(f"/banks/{bank.pk}/delete/")
        self.assertEqual(r.status_code, 302, getattr(r, "content", b"")[:500])
        self.assertTrue(BankAccount.objects.filter(pk=bank.pk).exists())

    def test_bill_with_credit_note_does_not_500(self):
        original = Bill.objects.create(party=self.party, bill_date=timezone.localdate())
        Bill.objects.create(
            party=self.party, bill_date=timezone.localdate(), against_bill=original,
        )
        r = self.client.post(f"/bills/{original.pk}/delete/")
        self.assertEqual(r.status_code, 302, getattr(r, "content", b"")[:500])
        self.assertTrue(Bill.objects.filter(pk=original.pk).exists())
        follow = self.client.get(r.url)
        self.assertEqual(follow.status_code, 200)
        self.assertContains(follow, "Cannot delete")

    def test_product_toolbar_posts_delete(self):
        product = Product.objects.create(name="Fresh SKU", unit=self.nos)
        r = self.client.get(f"/products/{product.pk}/edit/?mode=view")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "btnProductDelete")
        self.assertContains(r, f'action="/products/{product.pk}/delete/"')
        self.assertNotContains(r, f'href="/products/{product.pk}/delete/"')
        self.assertNotContains(r, "ibar del disabled")

    def test_new_product_delete_is_a_button(self):
        r = self.client.get("/products/new/")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "btnProductDelete")
        self.assertNotContains(r, "ibar del disabled")

    def test_product_form_exit_returns_to_list_without_ls_button(self):
        r = self.client.get("/products/new/")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, 'href="/products/"')
        self.assertContains(r, ">EX</span>Exit")
        self.assertNotContains(r, ">LS</span>View")
        self.assertNotContains(r, 'href="/" title="Exit"')


@override_settings(REQUIRE_OWNER_2FA=False)
class DispatchPublishFlowTests(TestCase):
    """Make slip → published + notify. Gate QR/slip no → stock. Bill → billed."""

    def setUp(self):
        from django.contrib.auth.models import User

        Unit.ensure_standards()
        self.nos = Unit.objects.get(code="NOS")
        CompanyProfile.objects.create(name="ORFLAX", gstin="27AAAAA0000A1Z5", state_code="27")
        self.party = Party.objects.create(
            name="Gate Buyer", party_type="customer", state_code="27", gstin="27EEEEE4444E1Z5",
        )
        self.product = Product.objects.create(
            name="Sheet", unit=self.nos, sale_rate=Decimal("100"), gst_percent=Decimal("18"),
        )
        self.user = User.objects.create_user("office-disp", password="x", is_superuser=True)
        self.client.force_login(self.user)

    def test_form_publishes_and_notifies_without_gating(self):
        page = self.client.get("/dispatch/new/")
        self.assertContains(page, "Publish &amp; print slip")
        self.assertContains(page, 'href="/dispatch/"')
        self.assertContains(page, ">Cancel</a>")
        r = self.client.post("/dispatch/new/", {
            "party": str(self.party.pk),
            "transport_name": "Om Logistics",
            "vehicle_number": "MH12AB1234",
            "notes": "",
            "lines-TOTAL_FORMS": "1",
            "lines-INITIAL_FORMS": "0",
            "lines-MIN_NUM_FORMS": "0",
            "lines-MAX_NUM_FORMS": "1000",
            "lines-0-product": str(self.product.pk),
            "lines-0-units": "10",
        })
        self.assertEqual(r.status_code, 302, r.content[:500])
        slip = Dispatch.objects.get()
        self.assertEqual(slip.status, Dispatch.Status.PUBLISHED)
        self.assertIsNone(slip.gated_at)
        self.assertFalse(slip.is_billed)
        self.assertTrue(Dispatch.pending_gate().filter(pk=slip.pk).exists())
        notes = AppNotification.objects.filter(
            kind=AppNotification.Kind.DISPATCH, entity_id=str(slip.pk),
        )
        self.assertEqual(notes.count(), 2)
        self.assertTrue(notes.filter(action="CONFIRM_GATE", is_read=False).exists())
        self.assertTrue(notes.filter(action="CREATE_BILL", is_read=False).exists())
        self.assertIn(slip.slip_no, notes.get(action="CONFIRM_GATE").title)
        self.assertEqual(self.product.on_hand, Decimal("0"))
        pending = self.client.get("/reports/pending-slips/")
        self.assertContains(pending, slip.slip_no)

    def test_edit_slip_date_moves_slip_gate_and_stock(self):
        slip = Dispatch.objects.create(
            party=self.party, transport_name="Om Logistics", vehicle_number="MH12AB1234",
        )
        line = DispatchLine.objects.create(
            dispatch=slip, product=self.product, units=Decimal("4"),
        )
        slip.gate_scan(user=self.user, confirm_method=Dispatch.GateConfirm.SLIP_NO)
        slip_no = slip.slip_no
        page = self.client.get(f"/dispatch/{slip.pk}/edit/")
        self.assertContains(page, 'name="slip_date"')
        self.assertContains(page, 'type="date"')
        r = self.client.post(f"/dispatch/{slip.pk}/edit/", {
            "slip_date": "2026-01-15",
            "party": str(self.party.pk),
            "transport_name": "Om Logistics",
            "vehicle_number": "MH12AB1234",
            "notes": "",
            "lines-TOTAL_FORMS": "1",
            "lines-INITIAL_FORMS": "1",
            "lines-MIN_NUM_FORMS": "0",
            "lines-MAX_NUM_FORMS": "1000",
            "lines-0-id": str(line.pk),
            "lines-0-product": str(self.product.pk),
            "lines-0-units": "4",
        })
        self.assertEqual(r.status_code, 302, r.content[:500])
        slip.refresh_from_db()
        self.assertEqual(timezone.localtime(slip.created_at).date().isoformat(), "2026-01-15")
        self.assertEqual(timezone.localtime(slip.gated_at).date().isoformat(), "2026-01-15")
        self.assertEqual(slip.slip_no, slip_no)
        row = StockLedger.objects.get(dispatch=slip, reason=StockLedger.Reason.DISPATCH)
        self.assertEqual(timezone.localtime(row.created_at).date().isoformat(), "2026-01-15")
        kept = slip.created_at
        r = self.client.post(f"/dispatch/{slip.pk}/edit/", {
            "slip_date": "2026-01-15",
            "party": str(self.party.pk),
            "transport_name": "Om Logistics",
            "vehicle_number": "MH12AB1234",
            "notes": "",
            "lines-TOTAL_FORMS": "1",
            "lines-INITIAL_FORMS": "1",
            "lines-MIN_NUM_FORMS": "0",
            "lines-MAX_NUM_FORMS": "1000",
            "lines-0-id": str(line.pk),
            "lines-0-product": str(self.product.pk),
            "lines-0-units": "4",
        })
        self.assertEqual(r.status_code, 302, r.content[:500])
        slip.refresh_from_db()
        self.assertEqual(slip.created_at, kept)

    def test_gate_scan_then_bill_are_independent_steps(self):
        slip = Dispatch.objects.create(
            party=self.party, transport_name="Om", vehicle_number="MH12AB1234",
        )
        DispatchLine.objects.create(dispatch=slip, product=self.product, units=Decimal("4"), rate=Decimal("100"))
        self.assertEqual(slip.status, Dispatch.Status.PUBLISHED)
        self.assertTrue(slip.gate_scan(user=self.user, confirm_method=Dispatch.GateConfirm.SLIP_NO))
        slip.refresh_from_db()
        self.assertEqual(slip.status, Dispatch.Status.PUBLISHED)
        self.assertIsNotNone(slip.gated_at)
        self.assertEqual(slip.gate_confirm_method, Dispatch.GateConfirm.SLIP_NO)
        self.assertFalse(slip.is_billed)
        self.assertEqual(self.product.on_hand, Decimal("-4"))
        self.assertFalse(Dispatch.pending_gate().filter(pk=slip.pk).exists())
        notes = AppNotification.objects.filter(
            kind=AppNotification.Kind.DISPATCH, entity_id=str(slip.pk),
        )
        self.assertTrue(notes.filter(action="CONFIRM_GATE", is_read=True).exists())
        self.assertTrue(notes.filter(action="CREATE_BILL", is_read=False).exists())
        self.assertTrue(notes.filter(title__startswith="Gate confirmed").exists())
        self.assertTrue(Dispatch.pending_bill().filter(pk=slip.pk).exists())
        bill = Bill.from_dispatch(slip, user=self.user)
        slip.refresh_from_db()
        self.assertTrue(slip.is_billed)
        self.assertEqual(slip.status, Dispatch.Status.PUBLISHED)
        self.assertEqual(bill.party_id, self.party.pk)
        self.assertTrue(
            AppNotification.objects.filter(
                kind=AppNotification.Kind.DISPATCH, entity_id=str(slip.pk),
                action="CREATE_BILL", is_read=True,
            ).exists()
        )
        self.assertFalse(Dispatch.pending_bill().filter(pk=slip.pk).exists())

    def test_bill_links_slip_number_without_copying_lines(self):
        slip = Dispatch.objects.create(
            party=self.party, transport_name="Om", vehicle_number="MH12AB1234",
        )
        DispatchLine.objects.create(dispatch=slip, product=self.product, units=Decimal("2"), rate=Decimal("50"))
        choice = self.client.get("/bills/new/")
        self.assertContains(choice, "Link to a dispatch slip")
        self.assertContains(choice, "Bill directly")
        self.assertNotContains(choice, "Fetch from Dispatch")
        report = self.client.get("/reports/dispatch/")
        self.assertNotContains(report, "link bill")
        self.assertNotContains(report, "create bill")
        search = self.client.get("/bills/new/?source=link")
        self.assertContains(search, slip.slip_no)
        self.assertContains(search, "Lookup.attach")
        form = self.client.get(f"/bills/new/?source=blank&slip={slip.pk}")
        self.assertContains(form, slip.slip_no)
        self.assertContains(form, 'name="link_slip"')
        from core.views import _claim_existing_slip

        bill = Bill(party=self.party, created_by=self.user)
        claimed = _claim_existing_slip(bill, str(slip.pk))
        bill.save()
        slip.refresh_from_db()
        self.assertEqual(claimed.pk, slip.pk)
        self.assertEqual(bill.dispatch_id, slip.pk)
        self.assertIsNone(slip.linked_bill_id)
        self.assertEqual(bill.lines.count(), 0)
        self.assertEqual(slip.lines.count(), 1)
        self.assertFalse(Dispatch.objects.filter(notes__startswith="Auto from bill").exists())

    def test_auto_slip_beside_linked_challan_is_deleted(self):
        from core.views import remove_auto_slips_beside_linked_challans

        real = Dispatch.objects.create(
            party=self.party, transport_name="Om", vehicle_number="MH12AB1234",
        )
        DispatchLine.objects.create(
            dispatch=real, product=self.product, units=Decimal("2"), rate=Decimal("50"),
        )
        bill = Bill.objects.create(party=self.party, created_by=self.user)
        BillLine.objects.create(
            bill=bill, product=self.product, description="Sheet",
            units=Decimal("2"), rate=Decimal("50"), gst_percent=Decimal("18"),
        )
        auto = bill.ensure_dispatch_slip(user=self.user)
        self.assertNotEqual(auto.pk, real.pk)
        self.assertLess(self.product.on_hand, Decimal("0"))
        real.linked_bill = bill
        real.save(update_fields=["linked_bill"])
        removed = remove_auto_slips_beside_linked_challans()
        self.assertEqual(removed, 1)
        self.assertFalse(Dispatch.objects.filter(pk=auto.pk).exists())
        bill.refresh_from_db()
        real.refresh_from_db()
        self.product.refresh_from_db()
        self.assertEqual(bill.dispatch_id, real.pk)
        self.assertIsNone(real.linked_bill_id)
        self.assertEqual(real.lines.count(), 1)
        self.assertEqual(self.product.on_hand, Decimal("0"))

    def test_deleted_auto_slip_packing_shows_on_the_real_challan(self):
        from core.models import PackingMaterial
        from core.returnable import PackingTransaction, reattach_orphan_issues_to_real_slip

        PackingMaterial.ensure_defaults()
        white = PackingMaterial.objects.get(code="white")
        real = Dispatch.objects.create(
            party=self.party, transport_name="Om", vehicle_number="MH12AB1234",
        )
        bill = Bill(party=self.party, created_by=self.user, dispatch=real)
        bill.save()
        PackingTransaction.objects.create(
            packing_material=white, party=self.party, quantity=Decimal("-453"),
            actual_weight_kg=Decimal("-58.890"),
            transaction_type=PackingTransaction.TransactionType.DISPATCH_ISSUE,
            note="Issue DS26090051",
        )
        PackingTransaction.objects.create(
            packing_material=white, party=self.party, quantity=Decimal("453"),
            actual_weight_kg=Decimal("58.890"),
            transaction_type=PackingTransaction.TransactionType.ADJUSTMENT,
            note="Cancel slip DS26090051 packing",
        )
        self.assertEqual(reattach_orphan_issues_to_real_slip(), 1)
        issue = PackingTransaction.objects.get(note=f"Issue {real.slip_no}")
        self.assertEqual(issue.dispatch_id, real.pk)
        self.assertFalse(
            PackingTransaction.objects.filter(note="Cancel slip DS26090051 packing").exists()
        )

    def test_backfill_sets_bill_number_on_old_slips(self):
        owned = Dispatch.objects.create(
            party=self.party, transport_name="Om", vehicle_number="MH12AB1234",
        )
        DispatchLine.objects.create(
            dispatch=owned, product=self.product, units=Decimal("1"), rate=Decimal("10"),
        )
        owned_bill = Bill.from_dispatch(owned, user=self.user)
        Dispatch.objects.filter(pk=owned.pk).update(linked_bill_id=None)

        typed = Dispatch.objects.create(
            party=self.party, transport_name="Om", vehicle_number="MH12AB1234",
        )
        blank = Bill.objects.create(party=self.party, created_by=self.user)
        Bill.objects.filter(pk=blank.pk).update(challan_no=typed.slip_no)
        stub = blank.dispatch

        other = Party.objects.create(
            name="Other Buyer", party_type="customer", state_code="27", gstin="27FFFFF5555F1Z5",
        )
        mismatch = Dispatch.objects.create(
            party=other, transport_name="Om", vehicle_number="MH12AB1234",
        )
        foreign = Bill.objects.create(party=self.party, created_by=self.user)
        Bill.objects.filter(pk=foreign.pk).update(challan_no=mismatch.slip_no)

        cancelled = Dispatch.objects.create(
            party=self.party, transport_name="Om", vehicle_number="MH12AB1234",
        )
        Dispatch.objects.filter(pk=cancelled.pk).update(status=Dispatch.Status.CANCELLED)
        extra = Bill.objects.create(party=self.party, created_by=self.user)
        Bill.objects.filter(pk=extra.pk).update(challan_no=cancelled.slip_no)

        from django.apps import apps
        from importlib import import_module

        mod = import_module("core.migrations.0078_backfill_dispatch_linked_bill")
        mod.forwards(apps, None)

        owned.refresh_from_db()
        typed.refresh_from_db()
        stub.refresh_from_db()
        mismatch.refresh_from_db()
        cancelled.refresh_from_db()
        owned_bill.refresh_from_db()
        self.assertEqual(owned.linked_bill_id, owned_bill.pk)
        self.assertEqual(owned_bill.dispatch_id, owned.pk)
        self.assertEqual(typed.linked_bill_id, blank.pk)
        self.assertIsNone(stub.linked_bill_id)
        self.assertIsNone(mismatch.linked_bill_id)
        self.assertIsNone(cancelled.linked_bill_id)

    def test_blank_bill_stub_stays_draft_until_lines(self):
        bill = Bill.objects.create(party=self.party, created_by=self.user)
        stub = bill.dispatch
        self.assertTrue(stub.is_bill_stub)
        self.assertEqual(stub.status, Dispatch.Status.DRAFT)
        self.assertFalse(
            AppNotification.objects.filter(
                kind=AppNotification.Kind.DISPATCH, entity_id=str(stub.pk),
            ).exists()
        )
        with self.assertRaises(Exception):
            stub.gate_scan(user=self.user, confirm_method=Dispatch.GateConfirm.QR)

    def test_deleting_bill_keeps_real_slip_published(self):
        slip = Dispatch.objects.create(
            party=self.party, transport_name="Om", vehicle_number="MH12CD3456",
        )
        DispatchLine.objects.create(dispatch=slip, product=self.product, units=Decimal("1"), rate=Decimal("100"))
        bill = Bill.from_dispatch(slip, user=self.user)
        r = self.client.post(f"/bills/{bill.pk}/delete/")
        self.assertEqual(r.status_code, 302)
        slip.refresh_from_db()
        self.assertFalse(slip.is_billed)
        self.assertEqual(slip.status, Dispatch.Status.PUBLISHED)
        self.assertTrue(
            AppNotification.objects.filter(
                kind=AppNotification.Kind.DISPATCH, entity_id=str(slip.pk),
                action="CREATE_BILL", is_read=False,
            ).exists()
        )


@override_settings(REQUIRE_OWNER_2FA=False)
class StockQtyUnitConsistencyTests(TestCase):
    """Purchase, bill, and dispatch all use Product.unit. Ledger rows are not rewritten."""

    def setUp(self):
        from django.contrib.auth.models import User

        Unit.ensure_standards()
        self.kg = Unit.objects.get(code="KG")
        self.nos = Unit.objects.get(code="NOS")
        CompanyProfile.objects.create(name="ORFLAX", gstin="27AAAAA0000A1Z5", state_code="27")
        self.customer = Party.objects.create(
            name="VKS GRG", party_type="customer", state_code="27", gstin="27EEEEE4444E1Z5",
        )
        self.supplier = Party.objects.create(
            name="MHT 16", party_type="supplier", state_code="27", gstin="27FFFFF5555F1Z5",
        )
        self.raw = Product.objects.create(name="Copper 16 No.", unit=self.kg)
        self.fin = Product.objects.create(name="Copper 215/8.5", unit=self.kg)
        self.user = User.objects.create_user("office-stock", password="x", is_superuser=True)

    def test_purchase_of_kg_product_writes_kg_column(self):
        from .models import Purchase, PurchaseLine

        pur = Purchase.objects.create(party=self.supplier)
        PurchaseLine.objects.create(
            purchase=pur, product=self.raw, qty=Decimal("529.900"), rate=Decimal("1380"),
        )
        row = StockLedger.objects.get(product=self.raw)
        self.assertEqual(row.delta_units, Decimal("0"))
        self.assertEqual(row.delta_kg, Decimal("529.900"))
        self.assertEqual(row.qty, Decimal("529.900"))
        self.assertEqual(row.unit_code, "KG")
        self.assertEqual(self.raw.on_hand, Decimal("529.900"))

    def test_gate_scan_of_kg_product_writes_kg_not_units(self):
        from .models import Dispatch, DispatchLine

        slip = Dispatch(
            party=self.customer, transport_name="Self", vehicle_number="MH12AB1234",
        )
        slip.save()
        DispatchLine.objects.create(
            dispatch=slip, product=self.fin, units=Decimal("167.050"),
        )
        slip.gate_scan(user=self.user)
        row = StockLedger.objects.get(dispatch=slip, product=self.fin)
        self.assertEqual(row.delta_units, Decimal("0"))
        self.assertEqual(row.delta_kg, Decimal("-167.050"))
        self.assertEqual(row.qty, Decimal("-167.050"))
        self.assertEqual(row.unit_code, "KG")
        self.assertEqual(self.fin.on_hand, Decimal("-167.050"))

    def test_bill_ensure_dispatch_reduces_kg_stock(self):
        bill = Bill.objects.create(party=self.customer, created_by=self.user)
        BillLine.objects.create(
            bill=bill, product=self.fin, description=self.fin.name,
            units=Decimal("167.050"), rate=Decimal("1478.50"),
        )
        slip = bill.ensure_dispatch_slip(user=self.user)
        row = StockLedger.objects.get(dispatch=slip, product=self.fin)
        self.assertEqual(row.delta_units, Decimal("0"))
        self.assertEqual(row.delta_kg, Decimal("-167.050"))
        self.assertEqual(self.fin.on_hand, Decimal("-167.050"))
        dline = slip.lines.get()
        self.assertEqual(dline.units, Decimal("167.050"))
        self.assertEqual(dline.weight_kg, Decimal("167.050"))

    def test_bill_slip_copies_stored_gross_onto_each_row(self):
        from .models import BillPackingLine, PackingMaterial

        PackingMaterial.ensure_defaults()
        white = PackingMaterial.objects.get(code="white")
        black = PackingMaterial.objects.get(code="black")
        bill = Bill.objects.create(party=self.customer, created_by=self.user)
        first = BillLine.objects.create(
            bill=bill, product=self.fin, description=self.fin.name,
            units=Decimal("1070.810"), rate=Decimal("1512"),
            rate_calc={"inputs": {"gross_weight": "1099.8", "net_weight": "1070.81"}},
            sort_order=0,
        )
        second = BillLine.objects.create(
            bill=bill, product=self.fin, description=self.fin.name,
            units=Decimal("266.980"), rate=Decimal("1501"),
            rate_calc={"inputs": {"gross_weight": "276.10", "net_weight": "266.98"}},
            sort_order=1,
        )
        BillPackingLine.objects.create(
            bill=bill, bill_line=first, packaging_type=white,
            qty=Decimal("223"), actual_weight_kg=Decimal("28.990"),
        )
        BillPackingLine.objects.create(
            bill=bill, bill_line=second, packaging_type=black,
            qty=Decimal("48"), actual_weight_kg=Decimal("9.120"),
        )
        slip = bill.ensure_dispatch_slip(user=self.user)
        lines = list(slip.lines.order_by("id"))
        self.assertEqual(
            [(ln.units, ln.weight_kg) for ln in lines],
            [
                (Decimal("1070.810"), Decimal("1099.800")),
                (Decimal("266.980"), Decimal("276.100")),
            ],
        )
        self.assertEqual(lines[0].packing_lines.get().actual_weight_kg, Decimal("28.990"))
        self.assertEqual(lines[1].packing_lines.get().packing_material_id, black.pk)
        self.assertEqual(lines[0].print_rows()[0]["net"], "1070.81")
        self.assertEqual(lines[1].print_rows()[0]["net"], "266.98")
        posted = StockLedger.objects.filter(dispatch=slip, product=self.fin)
        self.assertEqual(posted.count(), 2)
        self.assertEqual(
            sum((row.delta_kg for row in posted), Decimal("0")),
            Decimal("-1337.790"),
        )
        self.assertFalse(posted.exclude(reason=StockLedger.Reason.DISPATCH).exists())

    def test_bill_slip_gross_is_net_plus_reels_when_gross_was_not_stored(self):
        from .models import BillPackingLine, PackingMaterial

        PackingMaterial.ensure_defaults()
        white = PackingMaterial.objects.get(code="white")
        bill = Bill.objects.create(party=self.customer, created_by=self.user)
        line = BillLine.objects.create(
            bill=bill, product=self.fin, description=self.fin.name,
            units=Decimal("100.000"), rate=Decimal("10"),
        )
        BillPackingLine.objects.create(
            bill=bill, bill_line=line, packaging_type=white,
            qty=Decimal("10"), actual_weight_kg=Decimal("1.500"),
        )
        slip = bill.ensure_dispatch_slip(user=self.user)
        dline = slip.lines.get()
        self.assertEqual(dline.units, Decimal("100.000"))
        self.assertEqual(dline.weight_kg, Decimal("101.500"))
        self.assertEqual(dline.print_rows()[0]["net"], "100")

    def test_later_bill_save_rewrites_slip_qty_and_stock(self):
        bill = Bill.objects.create(party=self.customer, created_by=self.user)
        line = BillLine.objects.create(
            bill=bill, product=self.fin, description=self.fin.name,
            units=Decimal("1070.810"), rate=Decimal("1512"),
            rate_calc={"inputs": {"gross_weight": "1099.8", "net_weight": "1070.81"}},
        )
        slip = bill.ensure_dispatch_slip(user=self.user)
        first = StockLedger.objects.get(dispatch=slip, product=self.fin)
        self.assertEqual(self.fin.on_hand, Decimal("-1070.810"))
        line.units = Decimal("1050.000")
        line.rate_calc = {"inputs": {"gross_weight": "1099.8", "net_weight": "1050"}}
        line.save(update_fields=["units", "rate_calc"])
        bill.transporter = "Om"
        bill.vehicle_number = "MH12AB1234"
        bill.save(update_fields=["transporter", "vehicle_number"])
        bill.ensure_dispatch_slip(user=self.user)
        slip.refresh_from_db()
        dline = slip.lines.get()
        self.assertEqual(dline.units, Decimal("1050.000"))
        self.assertEqual(dline.weight_kg, Decimal("1099.800"))
        self.assertEqual(slip.transport_name, "Om")
        self.assertEqual(slip.vehicle_number, "MH12AB1234")
        self.assertEqual(self.fin.on_hand, Decimal("-1050.000"))
        row = StockLedger.objects.get(dispatch=slip, product=self.fin)
        self.assertEqual(row.pk, first.pk)
        self.assertEqual(row.reason, StockLedger.Reason.DISPATCH)
        self.assertEqual(row.delta_kg, Decimal("-1050.000"))

    def test_equate_owned_slips_copies_bill_qty_onto_drifted_slip(self):
        bill = Bill.objects.create(party=self.customer, created_by=self.user)
        BillLine.objects.create(
            bill=bill, product=self.fin, description=self.fin.name,
            units=Decimal("1070.810"), rate=Decimal("1512"),
            rate_calc={"inputs": {"gross_weight": "1099.8", "net_weight": "1070.81"}},
        )
        slip = bill.ensure_dispatch_slip(user=self.user)
        dline = slip.lines.get()
        dline.units = Decimal("1041.820")
        dline.weight_kg = Decimal("1070.810")
        dline.save(update_fields=["units", "weight_kg"])
        n = Bill.equate_owned_slips(user=self.user)
        self.assertGreaterEqual(n, 1)
        slip.refresh_from_db()
        dline = slip.lines.get()
        self.assertEqual(dline.units, Decimal("1070.810"))
        self.assertEqual(dline.weight_kg, Decimal("1099.800"))
        self.assertEqual(self.fin.on_hand, Decimal("-1070.810"))

    def test_blank_bill_dispatch_date_matches_bill_date(self):
        from datetime import date

        day = date(2026, 8, 1)
        bill = Bill.objects.create(
            party=self.customer, bill_date=day, created_by=self.user,
        )
        BillLine.objects.create(
            bill=bill, product=self.fin, description=self.fin.name,
            units=Decimal("10"), rate=Decimal("100"),
        )
        bill.refresh_from_db()
        self.assertEqual(timezone.localdate(bill.dispatch.created_at), day)
        self.assertEqual(bill.challan_date, day)
        self.assertEqual(bill.challan_no, bill.dispatch.slip_no)
        slip = bill.ensure_dispatch_slip(user=self.user)
        bill.refresh_from_db()
        self.assertEqual(timezone.localdate(slip.created_at), day)
        self.assertEqual(timezone.localdate(slip.gated_at), day)
        self.assertEqual(bill.challan_date, day)
        for row in StockLedger.objects.filter(dispatch=slip):
            self.assertEqual(timezone.localdate(row.created_at), day)

    def test_legacy_kg_qty_in_units_column_still_counts_without_rewriting(self):
        from .models import EntryMode

        row = StockLedger.objects.create(
            product=self.fin,
            delta_units=Decimal("-167"),
            delta_kg=Decimal("0"),
            reason=StockLedger.Reason.DISPATCH,
            entry_mode=EntryMode.MANUAL,
        )
        row.refresh_from_db()
        self.assertEqual(row.delta_units, Decimal("-167"))
        self.assertEqual(row.delta_kg, Decimal("0"))
        self.assertEqual(self.fin.stock_kg, Decimal("0"))
        self.assertEqual(self.fin.stock_units, Decimal("-167"))
        self.assertEqual(self.fin.on_hand, Decimal("-167"))
        self.assertEqual(row.qty, Decimal("-167"))
        self.assertEqual(row.unit_code, "KG")

    def test_nos_dispatch_still_uses_units_column(self):
        from .models import Dispatch, DispatchLine

        sheet = Product.objects.create(name="Sheet", unit=self.nos)
        slip = Dispatch(
            party=self.customer, transport_name="Self", vehicle_number="MH12AB1234",
        )
        slip.save()
        DispatchLine.objects.create(dispatch=slip, product=sheet, units=Decimal("20"))
        slip.gate_scan()
        row = StockLedger.objects.get(dispatch=slip)
        self.assertEqual(row.delta_units, Decimal("-20"))
        self.assertEqual(row.qty, Decimal("-20"))
        self.assertEqual(row.unit_code, "NOS")
        self.assertEqual(sheet.on_hand, Decimal("-20"))

    def test_stock_ledger_page_shows_running_balance(self):
        from django.urls import reverse
        from .models import Purchase, PurchaseLine

        PurchaseLine.objects.create(
            purchase=Purchase.objects.create(party=self.supplier),
            product=self.raw, qty=Decimal("10"), rate=Decimal("1"),
        )
        self.client.force_login(self.user)
        r = self.client.get(reverse("report-stock-ledger"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Select product")
        self.assertNotContains(r, "Δ Units")
        self.assertNotContains(r, "Δ kg")
        today = timezone.localdate()
        r = self.client.get(reverse("report-stock-ledger"), {
            "product": self.raw.pk,
            "from": (today - timedelta(days=1)).isoformat(),
            "to": today.isoformat(),
        })
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, ">Receipts<")
        self.assertContains(r, ">Issue<")
        self.assertContains(r, ">Returned Item<")
        self.assertContains(r, ">Balance<")
        self.assertContains(r, "Op Bal")
        self.assertContains(r, "10.000")
        self.assertContains(r, "Balance =")
        self.assertContains(r, self.raw.name)
        self.assertNotContains(r, f" · {self.raw.code} · ")

    def test_stock_ledger_puts_debit_note_in_returned_column(self):
        from django.urls import reverse
        from .models import Purchase, PurchaseLine

        PurchaseLine.objects.create(
            purchase=Purchase.objects.create(party=self.supplier),
            product=self.raw, qty=Decimal("100"), rate=Decimal("10"),
        )
        note = Purchase.objects.create(
            party=self.supplier, doc_type=Purchase.DocType.DEBIT_NOTE,
        )
        PurchaseLine.objects.create(
            purchase=note, product=self.raw, qty=Decimal("15.500"),
            rate=Decimal("12.50"), description="scrap return",
        )
        self.client.force_login(self.user)
        today = timezone.localdate()
        r = self.client.get(reverse("report-stock-ledger"), {
            "product": self.raw.pk,
            "from": (today - timedelta(days=1)).isoformat(),
            "to": today.isoformat(),
        })
        self.assertEqual(r.status_code, 200)
        ledger = r.context["ledger"]
        ret_rows = [row for row in ledger["rows"] if row["returned"]]
        self.assertEqual(len(ret_rows), 1)
        self.assertEqual(ret_rows[0]["returned"], Decimal("15.500"))
        self.assertEqual(ret_rows[0]["issue"], Decimal("0"))
        self.assertEqual(ledger["total_returned"], Decimal("15.500"))
        self.assertEqual(ledger["total_out"], Decimal("0"))
        self.assertContains(r, "15.500")
        self.assertContains(r, "Date returned")
        self.assertContains(r, "scrap return")
        self.assertContains(r, "12.50")
        self.assertContains(r, "Returned Item")

    def test_cancelled_dispatch_shows_cancelled_not_qty_in_ledger(self):
        from django.urls import reverse
        from .models import Dispatch, DispatchLine, Purchase, PurchaseLine

        PurchaseLine.objects.create(
            purchase=Purchase.objects.create(party=self.supplier),
            product=self.raw, qty=Decimal("100"), rate=Decimal("10"),
        )
        slip = Dispatch(
            party=self.customer, transport_name="Self", vehicle_number="MH12AB1234",
        )
        slip.save()
        DispatchLine.objects.create(dispatch=slip, product=self.raw, units=Decimal("40"))
        slip.gate_scan(user=self.user)
        slip.cancel(user=self.user)
        self.assertEqual(self.raw.on_hand, Decimal("100"))

        self.client.force_login(self.user)
        today = timezone.localdate()
        r = self.client.get(reverse("report-stock-ledger"), {
            "product": self.raw.pk,
            "from": today.isoformat(),
            "to": today.isoformat(),
        })
        self.assertEqual(r.status_code, 200)
        ledger = r.context["ledger"]
        cancelled = [row for row in ledger["rows"] if row["cancelled"]]
        self.assertEqual(len(cancelled), 2)
        self.assertEqual(ledger["total_in"], Decimal("100"))
        self.assertEqual(ledger["total_out"], Decimal("0"))
        self.assertEqual(ledger["closing"], Decimal("100"))
        for row in cancelled:
            self.assertEqual(row["balance"], Decimal("100"))
        self.assertContains(r, "cancelled")
        self.assertNotContains(r, "40.000")

    def test_stock_ledger_shows_dispatch_packing_material(self):
        from django.urls import reverse
        from .models import Dispatch, DispatchLine, DispatchPackingLine, PackingMaterial, Purchase, PurchaseLine

        PackingMaterial.ensure_defaults()
        PurchaseLine.objects.create(
            purchase=Purchase.objects.create(party=self.supplier),
            product=self.fin, qty=Decimal("100"), rate=Decimal("10"),
        )
        slip = Dispatch(
            party=self.customer, transport_name="Self", vehicle_number="MH12AB1234",
        )
        slip.save()
        line = DispatchLine.objects.create(
            dispatch=slip, product=self.fin, units=Decimal("20"),
        )
        types = {t.code: t for t in PackingMaterial.objects.all()}
        DispatchPackingLine.objects.create(
            dispatch_line=line, packing_material=types["white"],
            qty=Decimal("38"), actual_weight_kg=Decimal("0"),
        )
        DispatchPackingLine.objects.create(
            dispatch_line=line, packing_material=types["black"],
            qty=Decimal("12"), actual_weight_kg=Decimal("0"),
        )
        slip.gate_scan(user=self.user)

        self.client.force_login(self.user)
        today = timezone.localdate()
        r = self.client.get(reverse("report-stock-ledger"), {
            "product": self.fin.pk,
            "from": today.isoformat(),
            "to": today.isoformat(),
        })
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "No. of PM")
        self.assertContains(r, "Name of PM")
        self.assertContains(r, "38")
        self.assertContains(r, "12")
        self.assertContains(r, "WHIT")
        self.assertContains(r, "BLAC")
        self.assertContains(r, 'title="White"')
        self.assertContains(r, 'title="Black"')
        issue_rows = [row for row in r.context["ledger"]["rows"] if row["issue"]]
        self.assertEqual(len(issue_rows), 1)
        self.assertEqual(issue_rows[0]["packing"], [
            {"qty": "38", "abbrev": "WHIT", "name": "White"},
            {"qty": "12", "abbrev": "BLAC", "name": "Black"},
        ])

    def test_box_dispatch_does_not_deduct_raw_material(self):
        from .models import Dispatch, DispatchLine, Purchase, PurchaseLine

        box_u = Unit.objects.get(code="BOX")
        box = Product.objects.create(name="Copper box", unit=box_u)
        BomLine.objects.create(
            finished_product=box, raw_material=self.raw, qty_per_unit=Decimal("2.5000"),
        )
        PurchaseLine.objects.create(
            purchase=Purchase.objects.create(party=self.supplier),
            product=self.raw, qty=Decimal("100"), rate=Decimal("10"),
        )
        slip = Dispatch(
            party=self.customer, transport_name="Self", vehicle_number="MH12AB1234",
        )
        slip.save()
        DispatchLine.objects.create(dispatch=slip, product=box, units=Decimal("3"))
        slip.gate_scan(user=self.user)

        box_row = StockLedger.objects.get(dispatch=slip, product=box)
        self.assertEqual(box_row.qty, Decimal("-3"))
        self.assertEqual(box_row.unit_code, "BOX")
        self.assertEqual(box.on_hand, Decimal("-3"))
        self.assertFalse(
            StockLedger.objects.filter(dispatch=slip, product=self.raw).exists()
        )
        self.assertEqual(self.raw.on_hand, Decimal("100"))

    def test_produced_stock_dispatch_does_not_double_consume_bom(self):
        from .models import Dispatch, DispatchLine, EntryBatch, WeighLine

        sheet = Product.objects.create(name="Sheet pack", unit=self.nos)
        BomLine.objects.create(
            finished_product=sheet, raw_material=self.raw, qty_per_unit=Decimal("2.5"),
        )
        batch = EntryBatch.objects.create(product=sheet, station="bom-test")
        WeighLine(batch=batch, units=10, weight_kg=Decimal("40"), entry_mode="manual").save()
        self.assertEqual(sheet.on_hand, Decimal("10"))
        copper_after_prod = self.raw.on_hand
        self.assertEqual(copper_after_prod, Decimal("-25.0"))

        slip = Dispatch(
            party=self.customer, transport_name="Self", vehicle_number="MH12AB1234",
        )
        slip.save()
        DispatchLine.objects.create(dispatch=slip, product=sheet, units=Decimal("5"))
        slip.gate_scan(user=self.user)
        self.assertEqual(sheet.on_hand, Decimal("5"))
        self.assertEqual(self.raw.on_hand, copper_after_prod)
        self.assertFalse(
            StockLedger.objects.filter(
                dispatch=slip, reason=StockLedger.Reason.RAW_CONSUMPTION,
            ).exists()
        )

    def test_shortfall_dispatch_leaves_raw_material_on_production(self):
        from .models import Dispatch, DispatchLine, EntryBatch, WeighLine

        sheet = Product.objects.create(name="Sheet short", unit=self.nos)
        BomLine.objects.create(
            finished_product=sheet, raw_material=self.raw, qty_per_unit=Decimal("2"),
        )
        batch = EntryBatch.objects.create(product=sheet, station="bom-short")
        WeighLine(batch=batch, units=3, weight_kg=Decimal("12"), entry_mode="manual").save()
        self.assertEqual(self.raw.on_hand, Decimal("-6"))

        slip = Dispatch(
            party=self.customer, transport_name="Self", vehicle_number="MH12AB1234",
        )
        slip.save()
        DispatchLine.objects.create(dispatch=slip, product=sheet, units=Decimal("5"))
        slip.gate_scan(user=self.user)
        # Shortfall stays on finished goods. Raw material already fell on production.
        self.assertEqual(sheet.on_hand, Decimal("-2"))
        self.assertEqual(self.raw.on_hand, Decimal("-6"))
        self.assertFalse(
            StockLedger.objects.filter(
                dispatch=slip, reason=StockLedger.Reason.RAW_CONSUMPTION,
            ).exists()
        )

    def test_legacy_gated_slip_ensure_implied_bom_without_rewriting_dispatch_row(self):
        from .models import Dispatch, DispatchLine, EntryMode

        box_u = Unit.objects.get(code="BOX")
        box = Product.objects.create(name="Legacy box", unit=box_u)
        BomLine.objects.create(
            finished_product=box, raw_material=self.raw, qty_per_unit=Decimal("1.0000"),
        )
        slip = Dispatch(
            party=self.customer, transport_name="Self", vehicle_number="MH12AB1234",
        )
        slip.save()
        DispatchLine.objects.create(dispatch=slip, product=box, units=Decimal("4"))
        # Simulate old gate: finished out, no BOM
        StockLedger.objects.create(
            product=box, delta_units=Decimal("-4"), delta_kg=Decimal("0"),
            reason=StockLedger.Reason.DISPATCH, entry_mode=EntryMode.MANUAL,
            dispatch=slip,
        )
        slip.gated_at = timezone.now()
        slip.save(update_fields=["gated_at"])
        before_ids = set(StockLedger.objects.filter(dispatch=slip).values_list("pk", flat=True))
        self.assertFalse(slip.ensure_implied_bom(user=self.user))
        self.assertEqual(self.raw.on_hand, Decimal("0"))
        self.assertEqual(
            set(StockLedger.objects.filter(dispatch=slip).values_list("pk", flat=True)),
            before_ids,
        )

    def test_stamp_existing_dispatch_backdates_to_mdb_trndate(self):
        from datetime import date
        from core.management.commands.migrate_mdb import Command, Voucher

        bill = Bill.objects.create(
            party=self.customer, bill_date=timezone.localdate(), created_by=self.user,
        )
        BillLine.objects.create(
            bill=bill, product=self.fin, description=self.fin.name,
            units=Decimal("167.050"), rate=Decimal("1478.50"),
        )
        slip = bill.ensure_dispatch_slip(user=self.user)
        hist = Command.hist_dt(date(2026, 7, 29))
        self.assertIsNotNone(slip.gated_at)
        self.assertNotEqual(slip.gated_at, hist)

        v = Voucher(
            vno=3515, vtype="SALE", bill_no="26-27/0009", date=date(2026, 7, 29),
            accid="1", party_name="VKS GRG", netsale=Decimal("0"), salesamt=Decimal("0"),
            billamt=Decimal("0"), transport="", cancelled=False,
        )
        Command()._stamp_existing_dispatch(bill, v)
        slip.refresh_from_db()
        self.assertEqual(slip.gated_at, hist)
        row = StockLedger.objects.get(dispatch=slip, product=self.fin)
        self.assertEqual(row.created_at, hist)
        self.assertIn("[MDB masvoucher 3515]", row.note)

    def test_scrub_catchup_ledger_removes_leftover_production_one(self):
        from core.management.commands.migrate_mdb import Command
        from core.models import ProductionEntry, ProductionEntryLine

        BomLine.objects.create(
            finished_product=self.fin, raw_material=self.raw, qty_per_unit=Decimal("1"),
        )
        entry = ProductionEntry.objects.create(remarks="website catch-up", created_by=self.user)
        ProductionEntryLine.objects.create(entry=entry, product=self.fin, qty=Decimal("167.050"))
        self.assertEqual(entry.doc_no, 1)
        self.assertEqual(self.fin.on_hand, Decimal("167.050"))
        self.assertEqual(self.raw.on_hand, Decimal("-167.050"))

        cmd = Command()
        cmd.report = {"reversed_production": []}
        cmd.reverse_catchup_production()

        self.assertFalse(ProductionEntry.objects.filter(pk=entry.pk).exists())
        self.assertEqual(self.fin.on_hand, Decimal("0"))
        self.assertEqual(self.raw.on_hand, Decimal("0"))
        self.assertFalse(StockLedger.objects.filter(note="Production #1").exists())
        self.assertFalse(StockLedger.objects.filter(note="Reverse production #1").exists())
        self.assertFalse(
            StockLedger.objects.filter(reason=StockLedger.Reason.RAW_CONSUMPTION).exists()
        )


@override_settings(REQUIRE_OWNER_2FA=False)
class ProductionAndLookupTests(TestCase):
    def setUp(self):
        from django.contrib.auth.models import User

        Unit.ensure_standards()
        self.user = User.objects.create_user("prod-owner", password="x", is_superuser=True)
        self.client.force_login(self.user)
        self.nos = Unit.objects.get(code="NOS")
        self.product = Product.objects.create(
            name="Copper 16 No.", unit=self.nos, hsn_code="740811",
        )

    def test_production_list_is_voucher_not_batch(self):
        r = self.client.get("/production/")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Production Entry")
        self.assertNotContains(r, "Weighing machine")
        self.assertNotContains(r, "Open a batch")
        self.assertContains(r, "New production (F2)")

    def test_dashboard_links_to_production_entry(self):
        r = self.client.get("/")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Production entry")
        self.assertContains(r, "Payables")
        self.assertContains(r, "Purchases — last 12 months")
        self.assertContains(r, "dashActivityToggle")
        self.assertContains(r, "activityLaunch")
        self.assertContains(r, "aiLaunch")
        self.assertContains(r, "tutorialLaunch")
        self.assertContains(r, "data-morph-src")
        self.assertContains(r, "activity-hidden")
        self.assertContains(r, "ai-panel")
        self.assertContains(r, "aiSplitter")
        self.assertContains(r, "Ask AI")
        self.assertContains(r, "core/base.css")
        from pathlib import Path

        css = (Path(__file__).resolve().parent / "static" / "core" / "base.css").read_text()
        for cls in ("ai-typing", "ai-typing-dot", "ai-typing-shimmer"):
            self.assertIn(cls, css)
        self.assertNotContains(r, "ai-chip")
        self.assertNotContains(r, "Which products are below the low-stock threshold")
        self.assertContains(r, "Hide recent stock activity")
        self.assertContains(r, "dash-activity-heading")
        self.assertIn("ai_context", r.context)
        self.assertIn("low_stock", r.context["ai_context"])
        self.assertContains(r, "Last buy date")
        self.assertNotContains(r, "This month")
        self.assertNotContains(r, "Open production batches")
        self.assertNotContains(r, "Production batches")

    def test_dashboard_raw_cost_table_shows_last_buy_date(self):
        kg = Unit.objects.get(code="KG")
        resin = Product.objects.create(name="Resin", unit=kg)
        BomLine.objects.create(
            finished_product=self.product, raw_material=resin, qty_per_unit=Decimal("1"),
        )
        supplier = Party.objects.create(name="Raw Co", party_type="supplier", state_code="27")
        buy_date = timezone.localdate() - timedelta(days=3)
        PurchaseLine.objects.create(
            purchase=Purchase.objects.create(party=supplier, purchase_date=buy_date),
            product=resin, qty=Decimal("10"), rate=Decimal("1374"),
        )
        r = self.client.get("/")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(r.context["cost_rows"]), 1)
        row = r.context["cost_rows"][0]
        self.assertEqual(row["last"], Decimal("1374.0000"))
        self.assertEqual(row["last_date"], buy_date)
        self.assertNotIn("month_avg", row)
        self.assertContains(r, buy_date.strftime("%d/%m/%Y"))
        self.assertNotContains(r, "This month")

    def test_dashboard_payables_purchase_chart_and_six_stock_rows(self):
        customer = Party.objects.create(name="AR Co", party_type="customer", state_code="27")
        supplier = Party.objects.create(name="AP Co", party_type="supplier", state_code="27")
        Bill.objects.create(party=customer, grand_total=Decimal("250.00"))
        Purchase.objects.create(party=supplier, grand_total=Decimal("80.00"))
        for _ in range(7):
            StockLedger.objects.create(
                product=self.product, delta_units=Decimal("1"), delta_kg=Decimal("0"),
                reason=StockLedger.Reason.ADJUSTMENT, entry_mode=EntryMode.MANUAL,
            )
        r = self.client.get("/")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(r.context["recent"]), 6)
        self.assertEqual(r.context["payables"], Decimal("80.00"))
        self.assertEqual(r.context["receivables"], Decimal("250.00"))
        chart = json.loads(r.context["purchase_chart"])
        self.assertTrue(chart["labels"])
        self.assertEqual(chart["values"][-1], 80.0)

    def test_dashboard_indian_grouping_not_western_millions(self):
        customer = Party.objects.create(name="Lakh Co", party_type="customer", state_code="27")
        Bill.objects.create(party=customer, grand_total=Decimal("1200000.00"))
        r = self.client.get("/")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "12,00,000")
        self.assertNotContains(r, "1,200,000")
        self.assertContains(r, "INR.moneyChart")
        self.assertContains(r, "core/inr.js")

    def test_production_form_has_product_search_and_copy_from(self):
        r = self.client.get("/production/new/")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "core/lookup.js")
        self.assertContains(r, "Production Entry Screen")
        self.assertContains(r, 'title: "Product"')
        self.assertContains(r, "Copper 16 No.")
        self.assertContains(r, "Copy from")
        self.assertContains(r, "Add product")
        self.assertContains(r, 'id="btnClearLine"')
        self.assertContains(r, "Remove product entry")
        self.assertContains(r, "function editLine")
        self.assertContains(r, "Edit this line")
        self.assertContains(r, "Update line")
        self.assertContains(r, "Entry remarks")
        self.assertContains(r, "Line remarks")
        self.assertContains(r, "Add New Product")
        self.assertContains(r, "Qty / 1 unit")
        self.assertContains(r, 'id="btnProfile"')
        self.assertContains(r, "Details of Last Sales")
        self.assertContains(r, "Current Stock")
        self.assertNotContains(r, "Actual kg")
        self.assertNotContains(r, "Weighing machine")
        self.assertNotContains(r, "Packing (NOS)")
        self.assertNotContains(r, 'id="ePackWrap"')
        self.assertNotContains(r, "packing_qty")
        self.assertNotContains(r, 'id="eRate"')
        self.assertNotContains(r, 'id="eActual"')
        self.assertNotContains(r, "Saving increases finished stock")
        self.assertNotContains(r, "consumes BOM")
        self.assertNotContains(r, "entryDeleteForm")
        self.assertNotContains(r, "F4 Delete")
        self.assertNotContains(r, "ibar del")

    def test_save_manual_entry_writes_stock(self):
        from .models import ProductionEntry, ProductionEntryLine

        r = self.client.post("/production/new/", {
            "doc_no": "260",
            "entry_date": timezone.localdate().isoformat(),
            "remarks": "desk",
            "lines-TOTAL_FORMS": "1",
            "lines-INITIAL_FORMS": "0",
            "lines-MIN_NUM_FORMS": "0",
            "lines-MAX_NUM_FORMS": "1000",
            "lines-0-product": str(self.product.pk),
            "lines-0-qty": "3",
            "lines-0-sort_order": "0",
        })
        self.assertEqual(r.status_code, 302)
        entry = ProductionEntry.objects.get()
        self.assertEqual(entry.doc_no, 260)
        line = ProductionEntryLine.objects.get()
        self.assertEqual(line.product_id, self.product.pk)
        self.assertEqual(line.qty, Decimal("3.000"))
        self.assertEqual(line.remarks, "")
        self.assertEqual(self.product.on_hand, Decimal("3"))
        self.assertTrue(
            StockLedger.objects.filter(
                product=self.product, reason=StockLedger.Reason.PRODUCTION,
            ).exists()
        )
        self.assertIn(f"/production/{entry.pk}/", r.url)
        view = self.client.get(r.url)
        self.assertEqual(view.status_code, 200)
        self.assertContains(view, "Production Entry Screen")
        self.assertContains(view, "Copper 16 No.")
        self.assertNotContains(view, "entryDeleteForm")
        self.assertNotContains(view, "F4 Delete")
        self.assertNotContains(view, "ibar del")

    def test_modify_remove_line_deletes_it_and_its_stock(self):
        from .models import ProductionEntry, ProductionEntryLine

        other = Product.objects.create(name="Copper 209", unit=self.nos)
        entry = ProductionEntry.objects.create(doc_no=262)
        keep = ProductionEntryLine.objects.create(entry=entry, product=self.product, qty=Decimal("2"))
        gone = ProductionEntryLine.objects.create(entry=entry, product=other, qty=Decimal("5"), sort_order=1)
        self.assertEqual(other.on_hand, Decimal("5"))
        r = self.client.post(f"/production/{entry.pk}/?mode=edit", {
            "doc_no": "262",
            "entry_date": timezone.localdate().isoformat(),
            "remarks": "",
            "lines-TOTAL_FORMS": "2",
            "lines-INITIAL_FORMS": "2",
            "lines-MIN_NUM_FORMS": "0",
            "lines-MAX_NUM_FORMS": "1000",
            "lines-0-id": str(keep.pk),
            "lines-0-product": str(self.product.pk),
            "lines-0-qty": "2",
            "lines-0-sort_order": "0",
            "lines-1-id": str(gone.pk),
            "lines-1-product": str(other.pk),
            "lines-1-qty": "5",
            "lines-1-sort_order": "1",
            "lines-1-DELETE": "on",
        })
        self.assertEqual(r.status_code, 302)
        self.assertEqual(list(entry.lines.values_list("pk", flat=True)), [keep.pk])
        self.assertEqual(other.on_hand, Decimal("0"))
        self.assertEqual(self.product.on_hand, Decimal("2"))

    def test_save_multiple_products_with_line_and_entry_remarks(self):
        from .models import ProductionEntry, ProductionEntryLine

        other = Product.objects.create(name="Copper 208", unit=self.nos)
        r = self.client.post("/production/new/", {
            "doc_no": "261",
            "entry_date": timezone.localdate().isoformat(),
            "remarks": "morning shift",
            "lines-TOTAL_FORMS": "2",
            "lines-INITIAL_FORMS": "0",
            "lines-MIN_NUM_FORMS": "0",
            "lines-MAX_NUM_FORMS": "1000",
            "lines-0-product": str(self.product.pk),
            "lines-0-qty": "3",
            "lines-0-remarks": "40 reel black",
            "lines-0-sort_order": "0",
            "lines-1-product": str(other.pk),
            "lines-1-qty": "5",
            "lines-1-remarks": "white reels",
            "lines-1-sort_order": "1",
        })
        self.assertEqual(r.status_code, 302)
        entry = ProductionEntry.objects.get()
        self.assertEqual(entry.remarks, "morning shift")
        lines = list(entry.lines.order_by("sort_order"))
        self.assertEqual(len(lines), 2)
        self.assertEqual(lines[0].product_id, self.product.pk)
        self.assertEqual(lines[0].remarks, "40 reel black")
        self.assertEqual(lines[1].product_id, other.pk)
        self.assertEqual(lines[1].remarks, "white reels")
        listing = self.client.get("/production/")
        self.assertContains(listing, "Entry remarks")
        self.assertContains(listing, "morning shift")
        self.assertContains(listing, "40 reel black")
        self.assertContains(listing, "white reels")
        self.assertContains(listing, "Copper 208")

    def test_saved_entry_view_mode_renders_when_other_docs_exist(self):
        from .models import ProductionEntry, ProductionEntryLine

        other = ProductionEntry.objects.create(doc_no=1)
        ProductionEntryLine.objects.create(entry=other, product=self.product, qty=Decimal("1"))
        entry = ProductionEntry.objects.create(doc_no=2)
        ProductionEntryLine.objects.create(entry=entry, product=self.product, qty=Decimal("2"))
        r = self.client.get(f"/production/{entry.pk}/?mode=view")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Production Entry Screen")

    def test_product_profile_shows_last_buy_and_sell(self):
        customer = Party.objects.create(name="ORFLAX", party_type="customer", state_code="27")
        supplier = Party.objects.create(name="Resin Co", party_type="supplier", state_code="27")
        PurchaseLine.objects.create(
            purchase=Purchase.objects.create(party=supplier),
            product=self.product, qty=Decimal("10"), rate=Decimal("40"),
        )
        bill = Bill.objects.create(party=customer)
        BillLine.objects.create(
            bill=bill, product=self.product, description=self.product.name,
            units=Decimal("2"), rate=Decimal("55"), discount_percent=Decimal("10"),
        )
        r = self.client.get(f"/production/profile/{self.product.pk}/")
        self.assertEqual(r.status_code, 200)
        data = r.json()
        self.assertEqual(data["name"], "Copper 16 No.")
        self.assertEqual(len(data["purchases"]), 1)
        self.assertEqual(data["purchases"][0]["party"], "Resin Co")
        self.assertEqual(data["purchases"][0]["rate"], "40.00")
        self.assertEqual(len(data["sales"]), 1)
        self.assertEqual(data["sales"][0]["party"], "ORFLAX")
        self.assertEqual(data["sales"][0]["rate"], "55.00")
        self.assertEqual(data["sales"][0]["rate_per"], "49.50")
        self.assertIn("on_hand", data)

    def test_save_without_lines_stays_on_form(self):
        from .models import ProductionEntry

        r = self.client.post("/production/new/", {
            "doc_no": "1",
            "entry_date": timezone.localdate().isoformat(),
            "lines-TOTAL_FORMS": "0",
            "lines-INITIAL_FORMS": "0",
            "lines-MIN_NUM_FORMS": "0",
            "lines-MAX_NUM_FORMS": "1000",
        })
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Add at least one product line")
        self.assertFalse(ProductionEntry.objects.exists())

    def test_delete_reverses_stock(self):
        from .models import ProductionEntry, ProductionEntryLine

        entry = ProductionEntry.objects.create(doc_no=1, created_by=self.user)
        ProductionEntryLine.objects.create(entry=entry, product=self.product, qty=Decimal("5"))
        self.assertEqual(self.product.on_hand, Decimal("5"))
        r = self.client.post(f"/production/{entry.pk}/delete/")
        self.assertEqual(r.status_code, 302)
        self.assertFalse(ProductionEntry.objects.exists())
        self.assertEqual(self.product.on_hand, Decimal("0"))

    def test_production_list_newest_date_first_with_modify_delete(self):
        from .models import ProductionEntry, ProductionEntryLine

        older = ProductionEntry.objects.create(
            doc_no=900, entry_date=timezone.localdate() - timedelta(days=10),
        )
        newer = ProductionEntry.objects.create(
            doc_no=100, entry_date=timezone.localdate(),
        )
        ProductionEntryLine.objects.create(entry=older, product=self.product, qty=Decimal("1"))
        ProductionEntryLine.objects.create(entry=newer, product=self.product, qty=Decimal("2"))
        r = self.client.get("/production/")
        self.assertEqual(r.status_code, 200)
        entries = list(r.context["entries"])
        self.assertEqual([e.pk for e in entries], [newer.pk, older.pk])
        self.assertContains(r, "Modify")
        self.assertContains(r, "Delete")
        self.assertContains(r, f"/production/{newer.pk}/?mode=edit")
        self.assertContains(r, f"/production/{newer.pk}/delete/")
        self.assertContains(r, 'name="from"')
        self.assertContains(r, 'name="to"')
        self.assertContains(r, ">Search</button>")

    def test_production_list_filters_by_start_and_end_date(self):
        from .models import ProductionEntry, ProductionEntryLine

        today = timezone.localdate()
        older = ProductionEntry.objects.create(doc_no=1, entry_date=today - timedelta(days=10))
        mid = ProductionEntry.objects.create(doc_no=2, entry_date=today - timedelta(days=5))
        newer = ProductionEntry.objects.create(doc_no=3, entry_date=today)
        for e in (older, mid, newer):
            ProductionEntryLine.objects.create(entry=e, product=self.product, qty=Decimal("1"))

        same = self.client.get("/production/", {"from": mid.entry_date.isoformat(), "to": mid.entry_date.isoformat()})
        self.assertEqual(same.status_code, 200)
        self.assertEqual([e.pk for e in same.context["entries"]], [mid.pk])

        spanned = self.client.get("/production/", {
            "from": older.entry_date.isoformat(), "to": mid.entry_date.isoformat(),
        })
        self.assertEqual([e.pk for e in spanned.context["entries"]], [mid.pk, older.pk])

        swapped = self.client.get("/production/", {
            "from": newer.entry_date.isoformat(), "to": older.entry_date.isoformat(),
        })
        self.assertEqual([e.pk for e in swapped.context["entries"]], [newer.pk, mid.pk, older.pk])

    def test_backdated_entry_lists_on_document_date_not_created_at(self):
        from .models import ProductionEntry, ProductionEntryLine
        from .stock_reports import filter_stock_dates, stock_row_day
        from .views import _dashboard_snapshot

        today = timezone.localdate()
        yesterday = today - timedelta(days=1)
        entry = ProductionEntry.objects.create(doc_no=401, entry_date=yesterday)
        ProductionEntryLine.objects.create(entry=entry, product=self.product, qty=Decimal("5"))
        entry.refresh_from_db()
        self.assertEqual(entry.entry_date, yesterday)
        self.assertEqual(timezone.localdate(entry.created_at), today)

        listed_y = self.client.get("/production/", {
            "from": yesterday.isoformat(), "to": yesterday.isoformat(),
        })
        self.assertEqual([e.pk for e in listed_y.context["entries"]], [entry.pk])
        listed_t = self.client.get("/production/", {
            "from": today.isoformat(), "to": today.isoformat(),
        })
        self.assertNotIn(entry.pk, [e.pk for e in listed_t.context["entries"]])

        # Voucher row with insert-time stamp still reports on entry_date.
        line = ProductionEntryLine(
            entry=ProductionEntry.objects.create(doc_no=402, entry_date=yesterday),
            product=self.product, qty=Decimal("1"),
        )
        line.save(post_stock=False)
        raw = StockLedger.objects.create(
            product=self.product, delta_units=Decimal("1"),
            reason=StockLedger.Reason.PRODUCTION, production_line=line,
            note="unstamped backdate",
        )
        self.assertEqual(timezone.localdate(raw.created_at), today)
        self.assertEqual(stock_row_day(raw), yesterday)
        y_ids = set(
            filter_stock_dates(
                StockLedger.objects.filter(reason=StockLedger.Reason.PRODUCTION),
                date_from=yesterday, date_to=yesterday,
            ).values_list("pk", flat=True)
        )
        t_ids = set(
            filter_stock_dates(
                StockLedger.objects.filter(reason=StockLedger.Reason.PRODUCTION),
                date_from=today, date_to=today,
            ).values_list("pk", flat=True)
        )
        self.assertIn(raw.pk, y_ids)
        self.assertNotIn(raw.pk, t_ids)

        snap = _dashboard_snapshot()
        self.assertEqual(Decimal(snap["prod_today"]["units"]), Decimal("0"))

    def test_new_production_modify_opens_ledger(self):
        r = self.client.get("/production/new/")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, 'title="F3 Modify — pick from list"')
        self.assertNotContains(r, 'ibar edit disabled')

    def test_copy_from_lists_previous_docs(self):
        from .models import ProductionEntry, ProductionEntryLine

        entry = ProductionEntry.objects.create(doc_no=260, remarks="prior")
        ProductionEntryLine.objects.create(entry=entry, product=self.product, qty=Decimal("2"))
        r = self.client.get("/production/new/")
        self.assertContains(r, '"doc_no": 260')
        self.assertContains(r, "prior")

    def test_form_json_includes_bom_qty_per_unit(self):
        kg = Unit.objects.get(code="KG")
        raw = Product.objects.create(name="RESIN", unit=kg)
        BomLine.objects.create(
            finished_product=self.product, raw_material=raw, qty_per_unit=Decimal("0.472"),
        )
        r = self.client.get("/production/new/")
        self.assertContains(r, "RESIN")
        self.assertContains(r, '"qty_per_unit":')
        self.assertContains(r, "0.472")
        self.assertContains(r, '"unit": "KG"')
        self.assertContains(r, "Qty / 1 unit")

    def test_voucher_consumes_bom(self):
        from .models import ProductionEntry, ProductionEntryLine

        kg = Unit.objects.get(code="KG")
        raw = Product.objects.create(name="Copper rod", unit=kg)
        BomLine.objects.create(
            finished_product=self.product, raw_material=raw, qty_per_unit=Decimal("2.5"),
        )
        entry = ProductionEntry.objects.create(doc_no=3, created_by=self.user)
        ProductionEntryLine.objects.create(entry=entry, product=self.product, qty=Decimal("4"))
        self.assertEqual(self.product.on_hand, Decimal("4"))
        self.assertEqual(raw.on_hand, Decimal("-10.0"))
        r = self.client.get(f"/production/{entry.pk}/print/")
        self.assertContains(r, "Copper rod")
        self.assertContains(r, "Qty / 1 unit")
        self.assertContains(r, "2.5")
        self.assertContains(r, "KG")
        self.assertNotContains(r, "Actual kg")

    def test_dispatch_customer_opens_search_pane(self):
        r = self.client.get("/dispatch/new/")
        self.assertContains(r, 'title: "Customer"')
        self.assertContains(r, "name / code / city / GSTIN")

    def test_product_form_party_opens_search_pane(self):
        r = self.client.get("/products/new/")
        self.assertContains(r, 'title: "Party"')
        self.assertContains(r, "— Select customer or supplier —")

    def test_stock_ledger_product_opens_search_pane(self):
        r = self.client.get("/reports/stock-ledger/")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "core/lookup.js")
        self.assertContains(r, 'title: "Product"')

    def test_receipt_account_opens_search_pane(self):
        r = self.client.get("/vouchers/receipt/new/")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "core/lookup.js")
        self.assertContains(r, 'title: "Account"')
        self.assertContains(r, 'title: "Bank"')


@override_settings(REQUIRE_OWNER_2FA=False)
class StockReportsTests(TestCase):
    def setUp(self):
        from django.contrib.auth.models import User

        Unit.ensure_standards()
        self.kg = Unit.objects.get(code="KG")
        CompanyProfile.objects.create(
            name="ORFLAX", gstin="27AAAAA0000A1Z5", state_code="27",
            low_stock_threshold=Decimal("50"),
        )
        self.supplier = Party.objects.create(
            name="MHT 16", party_type="supplier", state_code="27", gstin="27FFFFF5555F1Z5",
        )
        self.customer = Party.objects.create(
            name="VKS GRG", party_type="customer", state_code="27", gstin="27EEEEE4444E1Z5",
        )
        self.raw = Product.objects.create(
            name="Copper 16 No.", unit=self.kg, sale_rate=Decimal("70"),
            goods_type=Product.GoodsType.RAW_MATERIAL,
        )
        self.user = User.objects.create_user("stock-rep", password="x", is_superuser=True)
        self.client.force_login(self.user)

    def _buy(self, qty, rate="70"):
        from .models import Purchase, PurchaseLine

        PurchaseLine.objects.create(
            purchase=Purchase.objects.create(party=self.supplier),
            product=self.raw, qty=Decimal(qty), rate=Decimal(rate),
        )

    def test_stock_ledger_without_product_lists_all_stock(self):
        from django.urls import reverse

        other = Product.objects.create(name="PVC resin", unit=self.kg)
        idle = Product.objects.create(name="Idle scrap", unit=self.kg)
        self._buy("10")
        from .models import Purchase, PurchaseLine
        PurchaseLine.objects.create(
            purchase=Purchase.objects.create(party=self.supplier),
            product=other, qty=Decimal("4"), rate=Decimal("20"),
        )
        today = timezone.localdate()
        r = self.client.get(reverse("report-stock-ledger"), {
            "from": today.isoformat(), "to": today.isoformat(),
        })
        self.assertEqual(r.status_code, 200)
        names = [block["product"].name for block in r.context["ledgers"]]
        self.assertEqual(names, ["Copper 16 No.", "PVC resin"])
        self.assertNotIn(idle.name, names)
        self.assertContains(r, "<h2>Copper 16 No.</h2>")
        self.assertContains(r, "<h2>PVC resin</h2>")
        self.assertNotContains(r, "<h2>Idle scrap</h2>")
        self.assertNotContains(r, "Pick a product")
        self.assertIsNone(r.context["product"])
        self.assertContains(r, "10.000")
        self.assertContains(r, "4.000")

    def test_menu_nests_negative_stock_under_stock_reports(self):
        r = self.client.get("/")
        self.assertEqual(r.status_code, 200)
        html = r.content.decode()
        self.assertIn("Stock Reports", html)
        self.assertIn("menu-flyout", html)
        self.assertIn("Stock Ledger", html)
        self.assertIn("Value Analysis", html)
        self.assertIn("Aging Report", html)
        self.assertIn("Negative Stock", html)
        self.assertNotIn(">Stock Report<", html)
        flyout = html.split("Stock Reports", 1)[1]
        self.assertIn("Negative Stock", flyout)
        self.assertIn("Sales Voucher", html)
        self.assertIn("Service Charges Invoice", html)
        self.assertIn("Credit Note Without Inventory", html)
        self.assertIn("Journal Debit Note", html)

    def test_stock_on_hand_has_no_negative_stock_button(self):
        r = self.client.get("/reports/stock/")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Stock on hand")
        self.assertNotContains(r, "Negative stock")

    def test_stock_on_hand_filters_goods_type_and_totals(self):
        from .models import Purchase, PurchaseLine

        finished = Product.objects.create(
            name="EVO 1.5", unit=self.kg, sale_rate=Decimal("80"),
            goods_type=Product.GoodsType.FINISHED_GOODS,
        )
        self._buy("100")
        PurchaseLine.objects.create(
            purchase=Purchase.objects.create(party=self.supplier),
            product=finished, qty=Decimal("5"), rate=Decimal("80"),
        )
        raw = self.client.get("/reports/stock/", {"goods": "raw_material"})
        self.assertContains(raw, "Copper 16 No.")
        self.assertNotContains(raw, "EVO 1.5")
        self.assertContains(raw, "Total")
        self.assertContains(raw, "100.000")
        self.assertContains(raw, "Type of PM")
        self.assertContains(raw, ">NOS<")
        self.assertNotContains(raw, "Machine kg in")
        self.assertNotContains(raw, "Manual kg in")
        self.assertNotContains(raw, "Value ₹")
        fin = self.client.get("/reports/stock/", {"goods": "finished_goods"})
        self.assertContains(fin, "EVO 1.5")
        self.assertNotContains(fin, "Copper 16 No.")
        self.assertContains(fin, "5.000")
        self.assertContains(fin, "Positive")
        self.assertContains(fin, "Negative")

    def test_stock_on_hand_sign_filter(self):
        from .models import StockLedger

        self._buy("100")
        Product.objects.create(
            name="Idle wire", unit=self.kg, sale_rate=Decimal("1"),
            goods_type=Product.GoodsType.FINISHED_GOODS,
        )
        over = Product.objects.create(
            name="Overdrawn", unit=self.kg, sale_rate=Decimal("1"),
            goods_type=Product.GoodsType.FINISHED_GOODS,
        )
        StockLedger.objects.create(
            product=over, delta_units=Decimal("0"), delta_kg=Decimal("-4"),
            reason=StockLedger.Reason.ADJUSTMENT, entry_mode=EntryMode.MANUAL,
        )
        positive = self.client.get("/reports/stock/", {"sign": "positive"})
        self.assertContains(positive, "Copper 16 No.")
        self.assertNotContains(positive, "Overdrawn")
        self.assertNotContains(positive, "Idle wire")
        self.assertContains(positive, "100.000")
        negative = self.client.get("/reports/stock/", {"sign": "negative"})
        self.assertContains(negative, "Overdrawn")
        self.assertContains(negative, "-4.000")
        self.assertNotContains(negative, "Copper 16 No.")
        self.assertNotContains(negative, "Idle wire")

    def test_stock_on_hand_splits_black_and_white_and_maps_011(self):
        from . import returnable

        returnable.align_factory_reel_stock(user=self.user)
        Product.objects.create(
            name="Copper 165", unit=self.kg, sale_rate=Decimal("1"),
            goods_type=Product.GoodsType.FINISHED_GOODS,
        )
        Product.objects.create(
            name="Copper 195/7.7", unit=self.kg, sale_rate=Decimal("1"),
            goods_type=Product.GoodsType.FINISHED_GOODS,
        )
        copper_011 = Product.objects.create(
            name="Copper 011", unit=self.kg, sale_rate=Decimal("1"),
            goods_type=Product.GoodsType.RAW_MATERIAL,
        )
        page = self.client.get("/reports/stock/")
        self.assertEqual(page.status_code, 200)
        by_name = {}
        for row in page.context["rows"]:
            by_name.setdefault(row["p"].name, []).append(row)
        self.assertEqual(by_name["Copper 165"][0]["qty"], Decimal("0"))
        self.assertEqual(by_name["Copper 165"][0]["nos"], "49")
        self.assertEqual(by_name["Copper 165"][0]["pm_type"], "W")
        split = by_name["Copper 195/7.7"]
        self.assertEqual(
            [(r["pm_type"], r["qty"], r["nos"]) for r in split],
            [("B", Decimal("0"), "40"), ("W", None, "65")],
        )
        self.assertNotContains(page, "409.750")
        self.assertEqual(by_name["Copper 011"][0]["p"].pk, copper_011.pk)
        self.assertEqual(by_name["Copper 011"][0]["nos"], "")
        self.assertEqual(by_name["Copper 011"][0]["pm_type"], "")

    def test_reels_follow_the_product_not_the_size_in_the_name(self):
        from datetime import date

        from . import returnable
        from .models import (
            Bill, BillLine, BillPackingLine, Dispatch, PackingMaterial,
            ProductionEntry, ProductionEntryLine,
        )

        PackingMaterial.ensure_defaults()
        white = PackingMaterial.objects.get(code="white")
        returnable.align_factory_reel_stock(user=self.user)
        plain = Product.objects.create(
            name="Copper 290/11.4", unit=self.kg, sale_rate=Decimal("1"),
            goods_type=Product.GoodsType.FINISHED_GOODS,
        )
        ccr = Product.objects.create(
            name="Copper 290/11.4 CCR", unit=self.kg, sale_rate=Decimal("1"),
            goods_type=Product.GoodsType.FINISHED_GOODS,
        )
        copper_220 = Product.objects.create(
            name="Copper 220", unit=self.kg, sale_rate=Decimal("1"),
            goods_type=Product.GoodsType.FINISHED_GOODS,
        )
        sept = ProductionEntry.objects.create(
            entry_date=date(2026, 9, 30), created_by=self.user,
        )
        ProductionEntryLine.objects.create(
            entry=sept, product=plain, qty=Decimal("1"),
            packing_material=white, reel_qty=5,
        )
        page = self.client.get("/reports/stock/")
        by_name = {}
        for row in page.context["rows"]:
            by_name.setdefault(row["p"].name, []).append(row)
        self.assertEqual(by_name["Copper 290/11.4"][0]["nos"], "52")
        self.assertEqual(by_name["Copper 290/11.4"][0]["pm_type"], "W")
        self.assertEqual(by_name["Copper 290/11.4 CCR"][0]["nos"], "")
        self.assertEqual(by_name["Copper 220"][0]["nos"], "")

        ProductionEntryLine.objects.create(
            entry=ProductionEntry.objects.create(
                entry_date=date(2026, 10, 2), created_by=self.user,
            ),
            product=plain, qty=Decimal("1"),
            packing_material=white, reel_qty=2,
        )
        bill = Bill.objects.create(
            party=self.customer, bill_date=date(2026, 10, 1), created_by=self.user,
        )
        ccr_line = BillLine.objects.create(
            bill=bill, product=ccr, description="CCR", units=Decimal("1"), rate=Decimal("1"),
        )
        BillPackingLine.objects.create(
            bill=bill, bill_line=ccr_line, packaging_type=white, qty=Decimal("1"),
        )
        line_220 = BillLine.objects.create(
            bill=bill, product=copper_220, description="220",
            units=Decimal("12"), rate=Decimal("1"),
        )
        BillPackingLine.objects.create(
            bill=bill, bill_line=line_220, packaging_type=white, qty=Decimal("12"),
        )
        cancelled = Bill.objects.create(
            party=self.customer, bill_date=date(2026, 10, 1), created_by=self.user,
        )
        cancelled_line = BillLine.objects.create(
            bill=cancelled, product=ccr, description="CCR",
            units=Decimal("9"), rate=Decimal("1"),
        )
        BillPackingLine.objects.create(
            bill=cancelled, bill_line=cancelled_line, packaging_type=white, qty=Decimal("9"),
        )
        cancelled.dispatch.status = Dispatch.Status.CANCELLED
        cancelled.dispatch.save(update_fields=["status"])
        white_before = returnable.plant_qty(white)
        page = self.client.get("/reports/stock/")
        self.assertEqual(returnable.plant_qty(white), white_before)
        by_name = {}
        for row in page.context["rows"]:
            by_name.setdefault(row["p"].name, []).append(row)
        self.assertEqual(by_name["Copper 290/11.4"][0]["nos"], "54")
        self.assertEqual(by_name["Copper 290/11.4 CCR"][0]["nos"], "-1")
        self.assertEqual(by_name["Copper 290/11.4 CCR"][0]["pm_type"], "W")
        self.assertEqual(by_name["Copper 220"][0]["nos"], "-12")
        self.assertEqual(by_name["Copper 220"][0]["pm_type"], "W")

    def test_summary_splits_opening_receipts_issued(self):
        from .models import Dispatch, DispatchLine

        self._buy("100")
        slip = Dispatch(
            party=self.customer, transport_name="Self", vehicle_number="MH12AB1234",
        )
        slip.save()
        DispatchLine.objects.create(dispatch=slip, product=self.raw, units=Decimal("40"))
        slip.gate_scan(user=self.user)
        today = timezone.localdate()
        r = self.client.get("/reports/stock-summary/", {
            "from": today.isoformat(), "to": today.isoformat(),
        })
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Stock summary")
        self.assertContains(r, "Op Bal")
        self.assertContains(r, "Raw Material")
        self.assertContains(r, "100.00")
        self.assertContains(r, "40.00")
        self.assertContains(r, "60.00")
        from .models import Purchase, PurchaseLine
        finished = Product.objects.create(
            name="EVO 1.5", unit=self.kg,
            goods_type=Product.GoodsType.FINISHED_GOODS,
        )
        PurchaseLine.objects.create(
            purchase=Purchase.objects.create(party=self.supplier),
            product=finished, qty=Decimal("5"), rate=Decimal("80"),
        )
        r = self.client.get("/reports/stock-summary/", {
            "from": today.isoformat(), "to": today.isoformat(),
        })
        self.assertContains(r, "Finished Goods")
        self.assertContains(r, "EVO 1.5")

    def test_cancelled_dispatch_excluded_from_summary_turnover(self):
        from .models import Dispatch, DispatchLine

        self._buy("100")
        slip = Dispatch(
            party=self.customer, transport_name="Self", vehicle_number="MH12AB1234",
        )
        slip.save()
        DispatchLine.objects.create(dispatch=slip, product=self.raw, units=Decimal("40"))
        slip.gate_scan(user=self.user)
        slip.cancel(user=self.user)
        today = timezone.localdate()
        r = self.client.get("/reports/stock-summary/", {
            "from": today.isoformat(), "to": today.isoformat(),
        })
        self.assertEqual(r.status_code, 200)
        rows = {row["p"].pk: row for row in r.context["rows"]}
        raw = rows[self.raw.pk]
        self.assertEqual(raw["receipts"], Decimal("100"))
        self.assertEqual(raw["issued"], Decimal("0"))
        self.assertEqual(raw["balance"], Decimal("100"))
        self.assertNotContains(r, "40.00")

        from . import stock_reports
        aged = stock_reports.aging_report(today, (30, 60, 90, 120))
        raw_aged = [row for row in aged["rows"] if row["p"].pk == self.raw.pk]
        self.assertEqual(len(raw_aged), 1)
        self.assertEqual(raw_aged[0]["total"], Decimal("100"))

    def test_value_analysis_uses_qty_times_rate(self):
        self._buy("10", "70")
        r = self.client.get("/reports/stock-value/")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Value analysis")
        self.assertContains(r, "10.00")
        self.assertContains(r, "700.00")

    def test_under_and_negative_are_separate(self):
        from .models import EntryMode

        self._buy("10")
        r = self.client.get("/reports/stock-under/", {"below": "50"})
        self.assertContains(r, "Copper 16 No.")
        StockLedger.objects.create(
            product=self.raw, delta_units=Decimal("0"), delta_kg=Decimal("-20"),
            reason=StockLedger.Reason.ADJUSTMENT, entry_mode=EntryMode.MANUAL,
        )
        r = self.client.get("/reports/stock-under/", {"below": "50"})
        self.assertNotContains(r, "Copper 16 No.")
        r = self.client.get("/reports/negative-stock/")
        self.assertContains(r, "Copper 16 No.")

    def test_day_book_and_aging_render(self):
        self._buy("25")
        r = self.client.get("/reports/stock-day-book/")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Stock day book")
        self.assertContains(r, "Copper 16 No.")
        self.assertContains(r, "25.00")
        r = self.client.get("/reports/stock-aging/")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Stock aging")
        self.assertContains(r, "Copper 16 No.")
        self.assertContains(r, "0–30")

    def test_cancelled_dispatch_excluded_from_day_book_totals(self):
        from .models import Dispatch, DispatchLine

        self._buy("25")
        slip = Dispatch(
            party=self.customer, transport_name="Self", vehicle_number="MH12AB1234",
        )
        slip.save()
        DispatchLine.objects.create(dispatch=slip, product=self.raw, units=Decimal("10"))
        slip.gate_scan(user=self.user)
        slip.cancel(user=self.user)
        today = timezone.localdate()
        r = self.client.get("/reports/stock-day-book/", {
            "from": today.isoformat(), "to": today.isoformat(),
        })
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.context["total_in"], Decimal("25"))
        self.assertEqual(r.context["total_out"], Decimal("0"))
        cancelled = [row for row in r.context["rows"] if row["cancelled"]]
        self.assertEqual(len(cancelled), 2)
        self.assertContains(r, "cancelled")

    def test_reversed_production_shows_cancelled_not_qty_in_ledger(self):
        from django.urls import reverse
        from .models import ProductionEntry, ProductionEntryLine

        entry = ProductionEntry.objects.create(doc_no=35774, created_by=self.user)
        ProductionEntryLine.objects.create(
            entry=entry, product=self.raw, qty=Decimal("938.600"),
        )
        entry.delete()
        self.assertEqual(self.raw.on_hand, Decimal("0"))

        today = timezone.localdate()
        r = self.client.get(reverse("report-stock-ledger"), {
            "product": self.raw.pk,
            "from": today.isoformat(),
            "to": today.isoformat(),
        })
        self.assertEqual(r.status_code, 200)
        ledger = r.context["ledger"]
        cancelled = [row for row in ledger["rows"] if row["cancelled"]]
        self.assertEqual(cancelled, [])
        self.assertFalse(any("Production" in str(row["doc_no"]) for row in ledger["rows"]))
        self.assertEqual(ledger["total_in"], Decimal("0"))
        self.assertEqual(ledger["total_out"], Decimal("0"))
        self.assertEqual(ledger["closing"], Decimal("0"))
        self.assertNotContains(r, "Reverse production")
        self.assertNotContains(r, "938.600")

    def test_reversed_purchase_shows_both_cancelled_not_qty(self):
        from django.urls import reverse
        from .models import Purchase, PurchaseLine, StockLedger

        first = Purchase.objects.create(party=self.supplier)
        line = PurchaseLine.objects.create(
            purchase=first, product=self.raw, qty=Decimal("158.450"), rate=Decimal("10"),
        )
        StockLedger.objects.filter(
            purchase=first, reason=StockLedger.Reason.RAW_PURCHASE,
        ).update(note=f"Purchase Invoice {first.purchase_no} [MDB masvoucher 3666]")
        PurchaseLine.objects.create(
            purchase=Purchase.objects.create(party=self.supplier),
            product=self.raw, qty=Decimal("470.450"), rate=Decimal("10"),
        )
        line.reverse_stock()
        self.assertEqual(self.raw.on_hand, Decimal("470.450"))

        today = timezone.localdate()
        window = {"from": today.isoformat(), "to": today.isoformat()}
        r = self.client.get(reverse("report-stock-ledger"), {"product": self.raw.pk, **window})
        self.assertEqual(r.status_code, 200)
        ledger = r.context["ledger"]
        cancelled = [row for row in ledger["rows"] if row["cancelled"]]
        live = [row for row in ledger["rows"] if not row["cancelled"]]
        self.assertEqual(len(cancelled), 2)
        self.assertEqual(len(live), 1)
        self.assertEqual(live[0]["receipts"], Decimal("470.450"))
        self.assertTrue(any("PUR" in str(row["doc_no"]) and "Reverse" not in str(row["doc_no"]) for row in cancelled))
        self.assertTrue(any(str(row["doc_no"]).startswith("Reverse Purchase Invoice") for row in cancelled))
        self.assertEqual(ledger["total_in"], Decimal("470.450"))
        self.assertEqual(ledger["total_out"], Decimal("0"))
        self.assertEqual(ledger["closing"], Decimal("470.450"))
        self.assertContains(r, "cancelled")
        self.assertContains(r, "470.450")
        self.assertNotContains(r, "158.450")

        summary = self.client.get("/reports/stock-summary/", window)
        rows = {row["p"].pk: row for row in summary.context["rows"]}
        self.assertEqual(rows[self.raw.pk]["receipts"], Decimal("470.450"))
        self.assertEqual(rows[self.raw.pk]["issued"], Decimal("0"))
        self.assertEqual(rows[self.raw.pk]["balance"], Decimal("470.450"))

        book = self.client.get("/reports/stock-day-book/", window)
        self.assertEqual(book.context["total_in"], Decimal("470.450"))
        self.assertEqual(book.context["total_out"], Decimal("0"))
        self.assertEqual(len([row for row in book.context["rows"] if row["cancelled"]]), 2)

    def test_edited_purchase_keeps_live_qty_marks_old_cancelled(self):
        from django.urls import reverse
        from .models import Purchase, PurchaseLine

        pur = Purchase.objects.create(party=self.supplier)
        line = PurchaseLine.objects.create(
            purchase=pur, product=self.raw, qty=Decimal("158.450"), rate=Decimal("10"),
        )
        line.qty = Decimal("200")
        line.save()
        self.assertEqual(self.raw.on_hand, Decimal("200"))

        today = timezone.localdate()
        r = self.client.get(reverse("report-stock-ledger"), {
            "product": self.raw.pk,
            "from": today.isoformat(),
            "to": today.isoformat(),
        })
        ledger = r.context["ledger"]
        cancelled = [row for row in ledger["rows"] if row["cancelled"]]
        live = [row for row in ledger["rows"] if not row["cancelled"]]
        self.assertEqual(len(cancelled), 2)
        self.assertEqual(len(live), 1)
        self.assertEqual(live[0]["receipts"], Decimal("200"))
        self.assertEqual(ledger["total_in"], Decimal("200"))
        self.assertEqual(ledger["total_out"], Decimal("0"))
        self.assertEqual(ledger["closing"], Decimal("200"))
        self.assertNotContains(r, "158.450")

    def test_reversed_debit_note_shows_both_cancelled(self):
        from django.urls import reverse
        from .models import Purchase, PurchaseLine

        self._buy("100")
        note = Purchase.objects.create(
            party=self.supplier, doc_type=Purchase.DocType.DEBIT_NOTE,
        )
        line = PurchaseLine.objects.create(
            purchase=note, product=self.raw, qty=Decimal("40"), rate=Decimal("10"),
        )
        line.reverse_stock()
        self.assertEqual(self.raw.on_hand, Decimal("100"))

        today = timezone.localdate()
        r = self.client.get(reverse("report-stock-ledger"), {
            "product": self.raw.pk,
            "from": today.isoformat(),
            "to": today.isoformat(),
        })
        ledger = r.context["ledger"]
        cancelled = [row for row in ledger["rows"] if row["cancelled"]]
        live = [row for row in ledger["rows"] if not row["cancelled"]]
        self.assertEqual(len(cancelled), 2)
        self.assertEqual(len(live), 1)
        self.assertEqual(live[0]["receipts"], Decimal("100"))
        self.assertEqual(ledger["total_out"], Decimal("0"))
        self.assertEqual(ledger["closing"], Decimal("100"))
        self.assertNotContains(r, ">40.000<")

    def test_resave_same_qty_applies_bom_added_later(self):
        from .models import BomLine, ProductionEntry, ProductionEntryLine

        fin = Product.objects.create(name="Copper 275/10.8", unit=self.kg)
        entry = ProductionEntry.objects.create(
            doc_no=15, entry_date=timezone.localdate(), created_by=self.user,
        )
        line = ProductionEntryLine.objects.create(entry=entry, product=fin, qty=Decimal("98.700"))
        self.assertEqual(fin.on_hand, Decimal("98.700"))
        self.assertEqual(self.raw.on_hand, Decimal("0"))
        BomLine.objects.create(
            finished_product=fin, raw_material=self.raw, qty_per_unit=Decimal("1"),
        )
        r = self.client.post(f"/production/{entry.pk}/?mode=edit", {
            "doc_no": "15",
            "entry_date": timezone.localdate().isoformat(),
            "remarks": "",
            "lines-TOTAL_FORMS": "1",
            "lines-INITIAL_FORMS": "1",
            "lines-MIN_NUM_FORMS": "0",
            "lines-MAX_NUM_FORMS": "1000",
            "lines-0-id": str(line.pk),
            "lines-0-product": str(fin.pk),
            "lines-0-qty": "98.700",
            "lines-0-sort_order": "0",
            "lines-0-DELETE": "",
        })
        self.assertEqual(r.status_code, 302, getattr(r, "content", b"")[:400])
        fin.refresh_from_db()
        self.raw.refresh_from_db()
        self.assertEqual(fin.on_hand, Decimal("98.700"))
        self.assertEqual(self.raw.on_hand, Decimal("-98.700"))
        self.assertFalse(StockLedger.objects.filter(note__startswith="Reverse production").exists())

    def test_edit_production_qty_reposts_finished_and_raw(self):
        from .models import BomLine, ProductionEntry, ProductionEntryLine

        fin = Product.objects.create(name="Copper 203", unit=self.kg)
        BomLine.objects.create(
            finished_product=fin, raw_material=self.raw, qty_per_unit=Decimal("1"),
        )
        entry = ProductionEntry.objects.create(doc_no=4, created_by=self.user)
        line = ProductionEntryLine.objects.create(entry=entry, product=fin, qty=Decimal("100"))
        line.qty = Decimal("50")
        line.save()
        fin.refresh_from_db()
        self.raw.refresh_from_db()
        self.assertEqual(fin.on_hand, Decimal("50"))
        self.assertEqual(self.raw.on_hand, Decimal("-50"))
        self.assertFalse(StockLedger.objects.filter(note__startswith="Reverse production").exists())

    def test_edited_production_keeps_live_qty_hides_reverse(self):
        from django.urls import reverse
        from .models import ProductionEntry, ProductionEntryLine

        entry = ProductionEntry.objects.create(doc_no=10, created_by=self.user)
        line = ProductionEntryLine.objects.create(
            entry=entry, product=self.raw, qty=Decimal("5"),
        )
        line.qty = Decimal("8")
        line.save()
        self.assertEqual(self.raw.on_hand, Decimal("8"))

        today = timezone.localdate()
        r = self.client.get(reverse("report-stock-ledger"), {
            "product": self.raw.pk,
            "from": today.isoformat(),
            "to": today.isoformat(),
        })
        self.assertEqual(r.status_code, 200)
        ledger = r.context["ledger"]
        cancelled = [row for row in ledger["rows"] if row["cancelled"]]
        live = [row for row in ledger["rows"] if not row["cancelled"]]
        self.assertEqual(cancelled, [])
        self.assertEqual(len(live), 1)
        self.assertEqual(live[0]["receipts"], Decimal("8"))
        self.assertEqual(ledger["total_in"], Decimal("8"))
        self.assertEqual(ledger["total_out"], Decimal("0"))
        self.assertEqual(ledger["closing"], Decimal("8"))
        self.assertFalse(any("Reverse" in str(row["doc_no"]) for row in ledger["rows"]))
        self.assertNotContains(r, "Reverse production")

    def test_reversed_production_excluded_from_summary_turnover(self):
        from .models import ProductionEntry, ProductionEntryLine

        self._buy("100")
        entry = ProductionEntry.objects.create(doc_no=35775, created_by=self.user)
        ProductionEntryLine.objects.create(
            entry=entry, product=self.raw, qty=Decimal("197.500"),
        )
        entry.delete()
        today = timezone.localdate()
        r = self.client.get("/reports/stock-summary/", {
            "from": today.isoformat(), "to": today.isoformat(),
        })
        self.assertEqual(r.status_code, 200)
        rows = {row["p"].pk: row for row in r.context["rows"]}
        raw = rows[self.raw.pk]
        self.assertEqual(raw["receipts"], Decimal("100"))
        self.assertEqual(raw["issued"], Decimal("0"))
        self.assertEqual(raw["balance"], Decimal("100"))
        self.assertNotContains(r, "197.50")

    def test_reversed_production_excluded_from_day_book_totals(self):
        from .models import ProductionEntry, ProductionEntryLine

        self._buy("25")
        entry = ProductionEntry.objects.create(doc_no=35774, created_by=self.user)
        ProductionEntryLine.objects.create(
            entry=entry, product=self.raw, qty=Decimal("10"),
        )
        entry.delete()
        today = timezone.localdate()
        r = self.client.get("/reports/stock-day-book/", {
            "from": today.isoformat(), "to": today.isoformat(),
        })
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.context["total_in"], Decimal("25"))
        self.assertEqual(r.context["total_out"], Decimal("0"))
        cancelled = [row for row in r.context["rows"] if row["cancelled"]]
        self.assertEqual(cancelled, [])
        self.assertFalse(any("Reverse" in str(row["doc_no"]) for row in r.context["rows"]))
        self.assertNotContains(r, "Reverse production")

    def test_reversed_production_bom_still_nets_on_raw(self):
        from .models import BomLine, ProductionEntry, ProductionEntryLine
        from . import stock_reports

        fin = Product.objects.create(name="Cable 215", unit=self.kg)
        BomLine.objects.create(
            finished_product=fin, raw_material=self.raw, qty_per_unit=Decimal("1"),
        )
        self._buy("100")
        entry = ProductionEntry.objects.create(doc_no=80, created_by=self.user)
        ProductionEntryLine.objects.create(entry=entry, product=fin, qty=Decimal("10"))
        entry.delete()
        self.assertEqual(self.raw.on_hand, Decimal("100"))
        self.assertEqual(fin.on_hand, Decimal("0"))
        qty, rec, iss = stock_reports._qty_maps([self.raw.pk, fin.pk])
        self.assertEqual(qty[self.raw.pk], Decimal("100"))
        self.assertEqual(qty[fin.pk], Decimal("0"))
        self.assertEqual(rec[fin.pk], Decimal("0"))
        self.assertEqual(iss[fin.pk], Decimal("0"))
        self.assertEqual(rec[self.raw.pk], Decimal("100"))
        self.assertEqual(iss[self.raw.pk], Decimal("0"))

        today = timezone.localdate()
        raw_ledger = stock_reports.ledger_for_product(self.raw, today, today)
        self.assertFalse(any("Reverse" in str(row["doc_no"]) for row in raw_ledger["rows"]))
        self.assertEqual(raw_ledger["total_in"], Decimal("100"))
        self.assertEqual(raw_ledger["total_out"], Decimal("0"))

    def test_over_stock_filters_above_qty(self):
        self._buy("80")
        r = self.client.get("/reports/stock-over/", {"above": "50"})
        self.assertContains(r, "Copper 16 No.")
        r = self.client.get("/reports/stock-over/", {"above": "90"})
        self.assertNotContains(r, "Copper 16 No.")


@override_settings(REQUIRE_OWNER_2FA=False)
class SalesVoucherKindsTests(TestCase):
    """Service / credit / debit notes reuse Bill; stock and ledger follow doc_type."""

    def setUp(self):
        from django.contrib.auth.models import User

        Unit.ensure_standards()
        self.nos = Unit.objects.get(code="NOS")
        CompanyProfile.objects.create(name="ORFLAX", gstin="27AAAAA0000A1Z5", state_code="27")
        self.user = User.objects.create_user("svk", password="x", is_superuser=True)
        self.client.force_login(self.user)
        self.customer = Party.objects.create(
            name="Acme Cables", party_type="customer", state_code="27", gstin="27AAAAA0000A1Z5",
        )
        self.product = Product.objects.create(
            name="Cable 1.5", unit=self.nos, sale_rate=Decimal("100"),
            gst_percent=Decimal("18"), hsn_code="854449",
        )

    def _post(self, kind, *, product=True, amount="0", extra=None, pk=None):
        data = {
            "party": str(self.customer.pk),
            "bill_date": timezone.localdate().isoformat(),
            "bill_no": "",
            "tax_amount": "0",
            "doc_type": Bill.kind_to_doc_type(kind),
            "kind": kind,
            "sales_account": Bill.default_sales_account(kind),
            "apply_round_off": "on",
            "declared_amount": amount,
            "supply_type": "EXPWP" if kind == "export" else "B2B",
            "gr_no": "GR-9",
            "order_no": "PO-1",
            "challan_no": "CH-2",
            "transporter": "TCI",
            "salesman": "Ravi",
            "commission": "10",
            "banker": "SBI",
            "packet": "12",
            "weight": "40kg",
            "detail_notes": "Handle with care",
            "lines-TOTAL_FORMS": "1" if product else "0",
            "lines-INITIAL_FORMS": "0",
            "lines-MIN_NUM_FORMS": "0",
            "lines-MAX_NUM_FORMS": "1000",
            "charges-TOTAL_FORMS": "0",
            "charges-INITIAL_FORMS": "0",
            "charges-MIN_NUM_FORMS": "0",
            "charges-MAX_NUM_FORMS": "1000",
        }
        if product:
            data.update({
                "lines-0-description": "Cable 1.5",
                "lines-0-product": str(self.product.pk),
                "lines-0-units": "2",
                "lines-0-unit_label": "NOS",
                "lines-0-rate": "100",
                "lines-0-discount_percent": "0",
                "lines-0-gst_percent": "18",
                "lines-0-hsn_code": "854449",
                "lines-0-sort_order": "0",
                "lines-0-components": "[]",
                "lines-0-rate_calc": "",
            })
        if extra:
            data.update(extra)
        url = f"/bills/{pk}/?mode=edit" if pk else f"/bills/new/?kind={kind}&source=blank"
        return self.client.post(url, data)

    def test_voucher_lines_stay_inside_the_save_form(self):
        # A stray </div> closed the box around the form, so the lines and charges
        # rebuilt on Save were posted without the form and every save was refused.
        import re

        self._post("invoice")
        bill = Bill.objects.get()
        for url in (
            f"/bills/{bill.pk}/?mode=edit",
            "/bills/new/?source=blank",
            "/bills/new/?kind=credit&source=blank",
        ):
            html = self.client.get(url).content.decode()
            start = html.index('id="salesForm"')
            body = html[start:html.index("</form>", start)]
            self.assertIn('id="hiddenForms"', body, url)
            depth = 0
            for tag in re.findall(r"<(/?)div[\s>]", body):
                depth += -1 if tag else 1
                self.assertGreaterEqual(depth, 0, url)

    def test_refused_charge_row_shows_its_reason(self):
        r = self._post("invoice", extra={
            "charges-TOTAL_FORMS": "1",
            "charges-0-charge_account": "999999",
            "charges-0-percent": "0",
            "charges-0-before_after": "after",
            "charges-0-add_less": "add",
            "charges-0-amount": "100",
        })
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Charge charge_account:")

    def test_menu_lists_sales_voucher_submenu(self):
        r = self.client.get("/")
        self.assertContains(r, "Sales Voucher")
        self.assertContains(r, "Service Charges Invoice")
        self.assertContains(r, "Credit Note Without Inventory")
        self.assertContains(r, "Journal Debit Note")
        self.assertContains(r, "Delivery Note")
        self.assertNotContains(r, "Export Invoice")

    def test_sales_invoice_debits_customer_and_reduces_stock(self):
        before = self.product.on_hand
        r = self._post("invoice")
        self.assertEqual(r.status_code, 302, r.content[:400])
        bill = Bill.objects.get()
        self.assertEqual(bill.doc_type, Bill.DocType.INVOICE)
        self.assertTrue(bill.dispatch_id)
        self.assertEqual(self.customer.current_balance, bill.grand_total)
        self.assertEqual(self.product.on_hand, before - Decimal("2"))
        self.assertTrue(any(row["debit"] == bill.grand_total for row in self.customer.ledger_rows()))

    def test_blank_invoice_dispatch_date_matches_bill_date(self):
        day = timezone.localdate() - timedelta(days=5)
        r = self._post("invoice", extra={
            "bill_date": day.isoformat(),
            "challan_no": "",
            "challan_date": "",
        })
        self.assertEqual(r.status_code, 302, r.content[:400])
        bill = Bill.objects.select_related("dispatch").get()
        self.assertEqual(bill.bill_date, day)
        self.assertEqual(bill.challan_date, day)
        self.assertEqual(bill.challan_no, bill.dispatch.slip_no)
        slip = bill.dispatch
        self.assertIsNotNone(slip.gated_at)
        self.assertEqual(timezone.localdate(slip.created_at), day)
        self.assertEqual(timezone.localdate(slip.gated_at), day)
        for row in StockLedger.objects.filter(dispatch=slip):
            self.assertEqual(timezone.localdate(row.created_at), day)

    def test_service_invoice_debits_customer_without_stock(self):
        before = self.product.on_hand
        r = self._post("service", extra={
            "lines-0-product": "",
            "lines-0-description": "Testing charges",
            "lines-0-units": "1",
            "lines-0-rate": "500",
            "lines-0-discount_percent": "0",
            "lines-0-gst_percent": "18",
            "lines-0-hsn_code": "9983",
            "lines-0-sort_order": "0",
            "lines-0-components": "[]",
            "lines-0-rate_calc": "",
        })
        self.assertEqual(r.status_code, 302, r.content[:400])
        bill = Bill.objects.get()
        self.assertEqual(bill.doc_type, Bill.DocType.SERVICE)
        self.assertFalse(bill.dispatch_id)
        self.assertGreater(bill.grand_total, 0)
        self.assertEqual(self.customer.current_balance, bill.grand_total)
        self.assertEqual(self.product.on_hand, before)
        self.assertFalse(StockLedger.objects.filter(bill=bill).exists())
        page = self.client.get(f"/bills/{bill.pk}/?mode=edit")
        self.assertContains(page, "Service Charges Invoice")
        self.assertContains(page, "Sale Details")
        self.assertContains(page, "Customer Profile")

    def test_credit_note_credits_customer_and_returns_stock(self):
        self._post("invoice")
        sold = Bill.objects.get()
        stock_after_sale = self.product.on_hand
        r = self._post("credit", extra={"against_bill": str(sold.pk)})
        self.assertEqual(r.status_code, 302, r.content[:400])
        note = Bill.objects.exclude(pk=sold.pk).get()
        self.assertEqual(note.doc_type, Bill.DocType.CREDIT_NOTE)
        self.assertFalse(note.dispatch_id)
        self.assertEqual(self.product.on_hand, stock_after_sale + Decimal("2"))
        self.assertTrue(
            StockLedger.objects.filter(bill=note, reason=StockLedger.Reason.SALES_RETURN).exists()
        )
        due = {row["bill"].pk: row["due_amt"] for row in self.customer.outstanding_bills()}
        self.assertEqual(due.get(sold.pk, Decimal("0")), Decimal("0"))
        credits = [row for row in self.customer.ledger_rows() if row["credit"] == note.grand_total]
        self.assertEqual(len(credits), 1)

    def test_credit_note_uses_own_number_series(self):
        from .einvoice.payload import DOC_NO_RE

        invoice_no = Bill.next_bill_no()
        credit_no = Bill.next_bill_no(kind="credit")
        self.assertTrue(credit_no.startswith("CR-"))
        self.assertFalse(invoice_no.startswith("CR-"))
        self.assertNotEqual(invoice_no, credit_no)
        self.assertTrue(DOC_NO_RE.match(credit_no), credit_no)
        self.assertLessEqual(len(credit_no), 16)

        self._post("invoice")
        sold = Bill.objects.get()
        r = self._post("credit", extra={"against_bill": str(sold.pk)})
        self.assertEqual(r.status_code, 302, r.content[:400])
        note = Bill.objects.exclude(pk=sold.pk).get()
        self.assertTrue(note.bill_no.startswith("CR-"), note.bill_no)
        self.assertNotEqual(note.bill_no, sold.bill_no)
        self.assertEqual(note.against_bill_no, sold.bill_no)
        self.assertEqual(note.against_bill_date, sold.bill_date)
        fy = Bill.fy_label_for()
        self.assertEqual(Bill.next_bill_no(), f"{fy}/000002")
        self.assertEqual(Bill.next_bill_no(kind="credit"), f"CR-{fy}/000002")

    def test_credit_form_search_menu_lists_customer_invoices(self):
        self._post("invoice")
        sold = Bill.objects.get()
        page = self.client.get("/bills/new/?kind=credit&source=blank")
        self.assertContains(page, "Cr. Note")
        self.assertContains(page, f"CR-{Bill.fy_label_for()}/000001")
        self.assertContains(page, "Original invoice")
        self.assertContains(page, sold.bill_no)
        self.assertContains(page, f'"id": {sold.pk}')
        self.assertContains(page, "id_against_bill")
        self.assertContains(page, "id_against_bill_no")
        self.assertContains(page, "id_against_bill_date")

    def test_credit_without_inventory_does_not_move_stock(self):
        self._post("invoice")
        sold = Bill.objects.get()
        stock = self.product.on_hand
        r = self._post("credit_no_inv", product=False, amount="118")
        self.assertEqual(r.status_code, 302, r.content[:400])
        note = Bill.objects.exclude(pk=sold.pk).get()
        self.assertEqual(note.doc_type, Bill.DocType.CREDIT_NO_INV)
        self.assertEqual(self.product.on_hand, stock)
        self.assertFalse(StockLedger.objects.filter(bill=note).exists())
        self.assertTrue(any(row["credit"] == note.grand_total for row in self.customer.ledger_rows()))

    def test_debit_note_increases_receivable_without_stock(self):
        stock = self.product.on_hand
        r = self._post("debit", product=False, amount="50")
        self.assertEqual(r.status_code, 302, r.content[:400])
        note = Bill.objects.get()
        self.assertEqual(note.doc_type, Bill.DocType.DEBIT_NOTE)
        self.assertEqual(self.product.on_hand, stock)
        self.assertEqual(self.customer.current_balance, note.grand_total)
        self.assertTrue(any(row["debit"] == note.grand_total for row in self.customer.ledger_rows()))

    def test_sale_details_reload_on_modify(self):
        r = self._post("service", extra={
            "lines-0-product": "",
            "lines-0-description": "Labour",
            "lines-0-units": "1",
            "lines-0-rate": "200",
            "lines-0-discount_percent": "0",
            "lines-0-gst_percent": "0",
            "lines-0-hsn_code": "9983",
            "lines-0-sort_order": "0",
            "lines-0-components": "[]",
            "lines-0-rate_calc": "",
        })
        self.assertEqual(r.status_code, 302, r.content[:400])
        bill = Bill.objects.get()
        page = self.client.get(f"/bills/{bill.pk}/?mode=edit")
        self.assertContains(page, "GR-9")
        self.assertContains(page, "PO-1")
        self.assertContains(page, "CH-2")
        self.assertContains(page, "TCI")
        self.assertContains(page, "Ravi")
        self.assertContains(page, "SBI")
        self.assertContains(page, "12")
        self.assertContains(page, "40kg")
        self.assertContains(page, "Handle with care")
        print_page = self.client.get(f"/bills/{bill.pk}/print/")
        self.assertEqual(print_page.status_code, 200)
        self.assertContains(print_page, "Service Charges Invoice")
        self.assertContains(print_page, "GR-9")

    def test_modify_credit_does_not_duplicate_stock(self):
        self._post("invoice")
        sold = Bill.objects.get()
        self._post("credit", extra={"against_bill": str(sold.pk)})
        note = Bill.objects.exclude(pk=sold.pk).get()
        after_first = self.product.on_hand
        line = note.lines.get()
        r = self._post("credit", extra={
            "against_bill": str(sold.pk),
            "lines-INITIAL_FORMS": "1",
            "lines-0-id": str(line.pk),
        }, pk=note.pk)
        self.assertEqual(r.status_code, 302, r.content[:400])
        self.assertEqual(self.product.on_hand, after_first)
        net = sum(
            (row.qty for row in StockLedger.objects.filter(bill=note)),
            Decimal("0"),
        )
        self.assertEqual(net, Decimal("2"))

    def test_delete_credit_reverses_stock(self):
        self._post("invoice")
        sold = Bill.objects.get()
        after_sale = self.product.on_hand
        self._post("credit", extra={"against_bill": str(sold.pk)})
        note = Bill.objects.exclude(pk=sold.pk).get()
        r = self.client.post(f"/bills/{note.pk}/delete/")
        self.assertEqual(r.status_code, 302)
        self.assertFalse(Bill.objects.filter(pk=note.pk).exists())
        self.assertEqual(self.product.on_hand, after_sale)

    def test_export_invoice_form_and_print(self):
        r = self.client.get("/bills/new/?kind=export&source=blank")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Export Invoice")
        r = self._post("export")
        self.assertEqual(r.status_code, 302, r.content[:400])
        bill = Bill.objects.get()
        self.assertEqual(bill.supply_type, Bill.SupplyType.EXPWP)
        self.assertEqual(bill.einv_typ, Bill.DocType.INVOICE)
        page = self.client.get(f"/bills/{bill.pk}/print/")
        self.assertContains(page, "Export Invoice")


@override_settings(REQUIRE_OWNER_2FA=False)
class PurchaseVoucherKindsTests(TestCase):
    """Purchase invoice / service / debit notes / challan share Purchase.doc_type."""

    def setUp(self):
        from django.contrib.auth.models import User

        Unit.ensure_standards()
        self.kg = Unit.objects.get(code="KG")
        CompanyProfile.objects.create(name="ORFLAX", gstin="27AAAAA0000A1Z5", state_code="27")
        self.user = User.objects.create_user("pvk", password="x", is_superuser=True)
        self.client.force_login(self.user)
        self.supplier = Party.objects.create(
            name="MHT Copper", party_type="supplier", state_code="27", gstin="27FFFFF5555F1Z5",
        )
        self.product = Product.objects.create(name="Copper 16 No.", unit=self.kg)

    def _post(self, kind, *, product=True, amount="0", extra=None, pk=None):
        data = {
            "party": str(self.supplier.pk),
            "purchase_date": timezone.localdate().isoformat(),
            "kind": kind,
            "gst_percent": "0",
            "tax_amount": "0",
            "declared_amount": amount,
            "gr_no": "GR-1",
            "gr_date": timezone.localdate().isoformat(),
            "order_no": "PO-9",
            "challan_no": "CH-4",
            "transport": "VRL",
            "banker": "HDFC",
            "salesman": "Amit",
            "commission": "25",
            "detail_notes": "Unload at dock 2",
            "lines-TOTAL_FORMS": "1" if product else "0",
            "lines-INITIAL_FORMS": "0",
            "lines-MIN_NUM_FORMS": "0",
            "lines-MAX_NUM_FORMS": "1000",
            "charges-TOTAL_FORMS": "0",
            "charges-INITIAL_FORMS": "0",
            "charges-MIN_NUM_FORMS": "0",
            "charges-MAX_NUM_FORMS": "1000",
        }
        if product:
            data.update({
                "lines-0-product": str(self.product.pk),
                "lines-0-qty": "10",
                "lines-0-rate": "100",
                "lines-0-discount_percent": "0",
                "lines-0-gst_percent": "0",
                "lines-0-description": "copper",
            })
        if extra:
            data.update(extra)
        url = f"/purchases/{pk}/?mode=edit" if pk else f"/purchases/new/?kind={kind}"
        return self.client.post(url, data)

    def test_menu_lists_purchase_voucher_submenu(self):
        r = self.client.get("/")
        self.assertContains(r, "Purchase Voucher")
        self.assertContains(r, "Purchase Invoice")
        self.assertContains(r, "Service Charges Purchase")
        self.assertContains(r, "Debit Note Without Inventory")
        self.assertContains(r, "Purchase Challan")
        self.assertContains(r, "Journal Credit Note")
        self.assertContains(r, "Ctrl+P")
        self.assertContains(r, "Ctrl+K")
        self.assertContains(r, "Ctrl+H")

    def test_purchase_invoice_credits_supplier_and_increases_stock(self):
        before = self.product.on_hand
        r = self._post("invoice")
        self.assertEqual(r.status_code, 302, r.content[:500])
        pur = Purchase.objects.get()
        self.assertEqual(pur.doc_type, Purchase.DocType.INVOICE)
        self.assertTrue(pur.purchase_no.startswith("PUR"))
        self.assertEqual(self.product.on_hand, before + Decimal("10"))
        self.assertTrue(any(row["credit"] == pur.grand_total for row in self.supplier.ledger_rows()))
        self.assertEqual(
            StockLedger.objects.filter(reason=StockLedger.Reason.RAW_PURCHASE).count(), 1,
        )
        due = {row["purchase"].pk: row["due_amt"] for row in self.supplier.outstanding_bills()}
        self.assertEqual(due.get(pur.pk), pur.grand_total)

    def test_stock_summary_reads_purchase_voucher_date(self):
        from datetime import date

        from .models import local_noon
        from .stock_reports import stock_summary

        old = date(2026, 10, 27)
        new = date(2026, 9, 27)
        pur = Purchase.objects.create(party=self.supplier, purchase_date=old)
        PurchaseLine.objects.create(
            purchase=pur, product=self.product, qty=Decimal("385.050"), rate=Decimal("1"),
        )
        row = StockLedger.objects.get(purchase=pur)
        pur.purchase_date = new
        pur.save()
        row.refresh_from_db()
        self.assertEqual(timezone.localtime(row.created_at).date(), new)

        StockLedger.objects.filter(pk=row.pk).update(created_at=local_noon(old))
        window = stock_summary(date(2026, 4, 1), date(2026, 10, 2))
        hit = next(item for item in window["rows"] if item["p"].pk == self.product.pk)
        self.assertEqual(hit["receipts"], Decimal("385.050"))
        self.assertEqual(hit["balance"], Decimal("385.050"))
        later = stock_summary(date(2026, 10, 1), date(2026, 10, 2))
        carried = next(item for item in later["rows"] if item["p"].pk == self.product.pk)
        self.assertEqual(carried["op"], Decimal("385.050"))
        self.assertEqual(carried["receipts"], Decimal("0"))
        before = stock_summary(date(2026, 9, 1), date(2026, 9, 26))
        self.assertFalse(any(item["p"].pk == self.product.pk for item in before["rows"]))

    def test_service_purchase_credits_supplier_without_stock(self):
        before = self.product.on_hand
        r = self._post("service", product=False, amount="500")
        self.assertEqual(r.status_code, 302, r.content[:500])
        pur = Purchase.objects.get()
        self.assertEqual(pur.doc_type, Purchase.DocType.SERVICE)
        self.assertTrue(pur.purchase_no.startswith("PSV"))
        self.assertEqual(self.product.on_hand, before)
        self.assertFalse(StockLedger.objects.exists())
        self.assertTrue(any(row["credit"] == pur.grand_total for row in self.supplier.ledger_rows()))
        page = self.client.get(f"/purchases/{pur.pk}/?mode=edit")
        self.assertContains(page, "Service Charges Purchase")
        self.assertContains(page, "Purchase Details")
        self.assertContains(page, "Supplier Profile")

    def test_debit_note_debits_supplier_and_reduces_stock(self):
        self._post("invoice")
        bought = Purchase.objects.get()
        stock = self.product.on_hand
        r = self._post("debit")
        self.assertEqual(r.status_code, 302, r.content[:500])
        note = Purchase.objects.exclude(pk=bought.pk).get()
        self.assertEqual(note.doc_type, Purchase.DocType.DEBIT_NOTE)
        self.assertTrue(note.purchase_no.startswith("PDN"))
        self.assertEqual(self.product.on_hand, stock - Decimal("10"))
        self.assertTrue(
            StockLedger.objects.filter(reason=StockLedger.Reason.PURCHASE_RETURN).exists()
        )
        self.assertTrue(any(row["debit"] == note.grand_total for row in self.supplier.ledger_rows()))

    def test_debit_note_list_expands_returned_items(self):
        r = self._post("debit")
        self.assertEqual(r.status_code, 302, r.content[:500])
        page = self.client.get("/purchases/?kind=debit")
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Returned Item")
        self.assertContains(page, "Date returned")
        self.assertContains(page, "Copper 16 No.")
        self.assertContains(page, "10.000")
        self.assertContains(page, "100.00")
        self.assertContains(page, "copper")

    def test_debit_without_inventory_does_not_move_stock(self):
        self._post("invoice")
        bought = Purchase.objects.get()
        stock = self.product.on_hand
        r = self._post("debit_no_inv", product=False, amount="200")
        self.assertEqual(r.status_code, 302, r.content[:500])
        note = Purchase.objects.exclude(pk=bought.pk).get()
        self.assertEqual(note.doc_type, Purchase.DocType.DEBIT_NO_INV)
        self.assertEqual(self.product.on_hand, stock)
        self.assertEqual(
            StockLedger.objects.filter(reason=StockLedger.Reason.PURCHASE_RETURN).count(), 0,
        )
        self.assertTrue(any(row["debit"] == note.grand_total for row in self.supplier.ledger_rows()))

    def test_challan_is_document_without_stock_or_payable(self):
        before = self.product.on_hand
        r = self._post("challan")
        self.assertEqual(r.status_code, 302, r.content[:500])
        chl = Purchase.objects.get()
        self.assertEqual(chl.doc_type, Purchase.DocType.CHALLAN)
        self.assertTrue(chl.purchase_no.startswith("PCH"))
        self.assertEqual(self.product.on_hand, before)
        self.assertFalse(StockLedger.objects.exists())
        self.assertEqual(self.supplier.ledger_rows(), [])
        self.assertEqual(self.supplier.outstanding_bills(), [])
        page = self.client.get(f"/purchases/{chl.pk}/print/")
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Purchase Challan")

    def test_journal_credit_increases_payable_without_stock(self):
        before = self.product.on_hand
        r = self._post("journal_credit", product=False, amount="75")
        self.assertEqual(r.status_code, 302, r.content[:500])
        pur = Purchase.objects.get()
        self.assertEqual(pur.doc_type, Purchase.DocType.JOURNAL_CREDIT)
        self.assertEqual(self.product.on_hand, before)
        self.assertTrue(any(row["credit"] == pur.grand_total for row in self.supplier.ledger_rows()))

    def test_purchase_details_reload_and_print(self):
        r = self._post("invoice")
        self.assertEqual(r.status_code, 302, r.content[:500])
        pur = Purchase.objects.get()
        page = self.client.get(f"/purchases/{pur.pk}/?mode=edit")
        self.assertContains(page, "GR-1")
        self.assertContains(page, "PO-9")
        self.assertContains(page, "CH-4")
        self.assertContains(page, "VRL")
        self.assertContains(page, "Amit")
        self.assertContains(page, "HDFC")
        self.assertContains(page, "Unload at dock 2")
        printed = self.client.get(f"/purchases/{pur.pk}/print/")
        self.assertEqual(printed.status_code, 200)
        self.assertContains(printed, "Purchase Invoice")
        self.assertContains(printed, "GR-1")
        self.assertContains(printed, "Unload at dock 2")

    def test_modify_invoice_does_not_duplicate_stock_or_ledger(self):
        self._post("invoice")
        pur = Purchase.objects.get()
        line = pur.lines.get()
        after_first = self.product.on_hand
        r = self._post("invoice", extra={
            "lines-INITIAL_FORMS": "1",
            "lines-0-id": str(line.pk),
            "lines-0-qty": "11",
        }, pk=pur.pk)
        self.assertEqual(r.status_code, 302, r.content[:500])
        self.assertEqual(Purchase.objects.count(), 1)
        self.assertEqual(self.product.on_hand, after_first + Decimal("1"))
        credits = [row for row in self.supplier.ledger_rows() if row["obj"].pk == pur.pk]
        self.assertEqual(len(credits), 1)
        pur.refresh_from_db()
        self.assertEqual(pur.sub_total, Decimal("1100.00"))

    def test_delete_invoice_reverses_stock(self):
        before = self.product.on_hand
        self._post("invoice")
        pur = Purchase.objects.get()
        r = self.client.post(f"/purchases/{pur.pk}/delete/")
        self.assertEqual(r.status_code, 302)
        self.assertFalse(Purchase.objects.filter(pk=pur.pk).exists())
        self.assertEqual(self.product.on_hand, before)
        self.assertEqual(self.supplier.ledger_rows(), [])

    def test_debit_against_purchase_reduces_outstanding(self):
        self._post("invoice")
        bought = Purchase.objects.get()
        r = self._post("debit", extra={"against_purchase": str(bought.pk)})
        self.assertEqual(r.status_code, 302, r.content[:500])
        due = {row["purchase"].pk: row["due_amt"] for row in self.supplier.outstanding_bills()}
        self.assertNotIn(bought.pk, due)

    def test_gst_report_includes_inward_purchases(self):
        self._post("invoice")
        r = self.client.get("/reports/gst/")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Inward (purchases)")
        self.assertContains(r, "Input tax")

    def test_service_and_debit_forms_open(self):
        for kind, title in (
            ("invoice", "Purchase Invoice"),
            ("service", "Service Charges Purchase"),
            ("debit", "Debit Note"),
            ("debit_no_inv", "Debit Note Without Inventory"),
            ("challan", "Purchase Challan"),
            ("journal_credit", "Journal Credit Note"),
        ):
            page = self.client.get(f"/purchases/new/?kind={kind}")
            self.assertEqual(page.status_code, 200, kind)
            self.assertContains(page, title)
            self.assertContains(page, "Purchase Details")
            self.assertContains(page, "F2 New")
            self.assertContains(page, "F5 Save")
            if kind in ("debit", "debit_no_inv"):
                self.assertContains(page, "Against")
            if kind in ("service", "debit_no_inv", "journal_credit"):
                self.assertContains(page, "id_declared_amount")


class MdbMoneyParseTests(SimpleTestCase):
    """MDB receipt/payment Particulars → deposit, against, cheque ref."""

    def test_cash_against_supplier_bills(self):
        from core.management.commands.migrate_mdb import parse_money_particulars

        p = parse_money_particulars("CASH PAID TO SBR Against Bill Nos:, 11, 21")
        self.assertEqual(p["deposit"], "cash")
        self.assertEqual(p["mode"], "cash")
        self.assertEqual(p["against"], "11, 21")
        self.assertIn("CASH PAID TO SBR", p["narration"])
        self.assertEqual(p["reference"], "")

    def test_cheque_icici_against_bills(self):
        from core.management.commands.migrate_mdb import parse_money_particulars

        p = parse_money_particulars("CHQ NO. ICIC Against Bill Nos:, 67, 68, 94")
        self.assertEqual(p["deposit"], "bank")
        self.assertEqual(p["mode"], "cheque")
        self.assertEqual(p["reference"], "ICIC")
        self.assertEqual(p["against"], "67, 68, 94")

    def test_receipt_fy_bill_nos(self):
        from core.management.commands.migrate_mdb import parse_money_particulars

        p = parse_money_particulars(
            "CASH PAID TO Against Bill Nos:, 26-27/0015, 26-27/0019"
        )
        self.assertEqual(p["against"], "26-27/0015, 26-27/0019")

    def test_empty_against(self):
        from core.management.commands.migrate_mdb import parse_money_particulars

        p = parse_money_particulars("CASH PAID TO DFRNC Against Bill Nos:,")
        self.assertEqual(p["against"], "")
        self.assertEqual(p["deposit"], "cash")

    def test_load_post_cutoff_counts(self):
        from datetime import date
        from pathlib import Path
        from collections import Counter
        from core.management.commands.migrate_mdb import Command

        csv_dir = Path("/tmp/mdbcsv")
        if not (csv_dir / "masvoucher.csv").exists():
            self.skipTest("MDB CSV export not present")
        cmd = Command()
        cmd.csv_dir = csv_dir
        vouchers = cmd.load(date(2026, 7, 16))
        counts = Counter(v.vtype for v in vouchers)
        self.assertEqual(counts["DEBIT"], 5)
        self.assertEqual(counts["PAYMENTS"], 44)
        self.assertEqual(counts["RECEIPT"], 13)
        self.assertEqual(counts["SALE"], 31)
        self.assertEqual(counts["PURC"], 36)
        money = [v for v in vouchers if v.vtype == "PAYMENTS"]
        chq = [v for v in money if v.mode == "cheque"]
        self.assertEqual(len(chq), 2)
        self.assertTrue(all(v.deposit == "bank" for v in chq))
        pvc_pay = {v.party_name.strip().upper() for v in money}
        self.assertTrue(
            {"CP MIGLANI", "METRO ONE PACK", "SHREE BALAJI TRADERS ASHU JI", "JAIN CHEMICALS"} <= pvc_pay
        )

    def test_pvc_party_names_are_skipped(self):
        from core.management.commands.migrate_mdb import is_pvc_party

        self.assertTrue(is_pvc_party("CP MIGLANI"))
        self.assertTrue(is_pvc_party("  jain chemicals "))
        self.assertFalse(is_pvc_party("MHT 16 NO."))
        self.assertFalse(is_pvc_party("VKS GRG"))


@override_settings(REQUIRE_OWNER_2FA=False)
class CustomerARReportsTests(TestCase):
    """INTAC A/R screens under Reports → Customer Report."""

    def setUp(self):
        from django.contrib.auth.models import User

        Unit.ensure_standards()
        CompanyProfile.objects.create(
            name="ORFLAX", gstin="27AAAAA0000A1Z5", state_code="27",
        )
        self.today = timezone.localdate()
        self.a = Party.objects.create(
            name="AMIT CABLE", party_type="customer", state_code="27",
            city="Delhi", credit_days=0, credit_limit=Decimal("500000"),
        )
        self.b = Party.objects.create(
            name="RCC", party_type="customer", state_code="27",
            city="Pune", credit_limit=Decimal("100000"),
        )
        self.old = Bill.objects.create(
            party=self.a, bill_date=self.today - timedelta(days=45),
            grand_total=Decimal("1000.00"), salesman="Ravi",
        )
        self.fresh = Bill.objects.create(
            party=self.a, bill_date=self.today - timedelta(days=10),
            grand_total=Decimal("400.00"), salesman="Ravi",
        )
        self.other = Bill.objects.create(
            party=self.b, bill_date=self.today - timedelta(days=80),
            grand_total=Decimal("2500.00"),
        )
        self.user = User.objects.create_user("ar-owner", password="x", is_superuser=True)
        self.client.force_login(self.user)

    def test_partial_receipt_and_credit_note_cut_balance(self):
        from . import ar_reports

        PartyVoucherBillAdjust.objects.create(
            voucher=PartyVoucher.objects.create(
                party=self.a, voucher_type=PartyVoucher.Type.RECEIPT,
                amount=Decimal("300.00"),
            ),
            bill=self.old, bill_no=self.old.bill_no, bill_date=self.old.bill_date,
            bill_amt=self.old.grand_total, due_amt=Decimal("1000.00"),
            adjust_amt=Decimal("300.00"),
        )
        Bill.objects.create(
            party=self.a, bill_date=self.today,
            doc_type=Bill.DocType.CREDIT_NO_INV, against_bill=self.old,
            grand_total=Decimal("100.00"),
        )
        rows = {r["bill"].pk: r for r in ar_reports.load_invoice_rows(as_of=self.today, party=self.a)}
        self.assertEqual(rows[self.old.pk]["received"], Decimal("400.00"))
        self.assertEqual(rows[self.old.pk]["balance"], Decimal("600.00"))
        self.assertEqual(rows[self.fresh.pk]["balance"], Decimal("400.00"))

    def test_outstanding_bills_respects_adjusts_without_n_plus_one(self):
        for i in range(5):
            Bill.objects.create(
                party=self.a, bill_date=self.today - timedelta(days=i + 1),
                grand_total=Decimal("50.00"),
            )
        PartyVoucherBillAdjust.objects.create(
            voucher=PartyVoucher.objects.create(
                party=self.a, voucher_type=PartyVoucher.Type.RECEIPT,
                amount=Decimal("300.00"),
            ),
            bill=self.old, bill_no=self.old.bill_no, bill_date=self.old.bill_date,
            bill_amt=self.old.grand_total, due_amt=Decimal("1000.00"),
            adjust_amt=Decimal("300.00"),
        )
        # credit notes + bills list + grouped adjusts + debit notes + purchases list
        with self.assertNumQueries(5):
            due = {row["bill"].pk: row["due_amt"] for row in self.a.outstanding_bills()}
        self.assertEqual(due[self.old.pk], Decimal("700.00"))
        self.assertEqual(due[self.fresh.pk], Decimal("400.00"))
        self.assertEqual(due[Bill.objects.filter(party=self.a).order_by("id").last().pk], Decimal("50.00"))

    def test_on_account_receipt_fifo_auto_adjust(self):
        from . import ar_reports

        PartyVoucher.objects.create(
            party=self.a, voucher_type=PartyVoucher.Type.RECEIPT,
            amount=Decimal("1100.00"),
        )
        self.assertEqual(ar_reports.unadjusted_map()[self.a.pk], Decimal("1100.00"))
        raw = ar_reports.load_invoice_rows(as_of=self.today, party=self.a)
        self.assertEqual(sum((r["balance"] for r in raw), Decimal("0")), Decimal("1400.00"))
        adj = ar_reports.load_invoice_rows(as_of=self.today, party=self.a, auto_adjust=True)
        by_pk = {r["bill"].pk: r for r in adj}
        self.assertNotIn(self.old.pk, by_pk)
        self.assertEqual(by_pk[self.fresh.pk]["balance"], Decimal("300.00"))

    def test_aging_buckets_and_min_days(self):
        from . import ar_reports

        rows = ar_reports.load_invoice_rows(as_of=self.today, party=self.a)
        labels, aged = ar_reports.aging_invoice_rows(rows, (30, 60, 90, 120))
        self.assertEqual(labels[0], "1 - 30")
        self.assertEqual(labels[-1], "Or More")
        cells = {r["bill"].pk: r["cells"] for r in aged}
        self.assertEqual(cells[self.fresh.pk][0], Decimal("400.00"))
        self.assertEqual(cells[self.old.pk][1], Decimal("1000.00"))
        wlabels, waged = ar_reports.aging_invoice_rows(rows, (7, 14, 21, 28))
        self.assertEqual(wlabels[0], "1 - 7")
        self.assertEqual(wlabels[1], "8 - 14")
        wcells = {r["bill"].pk: r["cells"] for r in waged}
        self.assertEqual(wcells[self.fresh.pk][1], Decimal("400.00"))
        self.assertEqual(wcells[self.old.pk][-1], Decimal("1000.00"))
        old_only = ar_reports.load_invoice_rows(as_of=self.today, min_days=30)
        ids = {r["bill"].pk for r in old_only}
        self.assertIn(self.old.pk, ids)
        self.assertNotIn(self.fresh.pk, ids)

    def test_grading_last_bill_and_outstanding(self):
        from . import ar_reports

        rows = {r["party"].pk: r for r in ar_reports.customer_grading(self.today)}
        self.assertEqual(rows[self.a.pk]["sales"], Decimal("1400.00"))
        self.assertEqual(rows[self.a.pk]["outstanding"], Decimal("1400.00"))
        self.assertEqual(rows[self.a.pk]["last_bill"], self.fresh.bill_date)
        self.assertEqual(rows[self.a.pk]["days_passed"], 10)
        self.assertEqual(rows[self.a.pk]["credit_limit"], Decimal("500000.00"))

    def test_menu_nests_customer_report(self):
        r = self.client.get("/")
        self.assertEqual(r.status_code, 200)
        html = r.content.decode()
        self.assertIn("Customer Report", html)
        flyout = html.split("Customer Report", 1)[1]
        for label in (
            "Customer Ledger",
            "Receivable Statement",
            "Receivable Summary",
            "Age Analysis",
            "Weekly Analysis",
            "Invoice Wise Outstanding",
            "Customer's Grading",
            "All Customer Outstanding (Days)",
            "Detailed Report",
            "Unified Ledger",
        ):
            self.assertIn(label, flyout)

    def test_pages_render_and_csv(self):
        urls = [
            "/reports/customer-ledger/",
            f"/reports/customer-ledger/?party={self.a.pk}",
            f"/reports/receivable-statement/?party={self.a.pk}",
            "/reports/receivable-summary/",
            "/reports/receivable-summary/?rtype=aging",
            f"/reports/age-analysis/?party={self.a.pk}",
            f"/reports/age-analysis/?party={self.a.pk}&weekly=1",
            "/reports/invoice-outstanding/",
            "/reports/customer-grading/",
            "/reports/customer-outstanding-days/",
            "/reports/customer-detailed/",
            "/reports/unified-ledger/",
            f"/reports/unified-ledger/?party={self.a.pk}",
        ]
        for url in urls:
            with self.subTest(url=url):
                r = self.client.get(url)
                self.assertEqual(r.status_code, 200, url)
                self.assertContains(r, "core/lookup.js")
                self.assertContains(r, 'id="id_party"')
                self.assertContains(r, 'onclick="print()"')
                self.assertContains(r, "orflaxPdfUrl")
        ledger = self.client.get(f"/reports/customer-ledger/?party={self.a.pk}")
        self.assertContains(ledger, "AMIT CABLE")
        self.assertContains(ledger, 'class="ledger-desk"')
        self.assertContains(ledger, 'id="ledgerSum"')
        self.assertContains(ledger, 'id="liveLedgerGrid"')
        weekly = self.client.get(f"/reports/age-analysis/?party={self.a.pk}&weekly=1")
        self.assertContains(weekly, "Weekly Analysis")
        self.assertContains(weekly, "1 - 7")
        stmt = self.client.get(f"/reports/receivable-statement/?party={self.a.pk}")
        self.assertContains(stmt, "Unadjusted receipt")
        self.assertContains(stmt, self.old.bill_no)
        summary = self.client.get("/reports/receivable-summary/")
        self.assertContains(summary, "RCC")
        csv_r = self.client.get("/reports/invoice-outstanding/", {"csv": "1"})
        self.assertEqual(csv_r.status_code, 200)
        self.assertIn("text/csv", csv_r["Content-Type"])
        self.assertIn(b"AMIT CABLE", csv_r.content)
        from unittest.mock import patch
        fake_pdf = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n%%EOF\n"
        with patch("core.middleware.pdf.html_to_pdf", return_value=fake_pdf):
            pdf = self.client.get(f"/reports/customer-ledger/?party={self.a.pk}&format=pdf")
        self.assertEqual(pdf["Content-Type"], "application/pdf")
        self.assertTrue(pdf.content.startswith(b"%PDF-"))

    def test_access_uses_customer_report_grant(self):
        from django.contrib.auth.models import User

        from .models import UserAccess

        denied = User.objects.create_user("ar-sales", password="x")
        UserAccess.objects.create(user=denied, keys=["report.sales"])
        self.client.force_login(denied)
        self.assertEqual(self.client.get("/reports/customer-ledger/").status_code, 302)
        self.assertEqual(self.client.get("/reports/unified-ledger/").status_code, 302)
        clerk = User.objects.create_user("ar-clerk", password="x")
        UserAccess.objects.create(user=clerk, keys=["customers"])
        self.client.force_login(clerk)
        self.assertEqual(self.client.get("/reports/age-analysis/").status_code, 200)
        self.assertEqual(self.client.get("/reports/unified-ledger/").status_code, 200)

    def test_unified_ledger_landscape_matches_customer_balance(self):
        r = self.client.get(f"/reports/unified-ledger/?party={self.a.pk}")
        self.assertContains(r, 'data-pdf-landscape="1"')
        self.assertContains(r, 'aria-label="Previous"')
        self.assertContains(r, 'aria-label="Next"')
        self.assertContains(r, 'aria-label="Print"')
        self.assertContains(r, "Customer Ledger")
        self.assertContains(r, 'class="ul-nav no-print"')
        self.assertContains(r, "size: A4 landscape")
        self.assertContains(r, self.fresh.bill_no)
        self.assertContains(r, "400.00")
        self.assertContains(r, "1400.00 Dr")
        self.assertContains(r, self.a.name)
        self.assertContains(r, "ul-grid")
        self.assertContains(r, 'id="sfFilterTab"')
        self.assertContains(r, 'aria-controls="sfFilterPane"')
        self.assertContains(r, "sf-filter__chev")
        self.assertContains(r, 'id="ulSheet"')
        import json
        import re
        from html import unescape
        match = re.search(r'data-sheet="(.*?)" tabindex="0"', r.content.decode())
        sheet = json.loads(unescape(match.group(1)))
        self.assertEqual(sheet["title"], "Sales invoice")
        self.assertTrue(sheet["pairs"])
        self.assertContains(r, "export=xlsx")

    def test_unified_ledger_excel_two_sheets(self):
        from io import BytesIO

        from openpyxl import load_workbook

        r = self.client.get(f"/reports/unified-ledger/?party={self.a.pk}&export=xlsx")
        self.assertEqual(r.status_code, 200)
        self.assertIn("spreadsheetml", r["Content-Type"])
        wb = load_workbook(BytesIO(r.content))
        self.assertEqual(wb.sheetnames, ["Ledgers", "Unified Ledger"])
        tables = [c.value for c in wb["Ledgers"]["A"] if c.value]
        self.assertTrue(any(str(v).startswith("Account ledger (") for v in tables))
        grid = [[c.value for c in row] for row in wb["Unified Ledger"].iter_rows()]
        flat = [v for row in grid for v in row if v is not None]
        self.assertIn(self.fresh.bill_no, flat)
        self.assertIn("1400.00 Dr", flat)
        self.assertIn("Total", flat)
        for gone in ("Basis", "Bunching amt", "Booking / lot"):
            self.assertNotIn(gone, flat)
        page = self.client.get(f"/reports/unified-ledger/?party={self.a.pk}")
        for gone in ("Basis", "Bunching amt", "Booking / lot"):
            self.assertNotContains(page, f">{gone}<")
        self.assertContains(page, ">Transaction<")
        self.assertContains(page, ">Item<")

    def test_ledger_tables_hide_redundant_columns(self):
        from datetime import date

        from openpyxl import load_workbook

        from .unified_ledger_excel import workbook

        def cells(*vals):
            return [{"v": v, "n": False} for v in vals]

        columns = [
            {"key": "date", "label": "Date", "num": False},
            {"key": "type", "label": "Transaction", "num": False},
            {"key": "doc", "label": "Bill / Voucher", "num": False},
            {"key": "item", "label": "Item", "num": False},
            {"key": "source", "label": "Source ledger", "num": False},
        ]
        report = {
            "summary": {
                "debit": "0", "credit": "0", "closing": "0 Dr",
                "nw": "0", "line_amt": "0",
            },
            "bands": [{"label": "Transaction", "span": len(columns)}],
            "columns": columns,
            "total_cells": cells("", "", "", "", ""),
            "rows": [
                {"css": "k-bill", "cells": cells(
                    "01/10/2026", "Sales invoice", "B1", "—", "Account ledger",
                )},
                {"css": "k-line", "cells": cells(
                    "01/10/2026", "Bill line", "B1", "Copper 220", "Detail ledger",
                )},
                {"css": "k-booking", "cells": cells(
                    "01/10/2026", "Booking draw", "B1", "Copper 16 No.", "Booking ledger",
                )},
                {"css": "k-packing", "cells": cells(
                    "01/10/2026", "Packing issue", "B1", "—", "Packing ledger",
                )},
            ],
        }
        wb = workbook(self.a, date(2026, 10, 1), date(2026, 10, 15), report)
        headers = {}
        title = None
        for row in wb["Ledgers"].iter_rows(values_only=True):
            if row[0] and str(row[0]).endswith(")") and "ledger" in str(row[0]):
                title = str(row[0]).split(" (")[0]
            elif title and row[0] == "Date":
                headers[title] = [c for c in row if c]
                title = None
        self.assertEqual(
            headers["Account ledger"],
            ["Date", "Transaction", "Bill / Voucher"],
        )
        self.assertEqual(
            headers["Detail ledger"],
            ["Date", "Bill / Voucher", "Item"],
        )
        self.assertEqual(
            headers["Booking ledger"],
            ["Date", "Bill / Voucher"],
        )
        self.assertEqual(
            headers["Packing ledger"],
            ["Date", "Bill / Voucher"],
        )


@override_settings(REQUIRE_OWNER_2FA=False)
class UnifiedLedgerOpeningTests(TestCase):
    """Each source ledger starts with the position from the day before From."""

    def test_openings_stay_out_of_the_period_total(self):
        from .models import Booking, PackingMaterial, PackingTransaction
        from .unified_ledger import build
        from .unified_ledger_excel import workbook

        Unit.ensure_standards()
        CompanyProfile.objects.create(name="ORFLAX", gstin="27AAAAA0000A1Z5", state_code="27")
        party = Party.objects.create(
            name="VKG", party_type="customer", state_code="27",
            opening_amount=Decimal("25"), opening_side="Dr",
        )
        copper = Product.objects.create(name="Copper 16 No.", unit=Unit.objects.get(code="KG"))
        today = timezone.localdate()
        past = today - timedelta(days=20)
        Booking.create_reserved(
            party=party, lines=[], mode=Booking.Mode.CUST_FULL,
            materials=[{"product_id": copper.pk, "qty": "80", "rate": "1520"}],
            booking_date=past,
        )
        BillLine.objects.create(
            bill=Bill.objects.create(party=party, bill_date=past, grand_total=Decimal("400")),
            product=copper, description="Copper", units=Decimal("4"), rate=Decimal("100"),
        )
        BillLine.objects.create(
            bill=Bill.objects.create(party=party, bill_date=today, grand_total=Decimal("50")),
            product=copper, description="Copper", units=Decimal("1"), rate=Decimal("50"),
        )
        white = PackingMaterial.objects.create(code="reel-w", name="White", short_label="W")
        old = PackingTransaction.objects.create(
            packing_material=white, party=party,
            quantity=Decimal("-10"), actual_weight_kg=Decimal("-2.5"),
            transaction_type=PackingTransaction.TransactionType.DISPATCH_ISSUE,
        )
        PackingTransaction.objects.filter(pk=old.pk).update(
            created_at=timezone.now() - timedelta(days=30),
        )
        PackingTransaction.objects.create(
            packing_material=white, party=party,
            quantity=Decimal("-1"), actual_weight_kg=Decimal("-0.2"),
            transaction_type=PackingTransaction.TransactionType.DISPATCH_ISSUE,
        )

        report = build(party, today, today)
        cols = [c["key"] for c in report["columns"]]

        def mapped(cells):
            return {key: cell["v"] for key, cell in zip(cols, cells)}

        by_source = {}
        for row in report["rows"]:
            got = mapped(row["cells"])
            if got["type"] == "Opening balance":
                by_source.setdefault(got["source"], []).append(got)
        self.assertEqual(by_source["Account ledger"][0]["balance"], "425.00 Dr")
        self.assertEqual(by_source["Detail ledger"][0]["nw"], "4.000")
        self.assertEqual(by_source["Detail ledger"][0]["line_amt"], "400.00")
        self.assertEqual(by_source["Booking ledger"][0]["left"], "80.000")
        self.assertEqual(by_source["Booking ledger"][0]["book_rate"], "1520.00")
        self.assertEqual(by_source["Booking ledger"][0]["doc"], "Opening · Copper 16 No.")
        self.assertEqual(by_source["Packing ledger"][0]["held_nos"], "10.000")
        self.assertEqual(by_source["Packing ledger"][0]["held_kg"], "2.500")
        total = mapped(report["total_cells"])
        self.assertEqual(total["nw"], "1.000")
        self.assertEqual(total["line_amt"], "50.00")
        self.assertEqual(total["pack_nos"], "1.000")
        self.assertEqual(total["booked"], "")

        wb = workbook(party, today, today, report)
        ws = wb["Ledgers"]
        title = None
        totals = {}
        for row in ws.iter_rows(values_only=True):
            if row[0] and str(row[0]).endswith(")") and "ledger" in str(row[0]):
                title = str(row[0]).split(" (")[0]
            elif title and row[0] == "Total":
                totals[title] = row
                title = None
        self.assertIn("Opening balance", [c.value for c in ws["B"] if c.value])
        detail_headers = None
        for row in ws.iter_rows(values_only=True):
            if row[0] == "Date" and "NW (kg)" in row:
                detail_headers = list(row)
                break
        nw_at = detail_headers.index("NW (kg)")
        self.assertEqual(totals["Detail ledger"][nw_at], 1)


@override_settings(REQUIRE_OWNER_2FA=False)
class SupplierAPReportsTests(TestCase):
    """INTAC A/P screens under Reports → Supplier Report."""

    def setUp(self):
        from django.contrib.auth.models import User

        Unit.ensure_standards()
        CompanyProfile.objects.create(
            name="ORFLAX", gstin="27AAAAA0000A1Z5", state_code="27",
        )
        self.today = timezone.localdate()
        self.a = Party.objects.create(
            name="AMT 16 NO.", party_type="supplier", state_code="27",
            city="Surat", credit_days=0,
        )
        self.b = Party.objects.create(
            name="MHT 16 NO.", party_type="supplier", state_code="27",
            city="Mumbai",
        )
        self.old = Purchase.objects.create(
            party=self.a, purchase_date=self.today - timedelta(days=45),
            grand_total=Decimal("1000.00"), supplier_bill_no="51", salesman="Amit",
        )
        self.fresh = Purchase.objects.create(
            party=self.a, purchase_date=self.today - timedelta(days=10),
            grand_total=Decimal("400.00"), supplier_bill_no="74", salesman="Amit",
        )
        self.other = Purchase.objects.create(
            party=self.b, purchase_date=self.today - timedelta(days=80),
            grand_total=Decimal("2500.00"), supplier_bill_no="12",
        )
        self.user = User.objects.create_user("ap-owner", password="x", is_superuser=True)
        self.client.force_login(self.user)

    def test_partial_payment_and_debit_note_cut_balance(self):
        from . import supplier_reports

        PartyVoucherBillAdjust.objects.create(
            voucher=PartyVoucher.objects.create(
                party=self.a, voucher_type=PartyVoucher.Type.PAYMENT,
                amount=Decimal("300.00"),
            ),
            purchase=self.old, bill_no=self.old.purchase_no,
            bill_date=self.old.purchase_date,
            bill_amt=self.old.grand_total, due_amt=Decimal("1000.00"),
            adjust_amt=Decimal("300.00"),
        )
        Purchase.objects.create(
            party=self.a, purchase_date=self.today,
            doc_type=Purchase.DocType.DEBIT_NO_INV, against_purchase=self.old,
            grand_total=Decimal("100.00"),
        )
        rows = {
            r["purchase"].pk: r
            for r in supplier_reports.load_invoice_rows(as_of=self.today, party=self.a)
        }
        self.assertEqual(rows[self.old.pk]["received"], Decimal("400.00"))
        self.assertEqual(rows[self.old.pk]["balance"], Decimal("600.00"))
        self.assertEqual(rows[self.fresh.pk]["balance"], Decimal("400.00"))

    def test_on_account_payment_fifo_auto_adjust(self):
        from . import supplier_reports

        PartyVoucher.objects.create(
            party=self.a, voucher_type=PartyVoucher.Type.PAYMENT,
            amount=Decimal("1100.00"),
        )
        self.assertEqual(supplier_reports.unadjusted_map()[self.a.pk], Decimal("1100.00"))
        raw = supplier_reports.load_invoice_rows(as_of=self.today, party=self.a)
        self.assertEqual(sum((r["balance"] for r in raw), Decimal("0")), Decimal("1400.00"))
        adj = supplier_reports.load_invoice_rows(as_of=self.today, party=self.a, auto_adjust=True)
        by_pk = {r["purchase"].pk: r for r in adj}
        self.assertNotIn(self.old.pk, by_pk)
        self.assertEqual(by_pk[self.fresh.pk]["balance"], Decimal("300.00"))

    def test_aging_buckets_and_min_days(self):
        from . import ar_reports
        from . import supplier_reports

        rows = supplier_reports.load_invoice_rows(as_of=self.today, party=self.a)
        labels, aged = ar_reports.aging_invoice_rows(rows, (30, 60, 90, 120))
        self.assertEqual(labels[0], "1 - 30")
        self.assertEqual(labels[-1], "Or More")
        cells = {r["purchase"].pk: r["cells"] for r in aged}
        self.assertEqual(cells[self.fresh.pk][0], Decimal("400.00"))
        self.assertEqual(cells[self.old.pk][1], Decimal("1000.00"))
        wlabels, waged = ar_reports.aging_invoice_rows(rows, (7, 14, 21, 28))
        self.assertEqual(wlabels[0], "1 - 7")
        wcells = {r["purchase"].pk: r["cells"] for r in waged}
        self.assertEqual(wcells[self.fresh.pk][1], Decimal("400.00"))
        self.assertEqual(wcells[self.old.pk][-1], Decimal("1000.00"))
        old_only = supplier_reports.load_invoice_rows(as_of=self.today, min_days=30)
        ids = {r["purchase"].pk for r in old_only}
        self.assertIn(self.old.pk, ids)
        self.assertNotIn(self.fresh.pk, ids)

    def test_challan_is_not_payable(self):
        from . import supplier_reports

        Purchase.objects.create(
            party=self.a, purchase_date=self.today,
            doc_type=Purchase.DocType.CHALLAN, grand_total=Decimal("99.00"),
        )
        ids = {
            r["purchase"].pk
            for r in supplier_reports.load_invoice_rows(as_of=self.today, party=self.a)
        }
        self.assertIn(self.old.pk, ids)
        self.assertEqual(
            {r["purchase"].doc_type for r in supplier_reports.load_invoice_rows(as_of=self.today, party=self.a)},
            {Purchase.DocType.INVOICE},
        )

    def test_menu_nests_supplier_report(self):
        r = self.client.get("/")
        self.assertEqual(r.status_code, 200)
        html = r.content.decode()
        self.assertIn("Supplier Report", html)
        flyout = html.split("Supplier Report", 1)[1]
        for label in (
            "Supplier Ledger",
            "Payable Statement",
            "Payable Summary",
            "Age Analysis",
            "Weekly Analysis",
            "Invoice Wise Outstanding",
            "All Supplier Outstanding (Days)",
            "Detailed Report",
        ):
            self.assertIn(label, flyout)

    def test_pages_render_and_csv(self):
        urls = [
            "/reports/supplier-ledger/",
            f"/reports/supplier-ledger/?party={self.a.pk}",
            f"/reports/payable-statement/?party={self.a.pk}",
            "/reports/payable-summary/",
            "/reports/payable-summary/?rtype=aging",
            f"/reports/supplier-age-analysis/?party={self.a.pk}",
            f"/reports/supplier-age-analysis/?party={self.a.pk}&weekly=1",
            "/reports/supplier-invoice-outstanding/",
            "/reports/supplier-outstanding-days/",
            "/reports/supplier-detailed/",
        ]
        for url in urls:
            with self.subTest(url=url):
                r = self.client.get(url)
                self.assertEqual(r.status_code, 200, url)
                self.assertContains(r, "core/lookup.js")
                self.assertContains(r, 'id="id_party"')
                self.assertContains(r, 'onclick="print()"')
                self.assertContains(r, "orflaxPdfUrl")
        ledger = self.client.get(f"/reports/supplier-ledger/?party={self.a.pk}")
        self.assertContains(ledger, "AMT 16 NO.")
        self.assertContains(ledger, "Supplier Ledger")
        self.assertContains(ledger, 'class="ledger-desk"')
        self.assertContains(ledger, 'id="ledgerSum"')
        weekly = self.client.get(f"/reports/supplier-age-analysis/?party={self.a.pk}&weekly=1")
        self.assertContains(weekly, "Weekly Analysis")
        self.assertContains(weekly, "1 - 7")
        stmt = self.client.get(f"/reports/payable-statement/?party={self.a.pk}")
        self.assertContains(stmt, "Unadjusted Payment")
        self.assertContains(stmt, "51")
        summary = self.client.get("/reports/payable-summary/")
        self.assertContains(summary, "MHT 16 NO.")
        csv_r = self.client.get("/reports/supplier-invoice-outstanding/", {"csv": "1"})
        self.assertEqual(csv_r.status_code, 200)
        self.assertIn("text/csv", csv_r["Content-Type"])
        self.assertIn(b"AMT 16 NO.", csv_r.content)
        from unittest.mock import patch
        fake_pdf = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n%%EOF\n"
        with patch("core.middleware.pdf.html_to_pdf", return_value=fake_pdf):
            pdf = self.client.get(f"/reports/supplier-ledger/?party={self.a.pk}&format=pdf")
        self.assertEqual(pdf["Content-Type"], "application/pdf")
        self.assertTrue(pdf.content.startswith(b"%PDF-"))

    def test_access_uses_supplier_report_grant(self):
        from django.contrib.auth.models import User

        from .models import UserAccess

        denied = User.objects.create_user("ap-sales", password="x")
        UserAccess.objects.create(user=denied, keys=["report.sales"])
        self.client.force_login(denied)
        self.assertEqual(self.client.get("/reports/supplier-ledger/").status_code, 302)
        clerk = User.objects.create_user("ap-clerk", password="x")
        UserAccess.objects.create(user=clerk, keys=["suppliers"])
        self.client.force_login(clerk)
        self.assertEqual(self.client.get("/reports/supplier-age-analysis/").status_code, 200)


class ChromeAppIconTests(SimpleTestCase):
    """Chrome 'Install app' needs 192/512 PNG + manifest — letter-Y avatar otherwise."""

    def test_icon_pngs_and_manifest_ship(self):
        from pathlib import Path

        static = Path(__file__).resolve().parent / "static" / "core"
        for rel in (
            "manifest.json",
            "icons/icon-192.png",
            "icons/icon-512.png",
            "icons/icon-512-maskable.png",
            "icons/apple-touch-icon.png",
            "icons/favicon-32.png",
            "icons/orflax.svg",
        ):
            self.assertTrue((static / rel).is_file(), rel)

    def test_base_head_points_at_manifest(self):
        from pathlib import Path

        html = (Path(__file__).resolve().parent / "templates" / "core" / "base.html").read_text()
        self.assertIn("{% static 'core/manifest.json' %}", html)
        self.assertIn("{% static 'core/icons/apple-touch-icon.png' %}", html)
        self.assertIn("{% static 'core/icons/favicon-32.png' %}", html)


@override_settings(REQUIRE_OWNER_2FA=False)
class SalesPurchaseBookQtyTests(TestCase):
    """Sales / purchase book: qty column, note highlighting, split totals."""

    def setUp(self):
        from django.contrib.auth.models import User

        Unit.ensure_standards()
        self.kg = Unit.objects.get(code="KG")
        CompanyProfile.objects.create(name="ORFLAX", gstin="27AAAAA0000A1Z5", state_code="27")
        self.user = User.objects.create_user("book-qty", password="x", is_superuser=True)
        self.client.force_login(self.user)
        self.customer = Party.objects.create(
            name="VKS GRG", party_type="customer", state_code="27", gstin="27EEEEE4444E1Z5",
        )
        self.supplier = Party.objects.create(
            name="MHT 16", party_type="supplier", state_code="27", gstin="27FFFFF5555F1Z5",
        )
        self.product = Product.objects.create(name="Copper 16 No.", unit=self.kg, sale_rate=Decimal("70"))
        self.today = timezone.localdate()

    def _sale(self, qty, *, doc_type=Bill.DocType.INVOICE, declared="0"):
        bill = Bill.objects.create(
            party=self.customer, bill_date=self.today, doc_type=doc_type,
            declared_amount=Decimal(declared), apply_round_off=False,
        )
        if Decimal(qty) > 0:
            BillLine.objects.create(
                bill=bill, product=self.product, description=self.product.name,
                units=Decimal(qty), rate=Decimal("10"),
            )
        bill.recompute_totals()
        return bill

    def _buy(self, qty, *, doc_type=Purchase.DocType.INVOICE):
        pur = Purchase.objects.create(
            party=self.supplier, purchase_date=self.today, doc_type=doc_type,
        )
        PurchaseLine.objects.create(
            purchase=pur, product=self.product, qty=Decimal(qty), rate=Decimal("10"),
        )
        pur.recompute_totals()
        return pur

    def test_sales_book_qty_and_credit_note_split(self):
        from . import sales_reports

        self._sale("10")
        self._sale("2", doc_type=Bill.DocType.CREDIT_NOTE)
        data = sales_reports.book(self.today, self.today, note="all")
        self.assertEqual(data["totals"]["qty"], Decimal("12"))
        self.assertEqual(data["totals"]["book"]["qty"], Decimal("10"))
        self.assertEqual(data["totals"]["return"]["qty"], Decimal("2"))
        self.assertTrue(data["totals"]["has_split"])
        credit = [r for r in data["rows"] if r["is_credit"]][0]
        self.assertEqual(credit["qty"], Decimal("2"))
        self.assertEqual(credit["note_label"], "Credit Note")
        self.assertEqual(credit["row_class"], "is-credit")
        monthly = sales_reports.book(self.today, self.today, note="all", group="monthly")
        self.assertEqual(monthly["rows"][0]["qty"], Decimal("12"))
        self.assertEqual(monthly["rows"][0]["unit"], "KG")
        self.assertEqual(monthly["totals"]["unit"], "KG")

    def test_sales_all_includes_debit_note_even_with_invoice_doc_types(self):
        from . import sales_reports

        self._sale("5")
        self._sale("0", doc_type=Bill.DocType.DEBIT_NOTE, declared="50")
        data = sales_reports.book(
            self.today, self.today, note="all", doc_types=sales_reports.SALES_DOC_TYPES,
        )
        self.assertEqual(len(data["rows"]), 2)
        debit = [r for r in data["rows"] if r["is_debit"]][0]
        self.assertEqual(debit["note_label"], "Debit Note")
        self.assertEqual(debit["row_class"], "is-debit")
        self.assertEqual(data["totals"]["debit"]["bill_amount"], debit["bill_amount"])

    def test_purchase_book_debit_note_qty_and_amount(self):
        from . import purchase_reports

        self._buy("100")
        self._buy("15", doc_type=Purchase.DocType.DEBIT_NOTE)
        data = purchase_reports.book(self.today, self.today, note="all")
        self.assertEqual(data["totals"]["qty"], Decimal("115"))
        self.assertEqual(data["totals"]["book"]["qty"], Decimal("100"))
        self.assertEqual(data["totals"]["return"]["qty"], Decimal("15"))
        debit = [r for r in data["rows"] if r["is_debit"]][0]
        self.assertEqual(debit["qty"], Decimal("15"))
        self.assertEqual(debit["note_label"], "Debit Note")
        self.assertEqual(debit["row_class"], "is-debit")
        self.assertGreater(debit["bill_amount"], 0)
        monthly = purchase_reports.book(self.today, self.today, note="all", group="monthly")
        self.assertEqual(monthly["totals"]["book"]["qty"], Decimal("100"))
        self.assertEqual(monthly["totals"]["return"]["qty"], Decimal("15"))
        self.assertEqual(monthly["rows"][0]["qty"], Decimal("115"))

    def test_pages_show_qty_and_highlight_notes(self):
        self._sale("10")
        self._sale("2", doc_type=Bill.DocType.CREDIT_NOTE)
        self._buy("100")
        self._buy("15", doc_type=Purchase.DocType.DEBIT_NOTE)
        sales = self.client.get("/reports/sales/", {"note": "all"})
        self.assertEqual(sales.status_code, 200)
        self.assertContains(sales, "Qty")
        self.assertContains(sales, "Unit")
        self.assertContains(sales, "10.000")
        self.assertContains(sales, "2.000")
        self.assertContains(sales, "KG")
        self.assertContains(sales, "Qty by unit")
        self.assertContains(sales, "is-credit")
        self.assertContains(sales, "Credit Note")
        self.assertContains(sales, "Total Sales")
        self.assertContains(sales, "Credit Note (Returned)")
        purchase = self.client.get("/reports/purchase/", {"note": "all"})
        self.assertEqual(purchase.status_code, 200)
        self.assertContains(purchase, "Qty")
        self.assertContains(purchase, "100.000")
        self.assertContains(purchase, "15.000")
        self.assertContains(purchase, "is-debit")
        self.assertContains(purchase, "Debit Note")
        self.assertContains(purchase, "Total Purchase")
        self.assertContains(purchase, "Debit Note (Returned)")
        csv_r = self.client.get("/reports/sales/", {"note": "all", "csv": "1"})
        self.assertIn(b"Qty", csv_r.content)
        self.assertIn(b"Unit", csv_r.content)
        self.assertIn(b"Credit Note", csv_r.content)

    def test_qty_summed_by_unit(self):
        from . import sales_reports

        nos = Unit.objects.get(code="NOS")
        box = Product.objects.create(name="Box pack", unit=nos, sale_rate=Decimal("10"))
        bill = self._sale("10")
        BillLine.objects.create(
            bill=bill, product=box, description=box.name, units=Decimal("4"), rate=Decimal("1"),
        )
        bill.recompute_totals()
        data = sales_reports.book(self.today, self.today)
        row = data["rows"][0]
        self.assertEqual(row["unit"], "MIXED")
        by = {u["unit"]: u["qty"] for u in data["totals"]["qty_by_unit"]}
        self.assertEqual(by["KG"], Decimal("10"))
        self.assertEqual(by["NOS"], Decimal("4"))
        page = self.client.get("/reports/sales/")
        self.assertContains(page, "10.000")
        self.assertContains(page, "4.000")
        self.assertContains(page, "Qty by unit")

    def test_credit_and_debit_books_show_qty_and_unit(self):
        self._sale("2", doc_type=Bill.DocType.CREDIT_NOTE)
        self._sale("3", doc_type=Bill.DocType.DEBIT_NOTE)
        credit = self.client.get("/reports/sales/credit-book/")
        self.assertEqual(credit.status_code, 200)
        self.assertContains(credit, "Qty")
        self.assertContains(credit, "Unit")
        self.assertContains(credit, "2.000")
        self.assertContains(credit, "KG")
        debit = self.client.get("/reports/sales/journal-debit/")
        self.assertEqual(debit.status_code, 200)
        self.assertContains(debit, "Qty")
        self.assertContains(debit, "3.000")
        self.assertContains(debit, "KG")

    def test_party_wise_lists_bills_with_qty_not_count(self):
        from . import sales_reports

        self._sale("10")
        self._sale("5")
        data = sales_reports.party_wise(self.today, self.today, summary=False)
        self.assertEqual(len(data["rows"]), 2)
        self.assertEqual(data["totals"]["qty"], Decimal("15"))
        self.assertEqual(data["totals"]["n"], 2)
        self.assertEqual(data["rows"][0]["unit"], "KG")
        self.assertEqual(len(data["groups"]), 1)
        page = self.client.get("/reports/sales/party/")
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Qty")
        self.assertContains(page, "Unit")
        self.assertContains(page, "10.000")
        self.assertContains(page, "5.000")
        self.assertNotContains(page, ">Bills</th>")
        summary = self.client.get("/reports/sales/party/", {"summary": "1"})
        self.assertContains(summary, "15.000")
        self.assertContains(summary, "KG")
        self.assertNotContains(summary, ">Bills</th>")

    def test_report_caps_keep_full_totals(self):
        from unittest.mock import patch

        from . import purchase_reports, sales_reports

        self._sale("10")
        self._sale("7")
        self._sale("3")
        self._buy("4")
        self._buy("5")
        self._buy("6")
        with patch.object(sales_reports, "DETAIL_CAP", 2):
            book = sales_reports.book(self.today, self.today)
            product = sales_reports.product_wise(
                self.today, self.today, summary=False,
            )
        self.assertEqual(len(book["rows"]), 2)
        self.assertTrue(book["truncated"])
        self.assertEqual(book["totals"]["qty"], Decimal("20"))
        self.assertEqual(len(product["rows"]), 2)
        self.assertEqual(product["totals"]["units"], Decimal("20"))
        extra = [
            Product.objects.create(name=f"Cap SKU {i}", unit=self.kg, sale_rate=Decimal("10"))
            for i in range(2)
        ]
        for p in extra:
            bill = Bill.objects.create(
                party=self.customer, bill_date=self.today, apply_round_off=False,
            )
            BillLine.objects.create(
                bill=bill, product=p, description=p.name, units=Decimal("1"), rate=Decimal("10"),
            )
            bill.recompute_totals()
        with patch.object(sales_reports, "SUMMARY_CAP", 2):
            summary = sales_reports.product_wise(self.today, self.today, summary=True)
        self.assertTrue(summary["truncated"])
        self.assertEqual(summary["totals"]["units"], Decimal("22"))
        with patch.object(purchase_reports, "DETAIL_CAP", 2):
            pbook = purchase_reports.book(self.today, self.today)
            preg = purchase_reports.register(self.today, self.today)
        self.assertEqual(len(pbook["rows"]), 2)
        self.assertEqual(pbook["totals"]["qty"], Decimal("15"))
        self.assertEqual(preg["totals"]["qty"], Decimal("15"))
        page = self.client.get("/reports/sales/")
        self.assertEqual(page.status_code, 200)
        with patch.object(sales_reports, "DETAIL_CAP", 2):
            capped_page = self.client.get("/reports/sales/")
        self.assertContains(capped_page, "Showing first 2 rows")
        self.assertContains(capped_page, "22.000")







class SyncDefaultsTests(TestCase):
    def test_second_call_only_reads(self):
        from .models import PurchaseAccount, PurchaseChargeAccount, Unit

        for seed in (Unit.ensure_standards, PurchaseAccount.ensure_defaults, PurchaseChargeAccount.ensure_defaults):
            seed()
            with self.assertNumQueries(1):
                seed()

    def test_drifted_default_is_restored(self):
        from .models import PurchaseChargeAccount

        PurchaseChargeAccount.ensure_defaults()
        PurchaseChargeAccount.objects.filter(name="Freight Inward").update(is_active=False, sort_order=99)
        PurchaseChargeAccount.ensure_defaults()
        row = PurchaseChargeAccount.objects.get(name="Freight Inward")
        self.assertTrue(row.is_active)
        self.assertEqual(row.sort_order, 10)
