"""Optional returnable packing material: raw copper none, finished W/B, charak Charak."""

import json
from decimal import Decimal

from django.test import TestCase, override_settings
from django.urls import reverse
from django.contrib.auth.models import User

from .models import (
    Bill, BillLine, BillPackingLine, CompanyProfile, Dispatch, DispatchLine, EmptyReturn, EmptyReturnLine,
    PackagingType, Party, Product, ProductCategory, RateVariable, ReturnableLedger, Unit,
)
from . import returnable
from .forms import DispatchLineForm


def _party():
    return Party.objects.create(
        name="Packing Customer", party_type=Party.Type.CUSTOMER, state_code="27",
    )


def _slip(party, product, units="10", packing=None):
    slip = Dispatch(
        party=party, transport_name="Self", vehicle_number="MH12AB1234",
    )
    slip.save()
    DispatchLine.objects.create(
        dispatch=slip, product=product, units=Decimal(units),
        packing_qty=packing or {},
    )
    return slip


@override_settings(REQUIRE_OWNER_2FA=False)
class ReturnablePackingTests(TestCase):
    def setUp(self):
        Unit.ensure_standards()
        PackagingType.ensure_defaults()
        self.kg = Unit.objects.get(code="KG")
        CompanyProfile.objects.create(name="ORFLAX", gstin="27AAAAA0000A1Z5", state_code="27")
        self.user = User.objects.create_user("office", password="x", is_superuser=True)
        self.party = _party()

        self.raw_cat = ProductCategory.objects.create(
            name="Copper", code="copper-test-raw", goods_type="raw_material",
            tracks_returnable_packaging=False,
        )
        self.fin_cat = ProductCategory.objects.create(
            name="Copper Finished", code="copper-test-fin", goods_type="finished_goods",
            tracks_returnable_packaging=True,
        )
        self.chk_cat = ProductCategory.objects.create(
            name="Copper Charak Finished", code="copper-test-chk", goods_type="finished_goods",
            tracks_returnable_packaging=True,
        )
        types = {t.code: t for t in PackagingType.objects.all()}
        self.white, self.black, self.charak = types["white"], types["black"], types["charak"]
        self.fin_cat.packaging_types.set([self.white, self.black])
        self.chk_cat.packaging_types.set([self.charak])
        RateVariable.objects.create(
            category=self.fin_cat, code="no_of_reels", name="no of white packing",
            scope="line", default_value=Decimal("0"), packaging_type=self.white,
        )
        RateVariable.objects.create(
            category=self.fin_cat, code="no_of_black_reels", name="no of black packing",
            scope="line", default_value=Decimal("0"), packaging_type=self.black,
        )

        self.raw = Product.objects.create(name="Copper 16 No.", unit=self.kg, category=self.raw_cat)
        self.fin = Product.objects.create(name="Copper 223/8.8", unit=self.kg, category=self.fin_cat)
        self.chk = Product.objects.create(name="Copper 232 Charak", unit=self.kg, category=self.chk_cat)

    def test_kg_line_nets_from_packing_tare(self):
        form = DispatchLineForm(data={
            "product": self.fin.pk,
            "weight_kg": "100",
            "packing_qty": '{"black": "10"}',
        })
        self.assertTrue(form.is_valid(), form.errors)
        line = form.save(commit=False)
        self.assertEqual(line.weight_kg, Decimal("100"))
        self.assertEqual(line.units, Decimal("98.100"))
        self.assertEqual(line.packing_qty, {"black": "10"})
        rows = line.print_rows()
        self.assertEqual(rows[0]["unit"], "KGS")
        self.assertEqual(rows[0]["gross"], "100")
        self.assertEqual(rows[0]["nos"], "10")
        self.assertEqual(rows[0]["pkg_wt"], "0.19")
        self.assertEqual(rows[0]["pkg"], "Black Reel")
        self.assertEqual(rows[0]["pkg_total"], "1.9")
        self.assertEqual(rows[0]["net"], "98.1")

    def test_raw_kg_allows_packing_for_tare(self):
        form = DispatchLineForm(data={
            "product": self.raw.pk,
            "weight_kg": "50",
            "packing_qty": '{"white": "10"}',
        })
        self.assertTrue(form.is_valid(), form.errors)
        line = form.save(commit=False)
        self.assertEqual(line.units, Decimal("48.700"))
        self.assertEqual(line.packing_qty, {"white": "10"})

    def test_finished_issues_white_black_at_gate(self):
        slip = _slip(self.party, self.fin, "166.100", {"white": "0", "black": "30"})
        self.assertTrue(slip.gate_scan(user=self.user))
        self.assertEqual(returnable.plant_qty(self.black), Decimal("0"))
        self.assertEqual(returnable.customer_qty(self.party, self.black), Decimal("30"))
        self.assertEqual(returnable.plant_qty(self.white), Decimal("0"))
        self.assertEqual(self.fin.on_hand, Decimal("-166.100"))

    def test_kg_line_accepts_any_named_packing(self):
        form = DispatchLineForm(data={
            "product": self.fin.pk,
            "weight_kg": "10",
            "packing_qty": '{"white": "2", "charak": "1"}',
        })
        self.assertTrue(form.is_valid(), form.errors)
        line = form.save(commit=False)
        self.assertEqual(line.units, Decimal("9.740"))
        self.assertEqual(line.packing_qty, {"white": "2", "charak": "1"})

    def test_non_kg_qty_optional_net_ignores_packing(self):
        nos = Unit.objects.get(code="NOS")
        box = Product.objects.create(name="Carton", unit=nos, category=self.fin_cat)
        form = DispatchLineForm(data={
            "product": box.pk,
            "units": "20",
            "weight_kg": "80.5",
            "packing_qty": '{"black": "10"}',
        })
        self.assertTrue(form.is_valid(), form.errors)
        line = form.save(commit=False)
        self.assertEqual(line.units, Decimal("20"))
        self.assertEqual(line.weight_kg, Decimal("80.5"))
        self.assertEqual(line.packing_qty, {})
        rows = line.print_rows()
        self.assertEqual(rows[0]["unit"], "NOS")
        self.assertEqual(rows[0]["gross"], "")
        self.assertEqual(rows[0]["pkg"], "")
        self.assertEqual(rows[0]["net"], "80.5")

    def test_dispatch_form_named_packing_columns(self):
        self.client.force_login(self.user)
        r = self.client.get(reverse("dispatch-new"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Item Name")
        self.assertContains(r, "Gross WT")
        self.assertContains(r, "Packing Material")
        self.assertContains(r, "Pkg WT")
        self.assertContains(r, "Net WT")
        self.assertContains(r, "White Reel")
        self.assertContains(r, "Black Reel")
        self.assertContains(r, "Nos × wt of packing material")
        self.assertNotContains(r, 'colspan="2"')
        self.assertNotContains(r, ">W</th>")
        self.assertNotContains(r, ">Charak</th>")
        self.assertNotContains(r, "Qty (stock unit)")
        self.assertNotContains(r, "Weight kg (opt)")

    def test_dispatch_form_post_kg_packing(self):
        self.client.force_login(self.user)
        r = self.client.post(reverse("dispatch-new"), {
            "party": str(self.party.pk),
            "transport_name": "Self",
            "vehicle_number": "MH12AB1234",
            "notes": "",
            "lines-TOTAL_FORMS": "1",
            "lines-INITIAL_FORMS": "0",
            "lines-MIN_NUM_FORMS": "0",
            "lines-MAX_NUM_FORMS": "1000",
            "lines-0-product": str(self.fin.pk),
            "lines-0-weight_kg": "100",
            "lines-0-packing_qty": '{"white": "10"}',
        })
        self.assertEqual(r.status_code, 302, r.content[:800])
        line = Dispatch.objects.get().lines.get()
        self.assertEqual(line.product_id, self.fin.pk)
        self.assertEqual(line.weight_kg, Decimal("100"))
        self.assertEqual(line.units, Decimal("98.700"))
        self.assertEqual(line.packing_qty, {"white": "10"})

    def test_print_kg_packing_columns(self):
        self.client.force_login(self.user)
        slip = _slip(self.party, self.fin, "98.700", {"white": "10"})
        line = slip.lines.get()
        line.weight_kg = Decimal("100")
        line.save(update_fields=["weight_kg"])
        r = self.client.get(reverse("dispatch-print", args=[slip.pk]))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Item Name")
        self.assertContains(r, "UNIT")
        self.assertContains(r, "Gross WT")
        self.assertContains(r, "Wt of Pkg")
        self.assertContains(r, "Pkg WT")
        self.assertContains(r, "Net WT")
        self.assertContains(r, "White Reel")
        self.assertContains(r, "KGS")
        self.assertContains(r, "98.7")
        self.assertContains(r, "0.13")
        self.assertContains(r, "1.3")
        detail = self.client.get(reverse("dispatch-detail", args=[slip.pk]))
        self.assertContains(detail, "Pkg WT")
        self.assertContains(detail, "1.3")
        self.assertNotContains(r, "Weight kg")
        self.assertNotContains(r, "38(W)")

    def test_charak_issues_charak_only(self):
        slip = _slip(self.party, self.chk, "250", {"charak": "2"})
        slip.gate_scan(user=self.user)
        self.assertEqual(returnable.customer_qty(self.party, self.charak), Decimal("2"))
        self.assertEqual(returnable.customer_qty(self.party, self.white), Decimal("0"))

    def test_category_flag_off_skips_ledger(self):
        other = ProductCategory.objects.create(name="PVC", code="pvc-test")
        sku = Product.objects.create(name="PVC mix", unit=self.kg, category=other)
        slip = _slip(self.party, sku, "5", {"white": "99"})
        slip.gate_scan(user=self.user)
        self.assertFalse(ReturnableLedger.objects.filter(dispatch=slip).exists())

    def test_empty_return_moves_customer_to_plant(self):
        slip = _slip(self.party, self.fin, "10", {"white": "8"})
        slip.gate_scan(user=self.user)
        er = EmptyReturn.objects.create(party=self.party)
        EmptyReturnLine.objects.create(empty_return=er, packaging_type=self.white, qty=Decimal("5"))
        self.assertTrue(er.post(user=self.user))
        self.assertEqual(returnable.customer_qty(self.party, self.white), Decimal("3"))
        self.assertEqual(returnable.plant_qty(self.white), Decimal("5"))

    def test_cancel_dispatch_reverses_packing(self):
        slip = _slip(self.party, self.fin, "10", {"white": "4", "black": "1"})
        slip.gate_scan(user=self.user)
        slip.cancel(user=self.user)
        self.assertEqual(returnable.customer_qty(self.party, self.white), Decimal("0"))
        self.assertEqual(returnable.plant_qty(self.white), Decimal("0"))

    def test_from_dispatch_seeds_rate_qty_codes(self):
        slip = _slip(self.party, self.fin, "17.98", {"white": "4"})
        bill = Bill.from_dispatch(slip)
        line = bill.lines.get()
        self.assertEqual(line.rate_calc["inputs"]["no_of_reels"], 4.0)
        pack = line.packing_items.get()
        self.assertEqual(pack.packaging_type_id, self.white.pk)
        self.assertEqual(pack.qty, Decimal("4"))

    def test_bill_packing_qty_posts_without_formula(self):
        cat = ProductCategory.objects.create(
            name="Bare finished", code="bare-fin-pack", goods_type="finished_goods",
        )
        sku = Product.objects.create(name="Bare wire", unit=self.kg, category=cat)
        bill = Bill.objects.create(party=self.party)
        line = BillLine.objects.create(
            bill=bill, product=sku, description=sku.name,
            units=Decimal("10"), rate=Decimal("1400"),
        )
        BillPackingLine.objects.create(
            bill=bill, bill_line=line, packaging_type=self.white, qty=Decimal("7"),
        )
        bill.ensure_dispatch_slip(user=self.user)
        self.assertEqual(returnable.customer_qty(self.party, self.white), Decimal("7"))
        self.assertEqual(bill.dispatch.lines.get().packing_qty.get("white"), "7")

    def test_bill_packing_edit_updates_ledger(self):
        bill = Bill.objects.create(party=self.party)
        line = BillLine.objects.create(
            bill=bill, product=self.fin, description=self.fin.name,
            units=Decimal("10"), rate=Decimal("1400"),
        )
        BillPackingLine.objects.create(
            bill=bill, bill_line=line, packaging_type=self.white, qty=Decimal("7"),
        )
        bill.ensure_dispatch_slip(user=self.user)
        self.assertEqual(returnable.customer_qty(self.party, self.white), Decimal("7"))
        row = line.packing_items.get()
        row.qty = Decimal("3")
        row.save(update_fields=["qty"])
        bill.sync_returnable_packing(user=self.user)
        self.assertEqual(returnable.customer_qty(self.party, self.white), Decimal("3"))
        self.assertEqual(bill.dispatch.lines.get().packing_qty.get("white"), "3")

    def test_formula_reel_count_posts_packing(self):
        bill = Bill.objects.create(party=self.party)
        BillLine.objects.create(
            bill=bill, product=self.fin, description=self.fin.name,
            units=Decimal("167.05"), rate=Decimal("1400"),
            rate_calc={
                "category": self.fin_cat.pk,
                "inputs": {"no_of_reels": 100, "no_of_black_reels": 0, "gross_weight": 180.05},
            },
        )
        dispatch = bill.ensure_dispatch_slip(user=self.user)
        dline = dispatch.lines.get()
        self.assertEqual(dline.packing_qty.get("white"), "100")
        self.assertEqual(returnable.customer_qty(self.party, self.white), Decimal("100"))
        self.assertTrue(ReturnableLedger.objects.filter(dispatch=dispatch).exists())

    def test_gate_is_idempotent_for_packing(self):
        slip = _slip(self.party, self.fin, "10", {"white": "3"})
        slip.gate_scan(user=self.user)
        slip.gate_scan(user=self.user)
        self.assertEqual(ReturnableLedger.objects.filter(dispatch=slip).count(), 1)

    def test_known_live_codes_map(self):
        self.raw_cat.code = "copper"
        self.raw_cat.save(update_fields=["code"])
        self.fin_cat.code = "copper-finished"
        self.fin_cat.save(update_fields=["code"])
        self.chk_cat.code = "copper-charak-finished"
        self.chk_cat.save(update_fields=["code"])
        self.raw_cat.tracks_returnable_packaging = True
        self.raw_cat.save(update_fields=["tracks_returnable_packaging"])
        self.raw_cat.packaging_types.set([self.white])
        ProductCategory.apply_known_packing_defaults()
        raw = ProductCategory.objects.get(code="copper")
        fin = ProductCategory.objects.get(code="copper-finished")
        chk = ProductCategory.objects.get(code="copper-charak-finished")
        self.assertFalse(raw.tracks_returnable_packaging)
        self.assertEqual(raw.packaging_types.count(), 0)
        self.assertTrue(fin.tracks_returnable_packaging)
        self.assertEqual(set(fin.packaging_types.values_list("code", flat=True)), {"white", "black"})
        self.assertTrue(chk.tracks_returnable_packaging)
        self.assertEqual(set(chk.packaging_types.values_list("code", flat=True)), {"charak"})

    def test_packing_report_and_empty_return_pages(self):
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(reverse("report-reels")).status_code, 200)
        self.assertEqual(self.client.get(reverse("packaging-type-list")).status_code, 200)
        self.assertEqual(self.client.get(reverse("empty-return-new")).status_code, 200)
        slip = _slip(self.party, self.fin, "10", {"white": "2"})
        slip.gate_scan(user=self.user)
        r = self.client.get(reverse("report-reel-statement", args=[self.party.pk]))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "White")
        self.assertContains(r, self.party.name)
        self.assertNotContains(r, "Reel")

    def test_packing_ledger_links_dispatch_and_uses_slip_date(self):
        self.client.force_login(self.user)
        slip = _slip(self.party, self.fin, "10", {"white": "2"})
        slip.gate_scan(user=self.user)
        line = slip.lines.get()
        line.packing_qty = {"white": "1"}
        line.save(update_fields=["packing_qty"])
        returnable.sync_dispatch_issue(slip, user=self.user)
        adj = ReturnableLedger.objects.get(
            dispatch=slip, reason=ReturnableLedger.Reason.ADJUSTMENT,
        )
        self.assertEqual(adj.created_at, slip.created_at)
        r = self.client.get(reverse("report-reel-ledger"), {
            "type": str(self.white.pk), "party": str(self.party.pk),
        })
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, f'href="/dispatch/{slip.pk}/"')
        self.assertContains(r, slip.slip_no)
        self.assertContains(r, "<b>Total</b>")
        self.assertContains(r, ">Total</th>")

    def test_empty_return_packing_lookup_uses_master_and_customer_ledger(self):
        self.client.force_login(self.user)
        slip = _slip(self.party, self.fin, "10", {"white": "2"})
        slip.gate_scan(user=self.user)
        r = self.client.get(reverse("empty-return-new"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "title: \"Packing type\"")
        self.assertContains(r, '"code": "white"')
        self.assertContains(r, '"code": "black"')
        payload = json.loads(r.context["packing_types_json"])
        codes = {row["code"] for row in payload}
        self.assertEqual(codes, set(PackagingType.objects.filter(is_active=True).values_list("code", flat=True)))
        held = json.loads(r.context["packing_outstanding_json"])
        self.assertEqual(held[str(self.party.pk)][str(self.white.pk)], "2")

    def test_flagged_variable_posts_packing_on_bill(self):
        cat = ProductCategory.objects.create(
            name="Copper Flagged", code="copper-flagged", goods_type="finished_goods",
        )
        RateVariable.objects.create(
            category=cat, code="white_count", name="White packing",
            scope="line", packaging_type=self.white,
        )
        sku = Product.objects.create(name="Flagged wire", unit=self.kg, category=cat)
        bill = Bill.objects.create(party=self.party)
        BillLine.objects.create(
            bill=bill, product=sku, description=sku.name,
            units=Decimal("10"), rate=Decimal("1400"),
            rate_calc={"category": cat.pk, "inputs": {"white_count": 7}},
        )
        bill.ensure_dispatch_slip(user=self.user)
        self.assertEqual(returnable.customer_qty(self.party, self.white), Decimal("7"))

    def test_rate_sheet_saves_packing_flag(self):
        self.client.force_login(self.user)
        r = self.client.get(f"/categories/{self.fin_cat.pk}/sheet/")
        self.assertContains(r, "Packing material")
        self.assertContains(r, "no seed")
        r = self.client.post(f"/categories/{self.fin_cat.pk}/sheet/save/", json.dumps({
            "variables": [
                {"code": "gross_weight", "name": "Gross", "scope": "line", "default_value": 0},
                {
                    "code": "white_qty", "name": "White packing", "scope": "line",
                    "default_value": 0, "packaging_type": self.white.pk,
                },
            ],
            "formulas": [
                {"code": "rate", "name": "Rate", "expression": "1", "is_rate": True},
            ],
        }), content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)
        var = self.fin_cat.variables.get(code="white_qty")
        self.assertEqual(var.packaging_type_id, self.white.pk)
        self.assertTrue(self.fin_cat.packaging_types.filter(pk=self.white.pk).exists())

    def test_product_form_has_no_packing_column(self):
        self.client.force_login(self.user)
        r = self.client.get(reverse("product-new"))
        self.assertNotContains(r, "packing_types")
        self.assertContains(r, "On bill")

    def test_packaging_type_create(self):
        self.client.force_login(self.user)
        r = self.client.get(reverse("packaging-type-new"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "New packing item")
        r = self.client.post(reverse("packaging-type-new"), {
            "code": "drum", "name": "Drum", "short_label": "Dr",
            "tare_kg": "1.500", "rate_qty_code": "", "is_active": "on",
        })
        self.assertEqual(r.status_code, 302)
        drum = PackagingType.objects.get(code="drum")
        self.assertEqual(drum.name, "Drum")
        self.assertEqual(drum.tare_kg, Decimal("1.500"))

    def test_bill_form_has_no_separate_packing_box(self):
        self.client.force_login(self.user)
        r = self.client.get(reverse("bill-new") + "?source=blank")
        self.assertEqual(r.status_code, 200)
        self.assertNotContains(r, "packStrip")
        self.assertNotContains(r, "Independent of the rate formula")
        self.assertContains(r, "packingFromRatePanel")
        self.assertContains(r, "linePacking")

    def test_save_bill_packing_from_payload(self):
        bill = Bill.objects.create(party=self.party)
        line = BillLine.objects.create(
            bill=bill, product=self.fin, description=self.fin.name,
            units=Decimal("10"), rate=Decimal("1400"),
        )

        class _Form:
            cleaned_data = {"DELETE": False}
            instance = line

        class _Formset:
            forms = [_Form()]

        returnable.save_bill_packing_from_payload(bill, _Formset(), json.dumps([
            [{"type_id": self.white.pk, "qty": "8"}, {"type_id": self.black.pk, "qty": "0"}],
        ]))
        rows = {r.packaging_type.code: r.qty for r in line.packing_items.all()}
        self.assertEqual(rows, {"white": Decimal("8")})
        returnable.save_bill_packing_from_payload(bill, _Formset(), "[]")
        self.assertFalse(line.packing_items.exists())

    def test_save_bill_packing_uses_rate_reel_count(self):
        bill = Bill.objects.create(party=self.party)
        line = BillLine.objects.create(
            bill=bill, product=self.fin, description=self.fin.name,
            units=Decimal("10"), rate=Decimal("1400"),
            rate_calc={
                "category": self.fin_cat.pk,
                "inputs": {"no_of_reels": 4, "no_of_black_reels": 1},
            },
        )

        class _Form:
            cleaned_data = {"DELETE": False}
            instance = line

        class _Formset:
            forms = [_Form()]

        returnable.save_bill_packing_from_payload(bill, _Formset(), json.dumps([
            [{"type_id": self.white.pk, "qty": "8"}, {"type_id": self.charak.pk, "qty": "2"}],
        ]))
        rows = {r.packaging_type.code: r.qty for r in line.packing_items.all()}
        self.assertEqual(rows, {"white": Decimal("4"), "black": Decimal("1")})

    def test_backfill_copies_rate_reel_counts_to_packing_account(self):
        bill = Bill.objects.create(party=self.party)
        BillLine.objects.create(
            bill=bill, product=self.fin, description=self.fin.name,
            units=Decimal("17.98"), rate=Decimal("1400"),
            rate_calc={
                "category": self.fin_cat.pk,
                "inputs": {"no_of_reels": 4, "no_of_black_reels": 0},
            },
        )
        n_lines, _n_slips = returnable.backfill_bill_packing_from_rate()
        self.assertEqual(n_lines, 1)
        pack = bill.lines.get().packing_items.get()
        self.assertEqual(pack.packaging_type_id, self.white.pk)
        self.assertEqual(pack.qty, Decimal("4"))
        bill.ensure_dispatch_slip(user=self.user)
        self.assertEqual(returnable.customer_qty(self.party, self.white), Decimal("4"))

    def test_results_snapshot_maps_reel_count(self):
        bill = Bill.objects.create(party=self.party)
        line = BillLine.objects.create(
            bill=bill, product=self.fin, description=self.fin.name,
            units=Decimal("10"), rate=Decimal("1400"),
            rate_calc={
                "category": self.fin_cat.pk,
                "results": [{"kind": "input", "code": "no_of_reels", "value": 6}],
            },
        )
        self.assertEqual(returnable.effective_packing_qty(line).get("white"), "6")


@override_settings(REQUIRE_OWNER_2FA=False)
class PackingFullCycleTests(TestCase):
    """Receive empties → production loads → dispatch issues → empty return."""

    def setUp(self):
        from .models import ProductionEntry, ProductionEntryLine

        Unit.ensure_standards()
        PackagingType.ensure_defaults()
        self.kg = Unit.objects.get(code="KG")
        CompanyProfile.objects.create(name="ORFLAX", gstin="27AAAAA0000A1Z5", state_code="27")
        self.user = User.objects.create_user("office", password="x", is_superuser=True)
        self.party = _party()
        self.white = PackagingType.objects.get(code="white")
        cat = ProductCategory.objects.create(
            name="Copper Finished", code="copper-cycle-fin", goods_type="finished_goods",
            tracks_returnable_packaging=True,
        )
        cat.packaging_types.set([self.white])
        self.fin = Product.objects.create(name="Copper 223/8.8", unit=self.kg, category=cat)
        # receive 100 empties
        ReturnableLedger.objects.create(
            packaging_type=self.white, party=None, delta_qty=Decimal("100"),
            reason=ReturnableLedger.Reason.PURCHASE,
        )
        self.entry = ProductionEntry.objects.create(created_by=self.user)
        self.line = ProductionEntryLine(
            entry=self.entry, product=self.fin, qty=Decimal("100"),
            packing_qty={"white": "40"},
        )
        self.line.save()

    def _bal(self):
        Loc = ReturnableLedger.Location
        return (
            returnable.plant_qty(self.white, Loc.EMPTY),
            returnable.plant_qty(self.white, Loc.LOADED),
            returnable.customer_qty(self.party, self.white),
        )

    def test_full_cycle_ledger(self):
        returnable.sync_production_packing(self.entry, user=self.user)
        self.assertEqual(self._bal(), (Decimal("60"), Decimal("0"), Decimal("0")))

        slip = _slip(self.party, self.fin, "10", {"white": "40"})
        slip.gate_scan(user=self.user)
        self.assertEqual(self._bal(), (Decimal("60"), Decimal("0"), Decimal("40")))

        er = EmptyReturn.objects.create(party=self.party)
        EmptyReturnLine.objects.create(empty_return=er, packaging_type=self.white, qty=Decimal("40"))
        er.post(user=self.user)
        self.assertEqual(self._bal(), (Decimal("100"), Decimal("0"), Decimal("0")))

    def test_production_sync_is_incremental_and_reversible(self):
        returnable.sync_production_packing(self.entry, user=self.user)
        returnable.sync_production_packing(self.entry, user=self.user)  # idempotent
        self.assertEqual(self._bal(), (Decimal("60"), Decimal("0"), Decimal("0")))

        self.line.packing_qty = {"white": "25"}
        self.line.save()
        returnable.sync_production_packing(self.entry, user=self.user)
        self.assertEqual(self._bal(), (Decimal("75"), Decimal("0"), Decimal("0")))

        self.entry.delete()
        self.assertEqual(self._bal(), (Decimal("100"), Decimal("0"), Decimal("0")))

    def test_production_form_posts_line_packing(self):
        from .models import ProductionEntry

        self.client.force_login(self.user)
        r = self.client.post("/production/new/", {
            "doc_no": "9001",
            "entry_date": "2026-09-12",
            "lines-TOTAL_FORMS": "1",
            "lines-INITIAL_FORMS": "0",
            "lines-MIN_NUM_FORMS": "0",
            "lines-MAX_NUM_FORMS": "1000",
            "lines-0-product": str(self.fin.pk),
            "lines-0-qty": "100",
            "lines-0-packing_qty": '{"white": "22"}',
            "lines-0-sort_order": "0",
        })
        self.assertEqual(r.status_code, 302)
        entry = ProductionEntry.objects.get(doc_no=9001)
        self.assertEqual(entry.lines.get().packing_qty, {"white": "22"})
        Loc = ReturnableLedger.Location
        self.assertEqual(returnable.plant_qty(self.white, Loc.LOADED), Decimal("0"))
        self.assertEqual(returnable.plant_qty(self.white, Loc.EMPTY), Decimal("78"))

    def test_production_empty_may_go_negative(self):
        from .models import ProductionEntry, ProductionEntryLine

        ReturnableLedger.objects.filter(reason=ReturnableLedger.Reason.PURCHASE).delete()
        entry = ProductionEntry.objects.create(created_by=self.user)
        ProductionEntryLine.objects.create(
            entry=entry, product=self.fin, qty=Decimal("210"),
            packing_qty={"white": "100"},
        )
        returnable.sync_production_packing(entry, user=self.user)
        Loc = ReturnableLedger.Location
        self.assertEqual(returnable.plant_qty(self.white, Loc.EMPTY), Decimal("-100"))
        self.assertEqual(returnable.plant_qty(self.white, Loc.LOADED), Decimal("0"))

    def test_packing_ledger_page_running_balance(self):
        returnable.sync_production_packing(self.entry, user=self.user)
        slip = _slip(self.party, self.fin, "10", {"white": "40"})
        slip.gate_scan(user=self.user)
        er = EmptyReturn.objects.create(party=self.party)
        EmptyReturnLine.objects.create(empty_return=er, packaging_type=self.white, qty=Decimal("40"))
        er.post(user=self.user)

        self.client.force_login(self.user)
        r = self.client.get(f"/reports/reels/ledger/?type={self.white.pk}&party=plant")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.context["with_balance"])
        self.assertEqual(r.context["closing"], Decimal("100"))
        self.assertContains(r, "Used in production")
        # customer account view balances to zero after the return
        r = self.client.get(f"/reports/reels/ledger/?type={self.white.pk}&party={self.party.pk}")
        self.assertEqual(r.context["closing"], Decimal("0"))
        # unfiltered movement list still renders
        r = self.client.get("/reports/reels/ledger/")
        self.assertEqual(r.status_code, 200)
        self.assertFalse(r.context["with_balance"])
