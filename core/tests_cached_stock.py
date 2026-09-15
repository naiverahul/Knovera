"""T0.2 — Product.cached_stock denormalization invariants and concurrency.

cached_stock must equal the authoritative Product.stock_qty aggregate after every
stock-affecting operation, and must not lose updates under concurrent writes.
"""

import threading
from decimal import Decimal

from django.contrib.auth.models import User
from django.db import connection
from django.test import TestCase, TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext

from .models import (
    BomLine, CompanyProfile, Dispatch, DispatchLine, EntryMode, Party,
    Product, ProductCategory, ProductionEntry, ProductionEntryLine, Purchase,
    PurchaseLine, StockLedger, Unit,
)
from .stock import refresh_cached_stock


def _fresh(pk):
    return Product.objects.get(pk=pk)


class _StockFixture:
    def base(self):
        Unit.ensure_standards()
        self.kg = Unit.objects.get(code="KG")
        self.nos = Unit.objects.get(code="NOS")
        CompanyProfile.objects.create(
            name="ORFLAX", gstin="27AAAAA0000A1Z5", state_code="27",
            low_stock_threshold=Decimal("0"),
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
            name="Copper 16 No.", unit=self.kg, category=self.rm_cat, sale_rate=Decimal("70"),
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
        self.user = User.objects.create_user("stock-cache", password="x", is_superuser=True)

    def _buy(self, qty, rate="70"):
        return PurchaseLine.objects.create(
            purchase=Purchase.objects.create(party=self.supplier),
            product=self.raw, qty=Decimal(qty), rate=Decimal(rate),
        )

    def _produce(self, qty):
        entry = ProductionEntry.objects.create(created_by=self.user)
        ProductionEntryLine.objects.create(entry=entry, product=self.fg, qty=Decimal(qty))
        return entry

    def _dispatch(self, qty):
        slip = Dispatch(party=self.customer, transport_name="Self", vehicle_number="MH12AB1234")
        slip.save()
        DispatchLine.objects.create(dispatch=slip, product=self.fg, units=Decimal(qty))
        slip.gate_scan(user=self.user)
        return slip

    def assertCacheMatchesLedger(self):
        for p in Product.objects.all():
            fresh = _fresh(p.pk)
            self.assertEqual(
                fresh.cached_stock, fresh.stock_qty,
                f"{fresh.code}: cached_stock {fresh.cached_stock} != stock_qty {fresh.stock_qty}",
            )


class CachedStockInvariantTests(_StockFixture, TestCase):
    def setUp(self):
        self.base()

    def test_purchase_updates_cache(self):
        self._buy("100")
        self.assertEqual(_fresh(self.raw.pk).cached_stock, Decimal("100"))
        self.assertCacheMatchesLedger()

    def test_production_consumes_raw_outputs_fg(self):
        self._buy("100")
        self._produce("40")
        self.assertEqual(_fresh(self.raw.pk).cached_stock, Decimal("60"))
        self.assertEqual(_fresh(self.fg.pk).cached_stock, Decimal("40"))
        self.assertCacheMatchesLedger()

    def test_dispatch_reduces_fg(self):
        self._buy("100")
        self._produce("40")
        self._dispatch("10")
        self.assertEqual(_fresh(self.fg.pk).cached_stock, Decimal("30"))
        self.assertCacheMatchesLedger()

    def test_dispatch_cancel_restores(self):
        self._buy("100")
        self._produce("40")
        slip = self._dispatch("10")
        slip.cancel(user=self.user)
        self.assertEqual(_fresh(self.fg.pk).cached_stock, Decimal("40"))
        self.assertCacheMatchesLedger()

    def test_manual_adjustment(self):
        self._buy("100")
        StockLedger.objects.create(
            product=self.raw, delta_kg=Decimal("-2"), delta_units=Decimal("0"),
            reason=StockLedger.Reason.ADJUSTMENT, entry_mode=EntryMode.MANUAL,
        )
        self.assertEqual(_fresh(self.raw.pk).cached_stock, Decimal("98"))
        self.assertCacheMatchesLedger()

    def test_ledger_row_delete_reverses(self):
        row = StockLedger.objects.create(
            product=self.raw, delta_kg=Decimal("25"), delta_units=Decimal("0"),
            reason=StockLedger.Reason.ADJUSTMENT, entry_mode=EntryMode.MANUAL,
        )
        self.assertEqual(_fresh(self.raw.pk).cached_stock, Decimal("25"))
        row.delete()
        self.assertEqual(_fresh(self.raw.pk).cached_stock, Decimal("0"))
        self.assertCacheMatchesLedger()

    def test_ledger_row_edit_applies_diff(self):
        row = StockLedger.objects.create(
            product=self.raw, delta_kg=Decimal("10"), delta_units=Decimal("0"),
            reason=StockLedger.Reason.ADJUSTMENT, entry_mode=EntryMode.MANUAL,
        )
        row.delta_kg = Decimal("30")
        row.save()
        self.assertEqual(_fresh(self.raw.pk).cached_stock, Decimal("30"))
        self.assertCacheMatchesLedger()

    def test_refresh_is_idempotent(self):
        self._buy("100")
        before = _fresh(self.raw.pk).cached_stock
        refresh_cached_stock(self.raw.pk)
        refresh_cached_stock(self.raw.pk)
        self.assertEqual(_fresh(self.raw.pk).cached_stock, before)

    def test_production_reverse_via_entry_delete(self):
        self._buy("100")
        entry = self._produce("40")
        entry.delete()
        self.assertEqual(_fresh(self.raw.pk).cached_stock, Decimal("100"))
        self.assertEqual(_fresh(self.fg.pk).cached_stock, Decimal("0"))
        self.assertCacheMatchesLedger()

    def test_cached_on_hand_matches(self):
        self._buy("55")
        self.assertEqual(_fresh(self.raw.pk).cached_on_hand, Decimal("55"))


class CachedStockConcurrencyTests(_StockFixture, TransactionTestCase):
    reset_sequences = False

    def setUp(self):
        self.base()

    def test_concurrent_writes_no_lost_update(self):
        """Two threads each append 100 stock rows; F() updates must not lose any."""
        pid = self.raw.pk
        n = 40

        def worker(sign):
            try:
                for _ in range(n):
                    StockLedger.objects.create(
                        product_id=pid, delta_kg=Decimal(sign), delta_units=Decimal("0"),
                        reason=StockLedger.Reason.ADJUSTMENT, entry_mode=EntryMode.MANUAL,
                    )
            finally:
                connection.close()

        t1 = threading.Thread(target=worker, args=("1",))
        t2 = threading.Thread(target=worker, args=("1",))
        t1.start(); t2.start(); t1.join(); t2.join()

        fresh = _fresh(pid)
        self.assertEqual(fresh.cached_stock, Decimal(2 * n))
        self.assertEqual(fresh.cached_stock, fresh.stock_qty)


@override_settings(REQUIRE_OWNER_2FA=False, TWO_FACTOR_ENABLED=False)
class DashboardCachedStockReadTests(_StockFixture, TestCase):
    """Dashboard stock KPIs must read cached_stock, not per-SKU ledger SUM."""

    def setUp(self):
        self.base()
        CompanyProfile.objects.update(low_stock_threshold=Decimal("50"))
        self.client.force_login(self.user)
        from django.core.cache import cache
        cache.clear()

    def test_dashboard_stock_value_and_low_stock_use_cache(self):
        self._buy("100")
        self._produce("40")
        # Extra SKUs: stock_value must stay one aggregate even as product count grows.
        for i in range(8):
            Product.objects.create(
                name=f"Extra FG {i}", unit=self.nos, category=self.fg_cat,
                sale_rate=Decimal("25"), cached_stock=Decimal("10"),
            )
        # Extra BOM raws with price history: cost_rows must stay grouped, not 1 query/SKU.
        for i in range(5):
            raw = Product.objects.create(
                name=f"Extra RM {i}", unit=self.kg, category=self.rm_cat,
            )
            BomLine.objects.create(
                finished_product=self.fg, raw_material=raw, qty_per_unit=Decimal("0.1"),
            )
            PurchaseLine.objects.create(
                purchase=Purchase.objects.create(party=self.supplier),
                product=raw, qty=Decimal("10"), rate=Decimal("5"),
            )
        expected_value = sum(
            (p.cached_stock * p.sale_rate for p in Product.objects.filter(is_active=True)),
            Decimal("0"),
        )
        with CaptureQueriesContext(connection) as ctx:
            r = self.client.get("/")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.context["stock_value"], expected_value)
        self.assertEqual(len(r.context["cost_rows"]), 6)
        low = r.context["low_stock"]
        self.assertTrue(low)
        self.assertEqual(low[0]["on_hand"], min(p.cached_stock for p in Product.objects.filter(is_active=True)))
        # Per-SKU on_hand would emit many product_id-scoped ledger SUMs; keep that count ≤1
        # (prod_today may SUM ledger by date, but not once per product).
        per_sku_sums = 0
        per_sku_price = 0
        per_sku_buy = 0
        for q in ctx.captured_queries:
            sql = q["sql"].lower()
            eq = "product_id" in sql and ("= %s" in sql or "=%s" in sql)
            if "core_stockledger" in sql and "sum(" in sql and eq:
                per_sku_sums += 1
            if "core_rawmaterialprice" in sql and "sum(" in sql and eq:
                per_sku_price += 1
            if "core_purchaseline" in sql and eq:
                per_sku_buy += 1
        self.assertEqual(per_sku_sums, 0)
        self.assertEqual(per_sku_price, 0)
        self.assertEqual(per_sku_buy, 0)
        self.assertTrue(any("cached_stock" in q["sql"].lower() and "<" in q["sql"] for q in ctx.captured_queries))


@override_settings(REQUIRE_OWNER_2FA=False, TWO_FACTOR_ENABLED=False)
class StockReportCachedQtyTests(_StockFixture, TestCase):
    """Current-qty stock reports must use cached_stock, not full ledger walks."""

    def setUp(self):
        self.base()
        self.client.force_login(self.user)

    def _ledger_scans(self, ctx):
        n = 0
        for q in ctx.captured_queries:
            if "core_stockledger" in q["sql"].lower():
                n += 1
        return n

    def test_under_and_over_skip_ledger(self):
        self._buy("80")
        with CaptureQueriesContext(connection) as ctx:
            under = self.client.get("/reports/stock-under/", {"below": "100"})
        self.assertEqual(under.status_code, 200)
        self.assertContains(under, "Copper 16 No.")
        self.assertEqual(self._ledger_scans(ctx), 0)

        with CaptureQueriesContext(connection) as ctx:
            over = self.client.get("/reports/stock-over/", {"above": "50"})
        self.assertEqual(over.status_code, 200)
        self.assertContains(over, "Copper 16 No.")
        self.assertEqual(self._ledger_scans(ctx), 0)

    def test_value_analysis_today_skips_ledger(self):
        from django.utils import timezone

        self._buy("10", "70")
        today = timezone.localdate().isoformat()
        with CaptureQueriesContext(connection) as ctx:
            r = self.client.get("/reports/stock-value/", {"as_of": today})
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "700.00")
        self.assertEqual(self._ledger_scans(ctx), 0)

    def test_cached_qty_map_matches_ledger_totals(self):
        from . import stock_reports

        self._buy("100")
        self._produce("40")
        ids = [self.raw.pk, self.fg.pk]
        cached = stock_reports._cached_qty_map(ids)
        ledger, _, _ = stock_reports._qty_maps(ids)
        self.assertEqual(cached[self.raw.pk], ledger[self.raw.pk])
        self.assertEqual(cached[self.fg.pk], ledger[self.fg.pk])
