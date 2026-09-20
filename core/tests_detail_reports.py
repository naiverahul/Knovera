"""Customer / Supplier Detailed Report packing columns."""

from decimal import Decimal

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.utils import timezone

from . import detail_reports
from .models import (
    Bill, BillChargeLine, BillLine, BillPackingLine, CompanyProfile, Party, Product,
    ProductCategory, PackingMaterial, Purchase, PurchaseChargeAccount, PurchaseLine,
    RateCardEntry, RateFormula, RateVariable, Unit,
)


def _charak():
    PackingMaterial.ensure_defaults()
    charak = PackingMaterial.objects.get(code=PackingMaterial.CODE_CHARAK)
    cat = ProductCategory.objects.create(name="Copper Charak", code="copper-charak-det")
    vs = [
        ("gross_weight", "Gross Weight", "line", "kg", "0"),
        ("reels_sr", "Reels SR", "line", "nos", "0"),
        ("reel_sr_wt", "SR Reel Wt", "constant", "kg", "0.150"),
        ("rod_rate", "Rod Rate", "global", "₹/kg", "1444"),
        ("drawing", "Drawing", "product", "₹/kg", "33"),
    ]
    for i, (code, name, scope, unit, dv) in enumerate(vs):
        RateVariable.objects.create(
            category=cat, code=code, name=name, scope=scope, unit=unit,
            default_value=Decimal(dv), sort_order=i,
            is_processing_cost=code == "drawing",
            packaging_type=charak if code == "reels_sr" else None,
        )
    RateCardEntry.objects.update_or_create(
        code="rod_rate", defaults={"name": "Rod Rate", "value": Decimal("1444")},
    )
    RateFormula.objects.create(
        category=cat, code="reels_weight", name="Reels Weight",
        expression="reels_sr * reel_sr_wt", unit="kg", sort_order=0,
    )
    RateFormula.objects.create(
        category=cat, code="net_weight", name="Net Weight",
        expression="gross_weight - reels_weight", unit="kg", is_qty=True, sort_order=1,
    )
    RateFormula.objects.create(
        category=cat, code="rate", name="Rate / kg",
        expression="rod_rate + drawing", unit="₹/kg", is_rate=True, sort_order=2,
    )
    return cat


@override_settings(REQUIRE_OWNER_2FA=False)
class DetailedReportTests(TestCase):
    def setUp(self):
        Unit.ensure_standards()
        CompanyProfile.objects.create(name="ORFLAX", gstin="27AAAAA0000A1Z5", state_code="27")
        self.today = timezone.localdate()
        self.cat = _charak()
        self.cust = Party.objects.create(name="AMIT CABLE", party_type="customer", state_code="27")
        self.supp = Party.objects.create(name="AMT 16 NO.", party_type="supplier", state_code="27")
        self.prod = Product.objects.create(name="203", category=self.cat)
        self.user = User.objects.create_user("det-owner", password="x", is_superuser=True)
        self.client.force_login(self.user)

    def test_bill_gw_nw_from_rate_calc_not_header_weight(self):
        bill = Bill.objects.create(
            party=self.cust, bill_date=self.today, bill_no="26-27/000007",
            weight="9999",
        )
        BillLine.objects.create(
            bill=bill, product=self.prod, description="203",
            units=Decimal("0"), rate=Decimal("0"),
            rate_calc={
                "category": self.cat.pk,
                "inputs": {
                    "gross_weight": "364.500", "reels_sr": "76",
                    "rod_rate": "1444", "drawing": "33",
                },
            },
        )
        rows = detail_reports.customer_rows(self.today, self.today, party=self.cust)
        self.assertEqual(len(rows), 1)
        r = rows[0]
        self.assertEqual(r["no"], "(07)")
        self.assertEqual(r["size"], "203")
        self.assertEqual(r["pcs"], Decimal("76"))
        self.assertEqual(r["gw"], Decimal("364.500"))
        self.assertEqual(r["nw"], Decimal("353.100"))  # 364.5 - 76*0.15
        self.assertEqual(r["rb_lines"], ["1444"])
        self.assertEqual(r["drawing_rate"], Decimal("33"))
        self.assertEqual(r["bunching_rate"], Decimal("0"))
        self.assertEqual(r["total_rate"], Decimal("1477"))
        self.assertEqual(r["processing_rate"], Decimal("33"))
        self.assertEqual(r["drawing_value"], Decimal("11652.30"))
        self.assertEqual(r["packing_material"], "Charak")
        self.assertNotEqual(str(r["gw"]), bill.weight)

    def test_split_rod_rate_uses_components(self):
        bill = Bill.objects.create(party=self.cust, bill_date=self.today, bill_no="26-27/000011")
        BillLine.objects.create(
            bill=bill, product=self.prod, description="203-36",
            units=Decimal("176.870"), rate=Decimal("0"),
            components=[
                {"factor": "13.0", "rate": "1444"},
                {"factor": "46.870", "rate": "1441"},
            ],
            rate_calc={
                "category": self.cat.pk,
                "inputs": {
                    "gross_weight": "181.550", "reels_sr": "0",
                    "rod_rate": "1444", "drawing": "33",
                },
            },
        )
        r = detail_reports.customer_rows(self.today, self.today, party=self.cust)[0]
        self.assertEqual(r["rb_lines"], ["1444 x 13kg", "1441 x 46.87kg"])
        self.assertEqual(r["processing_rate"], Decimal("33"))
        self.assertEqual(r["gw"], Decimal("181.550"))

    def test_purchase_uses_purchase_rate_calc(self):
        purchase = Purchase.objects.create(
            party=self.supp, purchase_date=self.today, supplier_bill_no="08",
        )
        line = PurchaseLine(
            purchase=purchase, product=self.prod, qty=Decimal("273.910"),
            rate=Decimal("0"),
            rate_calc={
                "category": self.cat.pk,
                "inputs": {
                    "gross_weight": "280.700", "reels_sr": "52",
                    "rod_rate": "1444", "drawing": "29",
                },
            },
        )
        line.save(post_stock=False)
        r = detail_reports.supplier_rows(self.today, self.today, party=self.supp)[0]
        self.assertEqual(r["no"], "(08)")
        self.assertEqual(r["gw"], Decimal("280.700"))
        self.assertEqual(r["pcs"], Decimal("52"))
        self.assertEqual(r["rb_lines"], ["1444"])
        self.assertEqual(r["processing_rate"], Decimal("29"))
        self.assertEqual(r["packing_material"], "Charak")

    def test_processing_rates_sum(self):
        RateVariable.objects.create(
            category=self.cat, code="bunching", name="Bunching",
            scope="product", unit="₹/kg", default_value=Decimal("12"),
            is_processing_cost=True, sort_order=99,
        )
        bill = Bill.objects.create(party=self.cust, bill_date=self.today, bill_no="26-27/000020")
        BillLine.objects.create(
            bill=bill, product=self.prod, description="203",
            units=Decimal("0"), rate=Decimal("0"),
            rate_calc={
                "category": self.cat.pk,
                "inputs": {
                    "gross_weight": "100", "reels_sr": "10",
                    "rod_rate": "1444", "drawing": "33", "bunching": "12",
                },
            },
        )
        r = detail_reports.customer_rows(self.today, self.today, party=self.cust)[0]
        self.assertEqual(r["drawing_rate"], Decimal("33"))
        self.assertEqual(r["bunching_rate"], Decimal("12"))
        self.assertEqual(r["processing_rate"], Decimal("45"))
        self.assertEqual(r["total_rate"], Decimal("1489"))
        self.assertEqual(r["rb_lines"], ["1444"])
        self.assertEqual(r["nw"], Decimal("98.500"))
        self.assertEqual(r["drawing_value"], Decimal("3250.50"))
        self.assertEqual(r["bunching_value"], Decimal("1182.00"))

    def test_split_line_without_rate_calc_uses_units_and_packing_kg(self):
        """FIFO copper split used to save qty×rate lines with packing and
        no mill snapshot. Ledger must still show NW=units, GW=units+pack."""
        charak = PackingMaterial.objects.get(code=PackingMaterial.CODE_CHARAK)
        bill = Bill.objects.create(
            party=self.cust, bill_date=self.today, bill_no="26-27/000054",
        )
        first = BillLine.objects.create(
            bill=bill, product=self.prod, description="Copper 265",
            units=Decimal("82.660"), rate=Decimal("1531"),
        )
        BillPackingLine.objects.create(
            bill=bill, bill_line=first, packaging_type=charak,
            qty=Decimal("1"), actual_weight_kg=Decimal("9.150"),
        )
        BillLine.objects.create(
            bill=bill, product=self.prod, description="Copper 265",
            units=Decimal("9.540"), rate=Decimal("1545"),
        )
        rows = detail_reports.customer_rows(self.today, self.today, party=self.cust)
        self.assertEqual(rows[0]["nw"], Decimal("82.660"))
        self.assertEqual(rows[0]["gw"], Decimal("91.810"))
        self.assertEqual(rows[0]["pcs"], Decimal("1"))
        self.assertEqual(rows[0]["rb_lines"], ["1531"])
        self.assertEqual(rows[1]["nw"], Decimal("9.540"))
        self.assertEqual(rows[1]["gw"], Decimal("9.540"))
        self.assertEqual(rows[1]["rb_lines"], ["1545"])
        totals = detail_reports.totals_of(rows)
        self.assertEqual(totals["nw"], Decimal("92.200"))
        self.assertEqual(totals["gw"], Decimal("101.350"))
        self.assertEqual(totals["value"], Decimal("141291.76"))

    def test_split_line_takes_drawing_from_sibling_mill_row(self):
        """Same bill, later mill row has drawing 25. Split slices must show
        rod = billed − 25 (1531→1506, 1545→1520), not dump the whole rate
        in the rod column."""
        charak = PackingMaterial.objects.get(code=PackingMaterial.CODE_CHARAK)
        bill = Bill.objects.create(
            party=self.cust, bill_date=self.today, bill_no="26-27/000054",
        )
        first = BillLine.objects.create(
            bill=bill, product=self.prod, description="Copper 265",
            units=Decimal("82.660"), rate=Decimal("1531"), sort_order=0,
        )
        BillPackingLine.objects.create(
            bill=bill, bill_line=first, packaging_type=charak,
            qty=Decimal("1"), actual_weight_kg=Decimal("9.150"),
        )
        BillLine.objects.create(
            bill=bill, product=self.prod, description="Copper 265",
            units=Decimal("9.540"), rate=Decimal("1545"), sort_order=1,
        )
        BillLine.objects.create(
            bill=bill, product=self.prod, description="Copper 265",
            units=Decimal("112.700"), rate=Decimal("1545"), sort_order=2,
            rate_calc={
                "category": self.cat.pk,
                "inputs": {
                    "gross_weight": "118.400", "reels_sr": "1",
                    "rod_rate": "1520", "drawing": "25",
                },
            },
        )
        rows = detail_reports.customer_rows(self.today, self.today, party=self.cust)
        self.assertEqual(rows[0]["rod_rate"], Decimal("1506"))
        self.assertEqual(rows[0]["drawing_rate"], Decimal("25"))
        self.assertEqual(rows[0]["total_rate"], Decimal("1531"))
        self.assertEqual(rows[0]["rb_lines"], ["1506"])
        self.assertEqual(rows[0]["drawing_value"], Decimal("2066.50"))
        self.assertEqual(rows[1]["rod_rate"], Decimal("1520"))
        self.assertEqual(rows[1]["drawing_rate"], Decimal("25"))
        self.assertEqual(rows[1]["total_rate"], Decimal("1545"))
        self.assertEqual(rows[1]["rb_lines"], ["1520"])
        self.assertEqual(rows[1]["drawing_value"], Decimal("238.50"))
        self.assertEqual(rows[2]["rod_rate"], Decimal("1520"))
        self.assertEqual(rows[2]["drawing_rate"], Decimal("25"))

    def test_packing_column_is_name_only(self):
        white = PackingMaterial.objects.get(code=PackingMaterial.CODE_WHITE)
        bill = Bill.objects.create(party=self.cust, bill_date=self.today, bill_no="26-27/000033")
        line = BillLine.objects.create(
            bill=bill, product=self.prod, description="215/8.5",
            units=Decimal("17.980"), rate=Decimal("1478"),
        )
        BillPackingLine.objects.create(
            bill=bill, bill_line=line, packaging_type=white, qty=Decimal("4"),
        )
        r = detail_reports.customer_rows(self.today, self.today, party=self.cust)[0]
        self.assertEqual(r["packing_material"], "White")
        self.assertEqual(r["pcs"], Decimal("4"))
        page = self.client.get(f"/reports/customer-detailed/?party={self.cust.pk}&all=1")
        self.assertContains(page, ">White<")
        self.assertContains(page, ">NOS<")
        self.assertContains(page, ">Drawing ₹<")
        self.assertContains(page, ">Bunching ₹<")
        self.assertContains(page, ">Other Charges<")
        self.assertNotContains(page, "Qty/PCS")
        self.assertNotContains(page, "White: 4")

    def test_pages_and_csv(self):
        bill = Bill.objects.create(party=self.cust, bill_date=self.today)
        BillLine.objects.create(
            bill=bill, product=self.prod,
            description="203", units=Decimal("1"), rate=Decimal("10"),
        )
        cust = self.client.get(f"/reports/customer-detailed/?party={self.cust.pk}")
        self.assertEqual(cust.status_code, 200)
        self.assertContains(cust, "Customer Detailed Report")
        self.assertContains(cust, "GW (kg)")
        self.assertContains(cust, "Packing Material")
        self.assertContains(cust, "Drawing")
        self.assertContains(cust, "Bunching")
        self.assertContains(cust, "NOS")
        self.assertContains(cust, "Other Charges")
        self.assertContains(cust, 'tbody class="bill"')
        self.assertContains(cust, "border:1px solid var(--border)")
        csv_r = self.client.get("/reports/customer-detailed/", {"csv": "1", "party": self.cust.pk})
        self.assertIn("text/csv", csv_r["Content-Type"])
        self.assertIn(b"AMIT CABLE", csv_r.content)
        self.assertIn(b"other_charges", csv_r.content)

        Purchase.objects.create(party=self.supp, purchase_date=self.today)
        supp = self.client.get(f"/reports/supplier-detailed/?party={self.supp.pk}")
        self.assertEqual(supp.status_code, 200)
        self.assertContains(supp, "Supplier Detailed Report")

    def test_other_charges_once_per_bill_with_names(self):
        freight = PurchaseChargeAccount.objects.create(name="FREIGHT")
        bilti = PurchaseChargeAccount.objects.create(name="BILTI CHARGES")
        tax = PurchaseChargeAccount.objects.create(name="IGST 18%", is_tax=True)
        bill = Bill.objects.create(
            party=self.cust, bill_date=self.today, bill_no="26-27/000040",
        )
        BillLine.objects.create(
            bill=bill, product=self.prod, description="203",
            units=Decimal("10"), rate=Decimal("100"),
        )
        BillLine.objects.create(
            bill=bill, product=self.prod, description="215",
            units=Decimal("5"), rate=Decimal("100"),
        )
        BillChargeLine.objects.create(
            bill=bill, charge_account=freight, amount=Decimal("50"),
        )
        BillChargeLine.objects.create(
            bill=bill, charge_account=bilti, amount=Decimal("200"),
        )
        BillChargeLine.objects.create(
            bill=bill, charge_account=tax, amount=Decimal("180"),
            before_after="before", add_less="add",
        )
        bill.recompute_totals()
        rows = detail_reports.customer_rows(self.today, self.today, party=self.cust)
        groups = detail_reports.group_rows(rows)
        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0]["other_charges"], Decimal("250.00"))
        self.assertEqual(
            [c["name"] for c in groups[0]["charges"]],
            ["FREIGHT", "BILTI CHARGES"],
        )
        totals = detail_reports.totals_of(rows, groups)
        self.assertEqual(totals["other_charges"], Decimal("250.00"))
        page = self.client.get(f"/reports/customer-detailed/?party={self.cust.pk}&all=1")
        self.assertContains(page, "Add FREIGHT")
        self.assertContains(page, "Add BILTI CHARGES")
        self.assertContains(page, ">50.00<")
        self.assertContains(page, ">200.00<")
        self.assertContains(page, ">250.00<")
        self.assertNotContains(page, "Add IGST 18%")
        csv_r = self.client.get(
            "/reports/customer-detailed/",
            {"csv": "1", "party": self.cust.pk, "all": "1"},
        )
        text = csv_r.content.decode()
        self.assertEqual(text.count("BILTI CHARGES"), 1)
        self.assertEqual(text.count("FREIGHT"), 1)
