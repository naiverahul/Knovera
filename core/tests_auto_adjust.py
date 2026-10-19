from datetime import timedelta
from decimal import Decimal

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.utils import timezone

from . import auto_adjust
from .management.commands.migrate_mdb import bank_mode, parse_money_particulars
from .models import (
    OPENING_ADJUST_NO, Bill, CompanyProfile, Party, PartyVoucher, PartyVoucherBillAdjust,
    PartyVoucherLine, Purchase, Unit,
)


def receipt(party, amount, days_ago=0, vtype=PartyVoucher.Type.RECEIPT):
    v = PartyVoucher.objects.create(
        party=party, voucher_type=vtype, amount=Decimal(amount),
        voucher_date=timezone.localdate() - timedelta(days=days_ago),
    )
    PartyVoucherLine.objects.create(voucher=v, party=party, amount=Decimal(amount))
    return v


def due_map(party):
    return {row["bill_no"]: row["due_amt"] for row in party.outstanding_bills()}


@override_settings(REQUIRE_OWNER_2FA=False)
class AutoAdjustTests(TestCase):
    def setUp(self):
        Unit.ensure_standards()
        CompanyProfile.objects.create(name="ORFLAX", state_code="27")
        self.today = timezone.localdate()
        self.cust = Party.objects.create(
            name="VKG GRG", party_type="customer", state_code="27",
            opening_amount=Decimal("500"), opening_side="Dr",
        )
        self.old = Bill.objects.create(
            party=self.cust, bill_date=self.today - timedelta(days=40), grand_total=Decimal("1000.00"),
        )
        self.fresh = Bill.objects.create(
            party=self.cust, bill_date=self.today - timedelta(days=5), grand_total=Decimal("400.00"),
        )

    def test_on_account_receipt_clears_opening_then_oldest_bill(self):
        receipt(self.cust, "1200")
        auto_adjust.rebuild_party(self.cust.pk)
        due = due_map(self.cust)
        self.assertNotIn(OPENING_ADJUST_NO, due)
        self.assertEqual(due[self.old.bill_no], Decimal("300.00"))
        self.assertEqual(due[self.fresh.bill_no], Decimal("400.00"))
        self.assertTrue(PartyVoucherBillAdjust.objects.filter(is_auto=True).exists())

    def test_rebuild_is_idempotent_and_keeps_manual_rows(self):
        v = receipt(self.cust, "500")
        PartyVoucherBillAdjust.objects.create(
            voucher=v, bill=self.fresh, bill_no=self.fresh.bill_no, adjust_amt=Decimal("400"),
        )
        auto_adjust.rebuild_party(self.cust.pk)
        auto_adjust.rebuild_party(self.cust.pk)
        due = due_map(self.cust)
        self.assertNotIn(self.fresh.bill_no, due)
        self.assertEqual(due[OPENING_ADJUST_NO], Decimal("400.00"))
        self.assertEqual(v.bill_adjusts.filter(is_auto=False).count(), 1)
        self.assertEqual(v.bill_adjusts.filter(is_auto=True).count(), 1)
        v.refresh_from_db()
        self.assertIn(self.fresh.bill_no, v.against)

    def test_older_voucher_takes_older_dues(self):
        late = receipt(self.cust, "400", days_ago=1)
        early = receipt(self.cust, "500", days_ago=30)
        auto_adjust.rebuild_party(self.cust.pk)
        self.assertEqual(early.bill_adjusts.get().bill_no, OPENING_ADJUST_NO)
        self.assertEqual(late.bill_adjusts.get().bill_id, self.old.pk)

    def test_advance_settles_bill_created_later(self):
        receipt(self.cust, "3000")
        auto_adjust.rebuild_party(self.cust.pk)
        with self.captureOnCommitCallbacks(execute=True):
            new = Bill.objects.create(party=self.cust, bill_date=self.today, grand_total=Decimal("600.00"))
        self.assertNotIn(new.bill_no, due_map(self.cust))

    def test_deleted_bill_frees_money_for_next_bill(self):
        receipt(self.cust, "1900")
        auto_adjust.rebuild_party(self.cust.pk)
        self.assertEqual(due_map(self.cust), {})
        with self.captureOnCommitCallbacks(execute=True):
            self.fresh.delete()
        self.assertFalse(PartyVoucherBillAdjust.objects.filter(bill__isnull=True, bill_no=self.fresh.bill_no).exists())
        with self.captureOnCommitCallbacks(execute=True):
            new = Bill.objects.create(party=self.cust, bill_date=self.today, grand_total=Decimal("400.00"))
        self.assertNotIn(new.bill_no, due_map(self.cust))

    def test_payment_settles_purchases_not_bills(self):
        sup = Party.objects.create(name="AMT 16 NO.", party_type="both", state_code="27")
        pur = Purchase.objects.create(
            party=sup, purchase_date=self.today - timedelta(days=3), grand_total=Decimal("700.00"),
        )
        bill = Bill.objects.create(party=sup, bill_date=self.today, grand_total=Decimal("100.00"))
        receipt(sup, "300", vtype=PartyVoucher.Type.PAYMENT)
        auto_adjust.rebuild_party(sup.pk)
        due = due_map(sup)
        self.assertEqual(due[pur.purchase_no], Decimal("400.00"))
        self.assertEqual(due[bill.bill_no], Decimal("100.00"))

    def test_unlinked_debit_note_settles_oldest_purchase(self):
        sup = Party.objects.create(name="MHT 16 NO.", party_type="supplier", state_code="27")
        p1 = Purchase.objects.create(party=sup, purchase_date=self.today - timedelta(days=9), grand_total=Decimal("500"))
        p2 = Purchase.objects.create(party=sup, purchase_date=self.today - timedelta(days=2), grand_total=Decimal("800"))
        Purchase.objects.create(
            party=sup, purchase_date=self.today, doc_type=Purchase.DocType.DEBIT_NO_INV, grand_total=Decimal("600"),
        )
        receipt(sup, "500", vtype=PartyVoucher.Type.PAYMENT)
        auto_adjust.rebuild_party(sup.pk)
        auto_adjust.rebuild_party(sup.pk)
        due = due_map(sup)
        self.assertNotIn(p1.purchase_no, due)
        self.assertEqual(due[p2.purchase_no], Decimal("200.00"))

    def test_unlinked_credit_note_settles_opening_then_bills(self):
        Bill.objects.create(
            party=self.cust, bill_date=self.today, doc_type=Bill.DocType.CREDIT_NO_INV, grand_total=Decimal("700"),
        )
        due = due_map(self.cust)
        self.assertNotIn(OPENING_ADJUST_NO, due)
        self.assertEqual(due[self.old.bill_no], Decimal("800.00"))

    def test_over_adjusted_bill_is_trimmed_and_money_flows_on(self):
        v = receipt(self.cust, "1500")
        PartyVoucherBillAdjust.objects.create(
            voucher=v, bill=self.old, bill_no=self.old.bill_no, adjust_amt=Decimal("1500"),
        )
        stats = auto_adjust.rebuild_party(self.cust.pk)
        self.assertEqual(stats["trimmed"], Decimal("500"))
        self.assertEqual(v.bill_adjusts.get(is_auto=False).adjust_amt, Decimal("1000"))
        due = due_map(self.cust)
        self.assertNotIn(OPENING_ADJUST_NO, due)
        self.assertNotIn(self.old.bill_no, due)
        self.assertEqual(due[self.fresh.bill_no], Decimal("400.00"))

    def test_header_only_mobile_voucher_is_allocated(self):
        PartyVoucher.objects.create(party=self.cust, voucher_type="receipt", amount=Decimal("600"))
        auto_adjust.rebuild_party(self.cust.pk)
        self.assertEqual(due_map(self.cust)[self.old.bill_no], Decimal("900.00"))

    def test_backfill_command_dry_run_then_apply(self):
        from django.core.management import call_command

        receipt(self.cust, "1200")
        call_command("auto_adjust_bills", stdout=open("/dev/null", "w"))
        self.assertFalse(PartyVoucherBillAdjust.objects.exists())
        call_command("auto_adjust_bills", "--apply", stdout=open("/dev/null", "w"))
        self.assertEqual(due_map(self.cust)[self.old.bill_no], Decimal("300.00"))


@override_settings(REQUIRE_OWNER_2FA=False)
class VoucherFormAutoAdjustTests(TestCase):
    def setUp(self):
        Unit.ensure_standards()
        CompanyProfile.objects.create(name="ORFLAX", state_code="27")
        self.today = timezone.localdate()
        self.cust = Party.objects.create(name="RCC", party_type="customer", state_code="27")
        self.old = Bill.objects.create(
            party=self.cust, bill_date=self.today - timedelta(days=9), grand_total=Decimal("1000.00"),
        )
        self.fresh = Bill.objects.create(
            party=self.cust, bill_date=self.today - timedelta(days=2), grand_total=Decimal("400.00"),
        )
        user = User.objects.create_user("owner", password="x", is_superuser=True)
        self.client.force_login(user)

    def payload(self, amount, adjusts=()):
        data = {
            "voucher_date": self.today.isoformat(), "amount": amount, "deposit": "cash", "mode": "cash",
            "note": "", "party": str(self.cust.pk),
            "lines-TOTAL_FORMS": "1", "lines-INITIAL_FORMS": "0",
            "lines-MIN_NUM_FORMS": "0", "lines-MAX_NUM_FORMS": "1000",
            "lines-0-account_key": f"party:{self.cust.pk}", "lines-0-amount": amount,
            "lines-0-narration": "", "lines-0-sort_order": "0",
            "adjusts-TOTAL_FORMS": str(len(adjusts)), "adjusts-INITIAL_FORMS": "0",
            "adjusts-MIN_NUM_FORMS": "0", "adjusts-MAX_NUM_FORMS": "1000",
        }
        for i, (bill, amt, auto) in enumerate(adjusts):
            data.update({
                f"adjusts-{i}-bill": str(bill.pk), f"adjusts-{i}-purchase": "",
                f"adjusts-{i}-bill_no": bill.bill_no, f"adjusts-{i}-bill_date": bill.bill_date.isoformat(),
                f"adjusts-{i}-bill_amt": str(bill.grand_total), f"adjusts-{i}-due_amt": str(bill.grand_total),
                f"adjusts-{i}-adjust_amt": amt, f"adjusts-{i}-through": "",
                f"adjusts-{i}-is_auto": "true" if auto else "false",
            })
        return data

    def test_save_without_adjusts_auto_settles_oldest(self):
        r = self.client.post("/vouchers/receipt/new/", self.payload("1200"))
        self.assertEqual(r.status_code, 302)
        due = due_map(self.cust)
        self.assertNotIn(self.old.bill_no, due)
        self.assertEqual(due[self.fresh.bill_no], Decimal("200.00"))

    def test_manual_override_kept_rest_flows_fifo(self):
        r = self.client.post("/vouchers/receipt/new/", self.payload("500", [
            (self.fresh, "400", False), (self.old, "100", True),
        ]))
        self.assertEqual(r.status_code, 302)
        v = PartyVoucher.objects.get()
        self.assertEqual(v.bill_adjusts.get(is_auto=False).bill_id, self.fresh.pk)
        self.assertEqual(v.bill_adjusts.get(is_auto=True).bill_id, self.old.pk)
        self.assertEqual(due_map(self.cust)[self.old.bill_no], Decimal("900.00"))

    def test_edit_grid_returns_bills_this_voucher_fully_settled(self):
        self.client.post("/vouchers/receipt/new/", self.payload("1200"))
        v = PartyVoucher.objects.get()
        rows = self.client.get(f"/api/receipt/bills/{self.cust.pk}/?voucher={v.pk}").json()["bills"]
        due = {r["bill_no"]: r["due_amt"] for r in rows}
        self.assertEqual(due[self.old.bill_no], "1000.00")
        self.assertEqual(due[self.fresh.bill_no], "400.00")
        self.assertTrue(all(r["side"] == "bill" for r in rows))

    def test_delete_voucher_reopens_bills(self):
        self.client.post("/vouchers/receipt/new/", self.payload("1200"))
        v = PartyVoucher.objects.get()
        self.client.post(f"/vouchers/receipt/{v.pk}/delete/")
        self.assertEqual(due_map(self.cust)[self.old.bill_no], Decimal("1000.00"))


class CashBalanceTests(TestCase):
    def test_opening_cash_and_date(self):
        company = CompanyProfile.objects.create(name="ORFLAX")
        today = timezone.localdate()
        PartyVoucher.objects.create(
            voucher_type="payment", amount=Decimal("20000000"), voucher_date=today - timedelta(days=90),
        )
        PartyVoucher.objects.create(voucher_type="receipt", amount=Decimal("1000"), voucher_date=today)
        self.assertEqual(PartyVoucher.cash_balance(), Decimal("-19999000.00"))
        company.cash_opening_balance = Decimal("50000")
        company.cash_opening_date = today - timedelta(days=1)
        company.save()
        self.assertEqual(PartyVoucher.cash_balance(), Decimal("51000.00"))

    def test_import_reads_bank_wording(self):
        self.assertEqual(parse_money_particulars("NEFT UTR 1234 Against Bill Nos: 26-27/1")["deposit"], "bank")
        self.assertEqual(bank_mode("paid by UPI"), "upi")
        self.assertEqual(bank_mode("RTGS"), "neft")
        self.assertEqual(bank_mode("UTR991"), "neft")
        self.assertEqual(bank_mode("BANKE BIHARI"), "")
        self.assertEqual(bank_mode("cash paid to driver"), "")
        self.assertEqual(parse_money_particulars("CHQ NO. 445 Against Bill Nos: 5")["mode"], "cheque")
