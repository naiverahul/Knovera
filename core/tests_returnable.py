"""Optional returnable packing material: raw copper none, finished W/B, charak Charak."""

import json
from decimal import Decimal
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.db.models import Sum
from django.test import TestCase, override_settings
from django.urls import reverse
from django.contrib.auth.models import User
from django.utils import timezone

from .models import (
    Bill, BillLine, BillPackingLine, CompanyProfile, Dispatch, DispatchLine,
    DispatchPackingLine, EmptyReturn, EmptyReturnLine,
    PackingMaterial, PackingTransaction, Party, Product, ProductCategory,
    ProductionEntry, ProductionEntryLine, RateVariable, Unit,
)
from . import returnable
from .forms import DispatchLineForm, EmptyReturnLineForm


def _party():
    return Party.objects.create(
        name="Packing Customer", party_type=Party.Type.CUSTOMER, state_code="27",
    )


def _slip(party, product, units="10", packing=None, packing_weight=None):
    slip = Dispatch(
        party=party, transport_name="Self", vehicle_number="MH12AB1234",
    )
    slip.save()
    line = DispatchLine.objects.create(
        dispatch=slip, product=product, units=Decimal(units),
    )
    types = {t.code: t for t in PackingMaterial.objects.all()}
    weights = packing_weight or {}
    for code, qty in (packing or {}).items():
        ptype = types.get(code)
        n = Decimal(str(qty))
        if ptype is None or n <= 0:
            continue
        wt = Decimal(str(weights.get(code, "0")))
        DispatchPackingLine.objects.create(
            dispatch_line=line, packing_material=ptype, qty=n, actual_weight_kg=wt,
        )
    return slip


def _pack_qty(line):
    return returnable.packing_qty_from_dispatch_line(line)


def _pack_wt(material, party=None):
    """party=None → factory weight; party set → weight still with that customer."""
    qs = PackingTransaction.objects.filter(packing_material=material)
    if party is not None:
        qs = qs.filter(party=party)
    total = qs.aggregate(s=Sum("actual_weight_kg"))["s"] or Decimal("0")
    return total if party is None else -total


@override_settings(REQUIRE_OWNER_2FA=False)
class ReturnablePackingTests(TestCase):
    def setUp(self):
        Unit.ensure_standards()
        PackingMaterial.ensure_defaults()
        self.kg = Unit.objects.get(code="KG")
        CompanyProfile.objects.create(name="ORFLAX", gstin="27AAAAA0000A1Z5", state_code="27")
        self.user = User.objects.create_user("office", password="x", is_superuser=True)
        self.party = _party()

        self.raw_cat = ProductCategory.objects.create(
            name="Copper", code="copper-test-raw", goods_type="raw_material",
        )
        self.fin_cat = ProductCategory.objects.create(
            name="Copper Finished", code="copper-test-fin", goods_type="finished_goods",
        )
        self.chk_cat = ProductCategory.objects.create(
            name="Copper Charak Finished", code="copper-test-chk", goods_type="finished_goods",
        )
        types = {t.code: t for t in PackingMaterial.objects.all()}
        self.white, self.black, self.charak = types["white"], types["black"], types["charak"]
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

    def test_packing_material_ensure_defaults_has_no_weight_field(self):
        PackingMaterial.ensure_defaults()
        by_code = {
            t.code: t
            for t in PackingMaterial.objects.filter(code__in=["white", "black", "charak"])
        }
        self.assertEqual(by_code["white"].name, "White")
        self.assertEqual(by_code["black"].name, "Black")
        self.assertEqual(by_code["charak"].name, "Charak")
        field_names = {f.name for f in PackingMaterial._meta.local_fields}
        self.assertNotIn("tare_kg", field_names)
        self.assertNotIn("rate_qty_code", field_names)

    def test_kg_line_nets_from_packing_tare(self):
        form = DispatchLineForm(data={
            "product": self.fin.pk,
            "weight_kg": "100",
            "packing_payload": '{"black": {"qty": "10", "weight": "15"}}',
        })
        self.assertTrue(form.is_valid(), form.errors)
        line = form.save(commit=False)
        self.assertEqual(line.weight_kg, Decimal("100"))
        self.assertEqual(line.units, Decimal("85.000"))
        self.assertEqual(form.cleaned_data["_packing_payload"]["black"][0], Decimal("10"))
        rows = line.print_rows()
        self.assertEqual(rows[0]["unit"], "KGS")
        self.assertEqual(rows[0]["gross"], "100")
        self.assertEqual(rows[0]["nos"], "10")
        self.assertEqual(rows[0]["pkg_wt"], "1.5")
        self.assertEqual(rows[0]["pkg"], "Black Reel")
        self.assertEqual(rows[0]["pkg_total"], "15")
        self.assertEqual(rows[0]["net"], "85")

    def test_raw_kg_allows_packing_for_tare(self):
        form = DispatchLineForm(data={
            "product": self.raw.pk,
            "weight_kg": "50",
            "packing_payload": '{"white": "10"}',
        })
        self.assertTrue(form.is_valid(), form.errors)
        line = form.save(commit=False)
        self.assertEqual(line.units, Decimal("50.000"))
        self.assertEqual(form.cleaned_data["_packing_payload"]["white"][0], Decimal("10"))

    def test_finished_issues_white_black_at_gate(self):
        slip = _slip(self.party, self.fin, "166.100", {"white": "0", "black": "30"})
        self.assertTrue(slip.gate_scan(user=self.user))
        self.assertEqual(returnable.plant_qty(self.black), Decimal("-30"))
        self.assertEqual(returnable.customer_qty(self.party, self.black), Decimal("30"))
        self.assertEqual(returnable.plant_qty(self.white), Decimal("0"))
        self.assertEqual(self.fin.on_hand, Decimal("-166.100"))

    def test_kg_line_accepts_any_named_packing(self):
        form = DispatchLineForm(data={
            "product": self.fin.pk,
            "weight_kg": "10",
            "packing_payload": '{"white": "2", "charak": "1"}',
        })
        self.assertTrue(form.is_valid(), form.errors)
        line = form.save(commit=False)
        self.assertEqual(line.units, Decimal("10.000"))
        self.assertEqual(form.cleaned_data["_packing_payload"]["white"][0], Decimal("2"))
        self.assertEqual(form.cleaned_data["_packing_payload"]["charak"][0], Decimal("1"))

    def test_totals_from_dispatch_counts_any_active_packing(self):
        slip = _slip(self.party, self.raw, "50", {"white": "10", "charak": "2"})
        totals = {t.code: q for t, (q, _w) in returnable._totals_from_dispatch(slip).items()}
        self.assertEqual(totals["white"], Decimal("10"))
        self.assertEqual(totals["charak"], Decimal("2"))

    def test_non_kg_qty_optional_net_ignores_packing(self):
        nos = Unit.objects.get(code="NOS")
        box = Product.objects.create(name="Carton", unit=nos, category=self.fin_cat)
        form = DispatchLineForm(data={
            "product": box.pk,
            "units": "20",
            "weight_kg": "80.5",
            "packing_payload": '{"black": "10"}',
        })
        self.assertTrue(form.is_valid(), form.errors)
        line = form.save(commit=False)
        self.assertEqual(line.units, Decimal("20"))
        self.assertEqual(line.weight_kg, Decimal("80.5"))
        self.assertEqual(form.cleaned_data["_packing_payload"], {})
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
        self.assertContains(r, "weight of one packing material (kg)")
        self.assertNotContains(r, 'colspan="2"')
        self.assertNotContains(r, ">W</th>")
        self.assertNotContains(r, ">Charak</th>")
        self.assertNotContains(r, "Qty (stock unit)")
        self.assertNotContains(r, "Weight kg (opt)")
        codes = {row["code"] for row in json.loads(r.context["packing_types_json"])}
        self.assertEqual(
            codes,
            set(PackingMaterial.objects.filter(is_active=True).values_list("code", flat=True)),
        )
        self.assertIn("charak", codes)
        meta = json.loads(r.context["product_meta_json"])
        self.assertNotIn("packing", meta[str(self.raw.pk)])
        self.assertNotIn("packing", meta[str(self.fin.pk)])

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
            "lines-0-packing_payload": '{"white": {"qty": "10", "weight": "12.5"}}',
        })
        self.assertEqual(r.status_code, 302, r.content[:800])
        line = Dispatch.objects.get().lines.get()
        self.assertEqual(line.product_id, self.fin.pk)
        self.assertEqual(line.weight_kg, Decimal("100"))
        self.assertEqual(line.units, Decimal("87.500"))
        self.assertEqual(_pack_qty(line), {"white": "10"})
        self.assertEqual(line.packing_lines.get().actual_weight_kg, Decimal("12.500"))

    def test_print_kg_packing_columns(self):
        self.client.force_login(self.user)
        slip = _slip(
            self.party, self.fin, "973.48", {"white": "204"},
            packing_weight={"white": "26.52"},
        )
        line = slip.lines.get()
        line.weight_kg = Decimal("1000")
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
        self.assertContains(r, ">1000<")
        self.assertContains(r, ">0.13<")
        self.assertContains(r, ">26.52<")
        self.assertContains(r, ">973.48<")
        detail = self.client.get(reverse("dispatch-detail", args=[slip.pk]))
        self.assertContains(detail, "Pkg WT")
        self.assertContains(detail, ">0.13<")
        self.assertNotContains(r, "Weight kg")
        self.assertNotContains(r, "38(W)")

    def test_charak_issues_charak_only(self):
        slip = _slip(self.party, self.chk, "250", {"charak": "2"})
        slip.gate_scan(user=self.user)
        self.assertEqual(returnable.customer_qty(self.party, self.charak), Decimal("2"))
        self.assertEqual(returnable.customer_qty(self.party, self.white), Decimal("0"))

    def test_any_active_packing_posts_ledger(self):
        other = ProductCategory.objects.create(name="PVC", code="pvc-test")
        sku = Product.objects.create(name="PVC mix", unit=self.kg, category=other)
        slip = _slip(self.party, sku, "5", {"white": "99"})
        slip.gate_scan(user=self.user)
        self.assertTrue(PackingTransaction.objects.filter(dispatch=slip).exists())
        self.assertEqual(returnable.customer_qty(self.party, self.white), Decimal("99"))
        self.assertEqual(returnable.plant_qty(self.white), Decimal("-99"))

    def test_empty_return_moves_customer_to_plant(self):
        slip = _slip(self.party, self.fin, "10", {"white": "8"}, {"white": "18.4"})
        slip.gate_scan(user=self.user)
        er = EmptyReturn.objects.create(party=self.party)
        EmptyReturnLine.objects.create(
            empty_return=er, packaging_type=self.white,
            qty=Decimal("5"), actual_weight_kg=Decimal("10"),
        )
        self.assertTrue(er.post(user=self.user))
        self.assertEqual(returnable.customer_qty(self.party, self.white), Decimal("3"))
        self.assertEqual(returnable.customer_weight(self.party, self.white), Decimal("8.400"))
        self.assertEqual(returnable.plant_qty(self.white), Decimal("-3"))
        tx = PackingTransaction.objects.get(
            empty_return=er,
            transaction_type=PackingTransaction.TransactionType.EMPTY_RETURN,
        )
        self.assertEqual(tx.quantity, Decimal("5"))
        self.assertEqual(tx.actual_weight_kg, Decimal("10"))

    def test_empty_return_rejects_over_outstanding_qty(self):
        slip = _slip(self.party, self.fin, "10", {"white": "8"}, {"white": "18.4"})
        slip.gate_scan(user=self.user)
        er = EmptyReturn.objects.create(party=self.party)
        EmptyReturnLine.objects.create(
            empty_return=er, packaging_type=self.white,
            qty=Decimal("9"), actual_weight_kg=Decimal("1"),
        )
        with self.assertRaises(ValidationError) as cm:
            er.post(user=self.user)
        self.assertIn("Cannot return 9 white", str(cm.exception))
        self.assertIn("customer holds 8", str(cm.exception))
        self.assertFalse(PackingTransaction.objects.filter(empty_return=er).exists())
        self.assertEqual(returnable.customer_qty(self.party, self.white), Decimal("8"))

    def test_empty_return_rejects_over_outstanding_weight(self):
        slip = _slip(self.party, self.fin, "10", {"white": "8"}, {"white": "18.4"})
        slip.gate_scan(user=self.user)
        er = EmptyReturn.objects.create(party=self.party)
        EmptyReturnLine.objects.create(
            empty_return=er, packaging_type=self.white,
            qty=Decimal("4"), actual_weight_kg=Decimal("18.401"),
        )
        with self.assertRaises(ValidationError) as cm:
            er.post(user=self.user)
        self.assertIn("Cannot return 18.401 kg white", str(cm.exception))
        self.assertIn("customer holds 18.4 kg", str(cm.exception))
        self.assertFalse(PackingTransaction.objects.filter(empty_return=er).exists())
        self.assertEqual(returnable.customer_weight(self.party, self.white), Decimal("18.400"))

    def test_empty_return_form_rejects_over_return(self):
        self.client.force_login(self.user)
        slip = _slip(self.party, self.fin, "10", {"white": "8"}, {"white": "18.4"})
        slip.gate_scan(user=self.user)
        r = self.client.post(reverse("empty-return-new"), {
            "party": str(self.party.pk),
            "return_date": str(timezone.localdate()),
            "notes": "",
            "lines-TOTAL_FORMS": "1",
            "lines-INITIAL_FORMS": "0",
            "lines-MIN_NUM_FORMS": "0",
            "lines-MAX_NUM_FORMS": "1000",
            "lines-0-packaging_type": str(self.white.pk),
            "lines-0-qty": "8",
            "lines-0-actual_weight_kg": "20",
        })
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Cannot return 20 kg white")
        self.assertEqual(EmptyReturn.objects.count(), 0)
        self.assertEqual(returnable.customer_qty(self.party, self.white), Decimal("8"))

    def test_empty_return_form_partial_posts(self):
        self.client.force_login(self.user)
        slip = _slip(self.party, self.fin, "10", {"white": "8"}, {"white": "18.4"})
        slip.gate_scan(user=self.user)
        r = self.client.post(reverse("empty-return-new"), {
            "party": str(self.party.pk),
            "return_date": str(timezone.localdate()),
            "notes": "",
            "lines-TOTAL_FORMS": "1",
            "lines-INITIAL_FORMS": "0",
            "lines-MIN_NUM_FORMS": "0",
            "lines-MAX_NUM_FORMS": "1000",
            "lines-0-packaging_type": str(self.white.pk),
            "lines-0-qty": "3",
            "lines-0-actual_weight_kg": "6.2",
        })
        self.assertEqual(r.status_code, 302, r.content[:800])
        self.assertEqual(returnable.customer_qty(self.party, self.white), Decimal("5"))
        self.assertEqual(returnable.customer_weight(self.party, self.white), Decimal("12.200"))

    def _posted_return(self, qty="3", weight="6.2"):
        slip = _slip(self.party, self.fin, "10", {"white": "8"}, {"white": "18.4"})
        slip.gate_scan(user=self.user)
        er = EmptyReturn.objects.create(party=self.party, notes="gate")
        line = EmptyReturnLine.objects.create(
            empty_return=er, packaging_type=self.white,
            qty=Decimal(qty), actual_weight_kg=Decimal(weight),
        )
        er.post(user=self.user)
        return er, line

    def _edit_payload(self, er, line, qty, weight, party=None):
        return {
            "party": str(party or er.party_id),
            "return_date": er.return_date.isoformat(),
            "notes": "edited",
            "lines-TOTAL_FORMS": "1",
            "lines-INITIAL_FORMS": "1",
            "lines-MIN_NUM_FORMS": "0",
            "lines-MAX_NUM_FORMS": "1000",
            "lines-0-id": str(line.pk),
            "lines-0-packaging_type": str(line.packaging_type_id),
            "lines-0-qty": qty,
            "lines-0-actual_weight_kg": weight,
        }

    def test_empty_return_view_offers_modify_and_delete(self):
        self.client.force_login(self.user)
        er, _line = self._posted_return()
        page = self.client.get(reverse("empty-return-edit", args=[er.pk]))
        self.assertContains(page, "Modify")
        self.assertContains(page, "Delete")
        self.assertContains(page, 'id="emptyReturnDeleteForm"')
        self.assertContains(page, 'id="emptyReturnSave" title="F5 Save" disabled')
        self.assertNotContains(page, "cannot be edited")
        listing = self.client.get(reverse("empty-return-list"))
        self.assertContains(listing, "?mode=edit")
        self.assertContains(listing, "Delete")

    def test_empty_return_edit_rewrites_ledger(self):
        self.client.force_login(self.user)
        er, line = self._posted_return()
        tx_pk = PackingTransaction.objects.get(empty_return=er).pk
        r = self.client.post(
            reverse("empty-return-edit", args=[er.pk]) + "?mode=edit",
            self._edit_payload(er, line, "5", "10"),
        )
        self.assertEqual(r.status_code, 302, r.content[:800])
        self.assertEqual(returnable.customer_qty(self.party, self.white), Decimal("3"))
        self.assertEqual(returnable.customer_weight(self.party, self.white), Decimal("8.400"))
        tx = PackingTransaction.objects.get(empty_return=er)
        self.assertEqual(tx.pk, tx_pk)
        self.assertEqual(tx.quantity, Decimal("5"))
        self.assertEqual(tx.actual_weight_kg, Decimal("10"))
        line.refresh_from_db()
        self.assertEqual(line.qty, Decimal("5"))

    def test_empty_return_edit_rejects_over_original_outstanding(self):
        self.client.force_login(self.user)
        er, line = self._posted_return()
        r = self.client.post(
            reverse("empty-return-edit", args=[er.pk]) + "?mode=edit",
            self._edit_payload(er, line, "9", "1"),
        )
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Cannot return 9 white")
        self.assertContains(r, "customer holds 8")
        line.refresh_from_db()
        self.assertEqual(line.qty, Decimal("3"))
        self.assertEqual(returnable.customer_qty(self.party, self.white), Decimal("5"))

    def test_empty_return_delete_reverses_packing(self):
        self.client.force_login(self.user)
        er, _line = self._posted_return()
        r = self.client.post(reverse("empty-return-delete", args=[er.pk]))
        self.assertEqual(r.status_code, 302)
        self.assertFalse(EmptyReturn.objects.filter(pk=er.pk).exists())
        self.assertFalse(PackingTransaction.objects.filter(empty_return_id=er.pk).exists())
        self.assertEqual(returnable.customer_qty(self.party, self.white), Decimal("8"))
        self.assertEqual(returnable.customer_weight(self.party, self.white), Decimal("18.400"))
        self.assertEqual(returnable.plant_qty(self.white), Decimal("-8"))

    def test_empty_return_qty_html_step_accepts_integers(self):
        # min=0.001 + step=1 makes 240 invalid (nearest 239.001 / 240.001).
        attrs = EmptyReturnLineForm().fields["qty"].widget.attrs
        step = Decimal(str(attrs["step"]))
        min_v = Decimal(str(attrs["min"]))
        remainder = ((Decimal("240") - min_v) / step) % 1
        self.assertEqual(remainder, Decimal("0"))

    def test_cancel_dispatch_reverses_packing(self):
        slip = _slip(self.party, self.fin, "10", {"white": "4", "black": "1"})
        slip.gate_scan(user=self.user)
        slip.cancel(user=self.user)
        self.assertEqual(returnable.customer_qty(self.party, self.white), Decimal("0"))
        self.assertEqual(returnable.plant_qty(self.white), Decimal("0"))

    def test_cancel_after_full_return_does_not_go_negative(self):
        slip = _slip(
            self.party, self.fin, "10",
            {"white": "40"}, packing_weight={"white": "80"},
        )
        slip.gate_scan(user=self.user)
        er = EmptyReturn.objects.create(party=self.party)
        EmptyReturnLine.objects.create(
            empty_return=er, packaging_type=self.white,
            qty=Decimal("40"), actual_weight_kg=Decimal("80"),
        )
        er.post(user=self.user)
        self.assertEqual(returnable.customer_qty(self.party, self.white), Decimal("0"))
        slip.cancel(user=self.user)
        self.assertEqual(returnable.customer_qty(self.party, self.white), Decimal("0"))
        self.assertEqual(returnable.customer_weight(self.party, self.white), Decimal("0"))
        self.assertGreaterEqual(returnable.customer_qty(self.party, self.white), Decimal("0"))

    def test_from_dispatch_seeds_rate_qty_codes(self):
        slip = _slip(self.party, self.fin, "17.98", {"white": "4"})
        bill = Bill.from_dispatch(slip)
        line = bill.lines.get()
        self.assertEqual(line.rate_calc["inputs"]["no_of_reels"], 4.0)
        pack = line.packing_items.get()
        self.assertEqual(pack.packaging_type_id, self.white.pk)
        self.assertEqual(pack.qty, Decimal("4"))
        self.assertEqual(pack.actual_weight_kg, Decimal("0"))

    def test_bill_packing_matches_dispatch_snapshot(self):
        slip = _slip(
            self.party, self.fin, "17.98",
            {"white": "8"}, packing_weight={"white": "18.4"},
        )
        bill = Bill.from_dispatch(slip)
        line = bill.lines.get()
        line.rate_calc = {
            "category": self.fin_cat.pk,
            "inputs": {"no_of_reels": 4, "no_of_black_reels": 1},
        }
        line.save(update_fields=["rate_calc"])
        bill.sync_returnable_packing(user=self.user)
        pack = line.packing_items.get()
        self.assertEqual(pack.packaging_type_id, self.white.pk)
        self.assertEqual(pack.qty, Decimal("8"))
        self.assertEqual(pack.actual_weight_kg, Decimal("18.400"))
        self.assertFalse(line.packing_items.filter(packaging_type=self.black).exists())
        line.packing_items.all().delete()
        bill.ensure_dispatch_slip(user=self.user)
        pack = bill.lines.get().packing_items.get()
        self.assertEqual(pack.qty, Decimal("8"))
        self.assertEqual(pack.actual_weight_kg, Decimal("18.400"))
        dpack = bill.dispatch.lines.get().packing_lines.get()
        self.assertEqual(dpack.qty, Decimal("8"))
        self.assertEqual(dpack.actual_weight_kg, Decimal("18.400"))

    def test_dispatch_packing_posts_without_formula(self):
        cat = ProductCategory.objects.create(
            name="Bare finished", code="bare-fin-pack", goods_type="finished_goods",
        )
        sku = Product.objects.create(name="Bare wire", unit=self.kg, category=cat)
        slip = _slip(self.party, sku, "10", {"white": "7"}, packing_weight={"white": "12"})
        slip.gate_scan(user=self.user)
        bill = Bill.from_dispatch(slip)
        pack = bill.lines.get().packing_items.get()
        self.assertEqual(returnable.customer_qty(self.party, self.white), Decimal("7"))
        self.assertEqual(pack.qty, Decimal("7"))
        self.assertEqual(pack.actual_weight_kg, Decimal("12.000"))

    def test_dispatch_packing_edit_updates_bill_snapshot(self):
        slip = _slip(
            self.party, self.fin, "10",
            {"white": "7"}, packing_weight={"white": "10"},
        )
        slip.gate_scan(user=self.user)
        bill = Bill.from_dispatch(slip)
        row = slip.lines.get().packing_lines.get()
        row.qty = Decimal("3")
        row.actual_weight_kg = Decimal("4.5")
        row.save(update_fields=["qty", "actual_weight_kg"])
        bill.sync_returnable_packing(user=self.user)
        pack = bill.lines.get().packing_items.get()
        self.assertEqual(returnable.customer_qty(self.party, self.white), Decimal("3"))
        self.assertEqual(pack.qty, Decimal("3"))
        self.assertEqual(pack.actual_weight_kg, Decimal("4.500"))

    def test_formula_reel_count_does_not_write_packing(self):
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
        self.assertFalse(dispatch.lines.get().packing_lines.exists())
        self.assertFalse(bill.lines.get().packing_items.exists())
        self.assertEqual(returnable.customer_qty(self.party, self.white), Decimal("0"))
        self.assertFalse(PackingTransaction.objects.filter(dispatch=dispatch).exists())

    def test_credit_note_returns_packing(self):
        slip = _slip(
            self.party, self.fin, "17.98",
            {"white": "8"}, packing_weight={"white": "18.4"},
        )
        slip.gate_scan(user=self.user)
        invoice = Bill.from_dispatch(slip)
        self.assertEqual(returnable.customer_qty(self.party, self.white), Decimal("8"))
        self.assertEqual(returnable.plant_qty(self.white), Decimal("-8"))
        self.assertEqual(_pack_wt(self.white, self.party), Decimal("18.400"))
        self.assertEqual(_pack_wt(self.white), Decimal("-18.400"))

        note = Bill.objects.create(
            party=self.party,
            doc_type=Bill.DocType.CREDIT_NOTE,
            against_bill=invoice,
        )
        line = BillLine.objects.create(
            bill=note, product=self.fin, description=self.fin.name,
            units=Decimal("17.98"), rate=Decimal("1400"),
        )
        BillPackingLine.objects.create(
            bill=note, bill_line=line, packaging_type=self.white,
            qty=Decimal("8"), actual_weight_kg=Decimal("18.400"),
        )
        note.sync_return_stock(user=self.user)
        self.assertEqual(returnable.customer_qty(self.party, self.white), Decimal("0"))
        self.assertEqual(returnable.plant_qty(self.white), Decimal("0"))
        self.assertEqual(_pack_wt(self.white, self.party), Decimal("0"))
        self.assertEqual(_pack_wt(self.white), Decimal("0"))

    def test_deleted_bill_packing_shows_cancelled_and_hides(self):
        slip = _slip(
            self.party, self.fin, "17.98",
            {"white": "8"}, packing_weight={"white": "18.4"},
        )
        slip.gate_scan(user=self.user)
        bill = Bill.from_dispatch(slip)
        bill.delete()
        self.client.force_login(self.user)
        url = reverse("report-reel-ledger")
        shown = self.client.get(url, {"type": str(self.white.pk), "hide_cancelled": "0"})
        self.assertEqual(shown.status_code, 200)
        cancelled = [row for row in shown.context["rows"] if row.cancelled]
        self.assertEqual(len(cancelled), 2)
        self.assertContains(shown, "Cancelled")
        self.assertContains(shown, "cancelled")
        self.assertNotContains(shown, "Adjustment")
        self.assertNotContains(shown, "8.000")
        self.assertEqual(shown.context["closing"], Decimal("0"))
        self.assertEqual(shown.context["total_in"], Decimal("0"))
        self.assertEqual(shown.context["total_out"], Decimal("0"))
        for row in cancelled:
            self.assertEqual(row.balance_qty, Decimal("0"))
        hidden = self.client.get(url, {"type": str(self.white.pk)})
        self.assertEqual(list(hidden.context["rows"]), [])
        self.assertTrue(hidden.context["hide_cancelled"])
        self.assertEqual(hidden.context["closing"], Decimal("0"))
        statement = self.client.get(
            reverse("report-reel-statement", args=[self.party.pk]),
            {"hide_cancelled": "0"},
        )
        moves = statement.context["moves"]
        self.assertEqual(len(moves), 2)
        self.assertTrue(all(m["cancelled"] for m in moves))
        self.assertEqual(moves[-1]["balance_qty"], Decimal("0"))
        self.assertContains(statement, "Hide cancelled")
        hidden_stmt = self.client.get(reverse("report-reel-statement", args=[self.party.pk]))
        self.assertEqual(hidden_stmt.context["moves"], [])

    def test_reissue_after_bill_delete_keeps_only_the_new_issue(self):
        slip = _slip(
            self.party, self.fin, "17.98",
            {"white": "8"}, packing_weight={"white": "18.4"},
        )
        slip.gate_scan(user=self.user)
        Bill.from_dispatch(slip).delete()
        returnable.sync_dispatch_issue(slip, user=self.user)
        self.client.force_login(self.user)
        url = reverse("report-reel-ledger")
        shown = self.client.get(url, {"type": str(self.white.pk), "hide_cancelled": "0"})
        cancelled = [row for row in shown.context["rows"] if row.cancelled]
        live = [row for row in shown.context["rows"] if not row.cancelled]
        self.assertEqual(len(cancelled), 2)
        self.assertEqual(len(live), 1)
        self.assertEqual(live[0].out_qty, Decimal("8"))
        self.assertNotContains(shown, "Adjustment")
        self.assertEqual(shown.context["closing"], Decimal("-8"))
        self.assertEqual(shown.context["total_out"], Decimal("8"))
        self.assertEqual(shown.context["total_in"], Decimal("0"))
        hidden = self.client.get(url, {"type": str(self.white.pk), "hide_cancelled": "1"})
        self.assertEqual(len(hidden.context["rows"]), 1)
        self.assertEqual(hidden.context["rows"][0].out_qty, Decimal("8"))
        self.assertNotContains(hidden, "Adjustment")
        self.assertNotContains(hidden, "Delete bill")

    def test_second_sync_after_reissue_does_not_duplicate(self):
        slip = _slip(
            self.party, self.fin, "17.98",
            {"white": "8"}, packing_weight={"white": "18.4"},
        )
        slip.gate_scan(user=self.user)
        Bill.from_dispatch(slip).delete()
        returnable.sync_dispatch_issue(slip, user=self.user)
        returnable.sync_dispatch_issue(slip, user=self.user)
        issues = PackingTransaction.objects.filter(
            dispatch=slip,
            transaction_type=PackingTransaction.TransactionType.DISPATCH_ISSUE,
        )
        live_ids = set(returnable.cancelled_packing_ids())
        live = [row for row in issues if row.pk not in live_ids]
        self.assertEqual(len(live), 1)
        self.assertEqual(live[0].quantity, Decimal("-8"))

    def test_fold_duplicate_keeps_one_live_on_rebilled_slip(self):
        slip = _slip(
            self.party, self.fin, "10",
            {"white": "342"}, packing_weight={"white": "44.460"},
        )
        slip.gate_scan(user=self.user)
        Bill.from_dispatch(slip).delete()
        returnable.sync_dispatch_issue(slip, user=self.user)
        PackingTransaction.objects.create(
            packing_material=self.white, party=self.party,
            quantity=Decimal("-342"), actual_weight_kg=Decimal("-44.460"),
            transaction_type=PackingTransaction.TransactionType.DISPATCH_ISSUE,
            dispatch=slip, note=f"Issue {slip.slip_no}",
        )
        marker = Bill(party=self.party, created_by=self.user, dispatch=slip)
        marker.save()
        Dispatch.objects.filter(pk=slip.pk).update(linked_bill=marker)
        self.assertTrue(Dispatch.objects.get(pk=slip.pk).is_billed)
        returnable.fold_duplicate_dispatch_issues()
        cancelled = returnable.cancelled_packing_ids()
        live = [
            row for row in PackingTransaction.objects.filter(
                dispatch=slip,
                transaction_type=PackingTransaction.TransactionType.DISPATCH_ISSUE,
            )
            if row.pk not in cancelled
        ]
        self.assertEqual(len(live), 1)
        self.assertEqual(live[0].quantity, Decimal("-342"))

    def test_fold_duplicate_drops_reissue_on_deleted_unbilled_slip(self):
        slip = _slip(
            self.party, self.fin, "10",
            {"white": "86"}, packing_weight={"white": "10"},
        )
        slip.gate_scan(user=self.user)
        Bill.from_dispatch(slip).delete()
        PackingTransaction.objects.create(
            packing_material=self.white, party=self.party,
            quantity=Decimal("-86"), actual_weight_kg=Decimal("-10"),
            transaction_type=PackingTransaction.TransactionType.DISPATCH_ISSUE,
            dispatch=slip, note=f"Issue {slip.slip_no}",
        )
        returnable.fold_duplicate_dispatch_issues()
        cancelled = returnable.cancelled_packing_ids()
        live = [
            row for row in PackingTransaction.objects.filter(dispatch=slip)
            if row.pk not in cancelled
        ]
        self.assertEqual(live, [])
        self.assertEqual(
            PackingTransaction.objects.filter(dispatch=slip).aggregate(
                q=Sum("quantity"),
            )["q"],
            Decimal("0"),
        )

    def test_deleted_slip_rows_with_null_dispatch_show_cancelled(self):
        slip = _slip(
            self.party, self.fin, "10",
            {"white": "453"}, packing_weight={"white": "58.890"},
        )
        slip.gate_scan(user=self.user)
        slip.cancel(user=self.user)
        PackingTransaction.objects.filter(dispatch=slip).update(dispatch=None)
        self.client.force_login(self.user)
        url = reverse("report-reel-ledger")
        shown = self.client.get(url, {"type": str(self.white.pk), "hide_cancelled": "0"})
        rows = list(shown.context["rows"])
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(row.cancelled for row in rows))
        self.assertContains(shown, "Cancelled")
        self.assertNotContains(shown, "Adjustment")
        self.assertNotContains(shown, "453")
        self.assertEqual(shown.context["closing"], Decimal("0"))
        self.assertEqual(shown.context["total_in"], Decimal("0"))
        self.assertEqual(shown.context["total_out"], Decimal("0"))
        hidden = self.client.get(url, {"type": str(self.white.pk)})
        self.assertEqual(list(hidden.context["rows"]), [])
        self.assertEqual(hidden.context["closing"], Decimal("0"))

    def test_slip_qty_adjust_is_not_cancelled(self):
        slip = _slip(self.party, self.fin, "10", {"white": "4"}, {"white": "9"})
        slip.gate_scan(user=self.user)
        line = slip.lines.get().packing_lines.get()
        line.qty = Decimal("2")
        line.save(update_fields=["qty"])
        returnable.sync_dispatch_issue(slip, user=self.user)
        self.client.force_login(self.user)
        r = self.client.get(reverse("report-reel-ledger"), {"type": str(self.white.pk)})
        self.assertTrue(r.context["rows"])
        self.assertFalse(any(row.cancelled for row in r.context["rows"]))
        self.assertContains(r, "Issued with dispatch")
        self.assertNotContains(r, "Adjust")
        self.assertEqual(r.context["rows"][0].out_qty, Decimal("2"))

    def test_bill_delete_nets_packing_to_zero(self):
        slip = _slip(
            self.party, self.fin, "17.98",
            {"white": "8"}, packing_weight={"white": "18.4"},
        )
        slip.gate_scan(user=self.user)
        bill = Bill.from_dispatch(slip)
        self.assertEqual(returnable.customer_qty(self.party, self.white), Decimal("8"))
        bill.delete()
        self.assertEqual(returnable.customer_qty(self.party, self.white), Decimal("0"))
        self.assertEqual(returnable.plant_qty(self.white), Decimal("0"))
        net = PackingTransaction.objects.filter(packing_material=self.white).aggregate(
            qty=Sum("quantity"), wt=Sum("actual_weight_kg"),
        )
        self.assertEqual(net["qty"] or Decimal("0"), Decimal("0"))
        self.assertEqual(net["wt"] or Decimal("0"), Decimal("0"))

    def test_gate_is_idempotent_for_packing(self):
        slip = _slip(self.party, self.fin, "10", {"white": "3"})
        slip.gate_scan(user=self.user)
        slip.gate_scan(user=self.user)
        self.assertEqual(PackingTransaction.objects.filter(dispatch=slip).count(), 1)

    def test_packing_qty_edit_rewrites_issue_and_drops_adjust(self):
        slip = _slip(
            self.party, self.fin, "10",
            {"white": "378"}, packing_weight={"white": "49.140"},
        )
        slip.gate_scan(user=self.user)
        issue = PackingTransaction.objects.get(dispatch=slip)
        PackingTransaction.objects.create(
            packing_material=self.white, party=self.party,
            quantity=Decimal("4"), actual_weight_kg=Decimal("0.520"),
            transaction_type=PackingTransaction.TransactionType.ADJUSTMENT,
            dispatch=slip, note=f"Adjust {slip.slip_no} packing",
        )
        pl = slip.lines.get().packing_lines.get()
        pl.qty = Decimal("374")
        pl.actual_weight_kg = Decimal("48.620")
        pl.save(update_fields=["qty", "actual_weight_kg"])
        returnable.sync_dispatch_issue(slip, user=self.user)
        rows = PackingTransaction.objects.filter(dispatch=slip)
        self.assertEqual(rows.count(), 1)
        row = rows.get()
        self.assertEqual(row.pk, issue.pk)
        self.assertEqual(row.transaction_type, PackingTransaction.TransactionType.DISPATCH_ISSUE)
        self.assertEqual((row.quantity, row.actual_weight_kg), (Decimal("-374"), Decimal("-48.620")))
        self.assertEqual(row.note, f"Issue {slip.slip_no}")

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
        pl = line.packing_lines.get()
        pl.qty = Decimal("1")
        pl.save(update_fields=["qty"])
        pk = PackingTransaction.objects.get(dispatch=slip).pk
        returnable.sync_dispatch_issue(slip, user=self.user)
        issue = PackingTransaction.objects.get(dispatch=slip)
        self.assertEqual(issue.pk, pk)
        self.assertEqual(issue.transaction_type, PackingTransaction.TransactionType.DISPATCH_ISSUE)
        self.assertEqual(issue.quantity, Decimal("-1"))
        self.assertEqual(issue.created_at, slip.created_at)
        r = self.client.get(reverse("report-reel-ledger"), {
            "type": str(self.white.pk), "party": str(self.party.pk),
        })
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, f'href="/dispatch/{slip.pk}/"')
        self.assertContains(r, slip.slip_no)
        self.assertContains(r, "<b>Total</b>")
        self.assertContains(r, ">Balance (NOS)</th>")
        self.assertContains(r, ">Balance (KG)</th>")
        self.assertContains(r, ">In (NOS)</th>")
        self.assertContains(r, ">In (KG)</th>")
        self.assertNotContains(r, "Loaded")
        self.assertNotContains(r, "Empty store")
        self.assertNotContains(r, ">Location<")

    def test_ledger_ignores_legacy_location_filter(self):
        self.client.force_login(self.user)
        slip = _slip(self.party, self.fin, "10", {"white": "2"}, {"white": "4.5"})
        slip.gate_scan(user=self.user)
        r = self.client.get(reverse("report-reel-ledger"), {"location": "loaded"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(r.context["rows"]), 1)
        self.assertEqual(r.context["rows"][0].out_qty, Decimal("2"))
        self.assertEqual(r.context["rows"][0].out_weight, Decimal("4.500"))

    def test_ledger_paginates_instead_of_truncating(self):
        from .views import PACKING_LEDGER_PAGE

        PackingTransaction.objects.bulk_create([
            PackingTransaction(
                packing_material=self.white, party=self.party,
                quantity=Decimal("1"), actual_weight_kg=Decimal("2"),
                transaction_type=PackingTransaction.TransactionType.OPENING,
            )
            for _ in range(PACKING_LEDGER_PAGE + 1)
        ])
        self.client.force_login(self.user)
        params = {"type": str(self.white.pk), "party": str(self.party.pk)}
        r1 = self.client.get(reverse("report-reel-ledger"), params)
        self.assertEqual(len(r1.context["rows"]), PACKING_LEDGER_PAGE)
        self.assertTrue(r1.context["page"].has_next())
        self.assertEqual(r1.context["closing"], Decimal(PACKING_LEDGER_PAGE + 1))
        self.assertEqual(r1.context["total_in"], Decimal(PACKING_LEDGER_PAGE + 1))
        self.assertContains(r1, "Page 1 / 2")
        r2 = self.client.get(reverse("report-reel-ledger"), {**params, "page": "2"})
        self.assertEqual(len(r2.context["rows"]), 1)
        self.assertEqual(r2.context["rows"][0].balance_qty, Decimal(PACKING_LEDGER_PAGE + 1))
        self.assertEqual(r2.context["closing"], Decimal(PACKING_LEDGER_PAGE + 1))
        self.assertContains(r1, 'data-pdf-landscape="1"')
        self.assertContains(r1, 'onclick="print()"')

    @patch("core.middleware.pdf.html_to_pdf", return_value=b"%PDF-1.4\n")
    def test_ledger_pdf_lists_every_row(self, convert):
        from .views import PACKING_LEDGER_PAGE

        PackingTransaction.objects.bulk_create([
            PackingTransaction(
                packing_material=self.white, party=self.party,
                quantity=Decimal("1"), actual_weight_kg=Decimal("2"),
                transaction_type=PackingTransaction.TransactionType.OPENING,
            )
            for _ in range(PACKING_LEDGER_PAGE + 1)
        ])
        self.client.force_login(self.user)
        params = {
            "type": str(self.white.pk), "party": str(self.party.pk),
            "format": "pdf", "landscape": "1",
        }
        r = self.client.get(reverse("report-reel-ledger"), params)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r["Content-Type"], "application/pdf")
        html = convert.call_args.args[0]
        self.assertEqual(html.count(">Opening<"), PACKING_LEDGER_PAGE + 1)
        self.assertNotIn("Page 1 /", html)
        self.assertTrue(convert.call_args.args[1].landscape)

    def test_empty_return_list_paginates(self):
        from .views import EMPTY_RETURN_PAGE

        EmptyReturn.objects.bulk_create([
            EmptyReturn(
                party=self.party, slip_no=f"ERTEST{i:04d}",
                return_date=timezone.localdate(),
            )
            for i in range(EMPTY_RETURN_PAGE + 1)
        ])
        self.client.force_login(self.user)
        r = self.client.get(reverse("empty-return-list"))
        self.assertEqual(len(list(r.context["rows"])), EMPTY_RETURN_PAGE)
        self.assertTrue(r.context["page"].has_next())

    def test_seed_commands_drop_removed_fields_and_run(self):
        from pathlib import Path
        from django.core.management import call_command

        root = Path(__file__).resolve().parent / "management" / "commands"
        dead = ("tare_kg", "rate_qty_code", "ReturnableLedger", "tracks_returnable", "location=")
        for name in ("seed_demo_reels.py", "seed_ytna_dev.py"):
            blob = (root / name).read_text()
            for token in dead:
                self.assertNotIn(token, blob, name)
        call_command("seed_demo_reels")
        self.assertTrue(
            PackingTransaction.objects.filter(note__startswith="DEMO-REELS").exists()
        )

    def test_empty_return_packing_lookup_uses_master_and_customer_ledger(self):
        self.client.force_login(self.user)
        slip = _slip(self.party, self.fin, "10", {"white": "2"})
        slip.gate_scan(user=self.user)
        r = self.client.get(reverse("empty-return-new"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "title: \"Packing type\"")
        self.assertContains(r, "+ Add packing")
        self.assertContains(r, "erline-remove")
        self.assertContains(r, '"code": "white"')
        self.assertContains(r, '"code": "black"')
        payload = json.loads(r.context["packing_types_json"])
        codes = {row["code"] for row in payload}
        self.assertEqual(codes, set(PackingMaterial.objects.filter(is_active=True).values_list("code", flat=True)))
        held = json.loads(r.context["packing_outstanding_json"])
        self.assertEqual(held[str(self.party.pk)][str(self.white.pk)]["qty"], "2")

    def test_flagged_variable_does_not_post_packing_on_bill(self):
        cat = ProductCategory.objects.create(
            name="Copper Flagged", code="copper-flagged", goods_type="finished_goods",
        )
        RateVariable.objects.create(
            category=cat, code="white_count", name="White packing",
            scope="line", packaging_type=self.white,
        )
        sku = Product.objects.create(name="Flagged wire", unit=self.kg, category=cat)
        bill = Bill.objects.create(party=self.party)
        line = BillLine.objects.create(
            bill=bill, product=sku, description=sku.name,
            units=Decimal("10"), rate=Decimal("1400"),
            rate_calc={"category": cat.pk, "inputs": {"white_count": 7}},
        )
        bill.ensure_dispatch_slip(user=self.user)
        self.assertEqual(
            returnable.packing_qty_from_rate_calc(sku, line.rate_calc).get("white"),
            "7",
        )
        self.assertFalse(line.packing_items.exists())
        self.assertEqual(returnable.customer_qty(self.party, self.white), Decimal("0"))

    def test_rate_sheet_saves_packing_flag(self):
        self.client.force_login(self.user)
        r = self.client.get(f"/categories/{self.fin_cat.pk}/sheet/")
        self.assertRedirects(r, reverse("product-list"), fetch_redirect_response=False)
        var = self.fin_cat.variables.get(code="no_of_reels")
        self.assertEqual(var.packaging_type_id, self.white.pk)

    def test_product_form_has_no_packing_column(self):
        self.client.force_login(self.user)
        r = self.client.get(reverse("product-new"))
        self.assertNotContains(r, "packing_types")
        self.assertContains(r, "Goods Type")

    def test_packaging_type_create(self):
        self.client.force_login(self.user)
        r = self.client.get(reverse("packaging-type-new"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "New packing item")
        r = self.client.post(reverse("packaging-type-new"), {
            "code": "drum", "name": "Drum", "short_label": "Dr",
            "sort_order": "40", "is_active": "on",
        })
        self.assertEqual(r.status_code, 302)
        drum = PackingMaterial.objects.get(code="drum")
        self.assertEqual(drum.name, "Drum")
        self.assertEqual(drum.short_label, "Dr")

    def test_packaging_type_delete_unused(self):
        self.client.force_login(self.user)
        drum = PackingMaterial.objects.create(code="drum", name="Drum", short_label="Dr")
        r = self.client.get(reverse("packaging-type-list"))
        self.assertContains(r, f'action="{reverse("packaging-type-delete", args=[drum.pk])}"')
        r = self.client.get(reverse("packaging-type-delete", args=[drum.pk]))
        self.assertEqual(r.status_code, 302)
        self.assertTrue(PackingMaterial.objects.filter(pk=drum.pk).exists())
        r = self.client.post(reverse("packaging-type-delete", args=[drum.pk]))
        self.assertEqual(r.status_code, 302)
        self.assertFalse(PackingMaterial.objects.filter(pk=drum.pk).exists())
        self.client.get(reverse("packaging-type-list"))
        self.assertFalse(PackingMaterial.objects.filter(code="drum").exists())

    def test_packaging_type_delete_used_refuses(self):
        self.client.force_login(self.user)
        PackingTransaction.objects.create(
            packing_material=self.white, party=None, quantity=Decimal("1"),
            actual_weight_kg=Decimal("10"),
            transaction_type=PackingTransaction.TransactionType.OPENING,
        )
        r = self.client.post(reverse("packaging-type-delete", args=[self.white.pk]))
        self.assertEqual(r.status_code, 302)
        self.assertTrue(PackingMaterial.objects.filter(pk=self.white.pk).exists())
        follow = self.client.get(r.url)
        self.assertContains(follow, "Cannot delete")
        self.assertContains(follow, "packing ledger row")

    def test_bill_form_has_no_separate_packing_box(self):
        self.client.force_login(self.user)
        r = self.client.get(reverse("bill-new") + "?source=blank")
        self.assertEqual(r.status_code, 200)
        self.assertNotContains(r, "packStrip")
        self.assertNotContains(r, "Independent of the rate formula")
        # Bill packing is the dispatch snapshot: never re-derived from the rate
        # panel, never posted back from the bill screen.
        self.assertNotContains(r, "packingFromRatePanel")
        self.assertNotContains(r, "linePacking")
        self.assertNotContains(r, "packing_json")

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
        self.assertEqual(
            returnable.packing_qty_from_rate_calc(line.product, line.rate_calc).get("white"),
            "6",
        )


@override_settings(REQUIRE_OWNER_2FA=False)
class PackingFullCycleTests(TestCase):
    """Purchase → dispatch (plant − / customer +) → empty return. No production step."""

    def setUp(self):
        Unit.ensure_standards()
        PackingMaterial.ensure_defaults()
        self.kg = Unit.objects.get(code="KG")
        CompanyProfile.objects.create(name="ORFLAX", gstin="27AAAAA0000A1Z5", state_code="27")
        self.user = User.objects.create_user("office", password="x", is_superuser=True)
        self.party = _party()
        self.other = Party.objects.create(
            name="Other Customer", party_type=Party.Type.CUSTOMER, state_code="27",
        )
        self.white = PackingMaterial.objects.get(code="white")
        cat = ProductCategory.objects.create(
            name="Copper Finished", code="copper-cycle-fin", goods_type="finished_goods",
        )
        self.fin = Product.objects.create(name="Copper 223/8.8", unit=self.kg, category=cat)
        PackingTransaction.objects.create(
            packing_material=self.white, party=None,
            quantity=Decimal("100"), actual_weight_kg=Decimal("200"),
            transaction_type=PackingTransaction.TransactionType.PURCHASE,
        )

    def _bal(self):
        return (
            returnable.plant_qty(self.white),
            returnable.customer_qty(self.party, self.white),
        )

    def test_full_cycle_ledger(self):
        self.assertEqual(self._bal(), (Decimal("100"), Decimal("0")))
        self.assertEqual(sum(self._bal()), Decimal("100"))

        slip = _slip(self.party, self.fin, "10", {"white": "40"}, {"white": "80"})
        slip.gate_scan(user=self.user)
        self.assertEqual(self._bal(), (Decimal("60"), Decimal("40")))
        self.assertEqual(sum(self._bal()), Decimal("100"))

        er = EmptyReturn.objects.create(party=self.party)
        EmptyReturnLine.objects.create(empty_return=er, packaging_type=self.white, qty=Decimal("40"))
        er.post(user=self.user)
        self.assertEqual(self._bal(), (Decimal("100"), Decimal("0")))
        self.assertEqual(sum(self._bal()), Decimal("100"))

    def test_cancel_after_return_keeps_customer_at_zero(self):
        slip = _slip(self.party, self.fin, "10", {"white": "40"}, {"white": "80"})
        slip.gate_scan(user=self.user)
        er = EmptyReturn.objects.create(party=self.party)
        EmptyReturnLine.objects.create(
            empty_return=er, packaging_type=self.white,
            qty=Decimal("40"), actual_weight_kg=Decimal("80"),
        )
        er.post(user=self.user)
        self.assertEqual(self._bal(), (Decimal("100"), Decimal("0")))
        slip.cancel(user=self.user)
        self.assertEqual(self._bal(), (Decimal("100"), Decimal("0")))
        self.assertGreaterEqual(returnable.customer_qty(self.party, self.white), Decimal("0"))
        self.assertGreaterEqual(returnable.customer_weight(self.party, self.white), Decimal("0"))
        self.assertEqual(sum(self._bal()), Decimal("100"))

    def test_cancel_after_partial_return_reverses_only_outstanding(self):
        slip = _slip(self.party, self.fin, "10", {"white": "40"}, {"white": "80"})
        slip.gate_scan(user=self.user)
        er = EmptyReturn.objects.create(party=self.party)
        EmptyReturnLine.objects.create(
            empty_return=er, packaging_type=self.white,
            qty=Decimal("15"), actual_weight_kg=Decimal("30"),
        )
        er.post(user=self.user)
        self.assertEqual(self._bal(), (Decimal("75"), Decimal("25")))
        slip.cancel(user=self.user)
        self.assertEqual(self._bal(), (Decimal("100"), Decimal("0")))
        self.assertEqual(returnable.customer_weight(self.party, self.white), Decimal("0"))
        self.assertGreaterEqual(returnable.customer_qty(self.party, self.white), Decimal("0"))

    def test_gated_slip_line_edit_syncs_ledger_without_bill(self):
        self.client.force_login(self.user)
        slip = _slip(self.party, self.fin, "10", {"white": "40"})
        line = slip.lines.get()
        line.weight_kg = Decimal("100")
        line.save(update_fields=["weight_kg"])
        slip.gate_scan(user=self.user)
        self.assertEqual(returnable.customer_qty(self.party, self.white), Decimal("40"))

        r = self.client.post(reverse("dispatch-edit", args=[slip.pk]), {
            "party": str(self.party.pk),
            "transport_name": "Self",
            "vehicle_number": "MH12AB1234",
            "notes": "",
            "lines-TOTAL_FORMS": "1",
            "lines-INITIAL_FORMS": "1",
            "lines-MIN_NUM_FORMS": "0",
            "lines-MAX_NUM_FORMS": "1000",
            "lines-0-id": str(line.pk),
            "lines-0-product": str(self.fin.pk),
            "lines-0-weight_kg": "100",
            "lines-0-packing_payload": '{"white": {"qty": "25", "weight": "50"}}',
        })
        self.assertEqual(r.status_code, 302, r.content[:800])
        self.assertEqual(returnable.customer_qty(self.party, self.white), Decimal("25"))
        self.assertEqual(returnable.plant_qty(self.white), Decimal("75"))
        self.assertEqual(
            returnable.plant_qty(self.white) + returnable.customer_qty(self.party, self.white),
            Decimal("100"),
        )

    def test_party_cannot_change_after_gate(self):
        self.client.force_login(self.user)
        slip = _slip(self.party, self.fin, "10", {"white": "8"})
        line = slip.lines.get()
        line.weight_kg = Decimal("10")
        line.save(update_fields=["weight_kg"])
        slip.gate_scan(user=self.user)
        r = self.client.post(reverse("dispatch-edit", args=[slip.pk]), {
            "party": str(self.other.pk),
            "transport_name": "Self",
            "vehicle_number": "MH12AB1234",
            "notes": "",
            "lines-TOTAL_FORMS": "1",
            "lines-INITIAL_FORMS": "1",
            "lines-MIN_NUM_FORMS": "0",
            "lines-MAX_NUM_FORMS": "1000",
            "lines-0-id": str(line.pk),
            "lines-0-product": str(self.fin.pk),
            "lines-0-weight_kg": "10",
            "lines-0-packing_payload": '{"white": {"qty": "8", "weight": "0"}}',
        })
        self.assertEqual(r.status_code, 200)
        slip.refresh_from_db()
        self.assertEqual(slip.party_id, self.party.pk)
        self.assertEqual(returnable.customer_qty(self.party, self.white), Decimal("8"))
        self.assertEqual(returnable.customer_qty(self.other, self.white), Decimal("0"))


class PackingTransactionModelTests(TestCase):
    """Phase 2: table shape + plant/customer balance helpers query the new ledger."""

    def setUp(self):
        PackingMaterial.ensure_defaults()
        self.white = PackingMaterial.objects.get(code="white")
        self.party = _party()

    def test_create_row_plant_and_customer_qty_query_it(self):
        PackingTransaction.objects.create(
            packing_material=self.white,
            party=None,
            quantity=Decimal("10"),
            actual_weight_kg=Decimal("23.500"),
            transaction_type=PackingTransaction.TransactionType.PURCHASE,
        )
        PackingTransaction.objects.create(
            packing_material=self.white,
            party=self.party,
            quantity=Decimal("-4"),
            actual_weight_kg=Decimal("-9.400"),
            transaction_type=PackingTransaction.TransactionType.DISPATCH_ISSUE,
        )
        self.assertEqual(returnable.plant_qty(self.white), Decimal("6"))
        self.assertEqual(returnable.customer_qty(self.party, self.white), Decimal("4"))
        self.assertEqual(returnable.customer_qty(None, self.white), Decimal("0"))

    def test_table_columns_replace_returnable_ledger(self):
        from django.db import connection

        table = PackingTransaction._meta.db_table
        with connection.cursor() as cursor:
            cols = {c.name for c in connection.introspection.get_table_description(cursor, table)}

        # Shim: old ReturnableLedger column names must not exist on the new table.
        old_ledger_cols = {
            "location", "delta_qty", "reason", "packaging_type_id", "production_id",
        }
        self.assertTrue(old_ledger_cols.isdisjoint(cols))
        self.assertTrue({
            "packing_material_id", "party_id", "quantity", "actual_weight_kg",
            "transaction_type", "dispatch_id", "empty_return_id", "purchase_id",
            "note", "created_by_id", "created_at",
        }.issubset(cols))
        types = {c.value for c in PackingTransaction.TransactionType}
        self.assertEqual(
            types,
            {
                "opening", "purchase", "dispatch_issue",
                "empty_return", "adjustment", "scrap",
            },
        )
        self.assertNotIn("production", types)


@override_settings(REQUIRE_OWNER_2FA=False)
class ProductionDoesNotTouchPackingTests(TestCase):
    """Phase 5: FG production never writes PackingTransaction."""

    def setUp(self):
        Unit.ensure_standards()
        PackingMaterial.ensure_defaults()
        self.kg = Unit.objects.get(code="KG")
        self.user = User.objects.create_user("office", password="x", is_superuser=True)
        self.white = PackingMaterial.objects.get(code="white")
        PackingTransaction.objects.create(
            packing_material=self.white, party=None,
            quantity=Decimal("100"), actual_weight_kg=Decimal("200"),
            transaction_type=PackingTransaction.TransactionType.PURCHASE,
        )
        cat = ProductCategory.objects.create(
            name="Copper Finished", code="phase5-fin", goods_type="finished_goods",
        )
        self.fin = Product.objects.create(name="Copper 223/8.8", unit=self.kg, category=cat)

    def test_voucher_save_and_delete_leave_packing_ledger(self):
        self.client.force_login(self.user)
        plant_before = returnable.plant_qty(self.white)
        txn_before = PackingTransaction.objects.count()

        r = self.client.post(reverse("production-new"), {
            "doc_no": "1",
            "entry_date": timezone.localdate().isoformat(),
            "remarks": "",
            "lines-TOTAL_FORMS": "1",
            "lines-INITIAL_FORMS": "0",
            "lines-MIN_NUM_FORMS": "0",
            "lines-MAX_NUM_FORMS": "1000",
            "lines-0-product": str(self.fin.pk),
            "lines-0-qty": "10",
            "lines-0-sort_order": "0",
        })
        self.assertEqual(r.status_code, 302, r.content[:800])
        entry = ProductionEntry.objects.get()
        self.assertEqual(self.fin.on_hand, Decimal("10"))
        self.assertEqual(PackingTransaction.objects.count(), txn_before)
        self.assertEqual(returnable.plant_qty(self.white), plant_before)

        d = self.client.post(reverse("production-delete", args=[entry.pk]))
        self.assertEqual(d.status_code, 302)
        self.assertFalse(ProductionEntry.objects.exists())
        self.assertEqual(self.fin.on_hand, Decimal("0"))
        self.assertEqual(PackingTransaction.objects.count(), txn_before)
        self.assertEqual(returnable.plant_qty(self.white), plant_before)

    def test_line_orm_save_delete_leave_packing_ledger(self):
        plant_before = returnable.plant_qty(self.white)
        txn_before = PackingTransaction.objects.count()
        entry = ProductionEntry.objects.create(doc_no=2, created_by=self.user)
        line = ProductionEntryLine.objects.create(
            entry=entry, product=self.fin, qty=Decimal("7"),
        )
        self.assertEqual(self.fin.on_hand, Decimal("7"))
        self.assertEqual(PackingTransaction.objects.count(), txn_before)
        line.delete()
        entry.delete()
        self.assertEqual(PackingTransaction.objects.count(), txn_before)
        self.assertEqual(returnable.plant_qty(self.white), plant_before)

    def test_reel_on_entry_is_recorded_not_issued(self):
        reel = self.white
        plant_before = returnable.plant_qty(reel)
        txn_before = PackingTransaction.objects.count()
        self.client.force_login(self.user)
        r = self.client.post(reverse("production-new"), {
            "doc_no": "9",
            "entry_date": timezone.localdate().isoformat(),
            "remarks": "",
            "lines-TOTAL_FORMS": "1",
            "lines-INITIAL_FORMS": "0",
            "lines-MIN_NUM_FORMS": "0",
            "lines-MAX_NUM_FORMS": "1000",
            "lines-0-product": str(self.fin.pk),
            "lines-0-qty": "10",
            "lines-0-packing_material": str(reel.pk),
            "lines-0-reel_qty": "49",
            "lines-0-sort_order": "0",
        })
        self.assertEqual(r.status_code, 302, r.content[:800])
        line = ProductionEntryLine.objects.get()
        self.assertEqual(line.reel_qty, 49)
        self.assertEqual(line.packing_material_id, reel.pk)
        self.assertEqual(self.fin.on_hand, Decimal("10"))
        self.assertEqual(PackingTransaction.objects.count(), txn_before)
        self.assertEqual(returnable.plant_qty(reel), plant_before)

        page = self.client.get(reverse("report-stock-ledger"), {
            "product": self.fin.pk,
            "from": timezone.localdate().isoformat(),
            "to": timezone.localdate().isoformat(),
        })
        self.assertEqual(page.status_code, 200)
        prod = [row for row in page.context["ledger"]["rows"] if row["receipts"]]
        self.assertEqual(prod[0]["packing"], [
            {"qty": "49", "abbrev": "WHIT", "name": "White"},
        ])
        self.assertNotContains(page, "Factory reel stock")

    def test_reel_count_must_be_a_whole_number_with_a_type(self):
        mats = returnable.ensure_factory_reels()
        reel = mats[0]
        self.client.force_login(self.user)
        missing_type = self.client.post(reverse("production-new"), {
            "doc_no": "11",
            "entry_date": timezone.localdate().isoformat(),
            "remarks": "",
            "lines-TOTAL_FORMS": "1",
            "lines-INITIAL_FORMS": "0",
            "lines-MIN_NUM_FORMS": "0",
            "lines-MAX_NUM_FORMS": "1000",
            "lines-0-product": str(self.fin.pk),
            "lines-0-qty": "10",
            "lines-0-reel_qty": "4",
            "lines-0-sort_order": "0",
        })
        self.assertEqual(missing_type.status_code, 200)
        self.assertFalse(ProductionEntry.objects.filter(doc_no=11).exists())

        half = self.client.post(reverse("production-new"), {
            "doc_no": "12",
            "entry_date": timezone.localdate().isoformat(),
            "remarks": "",
            "lines-TOTAL_FORMS": "1",
            "lines-INITIAL_FORMS": "0",
            "lines-MIN_NUM_FORMS": "0",
            "lines-MAX_NUM_FORMS": "1000",
            "lines-0-product": str(self.fin.pk),
            "lines-0-qty": "10",
            "lines-0-packing_material": str(reel.pk),
            "lines-0-reel_qty": "1.5",
            "lines-0-sort_order": "0",
        })
        self.assertEqual(half.status_code, 200)
        self.assertFalse(ProductionEntry.objects.filter(doc_no=12).exists())

    def test_factory_reel_sheet_is_the_plant_balance(self):
        before = PackingTransaction.objects.count()
        posted = returnable.align_factory_reel_stock(user=self.user)
        self.assertEqual(posted, len(returnable.FACTORY_REEL_STOCK))
        self.assertEqual(PackingTransaction.objects.count(), before + posted)
        rows = {(r["size"], r["type"]): r for r in returnable.factory_reel_rows()}
        self.assertEqual(rows[(165, "W")]["qty"], Decimal("49"))
        self.assertEqual(rows[(165, "W")]["weight"], Decimal("177.030"))
        self.assertEqual(rows[(195, "B")]["qty"], Decimal("40"))
        self.assertEqual(rows[(195, "W")]["qty"], Decimal("65"))
        self.assertEqual(rows[(275, "W")]["qty"], Decimal("20"))
        self.assertEqual(rows[(275, "W")]["weight"], Decimal("98.700"))
        self.assertEqual(sum((r["qty"] for r in rows.values()), Decimal("0")), Decimal("789"))
        self.assertEqual(returnable.align_factory_reel_stock(user=self.user), 0)
        self.assertEqual(returnable.plant_qty(self.white), Decimal("100"))
        self.client.force_login(self.user)
        ledger = self.client.get(reverse("report-stock-ledger"))
        self.assertNotContains(ledger, "Factory reel stock")
        page = self.client.get(reverse("report-reels"))
        self.assertContains(page, "177.030")
        self.assertContains(page, "98.700")
        self.assertContains(page, ">49<")
