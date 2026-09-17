"""Report engine tests: TOON budgets, high-volume rejection, mobile JSON unchanged."""

from __future__ import annotations

import json
from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth.models import User
from django.test import Client, TestCase, override_settings
from django.utils import timezone

from core.chat import tools
from core.models import Bill, EntryMode, Party, ProductionEntry, Product, StockLedger, Unit
from core.report_engine.engine import ROWS_CHAR_CAP, SUMMARY_CHAR_CAP, run_report
from core.report_engine.manifest import build_manifest, list_reports_summary, write_manifest
from core.report_engine.registry import REPORTS


@override_settings(TWO_FACTOR_ENABLED=False)
class ReportEngineTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user("re_owner", password="x", is_superuser=True)
        self.nos, _ = Unit.objects.get_or_create(code="NOS", defaults={"name": "Nos"})
        self.today = timezone.localdate()

    def test_manifest_matches_registry(self):
        summary = {r["report_id"] for r in list_reports_summary()}
        manifest = {r["report_id"] for r in build_manifest()}
        self.assertEqual(summary, set(REPORTS.keys()))
        self.assertEqual(manifest, set(REPORTS.keys()))
        path = write_manifest()
        disk = {r["report_id"] for r in json.loads(path.read_text())}
        self.assertEqual(disk, set(REPORTS.keys()))

    def test_production_summary_under_budget(self):
        ProductionEntry.objects.create(entry_date=date(2026, 9, 16), remarks="batch")
        text = run_report(
            "production_entries",
            {"from": "2026-09-16", "to": "2026-09-16"},
            mode="summary",
            user=self.owner,
        )
        self.assertIsInstance(text, str)
        self.assertLessEqual(len(text), SUMMARY_CHAR_CAP)
        self.assertIn("total_count", text)
        self.assertIn("mode: summary", text)

    def test_production_rows_toon_tabular(self):
        ProductionEntry.objects.create(entry_date=date(2026, 9, 16), remarks="batch")
        text = run_report(
            "production_entries",
            {"from": "2026-09-16", "to": "2026-09-16", "limit": 20},
            mode="rows",
            user=self.owner,
        )
        self.assertIn("rows[", text)
        self.assertLessEqual(len(text), ROWS_CHAR_CAP)
        self.assertIn("batch", text)

    def test_stock_rows_rejected_without_narrowing(self):
        text = run_report("mobile_stock", {}, mode="rows", user=self.owner)
        self.assertIn("ok: false", text)
        self.assertIn("narrowing", text.lower())

    def test_party_ledger_rows_rejected_without_dates(self):
        party = Party.objects.create(name="Ledger Co", party_type="customer", code="LC1")
        text = run_report(
            "mobile_party_ledger",
            {"pk": party.pk},
            mode="rows",
            user=self.owner,
        )
        self.assertIn("ok: false", text)

    def test_list_reports_tool_returns_toon(self):
        out = tools.execute(self.owner, "list_reports", {})
        self.assertIsInstance(out, str)
        self.assertIn("report_id", out)
        self.assertIn("production_entries", out)
        self.assertIn("stock_day_book", out)
        self.assertIn("stock_ledger", out)
        self.assertIn("desktop_paths", out)
        self.assertIn("/reports/stock-ledger/", out)

    def test_stock_ledger_requires_product_and_dates(self):
        text = run_report("stock_ledger", {}, mode="summary", user=self.owner)
        compact = text.replace(" ", "")
        self.assertIn("ok:false", compact)
        self.assertIn("product_id", text)

    def test_stock_day_book_requires_dates(self):
        text = run_report("stock_day_book", {}, mode="summary", user=self.owner)
        compact = text.replace(" ", "")
        self.assertIn("ok:false", compact)
        self.assertIn("from", text)

    def test_stock_day_book_rejects_wide_window(self):
        text = run_report(
            "stock_day_book",
            {"from": "2026-01-01", "to": "2026-09-01"},
            mode="summary",
            user=self.owner,
        )
        compact = text.replace(" ", "")
        self.assertIn("ok:false", compact)
        self.assertIn("14", text)

    def test_stock_day_book_summary_last_three_days(self):
        product = Product.objects.create(
            name="Day Book Wire", unit=self.nos, sale_rate=Decimal("10"),
            gst_percent=Decimal("18"),
        )
        StockLedger.objects.create(
            product=product, delta_units=Decimal("5"),
            reason=StockLedger.Reason.ADJUSTMENT, entry_mode=EntryMode.MANUAL,
        )
        start = self.today - timedelta(days=2)
        text = run_report(
            "stock_day_book",
            {"from": start.isoformat(), "to": self.today.isoformat()},
            mode="summary",
            user=self.owner,
        )
        self.assertIn("stock_day_book", text)
        self.assertIn("mode: summary", text)
        self.assertNotIn("ok: false", text)
        self.assertIn("move_count", text)

    def test_stock_ledger_summary_one_product(self):
        product = Product.objects.create(
            name="Ledger Coil", unit=self.nos, sale_rate=Decimal("10"),
            gst_percent=Decimal("18"),
        )
        StockLedger.objects.create(
            product=product, delta_units=Decimal("8"),
            reason=StockLedger.Reason.ADJUSTMENT, entry_mode=EntryMode.MANUAL,
        )
        text = run_report(
            "stock_ledger",
            {
                "pk": product.pk,
                "from": self.today.isoformat(),
                "to": self.today.isoformat(),
            },
            mode="summary",
            user=self.owner,
        )
        self.assertIn("stock_ledger", text)
        self.assertIn("Ledger Coil", text)
        self.assertNotIn("ok: false", text)

    def test_mobile_production_json_unchanged_shape(self):
        ProductionEntry.objects.create(entry_date=self.today, remarks="mobile json")
        c = Client()
        c.force_login(self.owner)
        r = c.get("/api/mobile/production/", {"date": self.today.isoformat()})
        self.assertEqual(r.status_code, 200, r.content[:500])
        body = r.json()
        self.assertTrue(body.get("ok"))
        self.assertIn("entries", body)
        self.assertIn("page", body)
        self.assertIn("limit", body)
        remarks = [e.get("remarks") for e in body["entries"]]
        self.assertIn("mobile json", remarks)

    def test_json_vs_toon_char_savings_production(self):
        for i in range(12):
            ProductionEntry.objects.create(
                entry_date=self.today, remarks=f"row-{i}-production-entry",
            )
        json_out = tools.execute(self.owner, "call_app", {
            "path": "/api/mobile/production/",
            "query": {"date": self.today.isoformat(), "limit": "30"},
        })
        json_text = json.dumps(json_out, default=str)
        toon_text = run_report(
            "production_entries",
            {"date": self.today.isoformat()},
            mode="summary",
            user=self.owner,
        )
        self.assertLess(len(toon_text), len(json_text))
        savings_pct = 100 * (1 - len(toon_text) / max(len(json_text), 1))
        self.assertGreater(savings_pct, 5)
        print(f"\nproduction savings: JSON {len(json_text)} → TOON {len(toon_text)} ({savings_pct:.0f}%)")

    def test_json_vs_toon_char_savings_bills(self):
        party = Party.objects.create(name="Bill Party", party_type="customer", code="BP1")
        for i in range(8):
            Bill.objects.create(
                party=party,
                bill_date=self.today,
                bill_no=f"B-{1000 + i}",
                grand_total=Decimal("1000"),
            )
        json_out = tools.execute(self.owner, "call_app", {
            "path": "/api/mobile/bills/",
            "query": {"date": self.today.isoformat(), "limit": "30"},
        })
        json_text = json.dumps(json_out, default=str)
        toon_text = run_report(
            "mobile_bills",
            {"date": self.today.isoformat()},
            mode="summary",
            user=self.owner,
        )
        self.assertLess(len(toon_text), len(json_text))
        savings_pct = 100 * (1 - len(toon_text) / max(len(json_text), 1))
        self.assertGreater(savings_pct, 5)
        print(f"\nbills savings: JSON {len(json_text)} → TOON {len(toon_text)} ({savings_pct:.0f}%)")
