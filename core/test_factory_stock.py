"""Factory material & stock control dashboard — live ledger KPIs."""

from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .factory_stock import (
    build,
    classify_products,
    inr_compact,
    kg_to_mt,
    parse_range,
    previous_window,
    qty_to_kg,
)
from .models import (
    BomLine,
    CompanyProfile,
    Dispatch,
    DispatchLine,
    EntryMode,
    Party,
    Product,
    ProductCategory,
    ProductionEntry,
    ProductionEntryLine,
    Purchase,
    PurchaseLine,
    StockLedger,
    Unit,
)


class FactoryStockHelpersTests(TestCase):
    def test_parse_range_month_and_previous(self):
        today = date(2026, 9, 4)
        a, b, key = parse_range("month", today=today)
        self.assertEqual(key, "month")
        self.assertEqual(a, date(2026, 9, 1))
        self.assertEqual(b, today)
        pf, pt = previous_window(a, b)
        self.assertEqual((pt - pf).days, (b - a).days)

    def test_parse_range_fy_april(self):
        a, b, key = parse_range("fy", today=date(2026, 9, 4), fy_month=4)
        self.assertEqual(key, "fy")
        self.assertEqual(a, date(2026, 4, 1))
        self.assertEqual(b, date(2026, 9, 4))

    def test_inr_compact_and_mt(self):
        self.assertEqual(inr_compact(Decimal("184200000")), "₹18.42 Cr")
        self.assertEqual(inr_compact(Decimal("186000")), "₹1.86 L")
        self.assertEqual(kg_to_mt(Decimal("4286.50")), Decimal("4.287"))

    def test_qty_to_kg_weight_and_unit_weight(self):
        Unit.ensure_standards()
        kg = Unit.objects.get(code="KG")
        nos = Unit.objects.get(code="NOS")
        copper = Product(name="Cu", unit=kg)
        sheet = Product(name="Sheet", unit=nos, unit_weight_kg=Decimal("4"))
        self.assertEqual(qty_to_kg(copper, Decimal("10")), Decimal("10"))
        self.assertEqual(qty_to_kg(sheet, Decimal("2")), Decimal("8"))


@override_settings(REQUIRE_OWNER_2FA=False)
class FactoryStockDashboardTests(TestCase):
    def setUp(self):
        Unit.ensure_standards()
        self.kg = Unit.objects.get(code="KG")
        self.nos = Unit.objects.get(code="NOS")
        CompanyProfile.objects.create(
            name="ORFLAX", gstin="27AAAAA0000A1Z5", state_code="27",
            low_stock_threshold=Decimal("50"),
        )
        self.rm_cat = ProductCategory.objects.create(
            name="Copper", code="copper",
            goods_type=ProductCategory.GoodsType.RAW_MATERIAL,
        )
        self.fg_cat = ProductCategory.objects.create(
            name="PVC Wire", code="pvc-wire",
            goods_type=ProductCategory.GoodsType.FINISHED_GOODS,
        )
        self.raw = Product.objects.create(
            name="Copper 16 No.", unit=self.kg, category=self.rm_cat,
            sale_rate=Decimal("70"),
        )
        self.fg = Product.objects.create(
            name="PVC Wire 1.5 sqmm", unit=self.nos, category=self.fg_cat,
            unit_weight_kg=Decimal("1"), sale_rate=Decimal("200"),
        )
        BomLine.objects.create(
            finished_product=self.fg, raw_material=self.raw, qty_per_unit=Decimal("1"),
        )
        self.supplier = Party.objects.create(
            name="MHT 16", party_type="supplier", state_code="27", gstin="27FFFFF5555F1Z5",
        )
        self.customer = Party.objects.create(
            name="VKS GRG", party_type="customer", state_code="27", gstin="27EEEEE4444E1Z5",
        )
        self.user = User.objects.create_user("factory-dash", password="x", is_superuser=True)
        self.client.force_login(self.user)

    def _buy(self, qty, rate="70"):
        PurchaseLine.objects.create(
            purchase=Purchase.objects.create(party=self.supplier),
            product=self.raw, qty=Decimal(qty), rate=Decimal(rate),
        )

    def _produce(self, qty):
        entry = ProductionEntry.objects.create(created_by=self.user)
        ProductionEntryLine.objects.create(entry=entry, product=self.fg, qty=Decimal(qty))
        return entry

    def _dispatch(self, qty):
        slip = Dispatch(
            party=self.customer, transport_name="Self", vehicle_number="MH12AB1234",
        )
        slip.save()
        DispatchLine.objects.create(dispatch=slip, product=self.fg, units=Decimal(qty))
        slip.gate_scan(user=self.user)
        return slip

    def test_classify_follows_goods_type(self):
        buckets = classify_products([self.raw, self.fg])
        self.assertEqual(buckets[self.raw.pk], "rm")
        self.assertEqual(buckets[self.fg.pk], "fg")

    def test_build_kpis_from_purchase_production_dispatch(self):
        self._buy("100")
        self._produce("40")
        self._dispatch("10")
        StockLedger.objects.create(
            product=self.raw, delta_kg=Decimal("-2"), delta_units=Decimal("0"),
            reason=StockLedger.Reason.ADJUSTMENT, entry_mode=EntryMode.MANUAL,
            note="Setup scrap",
        )
        today = timezone.localdate()
        dash = build(today, today)
        kpis = {k["id"]: k for k in dash["kpis"]}
        self.assertIn("₹", kpis["kpi-rm-in"]["value"])
        self.assertIn("MT", kpis["kpi-rm-in"]["sub"])
        self.assertEqual(dash["raw"]["rm_recv_kg"], Decimal("100"))
        self.assertEqual(dash["raw"]["rm_cons_kg"], Decimal("40"))
        self.assertEqual(dash["raw"]["fg_prod_kg"], Decimal("40"))
        self.assertEqual(dash["raw"]["fg_disp_kg"], Decimal("10"))
        self.assertTrue(dash["rm_rows"])
        self.assertTrue(dash["fg_rows"])
        self.assertAlmostEqual(dash["wastage"]["qty_mt"], 0.002, places=3)
        self.assertTrue(dash["recon_rm"]["ok"])
        self.assertTrue(dash["insights"])

    def test_cancelled_dispatch_not_in_fg_disp_kpi(self):
        self._buy("100")
        self._produce("40")
        slip = self._dispatch("10")
        slip.cancel(user=self.user)
        today = timezone.localdate()
        dash = build(today, today)
        self.assertEqual(dash["raw"]["fg_disp_kg"], Decimal("0"))
        self.assertEqual(self.fg.on_hand, Decimal("40"))

    def test_page_renders_and_uses_live_numbers(self):
        self._buy("100")
        self._produce("20")
        r = self.client.get(reverse("factory-stock"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Factory Material &amp; Stock Control")
        self.assertContains(r, "Raw Material Received")
        self.assertContains(r, "Stock Reconciliation")
        self.assertContains(r, "Management Insights")
        self.assertContains(r, "Copper 16 No.")
        self.assertContains(r, "PVC Wire 1.5 sqmm")

    def test_range_filter_today(self):
        self._buy("100")
        r = self.client.get(reverse("factory-stock"), {"range": "today"})
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, 'aria-pressed="true">Today')

    def test_from_to_query_uses_document_date(self):
        yesterday = timezone.localdate() - timedelta(days=1)
        entry = self._produce("20")
        entry.entry_date = yesterday
        entry.save()
        entry.align_stock_to_date()
        r = self.client.get(reverse("factory-stock"), {
            "from": yesterday.isoformat(), "to": yesterday.isoformat(),
        })
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.context["date_from"], yesterday)
        self.assertEqual(r.context["dash"]["raw"]["fg_prod_kg"], Decimal("20"))

    def test_category_filter_hides_other_goods(self):
        self._buy("100")
        self._produce("20")
        r = self.client.get(reverse("factory-stock"), {"category": str(self.rm_cat.pk)})
        self.assertEqual(r.status_code, 200)
        dash = r.context["dash"]
        self.assertTrue(any(row["material"] == "Copper 16 No." for row in dash["rm_rows"]))
        self.assertFalse(dash["fg_rows"])

    def test_variance_csv_export(self):
        self._buy("100")
        r = self.client.get(reverse("factory-stock"), {"export": "variance"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r["Content-Type"], "text/csv")
        self.assertIn("material", r.content.decode())
        self.assertIn("Copper 16 No.", r.content.decode())

    def test_menu_and_toolbar_link_removed(self):
        r = self.client.get("/")
        html = r.content.decode()
        self.assertNotIn("Factory Stock Control", html)
        self.assertNotIn(">ST<", html)
        self.assertEqual(self.client.get(reverse("factory-stock")).status_code, 200)

    def test_stock_grant_required(self):
        from .models import UserAccess

        clerk = User.objects.create_user("clerk-fs", password="x")
        UserAccess.objects.create(user=clerk, keys=["dashboard"])
        self.client.force_login(clerk)
        r = self.client.get(reverse("factory-stock"))
        self.assertEqual(r.status_code, 302)

    def test_empty_period_still_renders(self):
        r = self.client.get(reverse("factory-stock"), {"range": "today"})
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Factory Material")
        self.assertContains(r, "No material exceptions")
