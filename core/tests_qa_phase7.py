"""QA acceptance pass, Phase 0-7 packing material.

Covers what tests_packing_acceptance.py does not: category/rate-sheet
non-gating, edit + double submission idempotency, input validation,
decimal fidelity, product/packing isolation, ledger reconciliation and
the full real-world scenario.
"""

from decimal import Decimal
from html.parser import HTMLParser

from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.db.models import Sum
from django.test import TestCase, override_settings
from django.urls import reverse

from . import returnable
from .forms import DispatchForm
from .models import (
    Bill, BillPackingLine, CompanyProfile, Dispatch, DispatchLine,
    DispatchPackingLine, PackingMaterial, PackingTransaction, Party, Product,
    ProductCategory, RateVariable, StockLedger, Unit,
)

D = Decimal


def _bal(material, party=None):
    qs = PackingTransaction.objects.filter(packing_material=material)
    if party is not None:
        qs = qs.filter(party=party)
    agg = qs.aggregate(q=Sum("quantity"), w=Sum("actual_weight_kg"))
    qty, wt = agg["q"] or D("0"), agg["w"] or D("0")
    return (qty, wt) if party is None else (-qty, -wt)


@override_settings(REQUIRE_OWNER_2FA=False)
class PackingQaBase(TestCase):
    def setUp(self):
        Unit.ensure_standards()
        PackingMaterial.ensure_defaults()
        CompanyProfile.objects.create(name="ORFLAX", gstin="27AAAAA0000A1Z5", state_code="27")
        self.kg = Unit.objects.get(code="KG")
        self.user = User.objects.create_user("qa", password="x", is_superuser=True)
        self.client.force_login(self.user)
        self.mehta = Party.objects.create(
            name="Mehta Wire Works", party_type=Party.Type.CUSTOMER, state_code="27",
        )
        self.abc = Party.objects.create(
            name="ABC Cables", party_type=Party.Type.CUSTOMER, state_code="27",
        )
        self.cat = ProductCategory.objects.create(
            name="Fin", code="fin-acc", goods_type="finished_goods",
        )
        self.prod = Product.objects.create(name="Copper 223", unit=self.kg, category=self.cat)
        self.white = PackingMaterial.objects.get(code="white")
        self.black = PackingMaterial.objects.get(code="black")
        self.charak = PackingMaterial.objects.get(code="charak")

    # helpers ---------------------------------------------------------
    def _open(self, material, qty, wt):
        PackingTransaction.objects.create(
            packing_material=material, party=None, quantity=D(qty),
            actual_weight_kg=D(wt),
            transaction_type=PackingTransaction.TransactionType.OPENING,
        )

    def _slip(self, packing, party=None, units="500", gate=True):
        slip = Dispatch.objects.create(
            party=party or self.mehta, transport_name="Self", vehicle_number="MH12AB1234",
        )
        line = DispatchLine.objects.create(
            dispatch=slip, product=self.prod, units=D(units), weight_kg=D(units),
        )
        for mat, qty, wt in packing:
            DispatchPackingLine.objects.create(
                dispatch_line=line, packing_material=mat, qty=D(qty), actual_weight_kg=D(wt),
            )
        if gate:
            slip.gate_scan(user=self.user)
        return slip

    def _post_slip(self, payload, pk=None, party=None, gross="500"):
        url = reverse("dispatch-edit", args=[pk]) if pk else reverse("dispatch-new")
        data = {
            "party": str((party or self.mehta).pk),
            "transport_name": "Self",
            "vehicle_number": "MH12AB1234",
            "notes": "",
            "lines-TOTAL_FORMS": "1",
            "lines-INITIAL_FORMS": "1" if pk else "0",
            "lines-MIN_NUM_FORMS": "0",
            "lines-MAX_NUM_FORMS": "1000",
            "lines-0-product": str(self.prod.pk),
            "lines-0-weight_kg": gross,
            "lines-0-packing_payload": payload,
        }
        if pk:
            line = Dispatch.objects.get(pk=pk).lines.get()
            data["lines-0-id"] = str(line.pk)
            data["lines-0-dispatch"] = str(pk)
        return self.client.post(url, data)


@override_settings(REQUIRE_OWNER_2FA=False)
class QaPhase7Tests(PackingQaBase):
    # TEST 2 — ProductCategory is not a packing gate --------------------
    def test_t2_category_has_no_packing_gate_and_all_materials_dispatchable(self):
        names = {f.name for f in ProductCategory._meta.get_fields()}
        self.assertNotIn("tracks_returnable_packaging", names)
        self.assertNotIn("packaging_types", names)
        slip = self._slip([
            (self.white, "1", "1.1"), (self.black, "2", "2.2"), (self.charak, "3", "3.3"),
        ])
        got = {
            r.packing_material.code: (-r.quantity, -r.actual_weight_kg)
            for r in PackingTransaction.objects.filter(dispatch=slip)
        }
        self.assertEqual(got, {
            "white": (D("1.000"), D("1.100")),
            "black": (D("2.000"), D("2.200")),
            "charak": (D("3.000"), D("3.300")),
        })

    # TEST 3 — rate sheet seed does not restrict dispatch ---------------
    def test_t3_rate_sheet_seed_does_not_restrict_dispatch(self):
        RateVariable.objects.create(
            category=self.cat, code="white_qty", name="White Qty",
            packaging_type=self.white,
        )
        RateVariable.objects.create(category=self.cat, code="rod_rate", name="Rod Rate")
        mapped = returnable.variable_code_to_type(self.cat)
        self.assertEqual(set(mapped), {"white_qty"})
        # Black is not seeded anywhere; dispatch must still allow it.
        r = self._post_slip('{"black": {"qty": "5", "weight": "11.2"}}')
        self.assertEqual(r.status_code, 302, r.content[:600])
        slip = Dispatch.objects.get()
        slip.gate_scan(user=self.user)
        self.assertEqual(_bal(self.black), (D("-5.000"), D("-11.200")))

    # TEST 10 — edit before and after gate ------------------------------
    def test_t10_edit_before_gate_posts_only_final_values(self):
        r = self._post_slip('{"white": {"qty": "10", "weight": "23.4"}}')
        self.assertEqual(r.status_code, 302, r.content[:600])
        slip = Dispatch.objects.get()
        self.assertFalse(PackingTransaction.objects.exists())
        r = self._post_slip('{"white": {"qty": "12", "weight": "28.1"}}', pk=slip.pk)
        self.assertEqual(r.status_code, 302, r.content[:600])
        slip.refresh_from_db()
        slip.gate_scan(user=self.user)
        self.assertEqual(PackingTransaction.objects.count(), 1)
        self.assertEqual(_bal(self.white), (D("-12.000"), D("-28.100")))

    def test_t10b_edit_after_gate_nets_to_final_values(self):
        self._open(self.white, "100", "240.0")
        r = self._post_slip('{"white": {"qty": "10", "weight": "23.4"}}')
        slip = Dispatch.objects.get()
        slip.gate_scan(user=self.user)
        self.assertEqual(self._post_slip(
            '{"white": {"qty": "12", "weight": "28.1"}}', pk=slip.pk,
        ).status_code, 302)
        self.assertEqual(_bal(self.white), (D("88.000"), D("211.900")))
        self.assertEqual(_bal(self.white, self.mehta), (D("12.000"), D("28.100")))

    # TEST 11 / 29 — repeated post and double submission ----------------
    def test_t11_repeated_save_and_gate_is_idempotent(self):
        self._open(self.white, "100", "240.0")
        self._post_slip('{"white": {"qty": "10", "weight": "23.4"}}')
        slip = Dispatch.objects.get()
        slip.gate_scan(user=self.user)
        for _ in range(3):
            self._post_slip('{"white": {"qty": "10", "weight": "23.4"}}', pk=slip.pk)
            Dispatch.objects.get(pk=slip.pk).gate_scan(user=self.user)
        self.assertEqual(PackingTransaction.objects.filter(dispatch=slip).count(), 1)
        self.assertEqual(_bal(self.white), (D("90.000"), D("216.600")))
        self.assertEqual(
            StockLedger.objects.filter(dispatch=slip, reason=StockLedger.Reason.DISPATCH).count(), 1,
        )

    # TEST 12 — party change after gate ---------------------------------
    def test_t12_party_change_after_gate_is_blocked(self):
        slip = self._slip([(self.white, "2", "20")])
        form = DispatchForm({
            "party": str(self.abc.pk), "transport_name": "Self",
            "vehicle_number": "MH12AB1234", "notes": "",
        }, instance=slip)
        self.assertFalse(form.is_valid())
        self.assertIn("party", form.errors)
        slip.refresh_from_db()
        self.assertEqual(slip.party_id, self.mehta.pk)
        self.assertEqual(_bal(self.white, self.mehta), (D("2.000"), D("20.000")))
        self.assertEqual(_bal(self.white, self.abc), (D("0"), D("0")))

    # TEST 21/22 — decimal fidelity -------------------------------------
    def test_t21_exact_values_survive_dispatch_bill_and_ledger(self):
        cases = [
            ("1", "3.7"), ("1", "9.2"), ("5", "11.13"),
            ("10", "87.43"), ("100", "241.77"), ("2", "0.01"), ("3", "100.999"),
        ]
        for qty, wt in cases:
            slip = self._slip([(self.white, qty, wt)])
            bill = Bill.from_dispatch(slip, user=self.user)
            tx = PackingTransaction.objects.get(dispatch=slip)
            self.assertEqual(-tx.quantity, D(qty))
            self.assertEqual(-tx.actual_weight_kg, D(wt))
            bp = BillPackingLine.objects.get(bill=bill)
            self.assertEqual((bp.qty, bp.actual_weight_kg), (D(qty), D(wt)))
        total_wt = sum((D(w) for _q, w in cases), D("0"))
        total_qty = sum((D(q) for q, _w in cases), D("0"))
        self.assertEqual(_bal(self.white), (-total_qty, -total_wt))

    # TEST 23 — input validation ----------------------------------------
    def test_t23_receive_rejects_bad_input_but_balance_may_go_negative(self):
        url = reverse("packaging-receive")
        for bad in (
            {"kind": "opening", "type": self.white.pk, "qty": "0", "weight": "10"},
            {"kind": "opening", "type": self.white.pk, "qty": "-1", "weight": "20"},
            {"kind": "opening", "type": self.white.pk, "qty": "2", "weight": "-20"},
        ):
            self.client.post(url, bad)
        self.assertFalse(PackingTransaction.objects.exists())
        self._slip([(self.white, "2", "20")])
        self.assertEqual(_bal(self.white), (D("-2.000"), D("-20.000")))

    def test_t23b_negative_packing_input_never_reaches_the_ledger(self):
        self._post_slip('{"white": {"qty": "-2", "weight": "-20"}}')
        slip = Dispatch.objects.get()
        slip.gate_scan(user=self.user)
        self.assertFalse(DispatchPackingLine.objects.exists())
        self.assertFalse(PackingTransaction.objects.exists())

    # TEST 24 — product / packing isolation ------------------------------
    def test_t24_packing_and_product_stock_are_separate(self):
        self._open(self.white, "100", "240.0")
        self.assertFalse(StockLedger.objects.exists())
        before_stock = StockLedger.objects.count()
        slip = self._slip([(self.white, "10", "23.4")])
        self.assertEqual(
            StockLedger.objects.filter(dispatch=slip).aggregate(k=Sum("delta_kg"))["k"],
            D("-500.000"),
        )
        self.assertGreater(StockLedger.objects.count(), before_stock)
        # product-only dispatch touches no packing
        rows = PackingTransaction.objects.count()
        self._slip([], party=self.abc)
        self.assertEqual(PackingTransaction.objects.count(), rows)

    # TEST 25 — database integrity ---------------------------------------
    def test_t25_row_signs_and_references(self):
        self._open(self.white, "10", "100")
        slip = self._slip([(self.white, "2", "20")])
        Bill.from_dispatch(slip, user=self.user)
        Tx = PackingTransaction.TransactionType
        for row in PackingTransaction.objects.all():
            if row.transaction_type == Tx.DISPATCH_ISSUE:
                self.assertLess(row.quantity, 0)
                self.assertLessEqual(row.actual_weight_kg, 0)
                self.assertIsNotNone(row.dispatch_id)
                self.assertIsNone(row.bill_id)
            if row.transaction_type in (Tx.OPENING, Tx.PURCHASE, Tx.EMPTY_RETURN):
                self.assertGreaterEqual(row.quantity, 0)
        self.assertFalse(
            PackingTransaction.objects.filter(quantity__gt=0, dispatch=slip).exists(),
        )
        self.assertFalse(BillPackingLine.objects.filter(bill__isnull=True).exists())

    # TEST 26 — full real-world scenario ---------------------------------
    def test_t26_full_scenario(self):
        self._open(self.white, "100", "240.0")
        self._open(self.black, "50", "120.0")
        a = self._slip([(self.white, "10", "23.4")], party=self.mehta)
        b = self._slip([(self.white, "20", "47.8"), (self.black, "5", "12.2")], party=self.abc)
        bill_a = Bill.from_dispatch(a, user=self.user)
        bill_b = Bill.from_dispatch(b, user=self.user)
        bill_a.save()
        bill_b.sync_returnable_packing(user=self.user)
        self.assertEqual(_bal(self.white), (D("70.000"), D("168.800")))
        self.assertEqual(_bal(self.black), (D("45.000"), D("107.800")))
        self.assertEqual(_bal(self.white, self.mehta), (D("10.000"), D("23.400")))
        self.assertEqual(_bal(self.white, self.abc), (D("20.000"), D("47.800")))
        self.assertEqual(_bal(self.black, self.abc), (D("5.000"), D("12.200")))
        note = Bill.objects.create(
            party=self.mehta, doc_type=Bill.DocType.CREDIT_NOTE,
            against_bill=bill_a, created_by=self.user,
        )
        from .models import BillLine
        BillLine.objects.create(
            bill=note, product=self.prod, description=self.prod.name,
            units=D("500"), rate=D("100"),
        )
        note.sync_return_stock(user=self.user)
        self.assertEqual(_bal(self.white), (D("80.000"), D("192.200")))
        self.assertEqual(_bal(self.white, self.mehta), (D("0.000"), D("0.000")))
        self.assertEqual(_bal(self.white, self.abc), (D("20.000"), D("47.800")))
        self.assertEqual(_bal(self.black, self.abc), (D("5.000"), D("12.200")))

    # TEST 30 — ledger reconciliation vs UI ------------------------------
    def test_t30_ui_balances_match_database(self):
        self._open(self.white, "100", "240.0")
        self._slip([(self.white, "10", "23.4")], party=self.mehta)
        self._slip([(self.white, "20", "47.8"), (self.black, "5", "12.2")], party=self.abc)
        r = self.client.get(reverse("report-reel-ledger"))
        self.assertEqual(r.status_code, 200)
        rows = [row for row in r.context["rows"] if row.packing_material_id == self.white.pk]
        self.assertEqual(
            (rows[-1].balance_qty, rows[-1].balance_weight), _bal(self.white),
        )
        plant = {b["type"].code: (b["qty"], b["weight"]) for b in returnable.plant_balances()}
        self.assertEqual(plant["white"], _bal(self.white))
        self.assertEqual(plant["black"], _bal(self.black))
        for b in returnable.customer_balances():
            self.assertEqual(
                (b["qty"], b["weight"]),
                _bal(b["type"], Party.objects.get(pk=b["party_id"])),
            )

    # TEST 28 — routes ----------------------------------------------------
    def test_t28_packing_screens_load(self):
        self._slip([(self.white, "2", "20")])
        for name, args in (
            ("packaging-type-list", ()), ("packaging-type-new", ()),
            ("report-reels", ()), ("report-reel-ledger", ()),
            ("report-reel-statement", (self.mehta.pk,)),
            ("dispatch-new", ()), ("bill-new", ()),
        ):
            with self.subTest(name=name):
                self.assertEqual(self.client.get(reverse(name, args=args)).status_code, 200)
        r = self.client.get(reverse("rate-sheet-design", args=(self.cat.pk,)))
        self.assertEqual(r.status_code, 302)


class _FormScraper(HTMLParser):
    """Collect input/select/textarea values of the first <form> that posts."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.data = {}
        self._select = None
        self._textarea = None
        self._buf = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        name = a.get("name")
        if tag == "input" and name:
            kind = (a.get("type") or "text").lower()
            if kind in ("checkbox", "radio") and "checked" not in a:
                return
            if kind == "submit":
                return
            self.data.setdefault(name, a.get("value", ""))
            if a.get("value") is not None:
                self.data[name] = a["value"]
        elif tag == "select" and name:
            self._select = name
            self.data.setdefault(name, "")
        elif tag == "option" and self._select and "selected" in a:
            self.data[self._select] = a.get("value", "")
        elif tag == "textarea" and name:
            self._textarea = name
            self._buf = []

    def handle_endtag(self, tag):
        if tag == "select":
            self._select = None
        elif tag == "textarea" and self._textarea:
            self.data[self._textarea] = "".join(self._buf).strip()
            self._textarea = None

    def handle_data(self, data):
        if self._textarea:
            self._buf.append(data)


@override_settings(REQUIRE_OWNER_2FA=False)
class QaBillUiTests(PackingQaBase):
    """Bill screens driven through real HTTP posts."""

    def _scrape(self, url):
        r = self.client.get(url)
        self.assertEqual(r.status_code, 200)
        p = _FormScraper()
        p.feed(r.content.decode())
        return p.data

    def test_t17_bill_resave_through_ui_changes_nothing(self):
        self._open(self.white, "100", "240.0")
        slip = self._slip([(self.white, "10", "23.4")])
        bill = Bill.from_dispatch(slip, user=self.user)
        before = PackingTransaction.objects.count()
        url = reverse("bill-edit", args=[bill.pk])
        for _ in range(2):
            data = self._scrape(f"{url}?mode=edit")
            data.pop("csrfmiddlewaretoken", None)
            r = self.client.post(url, data)
            self.assertIn(r.status_code, (200, 302), r.content[:400])
        self.assertEqual(PackingTransaction.objects.count(), before)
        rows = list(BillPackingLine.objects.filter(bill=bill))
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0].qty, rows[0].actual_weight_kg), (D("10.000"), D("23.400")))
        self.assertEqual(_bal(self.white), (D("90.000"), D("216.600")))

    def test_t20_bill_delete_through_ui_reverses_once(self):
        self._open(self.white, "10", "100")
        slip = self._slip([(self.white, "2", "20")])
        bill = Bill.from_dispatch(slip, user=self.user)
        r = self.client.post(reverse("bill-delete", args=[bill.pk]))
        self.assertEqual(r.status_code, 302)
        self.assertFalse(Bill.objects.filter(pk=bill.pk).exists())
        self.assertFalse(BillPackingLine.objects.exists())
        self.assertEqual(_bal(self.white), (D("10.000"), D("100.000")))
        self.assertEqual(_bal(self.white, self.mehta), (D("0.000"), D("0.000")))
        self.assertEqual(Dispatch.objects.filter(pk=slip.pk).count(), 1)

    def test_t27_documents_render_after_packing_flow(self):
        self._open(self.white, "100", "240.0")
        slip = self._slip([(self.white, "10", "23.4"), (self.black, "5", "11.2")])
        bill = Bill.from_dispatch(slip, user=self.user)
        for url in (
            reverse("dispatch-detail", args=[slip.pk]),
            reverse("dispatch-print", args=[slip.pk]),
            reverse("bill-edit", args=[bill.pk]),
            reverse("bill-print", args=[bill.pk]),
            reverse("report-reels"),
            reverse("report-reel-ledger") + f"?party={self.mehta.pk}",
            reverse("report-reel-ledger") + "?party=none",
            reverse("report-reel-statement", args=[self.mehta.pk]),
        ):
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 200)


@override_settings(REQUIRE_OWNER_2FA=False)
class QaLedgerEdgeTests(PackingQaBase):
    def test_ledger_page_two_continues_the_running_balance(self):
        for i in range(105):
            self._open(self.white, "1", "2")
        r = self.client.get(reverse("report-reel-ledger") + "?page=2")
        self.assertEqual(r.status_code, 200)
        rows = r.context["rows"]
        self.assertEqual(len(rows), 5)
        self.assertEqual(rows[0].balance_qty, D("101.000"))
        self.assertEqual(rows[-1].balance_qty, D("105.000"))
        self.assertEqual(rows[-1].balance_weight, D("210.000"))
        self.assertEqual(rows[-1].balance_qty, _bal(self.white)[0])

    def test_inactive_material_with_stock_still_reconciles(self):
        self._open(self.white, "10", "100")
        self.white.is_active = False
        self.white.save(update_fields=["is_active"])
        plant = {b["type"].code: (b["qty"], b["weight"]) for b in returnable.plant_balances()}
        self.assertIn("white", plant)
        self.assertEqual(plant["white"], _bal(self.white))
        r = self.client.get(reverse("packaging-type-list"))
        self.assertEqual(r.status_code, 200)


@override_settings(REQUIRE_OWNER_2FA=False)
class QaPackingLifecycleTests(PackingQaBase):
    def test_cancel_after_gate_restores_packing_once(self):
        self._open(self.white, "10", "100")
        slip = self._slip([(self.white, "2", "20")])
        self.assertEqual(_bal(self.white), (D("8.000"), D("80.000")))
        self.assertEqual(
            self.client.post(reverse("dispatch-cancel", args=[slip.pk])).status_code, 302,
        )
        slip.refresh_from_db()
        self.assertEqual(slip.status, Dispatch.Status.CANCELLED)
        self.assertEqual(_bal(self.white), (D("10.000"), D("100.000")))
        self.assertEqual(_bal(self.white, self.mehta), (D("0.000"), D("0.000")))
        slip.cancel(user=self.user)
        self.assertEqual(_bal(self.white), (D("10.000"), D("100.000")))

    def test_removing_packing_after_gate_returns_it_to_the_factory(self):
        self._open(self.white, "10", "100")
        self._post_slip('{"white": {"qty": "2", "weight": "20"}}')
        slip = Dispatch.objects.get()
        slip.gate_scan(user=self.user)
        self.assertEqual(self._post_slip("{}", pk=slip.pk).status_code, 302)
        self.assertEqual(_bal(self.white), (D("10.000"), D("100.000")))
        self.assertEqual(_bal(self.white, self.mehta), (D("0.000"), D("0.000")))

    def test_same_material_on_two_lines_aggregates_into_one_row(self):
        slip = Dispatch.objects.create(
            party=self.mehta, transport_name="Self", vehicle_number="MH12AB1234",
        )
        for wt in ("20", "17.6"):
            dl = DispatchLine.objects.create(
                dispatch=slip, product=self.prod, units=D("100"), weight_kg=D("100"),
            )
            DispatchPackingLine.objects.create(
                dispatch_line=dl, packing_material=self.white, qty=D("2"), actual_weight_kg=D(wt),
            )
        slip.gate_scan(user=self.user)
        self.assertEqual(PackingTransaction.objects.filter(dispatch=slip).count(), 1)
        self.assertEqual(_bal(self.white), (D("-4.000"), D("-37.600")))

    def test_empty_return_round_trip_and_cap(self):
        from .models import EmptyReturn, EmptyReturnLine

        self._open(self.white, "10", "100")
        self._slip([(self.white, "4", "40")])
        er = EmptyReturn.objects.create(party=self.mehta)
        EmptyReturnLine.objects.create(
            empty_return=er, packaging_type=self.white, qty=D("3"), actual_weight_kg=D("29.5"),
        )
        returnable.post_empty_return(er, user=self.user)
        self.assertEqual(_bal(self.white), (D("9.000"), D("89.500")))
        self.assertEqual(_bal(self.white, self.mehta), (D("1.000"), D("10.500")))
        over = EmptyReturn.objects.create(party=self.mehta)
        EmptyReturnLine.objects.create(
            empty_return=over, packaging_type=self.white, qty=D("5"), actual_weight_kg=D("1"),
        )
        with self.assertRaises(ValidationError):
            returnable.post_empty_return(over, user=self.user)
        self.assertEqual(_bal(self.white), (D("9.000"), D("89.500")))

    def test_bill_snapshot_follows_a_later_dispatch_packing_edit(self):
        self._open(self.white, "100", "240")
        self._post_slip('{"white": {"qty": "10", "weight": "23.4"}}')
        slip = Dispatch.objects.get()
        slip.gate_scan(user=self.user)
        bill = Bill.from_dispatch(slip, user=self.user)
        self._post_slip('{"white": {"qty": "12", "weight": "28.1"}}', pk=slip.pk)
        bill.sync_returnable_packing(user=self.user)
        row = BillPackingLine.objects.get(bill=bill)
        self.assertEqual((row.qty, row.actual_weight_kg), (D("12.000"), D("28.100")))
        self.assertEqual(_bal(self.white), (D("88.000"), D("211.900")))
        self.assertEqual(PackingTransaction.objects.filter(dispatch=slip).count(), 1)
        issue = PackingTransaction.objects.get(dispatch=slip)
        self.assertEqual(issue.transaction_type, PackingTransaction.TransactionType.DISPATCH_ISSUE)
        self.assertEqual((issue.quantity, issue.actual_weight_kg), (D("-12.000"), D("-28.100")))


@override_settings(REQUIRE_OWNER_2FA=False)
class QaReportSmokeTests(PackingQaBase):
    """Every report renders with packing data present (a Phase-5 leftover 500'd here)."""

    def test_reports_render_with_packing_data(self):
        from django.urls import get_resolver

        self._open(self.white, "100", "240")
        slip = self._slip([(self.white, "10", "23.4"), (self.black, "5", "11.2")])
        Bill.from_dispatch(slip, user=self.user)
        names = [
            name for name in get_resolver().reverse_dict.keys()
            if isinstance(name, str) and name.startswith("report-")
        ]
        self.assertGreater(len(names), 30)
        hit = 0
        for name in sorted(names):
            try:
                url = reverse(name)
            except Exception:
                continue
            with self.subTest(name=name):
                self.assertEqual(self.client.get(url).status_code, 200)
                hit += 1
        self.assertGreater(hit, 30)


@override_settings(REQUIRE_OWNER_2FA=False)
class QaBillPackingUiTests(PackingQaBase):
    def test_bill_form_shows_only_the_stored_snapshot(self):
        slip = self._slip([(self.white, "10", "23.4")])
        bill = Bill.from_dispatch(slip, user=self.user)
        body = self.client.get(
            reverse("bill-edit", args=[bill.pk]) + "?mode=edit",
        ).content.decode()
        # packing display is the DB snapshot, never re-derived from the rate panel
        self.assertNotIn("packingFromRatePanel", body)
        self.assertNotIn("packing_json", body)
        self.assertIn("23.4", body)

    def test_blank_bill_without_packing_posts_no_packing(self):
        r = self.client.post("/bills/new/?kind=invoice", {
            "party": str(self.mehta.pk),
            "bill_date": "2026-01-10",
            "supply_type": "B2B",
            "gst_percent": "18",
            "tax_amount": "0",
            "lines-TOTAL_FORMS": "1",
            "lines-INITIAL_FORMS": "0",
            "lines-MIN_NUM_FORMS": "0",
            "lines-MAX_NUM_FORMS": "1000",
            "lines-0-product": str(self.prod.pk),
            "lines-0-description": "Copper",
            "lines-0-units": "500",
            "lines-0-rate": "100",
            "lines-0-gst_percent": "18",
            "lines-0-discount_percent": "0",
            "lines-0-sort_order": "0",
            "charges-TOTAL_FORMS": "0",
            "charges-INITIAL_FORMS": "0",
            "charges-MIN_NUM_FORMS": "0",
            "charges-MAX_NUM_FORMS": "1000",
        })
        self.assertEqual(r.status_code, 302, r.content[:400])
        self.assertEqual(Bill.objects.count(), 1)
        self.assertEqual(Dispatch.objects.count(), 1)  # bill-first slip
        self.assertFalse(BillPackingLine.objects.exists())
        self.assertFalse(PackingTransaction.objects.exists())


@override_settings(REQUIRE_OWNER_2FA=False)
class QaPackingPurchaseTests(PackingQaBase):
    """Packing purchases (Phase 9 code already merged) must stay in the packing domain."""

    def _purchase(self, qty="100", wt="240"):
        from .models import Purchase, PurchaseLine

        supplier = Party.objects.create(
            name="Reel Co", party_type=Party.Type.SUPPLIER, state_code="27",
        )
        pur = Purchase.objects.create(party=supplier, purchase_date=self.today)
        line = PurchaseLine.objects.create(
            purchase=pur, packing_material=self.white, qty=D(qty),
            actual_weight_kg=D(wt), rate=D("50"),
        )
        return pur, line

    def setUp(self):
        from datetime import date

        super().setUp()
        self.today = date(2026, 1, 15)

    def test_purchase_edit_and_delete_track_the_packing_balance(self):
        pur, line = self._purchase()
        self.assertEqual(_bal(self.white), (D("100.000"), D("240.000")))
        self.assertFalse(StockLedger.objects.exists())
        line.qty = D("80")
        line.actual_weight_kg = D("190.5")
        line.save()
        self.assertEqual(_bal(self.white), (D("80.000"), D("190.500")))
        pur.delete()
        self.assertEqual(_bal(self.white), (D("0.000"), D("0.000")))

    def test_packing_purchase_rows_have_no_party_and_stay_positive(self):
        self._purchase()
        row = PackingTransaction.objects.get()
        self.assertIsNone(row.party_id)
        self.assertGreater(row.quantity, 0)
        self.assertEqual(
            row.transaction_type, PackingTransaction.TransactionType.PURCHASE,
        )
        self.assertEqual(
            self.client.get(reverse("report-reel-ledger")).context["rows"][0].in_qty,
            D("100.000"),
        )


@override_settings(REQUIRE_OWNER_2FA=False)
class QaStockInScreenTests(PackingQaBase):
    def test_scrap_and_adjustment_can_be_posted_from_the_master_screen(self):
        body = self.client.get(reverse("packaging-type-list")).content.decode()
        for kind in ("opening", "adjustment", "scrap"):
            self.assertIn(f'value="{kind}"', body)
        url = reverse("packaging-receive")
        self.client.post(url, {
            "kind": "opening", "type": self.white.pk, "qty": "10", "weight": "100",
        })
        self.client.post(url, {
            "kind": "scrap", "type": self.white.pk, "qty": "2", "weight": "19.5",
        })
        self.client.post(url, {
            "kind": "adjustment", "type": self.white.pk, "qty": "1", "weight": "9",
        })
        self.assertEqual(_bal(self.white), (D("9.000"), D("89.500")))
        r = self.client.get(reverse("report-reel-ledger"))
        self.assertEqual([row.transaction_type for row in r.context["rows"]],
                         ["opening", "scrap", "adjustment"])
