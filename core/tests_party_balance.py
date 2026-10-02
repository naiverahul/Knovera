"""Write-time party balance cache matches the ledger, and list/dashboard reads stay O(1)."""

from datetime import timedelta
from decimal import Decimal

from django.contrib.auth.models import User
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from .models import (
    Bill, CompanyProfile, Party, PartyBalanceSnapshot, PartyVoucher, PartyVoucherLine,
    Product, Purchase, Unit,
)
from .party_balance import ar_ap_totals, balances_as_of, movement_sum


@override_settings(REQUIRE_OWNER_2FA=False, TWO_FACTOR_ENABLED=False)
class PartyCachedBalanceTests(TestCase):
    def setUp(self):
        Unit.ensure_standards()
        self.nos = Unit.objects.get(code="NOS")
        CompanyProfile.objects.create(name="ORFLAX", gstin="27AAAAA0000A1Z5", state_code="27")
        self.today = timezone.localdate()
        self.customer = Party.objects.create(
            name="Cache Buyer", party_type="customer", state_code="27",
            opening_amount=Decimal("1000.00"), opening_side="Dr",
        )
        self.supplier = Party.objects.create(
            name="Cache Seller", party_type="supplier", state_code="27",
        )
        self.other = Party.objects.create(
            name="Other Buyer", party_type="customer", state_code="27",
        )
        self.product = Product.objects.create(
            name="Sheet", unit=self.nos, sale_rate=Decimal("100"), gst_percent=Decimal("18"),
        )
        self.user = User.objects.create_user("bal", password="x", is_superuser=True)
        self.client.force_login(self.user)

    def _closing(self, party):
        rows = party.ledger_rows()
        return rows[-1]["balance"] if rows else party.opening_balance

    def test_new_party_cache_equals_opening(self):
        self.assertEqual(self.customer.cached_balance, Decimal("1000.00"))
        self.assertEqual(self.customer.current_balance, Decimal("1000.00"))
        self.assertEqual(self.customer.current_balance, self._closing(self.customer))

    def test_sales_invoice_and_receipt_match_ledger(self):
        bill = Bill.objects.create(
            party=self.customer, grand_total=Decimal("250.00"), bill_date=self.today,
        )
        self.assertEqual(self.customer.current_balance, self._closing(self.customer))
        self.assertEqual(self.customer.current_balance, Decimal("1250.00"))
        PartyVoucher.objects.create(
            party=self.customer, voucher_type=PartyVoucher.Type.RECEIPT,
            amount=Decimal("200.00"), voucher_date=self.today,
        )
        self.assertEqual(self.customer.current_balance, Decimal("1050.00"))
        self.assertEqual(self.customer.current_balance, self._closing(self.customer))
        bill.delete()
        self.assertEqual(self.customer.current_balance, Decimal("800.00"))
        self.assertEqual(self.customer.current_balance, self._closing(self.customer))

    def test_credit_note_and_purchase_signs(self):
        Bill.objects.create(
            party=self.customer, grand_total=Decimal("400.00"), bill_date=self.today,
        )
        Bill.objects.create(
            party=self.customer, grand_total=Decimal("50.00"), bill_date=self.today,
            doc_type=Bill.DocType.CREDIT_NOTE,
        )
        Purchase.objects.create(
            party=self.supplier, grand_total=Decimal("80.00"), purchase_date=self.today,
        )
        Purchase.objects.create(
            party=self.supplier, grand_total=Decimal("10.00"), purchase_date=self.today,
            doc_type=Purchase.DocType.CHALLAN,
        )
        self.assertEqual(self.customer.current_balance, Decimal("1350.00"))
        self.assertEqual(self.supplier.current_balance, Decimal("-80.00"))
        self.assertEqual(self.customer.current_balance, self._closing(self.customer))
        self.assertEqual(self.supplier.current_balance, self._closing(self.supplier))

    def test_voucher_lines_override_header(self):
        v = PartyVoucher.objects.create(
            party=self.customer, voucher_type=PartyVoucher.Type.RECEIPT,
            amount=Decimal("999.00"), voucher_date=self.today,
        )
        self.assertEqual(self.customer.current_balance, Decimal("1.00"))
        PartyVoucherLine.objects.create(voucher=v, party=self.customer, amount=Decimal("100.00"))
        self.assertEqual(self.customer.current_balance, Decimal("900.00"))
        self.assertEqual(self.customer.current_balance, self._closing(self.customer))
        PartyVoucherLine.objects.create(voucher=v, party=self.other, amount=Decimal("40.00"))
        self.assertEqual(self.customer.current_balance, Decimal("900.00"))
        self.assertEqual(self.other.current_balance, Decimal("-40.00"))
        self.assertEqual(self.other.current_balance, self._closing(self.other))

    def test_reassign_bill_updates_both_parties(self):
        bill = Bill.objects.create(
            party=self.customer, grand_total=Decimal("70.00"), bill_date=self.today,
        )
        bill.party = self.other
        bill.save()
        self.assertEqual(self.customer.current_balance, Decimal("1000.00"))
        self.assertEqual(self.other.current_balance, Decimal("70.00"))

    def test_opening_change_rebuilds_cache(self):
        Bill.objects.create(
            party=self.customer, grand_total=Decimal("10.00"), bill_date=self.today,
        )
        self.customer.opening_amount = Decimal("2000.00")
        self.customer.opening_side = Party.OpeningSide.DR
        self.customer.save()
        self.assertEqual(self.customer.current_balance, Decimal("2010.00"))
        self.assertEqual(self.customer.current_balance, self._closing(self.customer))

    def test_date_window_running_balance_matches_full_history(self):
        old = self.today - timedelta(days=40)
        Bill.objects.create(
            party=self.customer, grand_total=Decimal("100.00"), bill_date=old,
        )
        Bill.objects.create(
            party=self.customer, grand_total=Decimal("25.00"), bill_date=self.today,
        )
        date_from = self.today - timedelta(days=7)
        window = self.customer.ledger_rows(date_from=date_from, date_to=self.today)
        full = [r for r in self.customer.ledger_rows() if r["date"] >= date_from]
        self.assertEqual(len(window), 1)
        self.assertEqual(window[0]["balance"], full[0]["balance"])
        self.assertEqual(window[0]["balance"], Decimal("1125.00"))
        self.assertEqual(self.customer.balance_as_of(old), Decimal("1100.00"))

    def test_ledger_rows_limit_offset_matches_full_slice(self):
        """Paginated ledger keeps running balances; does not require full list in caller."""
        for i in range(5):
            Bill.objects.create(
                party=self.customer,
                grand_total=Decimal("10.00") + Decimal(i),
                bill_date=self.today - timedelta(days=4 - i),
            )
        full = self.customer.ledger_rows()
        self.assertEqual(self.customer.ledger_row_count(), len(full))
        page = self.customer.ledger_rows(limit=2, offset=2)
        self.assertEqual(len(page), 2)
        self.assertEqual(page[0]["balance"], full[2]["balance"])
        self.assertEqual(page[1]["balance"], full[3]["balance"])
        self.assertEqual(page[0]["debit"], full[2]["debit"])
        self.assertEqual(page[1]["obj"].pk, full[3]["obj"].pk)

    def test_ar_ap_uses_cache_not_per_party_walk(self):
        Bill.objects.create(party=self.customer, grand_total=Decimal("250.00"))
        Purchase.objects.create(party=self.supplier, grand_total=Decimal("80.00"))
        with CaptureQueriesContext(connection) as ctx:
            rec, pay = ar_ap_totals()
        self.assertEqual(rec, Decimal("1250.00"))
        self.assertEqual(pay, Decimal("80.00"))
        self.assertEqual(len(ctx.captured_queries), 1)
        r = self.client.get("/")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.context["receivables"], Decimal("1250.00"))
        self.assertEqual(r.context["payables"], Decimal("80.00"))

    def test_party_list_reads_cached_field(self):
        Bill.objects.create(party=self.customer, grand_total=Decimal("15.00"))
        with CaptureQueriesContext(connection) as ctx:
            r = self.client.get("/parties/?type=customer")
        self.assertEqual(r.status_code, 200)
        pairs = {p.pk: bal for p, bal in r.context["parties"]}
        self.assertEqual(pairs[self.customer.pk], Decimal("1015.00"))
        sql = " ".join(q["sql"] for q in ctx.captured_queries).lower()
        self.assertNotIn("core_bill", sql)
        self.assertNotIn("core_purchase", sql)
        self.assertNotIn("core_partyvoucher", sql)

    def test_party_ledger_page_shows_brought_forward(self):
        old = self.today - timedelta(days=40)
        Bill.objects.create(
            party=self.customer, grand_total=Decimal("100.00"), bill_date=old,
        )
        date_from = self.today - timedelta(days=7)
        r = self.client.get(
            f"/parties/{self.customer.pk}/ledger/",
            {"from": date_from.isoformat(), "to": self.today.isoformat()},
        )
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.context["opening"], Decimal("1100.00"))
        self.assertEqual(r.context["closing"], Decimal("1100.00"))
        self.assertContains(r, "1,100.00")

    def test_snapshot_invalidated_on_historical_write(self):
        old = self.today - timedelta(days=20)
        Bill.objects.create(party=self.customer, grand_total=Decimal("30.00"), bill_date=old)
        self.customer.balance_as_of(old)
        PartyBalanceSnapshot.objects.update_or_create(
            party=self.customer, as_of=old, defaults={"balance": Decimal("1030.00")},
        )
        Bill.objects.create(
            party=self.customer, grand_total=Decimal("5.00"),
            bill_date=old - timedelta(days=1),
        )
        # Older bill must drop snapshots on/after its date so as-of(old) is rebuilt.
        rebuilt = self.customer.balance_as_of(old)
        self.assertEqual(rebuilt, Decimal("1035.00"))
        self.assertEqual(movement_sum(self.customer.pk), Decimal("35.00"))

    def test_outstanding_index_is_party_balance_left(self):
        """Index Outstanding is the ledger balance, not open-invoice totals.

        Opening and an unallocated receipt stay in the party balance. Invoice
        outstanding would drop both.
        """
        Bill.objects.create(
            party=self.customer, grand_total=Decimal("250.00"), bill_date=self.today,
        )
        PartyVoucher.objects.create(
            party=self.customer, voucher_type=PartyVoucher.Type.RECEIPT,
            amount=Decimal("200.00"), voucher_date=self.today,
        )
        Purchase.objects.create(
            party=self.supplier, grand_total=Decimal("80.00"), purchase_date=self.today,
        )
        PartyVoucher.objects.create(
            party=self.supplier, voucher_type=PartyVoucher.Type.PAYMENT,
            amount=Decimal("30.00"), voucher_date=self.today,
        )

        cust = self.client.get("/reports/customer-ledger/")
        self.assertEqual(cust.status_code, 200)
        rows = {row["party"].pk: row["balance"] for row in cust.context["index_rows"]}
        self.assertEqual(rows[self.customer.pk], Decimal("1050.00"))
        self.assertContains(cust, "1,050.00")
        self.assertContains(cust, "Dr")
        opened = self.client.get("/reports/customer-ledger/", {"party": self.customer.pk})
        self.assertEqual(opened.context["ledger"]["closing"], rows[self.customer.pk])

        sup = self.client.get("/reports/supplier-ledger/")
        srows = {row["party"].pk: row["balance"] for row in sup.context["index_rows"]}
        self.assertEqual(srows[self.supplier.pk], Decimal("-50.00"))
        self.assertContains(sup, "Cr")
        opened_s = self.client.get("/reports/supplier-ledger/", {"party": self.supplier.pk})
        self.assertEqual(opened_s.context["ledger"]["closing"], srows[self.supplier.pk])

        with CaptureQueriesContext(connection) as ctx:
            self.client.get("/reports/customer-ledger/")
        sql = " ".join(q["sql"] for q in ctx.captured_queries).lower()
        self.assertNotIn("core_bill", sql)
        self.assertNotIn("core_purchase", sql)

    def test_outstanding_index_as_of_past_matches_ledger(self):
        old = self.today - timedelta(days=12)
        Bill.objects.create(
            party=self.customer, grand_total=Decimal("40.00"), bill_date=old,
        )
        Bill.objects.create(
            party=self.customer, grand_total=Decimal("9.00"), bill_date=self.today,
        )
        voucher = PartyVoucher.objects.create(
            party=self.supplier, voucher_type=PartyVoucher.Type.PAYMENT,
            amount=Decimal("999.00"), voucher_date=old,
        )
        PartyVoucherLine.objects.create(voucher=voucher, party=self.supplier, amount=Decimal("15.00"))
        PartyVoucherLine.objects.create(voucher=voucher, party=self.other, amount=Decimal("4.00"))
        got = balances_as_of([self.customer.pk, self.supplier.pk, self.other.pk], old)
        for party in (self.customer, self.supplier, self.other):
            self.assertEqual(got[party.pk], party.balance_as_of(old))

        page = self.client.get(
            "/reports/customer-ledger/",
            {"from": old.isoformat(), "to": old.isoformat()},
        )
        rows = {row["party"].pk: row["balance"] for row in page.context["index_rows"]}
        self.assertEqual(rows[self.customer.pk], Decimal("1040.00"))
        opened = self.client.get(
            "/reports/customer-ledger/",
            {"party": self.customer.pk, "from": old.isoformat(), "to": old.isoformat()},
        )
        self.assertEqual(opened.context["ledger"]["closing"], Decimal("1040.00"))
