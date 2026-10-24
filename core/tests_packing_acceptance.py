"""Phase 0-7 packing acceptance flow: qty and actual weight stay independent."""

from datetime import date
from decimal import Decimal

from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.db.models import Sum
from django.test import TestCase, override_settings
from django.urls import reverse

from .models import (
    Bill, BillLine, BillPackingLine, CompanyProfile, Dispatch, DispatchLine,
    DispatchPackingLine, PackingMaterial, PackingTransaction, Party, Product,
    ProductCategory, ProductionEntry, ProductionEntryLine, Purchase, PurchaseLine,
    StockLedger, Unit,
)
from . import returnable

D = Decimal


def _bal(material, party=None):
    """party=None → physical factory stock; party set → what they still hold."""
    qs = PackingTransaction.objects.filter(packing_material=material)
    if party is not None:
        qs = qs.filter(party=party)
    agg = qs.aggregate(q=Sum("quantity"), w=Sum("actual_weight_kg"))
    qty, wt = agg["q"] or D("0"), agg["w"] or D("0")
    return (qty, wt) if party is None else (-qty, -wt)


@override_settings(REQUIRE_OWNER_2FA=False)
class PackingAcceptanceTests(TestCase):
    def setUp(self):
        Unit.ensure_standards()
        PackingMaterial.ensure_defaults()
        CompanyProfile.objects.create(name="ORFLAX", gstin="27AAAAA0000A1Z5", state_code="27")
        self.kg = Unit.objects.get(code="KG")
        self.user = User.objects.create_user("office", password="x", is_superuser=True)
        self.client.force_login(self.user)
        self.party = Party.objects.create(
            name="Acme", party_type=Party.Type.CUSTOMER, state_code="27",
        )
        self.cat = ProductCategory.objects.create(
            name="Fin", code="fin-acc", goods_type="finished_goods",
        )
        self.prod = Product.objects.create(name="Copper 223", unit=self.kg, category=self.cat)
        self.white = PackingMaterial.objects.get(code="white")
        self.black = PackingMaterial.objects.get(code="black")

    # helpers ---------------------------------------------------------
    def _open(self, material, qty, wt):
        PackingTransaction.objects.create(
            packing_material=material, party=None, quantity=D(qty),
            actual_weight_kg=D(wt),
            transaction_type=PackingTransaction.TransactionType.OPENING,
        )

    def _slip(self, packing, units="500"):
        slip = Dispatch.objects.create(
            party=self.party, transport_name="Self", vehicle_number="MH12AB1234",
        )
        line = DispatchLine.objects.create(
            dispatch=slip, product=self.prod, units=D(units), weight_kg=D(units),
        )
        for mat, qty, wt in packing:
            DispatchPackingLine.objects.create(
                dispatch_line=line, packing_material=mat, qty=D(qty), actual_weight_kg=D(wt),
            )
        return slip

    # TEST 1 ----------------------------------------------------------
    def test_1_master_has_no_weight_field(self):
        names = {f.name for f in PackingMaterial._meta.local_fields}
        self.assertEqual(
            names, {
                "id", "code", "name", "short_label", "size", "product",
                "sort_order", "is_active",
            },
        )
        self.assertEqual(PackingMaterial.objects.filter(is_active=True).count(), 3)

    # TEST 2 ----------------------------------------------------------
    def test_2_receive_stores_entered_qty_and_weight(self):
        r = self.client.post(reverse("packaging-receive"), {
            "kind": "opening",
            "type": self.white.pk, "qty": "100", "weight": "240.0", "note": "opening",
        })
        self.assertEqual(r.status_code, 302)
        self.assertEqual(_bal(self.white), (D("100.000"), D("240.000")))
        row = PackingTransaction.objects.get()
        self.assertEqual(row.transaction_type, PackingTransaction.TransactionType.OPENING)
        self.assertIsNone(row.purchase_id)

    # TEST 3 ----------------------------------------------------------
    def test_3_dispatch_moves_qty_and_weight(self):
        self._open(self.white, "100", "240.0")
        slip = self._slip([(self.white, "10", "23.4")])
        slip.gate_scan(user=self.user)
        self.assertEqual(_bal(self.white), (D("90.000"), D("216.600")))
        self.assertEqual(_bal(self.white, self.party), (D("10.000"), D("23.400")))

    # TEST 4 ----------------------------------------------------------
    def test_4_bill_snapshots_dispatch_and_moves_nothing(self):
        self._open(self.white, "100", "240.0")
        slip = self._slip([(self.white, "10", "23.4")])
        slip.gate_scan(user=self.user)
        before = PackingTransaction.objects.count()
        bill = Bill.from_dispatch(slip, user=self.user)
        rows = list(BillPackingLine.objects.filter(bill=bill))
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0].qty, rows[0].actual_weight_kg), (D("10.000"), D("23.400")))
        self.assertEqual(PackingTransaction.objects.count(), before)
        self.assertEqual(_bal(self.white), (D("90.000"), D("216.600")))
        self.assertEqual(_bal(self.white, self.party), (D("10.000"), D("23.400")))

    # TEST 5 ----------------------------------------------------------
    def test_5_weight_never_derived_from_qty(self):
        self._open(self.white, "100", "240.0")
        for qty, wt in (("10", "23.4"), ("20", "37.6")):
            slip = self._slip([(self.white, qty, wt)])
            slip.gate_scan(user=self.user)
        self.assertEqual(_bal(self.white, self.party), (D("30.000"), D("61.000")))
        self.assertEqual(_bal(self.white), (D("70.000"), D("179.000")))

    # TEST 6 ----------------------------------------------------------
    def test_6_multiple_materials_copied_exactly(self):
        slip = self._slip([(self.white, "10", "23.4"), (self.black, "5", "11.2")])
        slip.gate_scan(user=self.user)
        bill = Bill.from_dispatch(slip, user=self.user)
        got = {
            r.packaging_type.code: (r.qty, r.actual_weight_kg)
            for r in BillPackingLine.objects.filter(bill=bill)
        }
        self.assertEqual(got, {
            "white": (D("10.000"), D("23.400")),
            "black": (D("5.000"), D("11.200")),
        })

    # TEST 7 ----------------------------------------------------------
    def test_7_production_never_touches_packing(self):
        self._open(self.white, "100", "240.0")
        entry = ProductionEntry.objects.create(entry_date=date(2026, 1, 5))
        line = ProductionEntryLine.objects.create(entry=entry, product=self.prod, qty=D("50"))
        line.post_stock()
        line.qty = D("60")
        line.save()
        self.assertEqual(_bal(self.white), (D("100.000"), D("240.000")))
        entry.delete()
        self.assertEqual(_bal(self.white), (D("100.000"), D("240.000")))

    # TEST 8 ----------------------------------------------------------
    def test_8_repeated_dispatch_sync_is_idempotent(self):
        self._open(self.white, "100", "240.0")
        slip = self._slip([(self.white, "10", "23.4")])
        slip.gate_scan(user=self.user)
        for _ in range(3):
            returnable.sync_dispatch_issue(slip, user=self.user)
        self.assertEqual(_bal(self.white), (D("90.000"), D("216.600")))
        self.assertEqual(_bal(self.white, self.party), (D("10.000"), D("23.400")))

    # TEST 9 ----------------------------------------------------------
    def test_9_repeated_bill_save_moves_nothing(self):
        self._open(self.white, "100", "240.0")
        slip = self._slip([(self.white, "10", "23.4")])
        slip.gate_scan(user=self.user)
        bill = Bill.from_dispatch(slip, user=self.user)
        for _ in range(3):
            bill.sync_returnable_packing(user=self.user)
        self.assertEqual(_bal(self.white), (D("90.000"), D("216.600")))
        self.assertEqual(_bal(self.white, self.party), (D("10.000"), D("23.400")))
        rows = list(BillPackingLine.objects.filter(bill=bill))
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0].qty, rows[0].actual_weight_kg), (D("10.000"), D("23.400")))

    # TEST 10 ---------------------------------------------------------
    def _credit_note(self, bill, units):
        note = Bill.objects.create(
            party=self.party, doc_type=Bill.DocType.CREDIT_NOTE,
            against_bill=bill, created_by=self.user,
        )
        BillLine.objects.create(
            bill=note, product=self.prod, description=self.prod.name,
            units=D(units), rate=D("100"),
        )
        return note

    def test_10_credit_note_returns_packing_once(self):
        self._open(self.white, "100", "240.0")
        slip = self._slip([(self.white, "10", "23.4")])
        slip.gate_scan(user=self.user)
        bill = Bill.from_dispatch(slip, user=self.user)
        note = self._credit_note(bill, "500")
        for _ in range(3):
            note.sync_return_stock(user=self.user)
        self.assertEqual(_bal(self.white), (D("100.000"), D("240.000")))
        self.assertEqual(_bal(self.white, self.party), (D("0.000"), D("0.000")))

    def test_10b_credit_note_survives_later_dispatch_sync(self):
        self._open(self.white, "100", "240.0")
        slip = self._slip([(self.white, "10", "23.4")])
        slip.gate_scan(user=self.user)
        bill = Bill.from_dispatch(slip, user=self.user)
        note = self._credit_note(bill, "500")
        note.sync_return_stock(user=self.user)
        returnable.sync_dispatch_issue(slip, user=self.user)
        self.assertEqual(_bal(self.white, self.party), (D("0.000"), D("0.000")))
        self.assertEqual(_bal(self.white), (D("100.000"), D("240.000")))

    def test_10c_bill_delete_reverses_packing_once(self):
        self._open(self.white, "100", "240.0")
        slip = self._slip([(self.white, "10", "23.4")])
        slip.gate_scan(user=self.user)
        bill = Bill.from_dispatch(slip, user=self.user)
        bill.delete()
        self.assertEqual(_bal(self.white), (D("100.000"), D("240.000")))
        self.assertEqual(_bal(self.white, self.party), (D("0.000"), D("0.000")))
        self.assertFalse(BillPackingLine.objects.exists())

    def test_10d_partial_credit_note_prorates_qty_and_weight(self):
        self._open(self.white, "100", "240.0")
        slip = self._slip([(self.white, "10", "23.4")], units="500")
        slip.gate_scan(user=self.user)
        bill = Bill.from_dispatch(slip, user=self.user)
        note = self._credit_note(bill, "250")  # half returned
        note.sync_return_stock(user=self.user)
        self.assertEqual(_bal(self.white, self.party), (D("5.000"), D("11.700")))
        self.assertEqual(_bal(self.white), (D("95.000"), D("228.300")))

    def test_10d2_full_credit_note_returns_original_reels(self):
        self._open(self.white, "100", "240.0")
        slip = self._slip([(self.white, "10", "23.4")], units="500")
        slip.gate_scan(user=self.user)
        bill = Bill.from_dispatch(slip, user=self.user)
        note = self._credit_note(bill, "250")  # half returned, no reels typed
        note.reel_return = "full"
        note.save(update_fields=["reel_return"])
        note.sync_return_stock(user=self.user)
        self.assertEqual(_bal(self.white, self.party), (D("5.000"), D("11.700")))
        self.assertEqual(_bal(self.white), (D("95.000"), D("228.300")))

    def test_10e_credit_note_delete_undoes_its_own_reversal(self):
        self._open(self.white, "100", "240.0")
        slip = self._slip([(self.white, "10", "23.4")])
        slip.gate_scan(user=self.user)
        bill = Bill.from_dispatch(slip, user=self.user)
        note = self._credit_note(bill, "500")
        note.sync_return_stock(user=self.user)
        note.delete()
        self.assertEqual(_bal(self.white), (D("90.000"), D("216.600")))
        self.assertEqual(_bal(self.white, self.party), (D("10.000"), D("23.400")))

    def test_10f_credit_note_keeps_reels_typed_on_the_return(self):
        page = self.client.get(reverse("bill-new") + "?kind=credit&source=blank")
        self.assertContains(page, "strip-qty")
        self.assertContains(page, 'const PACK_EDIT = BILL_FIRST || KIND === "credit"')
        self._open(self.white, "100", "240.0")
        slip = self._slip([(self.white, "10", "23.4")])
        slip.gate_scan(user=self.user)
        bill = Bill.from_dispatch(slip, user=self.user)
        bill.bill_date = date(2026, 10, 2)
        bill.save(update_fields=["bill_date"])
        self.prod.refresh_from_db()
        self.assertEqual(self.prod.on_hand, D("-500.000"))
        r = self.client.post(reverse("bill-new") + "?kind=credit&source=blank", {
            "party": self.party.pk, "bill_date": "2026-10-05",
            "doc_type": Bill.DocType.CREDIT_NOTE, "kind": "credit",
            "reel_return": "full",
            "sales_account": Bill.default_sales_account("credit"),
            "against_bill": bill.pk, "tax_amount": "0",
            "lines-TOTAL_FORMS": "1", "lines-INITIAL_FORMS": "0",
            "lines-MIN_NUM_FORMS": "0", "lines-MAX_NUM_FORMS": "1000",
            "lines-0-product": self.prod.pk, "lines-0-description": "Copper 223",
            "lines-0-units": "100", "lines-0-rate": "100", "lines-0-gst_percent": "0",
            "lines-0-discount_percent": "0", "lines-0-sort_order": "0",
            "lines-0-packing_payload": '{"white": {"qty": "4", "weight": "9.360"}}',
            "charges-TOTAL_FORMS": "0", "charges-INITIAL_FORMS": "0",
            "charges-MIN_NUM_FORMS": "0", "charges-MAX_NUM_FORMS": "1000",
        })
        self.assertEqual(r.status_code, 302, r.content[:500])
        note = Bill.objects.get(doc_type=Bill.DocType.CREDIT_NOTE)
        self.assertEqual(note.lines.get().units, D("100.000"))
        self.prod.refresh_from_db()
        self.assertEqual(self.prod.on_hand, D("-400.000"))
        row = note.lines.get().packing_items.get()
        self.assertEqual((row.packaging_type_id, row.qty), (self.white.pk, D("4.000")))
        # Full return brings the typed reels back off the customer.
        self.assertEqual(_bal(self.white), (D("94.000"), D("225.960")))
        self.assertEqual(_bal(self.white, self.party), (D("6.000"), D("14.040")))
        reels = returnable.product_reel_lines([self.prod.pk]).get(self.prod.pk)
        self.assertEqual(reels, [{"type": "W", "qty": D("-6.000")}])

    def test_10g_empty_credit_note_returns_reel_not_stock(self):
        slip = self._slip([(self.white, "8", "0")])
        slip.gate_scan(user=self.user)
        page = self.client.get(reverse("bill-new") + "?kind=credit&source=blank")
        html = page.content.decode()
        self.assertContains(page, 'id="reelReturnSwitch"')
        self.assertNotContains(page, 'id="emptyReelBox"')
        self.assertContains(page, 'id="ratePanel"')
        self.assertContains(page, 'id="rpTable"')
        self.assertIn("rp-pack-sel", html)
        self.assertNotIn("showCreditPackingPanel", html)
        self.assertNotIn("product = COPPER_ID", html)
        self.assertNotContains(page, "This customer's booked copper")
        gate_pack = html.split("function activePackType")[1].split("function ")[0]
        self.assertIn("if(!rp)", gate_pack)
        gate = html.split("function syncProductGate")[1].split("function loadPartyRates")[0]
        self.assertIn("sel.disabled = !currentPartyId();", gate)
        self.assertNotIn("reelReturnMode()", gate)
        r = self.client.post(reverse("bill-new") + "?kind=credit&source=blank", {
            "party": self.party.pk, "bill_date": "2026-10-06",
            "doc_type": Bill.DocType.CREDIT_NOTE, "kind": "credit",
            "reel_return": "empty",
            "sales_account": Bill.default_sales_account("credit"),
            "tax_amount": "0",
            "lines-TOTAL_FORMS": "1", "lines-INITIAL_FORMS": "0",
            "lines-MIN_NUM_FORMS": "0", "lines-MAX_NUM_FORMS": "1000",
            "lines-0-product": self.prod.pk, "lines-0-description": "residual",
            "lines-0-units": "0.250", "lines-0-rate": "400",
            "lines-0-gst_percent": "0", "lines-0-discount_percent": "0",
            "lines-0-sort_order": "0",
            "lines-0-packing_payload": '{"white": {"qty": "1", "weight": "0"}}',
            "charges-TOTAL_FORMS": "0", "charges-INITIAL_FORMS": "0",
            "charges-MIN_NUM_FORMS": "0", "charges-MAX_NUM_FORMS": "1000",
        })
        self.assertEqual(r.status_code, 302, r.content[:800])
        note = Bill.objects.get(doc_type=Bill.DocType.CREDIT_NOTE)
        self.assertEqual(note.reel_return, "empty")
        line = note.lines.get()
        self.assertEqual(line.product_id, self.prod.pk)
        self.assertEqual(line.units, D("0.250"))
        self.assertIsNone(line.booking_line_id)
        self.prod.refresh_from_db()
        self.assertEqual(self.prod.on_hand, D("-500.000"))
        self.assertFalse(StockLedger.objects.filter(bill=note).exists())
        self.assertEqual(returnable.customer_qty(self.party, self.white), D("7"))
        self.assertEqual(returnable.plant_qty(self.white), D("-7"))
        self.assertNotIn(self.prod.pk, returnable.product_reel_lines([self.prod.pk]) or {})

        too_many = self.client.post(reverse("bill-new") + "?kind=credit&source=blank", {
            "party": self.party.pk, "bill_date": "2026-10-06",
            "doc_type": Bill.DocType.CREDIT_NOTE, "kind": "credit",
            "reel_return": "empty",
            "sales_account": Bill.default_sales_account("credit"),
            "tax_amount": "0",
            "lines-TOTAL_FORMS": "1", "lines-INITIAL_FORMS": "0",
            "lines-MIN_NUM_FORMS": "0", "lines-MAX_NUM_FORMS": "1000",
            "lines-0-product": self.prod.pk, "lines-0-description": "residual",
            "lines-0-units": "0.100", "lines-0-rate": "400",
            "lines-0-gst_percent": "0", "lines-0-discount_percent": "0",
            "lines-0-sort_order": "0",
            "lines-0-packing_payload": '{"white": {"qty": "9", "weight": "0"}}',
            "charges-TOTAL_FORMS": "0", "charges-INITIAL_FORMS": "0",
            "charges-MIN_NUM_FORMS": "0", "charges-MAX_NUM_FORMS": "1000",
        })
        self.assertEqual(too_many.status_code, 200)
        self.assertContains(too_many, "Cannot return 9")
        self.assertEqual(Bill.objects.filter(doc_type=Bill.DocType.CREDIT_NOTE).count(), 1)

    def test_10b_empty_return_follows_customer_change(self):
        other = Party.objects.create(
            name="Other", party_type=Party.Type.CUSTOMER, state_code="27",
        )
        self._slip([(self.white, "8", "0")]).gate_scan(user=self.user)
        slip = self._slip([(self.white, "5", "0")])
        slip.party = other
        slip.save(update_fields=["party"])
        slip.gate_scan(user=self.user)
        note = Bill.objects.create(
            party=self.party, bill_date=date(2026, 10, 23),
            doc_type=Bill.DocType.CREDIT_NOTE, reel_return="empty",
            sales_account=Bill.default_sales_account("credit"),
        )
        line = BillLine.objects.create(bill=note, product=self.prod, units=D("0.1"), rate=D("1"))
        BillPackingLine.objects.create(
            bill=note, bill_line=line, packaging_type=self.white, qty=D("4"), actual_weight_kg=D("0"),
        )
        note.sync_return_stock(user=self.user)
        self.assertEqual(returnable.customer_qty(self.party, self.white), D("4"))

        note.party = other
        note.save(update_fields=["party"])
        note.sync_return_stock(user=self.user)
        self.assertEqual(returnable.customer_qty(self.party, self.white), D("8"))
        self.assertEqual(returnable.customer_qty(other, self.white), D("1"))
        self.assertEqual(
            set(PackingTransaction.objects.filter(bill=note).values_list("party_id", flat=True)),
            {other.pk},
        )
        reasons = [m["reason"] for m in returnable.party_statement(other)]
        self.assertIn(f"Credit Note {note.bill_no}", reasons)
        page = self.client.get(reverse("report-reel-ledger"))
        self.assertContains(page, f"Credit Note {note.bill_no}")
        self.assertContains(page, reverse("bill-edit", args=[note.pk]))

        note.bill_date = date(2026, 10, 25)
        note.save(update_fields=["bill_date"])
        BillPackingLine.objects.filter(bill=note).update(qty=D("3"), actual_weight_kg=D("0.39"))
        note.sync_return_stock(user=self.user)
        row = PackingTransaction.objects.get(bill=note)
        self.assertEqual((row.quantity, row.actual_weight_kg), (D("3.000"), D("0.390")))
        self.assertIsNone(row.dispatch_id)
        self.assertEqual(returnable.ledger_when(row).date(), date(2026, 10, 25))
        self.assertEqual(returnable.customer_qty(other, self.white), D("2"))

        note.delete()
        self.assertFalse(PackingTransaction.objects.filter(note__contains=note.bill_no).exists())
        self.assertEqual(returnable.customer_qty(other, self.white), D("5"))

    def test_11_multi_line_dispatch_snapshot(self):
        other = Product.objects.create(name="Copper 224", unit=self.kg, category=self.cat)
        slip = Dispatch.objects.create(
            party=self.party, transport_name="Self", vehicle_number="MH12AB1234",
        )
        for prod, mat, qty, wt in (
            (self.prod, self.white, "10", "23.4"), (other, self.black, "5", "11.2"),
        ):
            dl = DispatchLine.objects.create(
                dispatch=slip, product=prod, units=D("100"), weight_kg=D("100"),
            )
            DispatchPackingLine.objects.create(
                dispatch_line=dl, packing_material=mat, qty=D(qty), actual_weight_kg=D(wt),
            )
        slip.gate_scan(user=self.user)
        bill = Bill.from_dispatch(slip, user=self.user)
        got = {
            (r.bill_line.product_id, r.packaging_type.code): (r.qty, r.actual_weight_kg)
            for r in BillPackingLine.objects.select_related("bill_line", "packaging_type").filter(bill=bill)
        }
        self.assertEqual(got, {
            (self.prod.pk, "white"): (D("10.000"), D("23.400")),
            (other.pk, "black"): (D("5.000"), D("11.200")),
        })
        self.assertEqual(_bal(self.white, self.party), (D("10.000"), D("23.400")))
        self.assertEqual(_bal(self.black, self.party), (D("5.000"), D("11.200")))

    def test_12_ledger_is_one_factory_row_per_dispatch(self):
        self._open(self.white, "100", "240.0")
        slip = self._slip([(self.white, "10", "23.4")])
        slip.gate_scan(user=self.user)
        issue_rows = list(PackingTransaction.objects.filter(dispatch=slip))
        self.assertEqual(len(issue_rows), 1)
        self.assertEqual(issue_rows[0].party_id, self.party.pk)  # reference only
        r = self.client.get(reverse("report-reel-ledger"))
        self.assertEqual(r.status_code, 200)
        rows = r.context["rows"]
        self.assertEqual(len(rows), 2)  # opening + issue, no customer row
        issue = rows[-1]
        self.assertEqual((issue.out_qty, issue.out_weight), (D("10.000"), D("23.400")))
        self.assertIsNone(issue.in_qty)
        self.assertEqual((issue.balance_qty, issue.balance_weight),
                         (D("90.000"), D("216.600")))

    def test_12b_dispatch_without_stock_goes_negative(self):
        slip = self._slip([(self.white, "2", "20")])
        slip.gate_scan(user=self.user)
        self.assertEqual(_bal(self.white), (D("-2.000"), D("-20.000")))
        self.assertEqual(_bal(self.white, self.party), (D("2.000"), D("20.000")))
        self.assertEqual(PackingTransaction.objects.filter(dispatch=slip).count(), 1)

    def test_12c_two_dispatches_net_on_one_account(self):
        self._open(self.white, "10", "100")
        for qty, wt in (("2", "20"), ("3", "31.5")):
            slip = self._slip([(self.white, qty, wt)])
            slip.gate_scan(user=self.user)
        self.assertEqual(_bal(self.white), (D("5.000"), D("48.500")))
        self.assertEqual(
            PackingTransaction.objects.filter(dispatch__isnull=False).count(), 2,
        )

    def test_13_party_statement_lists_dispatch_movements(self):
        slip = self._slip([(self.white, "10", "23.4")])
        slip.gate_scan(user=self.user)
        r = self.client.get(reverse("report-reel-statement", args=[self.party.pk]))
        self.assertEqual(r.status_code, 200)
        moves = r.context["moves"]
        self.assertEqual(len(moves), 1)
        move = moves[0]
        self.assertEqual(move["dispatch"].slip_no, slip.slip_no)
        self.assertEqual((move["issued_qty"], move["issued_wt"]), (D("10.000"), D("23.400")))
        self.assertEqual((move["balance_qty"], move["balance_wt"]), (D("10.000"), D("23.400")))

    def _supplier(self):
        return Party.objects.create(
            name="Reel Co", party_type=Party.Type.SUPPLIER, state_code="27",
            gstin="27BBBBB0000B1Z5",
        )

    def _packing_purchase_post(self, kind, supplier, extra=None):
        data = {
            "party": str(supplier.pk),
            "purchase_date": "2026-01-15",
            "kind": kind,
            "gst_percent": "18",
            "tax_amount": "0",
            "supplier_bill_no": "SB-9",
            "lines-TOTAL_FORMS": "1",
            "lines-INITIAL_FORMS": "0",
            "lines-MIN_NUM_FORMS": "0",
            "lines-MAX_NUM_FORMS": "1000",
            "charges-TOTAL_FORMS": "0",
            "charges-INITIAL_FORMS": "0",
            "charges-MIN_NUM_FORMS": "0",
            "charges-MAX_NUM_FORMS": "1000",
            "lines-0-packing_material": str(self.white.pk),
            "lines-0-qty": "100",
            "lines-0-actual_weight_kg": "240.0",
            "lines-0-rate": "50",
            "lines-0-discount_percent": "0",
            "lines-0-gst_percent": "0",
            "lines-0-description": "white reels",
        }
        if extra:
            data.update(extra)
        return self.client.post(f"/purchases/new/?kind={kind}", data)

    def test_14_receive_rejects_purchase_kind(self):
        r = self.client.post(reverse("packaging-receive"), {
            "kind": "purchase",
            "type": self.white.pk, "qty": "10", "weight": "20",
        })
        self.assertEqual(r.status_code, 302)
        self.assertFalse(PackingTransaction.objects.exists())

    def test_15_purchase_invoice_packing_line_posts_packing_not_stock(self):
        supplier = self._supplier()
        r = self._packing_purchase_post("invoice", supplier)
        self.assertEqual(r.status_code, 302, r.content[:800])
        pur = Purchase.objects.get()
        self.assertEqual(pur.party_id, supplier.pk)
        self.assertEqual(pur.purchase_date, date(2026, 1, 15))
        self.assertEqual(pur.doc_type, Purchase.DocType.INVOICE)
        self.assertGreater(pur.grand_total, 0)
        self.assertEqual(_bal(self.white), (D("100.000"), D("240.000")))
        self.assertFalse(StockLedger.objects.exists())
        tx = PackingTransaction.objects.get()
        self.assertEqual(tx.transaction_type, PackingTransaction.TransactionType.PURCHASE)
        self.assertEqual(tx.purchase_id, pur.pk)
        self.assertIsNone(tx.party_id)
        line = PurchaseLine.objects.get()
        self.assertIsNone(line.product_id)
        self.assertEqual(line.packing_material_id, self.white.pk)
        self.assertTrue(line.stock_posted)

    def test_16_debit_note_reverses_packing_purchase(self):
        supplier = self._supplier()
        self.assertEqual(self._packing_purchase_post("invoice", supplier).status_code, 302)
        bought = Purchase.objects.get()
        r = self._packing_purchase_post("debit", supplier)
        self.assertEqual(r.status_code, 302, r.content[:800])
        note = Purchase.objects.exclude(pk=bought.pk).get()
        self.assertEqual(note.doc_type, Purchase.DocType.DEBIT_NOTE)
        self.assertEqual(_bal(self.white), (D("0.000"), D("0.000")))
        self.assertFalse(StockLedger.objects.exists())
        types = set(
            PackingTransaction.objects.values_list("transaction_type", flat=True)
        )
        self.assertEqual(types, {PackingTransaction.TransactionType.PURCHASE})
        signed = PackingTransaction.objects.aggregate(q=Sum("quantity"), w=Sum("actual_weight_kg"))
        self.assertEqual(signed["q"], D("0.000"))
        self.assertEqual(signed["w"], D("0.000"))

    def test_17_product_and_packing_on_same_line_rejected(self):
        supplier = self._supplier()
        pur = Purchase.objects.create(party=supplier)
        line = PurchaseLine(
            purchase=pur, product=self.prod, packing_material=self.white,
            qty=D("1"), actual_weight_kg=D("1"),
        )
        with self.assertRaises(ValidationError):
            line.full_clean()


    # TEST 19 — real FK, customer + products inherited ---------------
    def test_19_bill_carries_dispatch_fk_customer_and_products(self):
        slip = self._slip([(self.white, "2", "20")], units="500")
        slip.gate_scan(user=self.user)
        bill = Bill.from_dispatch(slip, user=self.user)
        self.assertEqual(bill.dispatch_id, slip.pk)
        self.assertEqual(bill.party_id, slip.party_id)
        bline = bill.lines.get()
        dline = slip.lines.get()
        self.assertEqual(bline.product_id, dline.product_id)
        self.assertEqual(bline.units, dline.units)
        # full chain is walkable from the bill
        chain = [
            (r.packing_material.code, r.qty, r.actual_weight_kg)
            for dl in bill.dispatch.lines.all() for r in dl.packing_lines.all()
        ]
        self.assertEqual(chain, [("white", D("2.000"), D("20.000"))])
        tx = PackingTransaction.objects.get(dispatch=bill.dispatch)
        self.assertEqual(tx.transaction_type,
                         PackingTransaction.TransactionType.DISPATCH_ISSUE)
        self.assertEqual((tx.quantity, tx.actual_weight_kg),
                         (D("-2.000"), D("-20.000")))

    # TEST 20 — rate sheet cannot overwrite the packing snapshot -----
    def test_20_rate_calc_cannot_overwrite_packing_snapshot(self):
        slip = self._slip([(self.white, "10", "100")])
        slip.gate_scan(user=self.user)
        bill = Bill.from_dispatch(slip, user=self.user)
        line = bill.lines.get()
        line.rate_calc = {
            "category": self.cat.pk,
            "inputs": {"no_of_reels": 99, "pkg_wt": 999},
        }
        line.save()
        bill.sync_returnable_packing(user=self.user)
        row = BillPackingLine.objects.get(bill=bill)
        self.assertEqual((row.qty, row.actual_weight_kg), (D("10.000"), D("100.000")))
        dl = slip.lines.get().packing_lines.get()
        self.assertEqual((dl.qty, dl.actual_weight_kg), (D("10.000"), D("100.000")))

    # TEST 21 — slip-first bills ignore packing typed on the bill ----
    def test_21_slip_first_bill_ignores_posted_packing(self):
        slip = self._slip([(self.white, "10", "100")])
        slip.gate_scan(user=self.user)
        bill = Bill.from_dispatch(slip, user=self.user)
        self.assertFalse(bill.is_bill_first)
        before = PackingTransaction.objects.count()
        bill.lines.update(rate_calc=None)  # plain typed rate, no rate sheet
        line = bill.lines.get()
        r = self.client.post(reverse("bill-edit", args=[bill.pk]) + "?mode=edit", {
            "party": self.party.pk, "bill_date": "2026-01-05",
            "doc_type": Bill.DocType.INVOICE, "sales_account": "SALE A/C",
            "tax_amount": "0",
            "lines-TOTAL_FORMS": "1", "lines-INITIAL_FORMS": "1",
            "lines-MIN_NUM_FORMS": "0", "lines-MAX_NUM_FORMS": "1000",
            "lines-0-id": line.pk, "lines-0-product": self.prod.pk,
            "lines-0-description": "Copper 223", "lines-0-units": line.units,
            "lines-0-rate": "100", "lines-0-gst_percent": "18",
            "lines-0-discount_percent": "0", "lines-0-sort_order": "0",
            "lines-0-rate_calc": "",
            "lines-0-packing_payload": '{"black": {"qty": "99", "weight": "999"}}',
            "charges-TOTAL_FORMS": "0", "charges-INITIAL_FORMS": "0",
            "charges-MIN_NUM_FORMS": "0", "charges-MAX_NUM_FORMS": "1000",
        })
        self.assertEqual(
            r.status_code, 302,
            f"{r.context['form'].errors if r.status_code == 200 else ''}"
            f"{r.context['formset'].errors if r.status_code == 200 else ''}",
        )
        rows = {
            row.packaging_type.code: (row.qty, row.actual_weight_kg)
            for row in BillPackingLine.objects.filter(bill=bill)
        }
        self.assertEqual(rows, {"white": (D("10.000"), D("100.000"))})
        self.assertEqual(PackingTransaction.objects.count(), before)

    # TEST 26 — bill typed without a slip owns its packing entry -----
    def _direct_bill(self, payload, units="500"):
        return self.client.post(reverse("bill-new") + "?source=blank", {
            "party": self.party.pk, "bill_date": "2026-01-05",
            "doc_type": Bill.DocType.INVOICE, "sales_account": "SALE A/C",
            "tax_amount": "0",
            "lines-TOTAL_FORMS": "1", "lines-INITIAL_FORMS": "0",
            "lines-MIN_NUM_FORMS": "0", "lines-MAX_NUM_FORMS": "1000",
            "lines-0-product": self.prod.pk, "lines-0-description": "Copper 223",
            "lines-0-units": units, "lines-0-rate": "100", "lines-0-gst_percent": "18",
            "lines-0-discount_percent": "0", "lines-0-sort_order": "0",
            "lines-0-packing_payload": payload,
            "charges-TOTAL_FORMS": "0", "charges-INITIAL_FORMS": "0",
            "charges-MIN_NUM_FORMS": "0", "charges-MAX_NUM_FORMS": "1000",
        })

    def test_26_direct_bill_packing_moves_stock_through_its_slip(self):
        self._open(self.white, "10", "0")
        # 10 NOS × 0.13 kg per reel = 1.3 kg total, posted by the browser.
        r = self._direct_bill('{"white": {"qty": "10", "weight": "1.3"}}')
        self.assertEqual(r.status_code, 302, r.content[:400])
        bill = Bill.objects.get()
        self.assertTrue(bill.is_bill_first)
        bpl = BillPackingLine.objects.get()
        self.assertEqual((bpl.packaging_type.code, bpl.qty, bpl.actual_weight_kg),
                         ("white", D("10.000"), D("1.300")))
        dpl = DispatchPackingLine.objects.get()
        self.assertEqual(dpl.dispatch_line.dispatch_id, bill.dispatch_id)
        self.assertEqual((dpl.packing_material.code, dpl.qty, dpl.actual_weight_kg),
                         ("white", D("10.000"), D("1.300")))
        tx = PackingTransaction.objects.filter(dispatch=bill.dispatch)
        self.assertEqual(tx.count(), 1)
        self.assertEqual((tx.get().quantity, tx.get().actual_weight_kg),
                         (D("-10.000"), D("-1.300")))
        self.assertEqual(_bal(self.white), (D("0.000"), D("-1.300")))
        self.assertEqual(_bal(self.white, self.party), (D("10.000"), D("1.300")))

    # TEST 27 — re-saving a direct bill moves nothing twice ----------
    def test_27_direct_bill_resave_is_idempotent(self):
        self._open(self.white, "10", "0")
        self._direct_bill('{"white": {"qty": "10", "weight": "1.3"}}')
        bill = Bill.objects.get()
        line = bill.lines.get()
        for _ in range(2):
            r = self.client.post(reverse("bill-edit", args=[bill.pk]) + "?mode=edit", {
                "party": self.party.pk, "bill_date": "2026-01-05",
                "doc_type": Bill.DocType.INVOICE, "sales_account": "SALE A/C",
                "tax_amount": "0",
                "lines-TOTAL_FORMS": "1", "lines-INITIAL_FORMS": "1",
                "lines-MIN_NUM_FORMS": "0", "lines-MAX_NUM_FORMS": "1000",
                "lines-0-id": line.pk, "lines-0-product": self.prod.pk,
                "lines-0-description": "Copper 223", "lines-0-units": line.units,
                "lines-0-rate": "100", "lines-0-gst_percent": "18",
                "lines-0-discount_percent": "0", "lines-0-sort_order": "0",
                "lines-0-packing_payload": '{"white": {"qty": "10", "weight": "1.3"}}',
                "charges-TOTAL_FORMS": "0", "charges-INITIAL_FORMS": "0",
                "charges-MIN_NUM_FORMS": "0", "charges-MAX_NUM_FORMS": "1000",
            })
            self.assertEqual(r.status_code, 302, r.content[:400])
        self.assertEqual(_bal(self.white), (D("0.000"), D("-1.300")))
        self.assertEqual(BillPackingLine.objects.count(), 1)
        self.assertEqual(DispatchPackingLine.objects.count(), 1)

    # TEST 28 — changing packing on a direct bill re-posts the delta -
    def test_28_direct_bill_packing_change_repost(self):
        self._open(self.white, "10", "0")
        self._open(self.black, "10", "0")
        self._direct_bill('{"white": {"qty": "10", "weight": "1.3"}}')
        bill = Bill.objects.get()
        line = bill.lines.get()
        r = self.client.post(reverse("bill-edit", args=[bill.pk]) + "?mode=edit", {
            "party": self.party.pk, "bill_date": "2026-01-05",
            "doc_type": Bill.DocType.INVOICE, "sales_account": "SALE A/C",
            "tax_amount": "0",
            "lines-TOTAL_FORMS": "1", "lines-INITIAL_FORMS": "1",
            "lines-MIN_NUM_FORMS": "0", "lines-MAX_NUM_FORMS": "1000",
            "lines-0-id": line.pk, "lines-0-product": self.prod.pk,
            "lines-0-description": "Copper 223", "lines-0-units": line.units,
            "lines-0-rate": "100", "lines-0-gst_percent": "18",
            "lines-0-discount_percent": "0", "lines-0-sort_order": "0",
            "lines-0-packing_payload": '{"black": {"qty": "5", "weight": "1.0"}}',
            "charges-TOTAL_FORMS": "0", "charges-INITIAL_FORMS": "0",
            "charges-MIN_NUM_FORMS": "0", "charges-MAX_NUM_FORMS": "1000",
        })
        self.assertEqual(r.status_code, 302, r.content[:400])
        self.assertEqual(_bal(self.white), (D("10.000"), D("0.000")))
        self.assertEqual(_bal(self.black), (D("5.000"), D("-1.000")))
        self.assertEqual(_bal(self.white, self.party), (D("0.000"), D("0.000")))

    # TEST 22 — dispatch edit reposts, never duplicates --------------
    def test_22_dispatch_edit_and_material_swap_net_correctly(self):
        self._open(self.white, "10", "0")
        slip = self._slip([(self.white, "2", "20")])
        slip.gate_scan(user=self.user)
        self.assertEqual(_bal(self.white), (D("8.000"), D("-20.000")))
        row = slip.lines.get().packing_lines.get()
        row.qty, row.actual_weight_kg = D("4"), D("35")
        row.save()
        returnable.sync_dispatch_issue(slip, user=self.user)
        self.assertEqual(_bal(self.white), (D("6.000"), D("-35.000")))
        self.assertEqual(_bal(self.white, self.party), (D("4.000"), D("35.000")))
        # swap material: white unwinds, black takes over
        row.delete()
        DispatchPackingLine.objects.create(
            dispatch_line=slip.lines.get(), packing_material=self.black,
            qty=D("4"), actual_weight_kg=D("35"),
        )
        returnable.sync_dispatch_issue(slip, user=self.user)
        self.assertEqual(_bal(self.white), (D("10.000"), D("0.000")))
        self.assertEqual(_bal(self.white, self.party), (D("0.000"), D("0.000")))
        self.assertEqual(_bal(self.black), (D("-4.000"), D("-35.000")))
        self.assertEqual(
            PackingTransaction.objects.filter(
                dispatch=slip, transaction_type=PackingTransaction.TransactionType.ADJUSTMENT,
            ).count(),
            0,
        )

    # TEST 23 — cancel reverses exactly once -------------------------
    def test_23_dispatch_cancel_reverses_once(self):
        self._open(self.white, "10", "0")
        slip = self._slip([(self.white, "2", "20")])
        slip.gate_scan(user=self.user)
        slip.cancel(user=self.user)
        self.assertEqual(_bal(self.white), (D("10.000"), D("0.000")))
        returnable.reverse_dispatch_issue(slip, user=self.user)
        self.assertEqual(_bal(self.white), (D("10.000"), D("0.000")))

    # TEST 24 — negative NOS and KG both survive, unclamped ----------
    def test_24_negative_nos_and_kg_are_preserved(self):
        self._open(self.white, "1", "0")
        slip = self._slip([(self.white, "3", "30")])
        slip.gate_scan(user=self.user)
        self.assertEqual(_bal(self.white), (D("-2.000"), D("-30.000")))
        r = self.client.get(reverse("report-reel-ledger") + f"?type={self.white.pk}")
        self.assertEqual(r.status_code, 200)
        last = r.context["rows"][-1]
        self.assertEqual((last.balance_qty, last.balance_weight),
                         (D("-2.000"), D("-30.000")))

    # TEST 25 — product stock and packing stock stay separate --------
    def test_25_product_stock_untouched_by_packing(self):
        self._open(self.white, "10", "0")
        slip = self._slip([(self.white, "2", "20")], units="500")
        slip.gate_scan(user=self.user)
        moved = StockLedger.objects.filter(product=self.prod).aggregate(
            k=Sum("delta_kg"))["k"] or D("0")
        self.assertEqual(moved, D("-500.000"))
        self.assertFalse(StockLedger.objects.filter(product__isnull=True).exists())
        self.assertEqual(_bal(self.white), (D("8.000"), D("-20.000")))
