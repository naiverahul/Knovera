"""Emergency [:300] row caps (Tier 0). Most reports silent; factory_stock sets truncated."""

from datetime import timedelta
from decimal import Decimal

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .expense_models import CommissionEntry, SalesPerson
from .factory_stock import _collect, build
from .models import (
    Bill,
    CompanyProfile,
    EntryMode,
    Party,
    PartyVoucher,
    Product,
    StockLedger,
    Unit,
)


@override_settings(REQUIRE_OWNER_2FA=False, TWO_FACTOR_ENABLED=False)
class EmergencyRowCapTests(TestCase):
    def setUp(self):
        Unit.ensure_standards()
        self.nos = Unit.objects.get(code="NOS")
        CompanyProfile.objects.create(
            name="ORFLAX", gstin="27AAAAA0000A1Z5", state_code="27", fy_start_month=4,
        )
        self.user = User.objects.create_user("cap-owner", password="x", is_superuser=True)
        self.client.force_login(self.user)
        self.party = Party.objects.create(name="Cap Party", state_code="27")
        self.today = timezone.localdate()

    def test_stock_ledger_all_sku_capped_at_300(self):
        products = Product.objects.bulk_create([
            Product(name=f"Cap SKU {i}", code=f"ZCAP{i:08d}", unit=self.nos, sale_rate=Decimal("1"))
            for i in range(301)
        ])
        StockLedger.objects.bulk_create([
            StockLedger(
                product=p, delta_units=Decimal("1"),
                reason=StockLedger.Reason.ADJUSTMENT, entry_mode=EntryMode.MANUAL,
            )
            for p in products
        ])
        self.assertGreaterEqual(Product.objects.filter(is_active=True).count(), 301)
        r = self.client.get(reverse("report-stock-ledger"))
        self.assertEqual(r.status_code, 200)
        self.assertLessEqual(len(r.context["ledgers"]), 300)

    def test_factory_stock_collect_caps_ledger_rows_at_300(self):
        product = Product.objects.create(name="Cap RM", code="ZCAPRM0001", unit=self.nos)
        StockLedger.objects.bulk_create([
            StockLedger(
                product=product, delta_units=Decimal("1"),
                reason=StockLedger.Reason.ADJUSTMENT, entry_mode=EntryMode.MANUAL,
            )
            for _ in range(301)
        ])
        _opening, _period, _wastage, closing, truncated = _collect(
            [product], self.today, self.today,
        )
        self.assertTrue(truncated)
        self.assertEqual(closing[product.pk], Decimal("300"))

    def test_factory_stock_collect_keeps_newest_rows(self):
        product = Product.objects.create(name="Cap RM New", code="ZCAPRM0002", unit=self.nos)
        old = StockLedger.objects.create(
            product=product, delta_units=Decimal("1000"),
            reason=StockLedger.Reason.ADJUSTMENT, entry_mode=EntryMode.MANUAL,
        )
        StockLedger.objects.filter(pk=old.pk).update(
            created_at=timezone.now() - timedelta(days=10),
        )
        StockLedger.objects.bulk_create([
            StockLedger(
                product=product, delta_units=Decimal("1"),
                reason=StockLedger.Reason.ADJUSTMENT, entry_mode=EntryMode.MANUAL,
            )
            for _ in range(301)
        ])
        opening, _period, _wastage, closing, truncated = _collect(
            [product], self.today, self.today,
        )
        self.assertTrue(truncated)
        self.assertEqual(opening[product.pk], Decimal("0"))
        self.assertEqual(closing[product.pk], Decimal("300"))

    def test_factory_stock_collect_truncated_false_under_cap(self):
        product = Product.objects.create(name="Cap RM Few", code="ZCAPRM0003", unit=self.nos)
        StockLedger.objects.create(
            product=product, delta_units=Decimal("5"),
            reason=StockLedger.Reason.ADJUSTMENT, entry_mode=EntryMode.MANUAL,
        )
        _opening, _period, _wastage, closing, truncated = _collect(
            [product], self.today, self.today,
        )
        self.assertFalse(truncated)
        self.assertEqual(closing[product.pk], Decimal("5"))

    def test_factory_stock_build_exposes_truncated(self):
        product = Product.objects.create(name="Cap RM Dash", code="ZCAPRM0004", unit=self.nos)
        StockLedger.objects.bulk_create([
            StockLedger(
                product=product, delta_units=Decimal("1"),
                reason=StockLedger.Reason.ADJUSTMENT, entry_mode=EntryMode.MANUAL,
            )
            for _ in range(301)
        ])
        dash = build(self.today, self.today, include_previous=False)
        self.assertTrue(dash["truncated"])
        r = self.client.get(reverse("factory-stock"), {"range": "today"})
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.context["dash"]["truncated"])
        self.assertContains(r, "most recent 300 ledger rows")

    def test_ar_customer_ledger_rows_capped_at_300(self):
        Bill.objects.bulk_create([
            Bill(
                party=self.party,
                bill_no=f"26-27/{i:06d}",
                bill_uid=f"SB{i:08d}",
                bill_date=self.today,
                grand_total=Decimal("10"),
            )
            for i in range(301)
        ])
        r = self.client.get(reverse("report-customer-ledger"), {"party": self.party.pk})
        self.assertEqual(r.status_code, 200)
        ledger = r.context["ledger"]
        self.assertIsNotNone(ledger)
        self.assertLessEqual(len(ledger["rows"]), 300)
        self.assertEqual(Bill.objects.filter(party=self.party).count(), 301)

    def test_salesman_commission_entries_capped_at_300(self):
        sp = SalesPerson.objects.create(name="Cap SP", commission_rate=Decimal("1"))
        CommissionEntry.objects.bulk_create([
            CommissionEntry(
                salesperson=sp,
                sale_date=self.today,
                sale_amount=Decimal("100"),
                commission_amount=Decimal("1"),
                entry_no=f"COMCAP{i:04d}",
            )
            for i in range(301)
        ])
        r = self.client.get(reverse("report-salesman-commission"))
        self.assertEqual(r.status_code, 200)
        self.assertLessEqual(len(r.context["entries"]), 300)
        self.assertEqual(CommissionEntry.objects.count(), 301)

    def test_voucher_list_omitted_dates_capped_at_300(self):
        PartyVoucher.objects.bulk_create([
            PartyVoucher(
                voucher_type=PartyVoucher.Type.RECEIPT,
                voucher_no=f"RCTCAP{i:04d}",
                party=self.party,
                amount=Decimal("1.00"),
                voucher_date=self.today,
            )
            for i in range(301)
        ])
        r = self.client.get(reverse("voucher-list", args=["receipt"]))
        self.assertEqual(r.status_code, 200)
        self.assertLessEqual(len(list(r.context["vouchers"])), 300)
        self.assertEqual(PartyVoucher.objects.filter(voucher_type="receipt").count(), 301)
        dated = self.client.get(
            reverse("voucher-list", args=["receipt"]),
            {"from": self.today.isoformat(), "to": self.today.isoformat()},
        )
        self.assertEqual(dated.status_code, 200)
        self.assertEqual(len(list(dated.context["vouchers"])), 301)
