import re
from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import Client, TestCase, override_settings
from django.utils import timezone

from core.models import (
    BomLine, EntryMode, Product, RawMaterialPrice, StockLedger, Unit, UserAccess,
)
from core.stock import StockQty

from . import costing, planning
from .models import (
    CostSetting, CostSheet, Downtime, Machine, PlanLine, ProductionInput, ProductionPlan,
    ProductionRun, RunStart, ScrapReason, Worker,
)

D = Decimal
DAY = date(2026, 12, 14)
S = Product.Stage
FAKE_PDF = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n%%EOF\n"


def post_stock(product, qty, reason=StockLedger.Reason.ADJUSTMENT):
    du, dk = StockQty.to_deltas(product, D(qty))
    return StockLedger.objects.create(
        product=product, delta_units=du, delta_kg=dk, reason=reason, entry_mode=EntryMode.MANUAL,
    )


class Chain(TestCase):
    """chemicals -> compound -> bare wire -> finished wire -> coil, tiny numbers."""

    def setUp(self):
        Unit.ensure_standards()
        kg = Unit.objects.get(code="KG")
        mk = lambda n, s: Product.objects.create(name=n, stage=s, unit=kg)
        self.resin, self.dop = mk("Resin", S.CHEMICAL), mk("DOP", S.CHEMICAL)
        self.rod = mk("Rod", S.RAW)
        self.compound, self.bare, self.wire = mk("Compound", S.COMPOUND), mk("Bare", S.BARE), mk("Wire", S.FINISHED)
        self.wrap, self.coil = mk("Wrap", S.PACKING), mk("Wire coil", S.FINISHED)
        bom = lambda f, r, q: BomLine.objects.create(finished_product=f, raw_material=r, qty_per_unit=q)
        bom(self.compound, self.resin, "0.7")
        bom(self.compound, self.dop, "0.3")
        bom(self.bare, self.rod, "1.02")
        bom(self.wire, self.bare, "0.72")
        bom(self.wire, self.compound, "0.28")
        bom(self.coil, self.wire, "1")
        bom(self.coil, self.wrap, "0.01")
        self.cm = Machine.objects.create(code="CMP-1", name="Compounder", stage="compound")
        self.dm = Machine.objects.create(code="DRW-1", name="Drawing", stage="drawing")
        self.em = Machine.objects.create(code="EXT-1", name="Extruder", stage="extrusion")
        self.km = Machine.objects.create(code="CLG-1", name="Coiler", stage="coiling")
        self.op = Worker.objects.create(name="Ramesh")
        self.user = User.objects.create_user("owner", password="pw-123456", is_superuser=True)
        for p, q in ((self.resin, 1000), (self.dop, 1000), (self.rod, 1000), (self.wrap, 100)):
            post_stock(p, q)

    def stock(self, product):
        return Product.objects.get(pk=product.pk).cached_stock

    def run_(self, stage, product, machine, out, scrap="0", day=DAY, **kw):
        return ProductionRun.record(
            stage=stage, product=product, machine=machine, work_date=day, shift="day",
            operator=self.op, qty_out=D(out), scrap_qty=D(scrap), user=self.user, **kw,
        )

    def assertCacheMatchesLedger(self):
        for p in Product.objects.all():
            p.refresh_from_db()
            self.assertEqual(p.cached_stock, p.stock_qty, f"{p.name}: cached_stock drifted from the ledger")


class LotNumberTests(Chain):
    def test_format_letter_date_serial_per_stage(self):
        a = self.run_("compound", self.compound, self.cm, "10")
        b = self.run_("compound", self.compound, self.cm, "10")
        c = self.run_("drawing", self.bare, self.dm, "10")
        e = self.run_("extrusion", self.wire, self.em, "10")
        k = self.run_("coiling", self.coil, self.km, "5")
        self.assertEqual(a.lot_no, "C261214-001")
        self.assertEqual(b.lot_no, "C261214-002")
        self.assertEqual(c.lot_no, "D261214-001")
        self.assertEqual(e.lot_no, "E261214-001")
        self.assertEqual(k.lot_no, "K261214-001")
        self.assertRegex(a.lot_no, r"^[CDEK]\d{6}-\d{3}$")

    def test_serial_restarts_each_day(self):
        self.run_("compound", self.compound, self.cm, "10")
        nxt = self.run_("compound", self.compound, self.cm, "10", day=DAY + timedelta(days=1))
        self.assertEqual(nxt.lot_no, "C261215-001")

    def test_editing_the_date_renumbers_the_lot(self):
        run = self.run_("compound", self.compound, self.cm, "10")
        run.revise(
            product=self.compound, machine=self.cm, work_date=DAY + timedelta(days=2), shift="day",
            operator=self.op, qty_out=D("10"),
        )
        self.assertEqual(run.lot_no, "C261216-001")
        self.assertTrue(StockLedger.objects.filter(note__contains="C261216-001").exists())


class StockPostingTests(Chain):
    def test_output_in_and_bom_inputs_out(self):
        run = self.run_("compound", self.compound, self.cm, "100")
        self.assertEqual(self.stock(self.compound), D("100"))
        self.assertEqual(self.stock(self.resin), D("930"))
        self.assertEqual(self.stock(self.dop), D("970"))
        self.assertEqual(run.inputs.count(), 2)
        out = StockLedger.objects.get(pk=run.out_ledger_id)
        self.assertEqual(out.reason, StockLedger.Reason.PRODUCTION)
        self.assertIn(run.lot_no, out.note)
        self.assertEqual(
            set(run.inputs.values_list("ledger__reason", flat=True)),
            {StockLedger.Reason.RAW_CONSUMPTION},
        )
        self.assertCacheMatchesLedger()

    def test_scrap_uses_material_but_is_not_stocked(self):
        self.run_("drawing", self.bare, self.dm, "100", scrap="10")
        self.assertEqual(self.stock(self.bare), D("100"))
        self.assertEqual(self.stock(self.rod), D("1000") - D("112.2"))  # 1.02 x 110

    def test_chain_through_all_stages(self):
        self.run_("compound", self.compound, self.cm, "50")
        self.run_("drawing", self.bare, self.dm, "100")
        self.run_("extrusion", self.wire, self.em, "100")
        self.run_("coiling", self.coil, self.km, "40")
        self.assertEqual(self.stock(self.compound), D("22"))  # 50 - 0.28*100
        self.assertEqual(self.stock(self.bare), D("28"))  # 100 - 0.72*100
        self.assertEqual(self.stock(self.wire), D("60"))
        self.assertEqual(self.stock(self.coil), D("40"))
        self.assertEqual(self.stock(self.wrap), D("99.6"))
        self.assertCacheMatchesLedger()

    def test_edit_reverses_old_postings_and_posts_new(self):
        run = self.run_("compound", self.compound, self.cm, "100")
        run.revise(
            product=self.compound, machine=self.cm, work_date=DAY, shift="night", operator=self.op,
            qty_out=D("40"),
        )
        self.assertEqual(self.stock(self.compound), D("40"))
        self.assertEqual(self.stock(self.resin), D("972"))
        self.assertEqual(self.stock(self.dop), D("988"))
        self.assertEqual(StockLedger.objects.filter(production_line=None, note__contains=run.lot_no).count(), 3)
        self.assertCacheMatchesLedger()

    def test_edit_with_custom_inputs(self):
        run = self.run_("compound", self.compound, self.cm, "100")
        run.revise(
            product=self.compound, machine=self.cm, work_date=DAY, shift="day", operator=self.op,
            qty_out=D("100"), inputs=[(self.resin, D("80"))],
        )
        self.assertEqual(self.stock(self.resin), D("920"))
        self.assertEqual(self.stock(self.dop), D("1000"))  # dropped line was put back
        self.assertEqual(run.inputs.count(), 1)
        self.assertCacheMatchesLedger()

    def test_delete_reverses_everything(self):
        before = {p.pk: self.stock(p) for p in Product.objects.all()}
        rows = StockLedger.objects.count()
        run = self.run_("compound", self.compound, self.cm, "100")
        run.delete()
        self.assertEqual({p.pk: self.stock(p) for p in Product.objects.all()}, before)
        self.assertEqual(StockLedger.objects.count(), rows)
        self.assertFalse(ProductionInput.objects.exists())
        self.assertCacheMatchesLedger()

    def test_negative_stock_is_allowed_like_production_entry(self):
        run = self.run_("compound", self.compound, self.cm, "5000")  # needs 3500 resin, have 1000
        self.assertEqual(self.stock(self.resin), D("-2500"))
        run.delete()
        self.assertEqual(self.stock(self.resin), D("1000"))

    def test_ledger_rows_dated_on_work_date(self):
        run = self.run_("compound", self.compound, self.cm, "10", day=DAY - timedelta(days=5))
        when = timezone.localtime(StockLedger.objects.get(pk=run.out_ledger_id).created_at).date()
        self.assertEqual(when, DAY - timedelta(days=5))

    def test_core_production_entry_untouched(self):
        from core.models import ProductionEntry, ProductionEntryLine

        entry = ProductionEntry.objects.create(created_by=self.user)
        ProductionEntryLine.objects.create(entry=entry, product=self.compound, qty=D("10"))
        self.run_("compound", self.compound, self.cm, "100")
        self.assertEqual(self.stock(self.compound), D("110"))
        entry.delete()
        self.assertEqual(self.stock(self.compound), D("100"))
        self.assertCacheMatchesLedger()


class InputSuggestionTests(Chain):
    def test_suggest_is_bom_times_output_plus_scrap(self):
        got = {c.name: q for c, q in ProductionRun.suggest_inputs(self.wire, D("100"))}
        self.assertEqual(got, {"Bare": D("72"), "Compound": D("28")})
        got = {c.name: q for c, q in ProductionRun.suggest_inputs(self.wire, D("110"))}
        self.assertEqual(got, {"Bare": D("79.2"), "Compound": D("30.8")})

    def test_recorded_inputs_default_to_suggestion_and_can_be_overridden(self):
        auto = self.run_("extrusion", self.wire, self.em, "100")
        self.assertEqual({i.product.name: i.qty for i in auto.inputs.all()}, {"Bare": D("72"), "Compound": D("28")})
        hand = self.run_("extrusion", self.wire, self.em, "100", inputs=[(self.bare, D("75"))])
        self.assertEqual([(i.product.name, i.qty) for i in hand.inputs.all()], [("Bare", D("75"))])

    def test_product_without_bom_has_no_suggestion(self):
        self.assertEqual(ProductionRun.suggest_inputs(self.rod, D("10")), [])


class RunStartTests(Chain):
    def test_finish_makes_the_run_once(self):
        rs = RunStart.objects.create(stage="drawing", machine=self.dm, product=self.bare, operator=self.op)
        run = rs.finish(qty_out=D("50"), user=self.user)
        self.assertTrue(run.lot_no.startswith("D"))
        self.assertEqual(self.stock(self.bare), D("50"))
        self.assertEqual(rs.finish(qty_out=D("50"), user=self.user), run)
        self.assertEqual(ProductionRun.objects.count(), 1)


class PlanTests(Chain):
    def setUp(self):
        super().setUp()
        self.em2 = Machine.objects.create(code="EXT-2", name="Extruder 2", stage="extrusion")
        self.dm2 = Machine.objects.create(code="DRW-2", name="Drawing 2", stage="drawing")
        self.plan = ProductionPlan.objects.create(day=DAY)

    def need(self, product, units=900, cover="1"):
        """A month's use of units/3 and a minimum cover, so the product is short when empty."""
        post_stock(product, -D(units), StockLedger.Reason.DISPATCH)
        post_stock(product, D(units))  # net stock back to zero
        Product.objects.filter(pk=product.pk).update(min_cover_months=D(cover))

    def test_shortage_from_minimum_stock(self):
        self.need(self.wire)
        rows = {p.name: (q, why) for p, q, why in planning.shortages(DAY)}
        self.assertEqual(rows["Wire"][0], D("300"))
        self.assertIn("minimum stock 300", rows["Wire"][1])

    def test_nothing_short_when_stocked(self):
        self.need(self.wire)
        post_stock(self.wire, 1000)
        self.assertNotIn("Wire", [p.name for p, _q, _w in planning.shortages(DAY)])

    def test_suggest_maps_stage_to_machine_stage(self):
        for p in (self.wire, self.bare, self.compound):
            self.need(p)
        self.assertEqual(planning.suggest(self.plan), 3)
        by = {l.product.name: l.machine for l in self.plan.lines.select_related("machine", "product")}
        self.assertEqual(by["Wire"].stage, "extrusion")
        self.assertEqual(by["Bare"].stage, "drawing")
        self.assertEqual(by["Compound"].stage, "compound")

    def test_each_item_gets_the_first_free_machine_of_its_stage(self):
        other = Product.objects.create(name="Wire 2.5", stage=S.FINISHED, unit=self.wire.unit)
        self.need(self.wire, units=1800)
        self.need(other)
        planning.suggest(self.plan)
        machines = sorted(self.plan.lines.values_list("machine__code", flat=True))
        self.assertEqual(machines, ["EXT-1", "EXT-2"])

    def test_stopped_machine_is_skipped(self):
        Downtime.objects.create(machine=self.em, reason="breakdown")
        self.need(self.wire)
        planning.suggest(self.plan)
        self.assertEqual(self.plan.lines.get().machine.code, "EXT-2")

    def test_plan_line_done_counts_runs(self):
        self.need(self.wire)
        planning.suggest(self.plan)
        line = self.plan.lines.get()
        self.run_("extrusion", self.wire, line.machine, "120")
        self.assertEqual(line.done, D("120"))


@override_settings(REQUIRE_OWNER_2FA=False)
class CostTests(Chain):
    def setUp(self):
        super().setUp()
        for p, rate in ((self.resin, "80"), (self.dop, "120"), (self.rod, "800")):
            RawMaterialPrice.objects.create(product=p, effective_from=DAY, qty=D("100"), rate=D(rate))
        for stage, rate in (("compound", "6"), ("drawing", "24"), ("extrusion", "18"), ("coiling", "4")):
            CostSetting.objects.update_or_create(stage=stage, defaults={"conversion_per_kg": D(rate)})

    def test_standard_sheet_uses_core_rollup_plus_conversion_of_each_stage(self):
        from core import costing as core_costing

        s = costing.standard_sheet(self.wire)
        self.assertEqual(s["material"], core_costing.bom_unit_cost(self.wire).quantize(D("0.01")))
        self.assertEqual(s["material"], D("613.28"))  # 0.72*816 + 0.28*92
        self.assertEqual(s["conversion"], D("36.96"))  # 18 + 0.72*24 + 0.28*6
        self.assertEqual(s["total"], D("650.24"))
        self.assertEqual(s["source"], "standard")

    def test_conversion_of_a_single_stage_product(self):
        self.assertEqual(costing.standard_conversion(self.compound), D("6"))
        self.assertEqual(costing.standard_sheet(self.compound)["total"], D("98.00"))

    def test_actual_sheet_from_consumed_inputs(self):
        self.run_("extrusion", self.wire, self.em, "100")
        s = costing.sheet(self.wire, "2026-12")
        self.assertEqual(s["source"], "actual")
        self.assertEqual(s["qty_made"], D("100"))
        self.assertEqual(s["material"], D("63224.00"))  # 72 x (816+24) + 28 x (92+6)
        self.assertEqual(s["conversion"], D("1800.00"))
        self.assertEqual(s["unit_cost"], D("650.24"))
        self.assertEqual({r["item"] for r in s["detail"]}, {"Bare", "Compound"})

    def test_actual_sheet_reflects_edited_inputs_and_scrap(self):
        self.run_("extrusion", self.wire, self.em, "100", scrap="10", inputs=[(self.bare, D("100"))])
        s = costing.sheet(self.wire, "2026-12")
        self.assertEqual(s["material"], D("84000.00"))  # 100 x 840
        self.assertEqual(s["conversion"], D("1980.00"))  # (100+10) x 18
        self.assertEqual(s["unit_cost"], D("859.8000"))  # (84000 + 1980) / 100

    def test_other_month_falls_back_to_standard(self):
        self.run_("extrusion", self.wire, self.em, "100")
        self.assertEqual(costing.sheet(self.wire, "2026-11")["source"], "standard")

    def test_cost_sheet_view_saves_rows(self):
        self.run_("extrusion", self.wire, self.em, "100")
        c = logged_in_client(self.user)
        r = c.get("/production/cost-sheet/?month=2026-12")
        self.assertContains(r, "650.24")
        r = c.post("/production/cost-sheet/", {"month": "2026-12"})
        self.assertEqual(r.status_code, 302)
        saved = CostSheet.objects.get(product=self.wire, month="2026-12")
        self.assertEqual(saved.total, D("65024.00"))
        self.assertEqual(saved.source, "actual")
        c.post("/production/cost-sheet/", {"month": "2026-12"})
        self.assertEqual(CostSheet.objects.filter(product=self.wire, month="2026-12").count(), 1)

    def test_cost_settings_view(self):
        c = logged_in_client(self.user)
        self.assertEqual(c.get("/production/cost-settings/").status_code, 200)
        r = c.post("/production/cost-settings/", {
            "conv_compound": "7", "conv_drawing": "25", "conv_extrusion": "19", "conv_coiling": "5",
        })
        self.assertEqual(r.status_code, 302)
        self.assertEqual(CostSetting.objects.get(stage="drawing").conversion_per_kg, D("25"))


def logged_in_client(user):
    c = Client(HTTP_HOST="localhost")
    c.force_login(user)
    return c


@override_settings(REQUIRE_OWNER_2FA=False)
class ViewTests(Chain):
    def setUp(self):
        super().setUp()
        self.c = logged_in_client(self.user)
        self.scrap = ScrapReason.objects.create(name="Start-up waste")
        self.run = self.run_("extrusion", self.wire, self.em, "100")
        self.down = Downtime.objects.create(machine=self.em, reason="power", by=self.user)

    def form_data(self, **over):
        data = {
            "stage": "extrusion", "product": self.wire.pk, "machine": self.em.pk,
            "work_date": "2026-12-14", "shift": "day", "operator": self.op.pk, "helper": "",
            "qty_out": "50", "scrap_qty": "2", "scrap_reason": self.scrap.pk, "remarks": "x",
            "inputs-TOTAL_FORMS": "0", "inputs-INITIAL_FORMS": "0",
            "inputs-MIN_NUM_FORMS": "0", "inputs-MAX_NUM_FORMS": "1000",
        }
        data.update(over)
        return data

    def test_every_screen_returns_200(self):
        urls = [
            "/production/runs/", "/production/runs/?stage=extrusion&machine=%d&from=2026-12-01&to=2026-12-31&q=Wire" % self.em.pk,
            "/production/runs/new/", "/production/runs/new/?stage=coiling",
            f"/production/runs/{self.run.pk}/", f"/production/runs/{self.run.pk}/?mode=edit",
            f"/production/runs/{self.run.pk}/print/",
            "/production/plan/?day=2026-12-15", "/production/wip/", "/production/wip/?all=1",
            "/production/downtime/", "/production/downtime/new/", f"/production/downtime/{self.down.pk}/",
            "/production/machines/", "/production/machines/new/", f"/production/machines/{self.em.pk}/",
            "/production/workers/", "/production/workers/new/", f"/production/workers/{self.op.pk}/",
            "/production/scrap-reasons/", "/production/scrap-reasons/new/", f"/production/scrap-reasons/{self.scrap.pk}/",
            "/production/cost-settings/", "/production/cost-sheet/",
            f"/production/api/bom/?product={self.wire.pk}&qty=100",
        ]
        for url in urls:
            with self.subTest(url=url):
                self.assertEqual(self.c.get(url).status_code, 200)

    def test_run_form_toolbar_matches_other_entry_screens(self):
        html = self.c.get(f"/production/runs/{self.run.pk}/").content.decode()
        for label in ("New", "Modify", "Delete", "Save", "Print", "Exit"):
            self.assertRegex(html, rf'class="ibar [^"]*"[^>]*>\s*<span class="ii">[^<]+</span>{label}')
        self.assertIn("intac-bar", html)

    def test_core_production_urls_still_resolve(self):
        self.assertEqual(self.c.get("/production/").status_code, 200)
        self.assertEqual(self.c.get("/production/new/").status_code, 200)

    def test_bom_api_returns_suggestion(self):
        data = self.c.get(f"/production/api/bom/?product={self.wire.pk}&qty=100&scrap=10").json()
        self.assertEqual({l["name"]: l["qty"] for l in data["lines"]}, {"Bare": "79.2", "Compound": "30.8"})
        self.assertTrue(data["has_bom"])

    def test_create_run_via_form_suggests_inputs_when_none_posted(self):
        r = self.c.post("/production/runs/new/", self.form_data())
        run = ProductionRun.objects.exclude(pk=self.run.pk).get()
        self.assertRedirects(r, f"/production/runs/{run.pk}/?mode=view")
        self.assertEqual(run.lot_no, "E261214-002")
        self.assertEqual({i.product.name: i.qty for i in run.inputs.all()}, {"Bare": D("37.44"), "Compound": D("14.56")})
        self.assertEqual(self.stock(self.wire), D("150"))

    def test_create_run_with_edited_inputs(self):
        data = self.form_data(**{
            "inputs-TOTAL_FORMS": "1", "inputs-0-product": self.bare.pk, "inputs-0-qty": "40",
        })
        self.c.post("/production/runs/new/", data)
        run = ProductionRun.objects.exclude(pk=self.run.pk).get()
        self.assertEqual([(i.product.name, i.qty) for i in run.inputs.all()], [("Bare", D("40"))])

    def test_edit_run_via_form_reposts_stock(self):
        data = self.form_data(**{
            "qty_out": "60", "inputs-TOTAL_FORMS": "1", "inputs-0-product": self.bare.pk, "inputs-0-qty": "10",
        })
        r = self.c.post(f"/production/runs/{self.run.pk}/?mode=edit", data)
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.stock(self.wire), D("60"))
        self.assertEqual(self.stock(self.bare), D("-10"))
        self.assertEqual(self.stock(self.compound), D("0"))
        self.assertCacheMatchesLedger()

    def test_wrong_stage_product_is_rejected(self):
        r = self.c.post("/production/runs/new/", self.form_data(product=self.bare.pk))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(ProductionRun.objects.count(), 1)

    def test_delete_run_reverses_stock(self):
        r = self.c.post(f"/production/runs/{self.run.pk}/delete/")
        self.assertRedirects(r, "/production/runs/")
        self.assertEqual(self.stock(self.wire), D("0"))
        self.assertEqual(self.stock(self.bare), D("0"))
        self.assertCacheMatchesLedger()

    def test_delete_needs_post(self):
        self.c.get(f"/production/runs/{self.run.pk}/delete/")
        self.assertTrue(ProductionRun.objects.filter(pk=self.run.pk).exists())

    def test_list_filters(self):
        self.run_("compound", self.compound, self.cm, "10")
        r = self.c.get("/production/runs/?stage=compound")
        self.assertContains(r, "C261214-001")
        self.assertNotContains(r, self.run.lot_no)
        r = self.c.get("/production/runs/?from=2026-12-15")
        self.assertNotContains(r, self.run.lot_no)

    def test_pdf_print_uses_core_mechanism(self):
        with patch("core.pdf.html_to_pdf", return_value=FAKE_PDF):
            for url in ("/production/runs/?format=pdf", f"/production/runs/{self.run.pk}/print/?format=pdf",
                        "/production/wip/?format=pdf", "/production/cost-sheet/?format=pdf"):
                r = self.c.get(url)
                self.assertEqual(r["Content-Type"], "application/pdf", url)

    def test_plan_actions(self):
        self.c.post("/production/plan/", {"day": "2026-12-15", "do": "add", "machine": self.em.pk, "product": self.wire.pk, "qty": "500", "shift": "night"})
        plan = ProductionPlan.objects.get(day=date(2026, 12, 15))
        line = plan.lines.get()
        self.assertEqual((line.qty, line.shift), (D("500"), "night"))
        self.c.post("/production/plan/", {"day": "2026-12-15", "do": "qty", f"q{line.pk}": "650"})
        line.refresh_from_db()
        self.assertEqual(line.qty, D("650"))
        self.c.post("/production/plan/", {"day": "2026-12-15", "do": "publish"})
        plan.refresh_from_db()
        self.assertEqual(plan.status, "published")
        self.c.post("/production/plan/", {"day": "2026-12-15", "do": "remove", "line": line.pk})
        self.assertFalse(PlanLine.objects.exists())

    def test_wip_lists_stock_by_stage(self):
        self.run_("compound", self.compound, self.cm, "10")
        r = self.c.get("/production/wip/?from=2026-12-01&to=2026-12-31")
        self.assertContains(r, "PVC compound")
        self.assertContains(r, "Bare wire")
        self.assertContains(r, "Finished wire")
        self.assertContains(r, "Compound")

    def test_downtime_and_master_crud(self):
        r = self.c.post("/production/downtime/new/", {
            "machine": self.dm.pk, "reason": "breakdown", "started_at": "2026-12-14T09:00",
            "ended_at": "2026-12-14T10:30", "operator": "", "note": "belt",
        })
        self.assertEqual(r.status_code, 302)
        d = Downtime.objects.get(machine=self.dm)
        self.assertEqual((d.minutes, d.by), (90, self.user))
        self.c.post("/production/machines/new/", {"code": "EXT-9", "name": "New", "stage": "extrusion", "is_active": "on"})
        self.assertTrue(Machine.objects.filter(code="EXT-9").exists())
        self.c.post("/production/workers/new/", {"name": "Hari", "is_active": "on"})
        self.assertTrue(Worker.objects.filter(name="Hari").exists())
        self.c.post("/production/scrap-reasons/new/", {"name": "Breakage", "is_active": "on"})
        self.assertTrue(ScrapReason.objects.filter(name="Breakage").exists())
        self.c.post(f"/production/downtime/{d.pk}/delete/")
        self.assertFalse(Downtime.objects.filter(pk=d.pk).exists())

    def test_machine_with_runs_cannot_be_deleted(self):
        self.c.post(f"/production/machines/{self.em.pk}/delete/")
        self.assertTrue(Machine.objects.filter(pk=self.em.pk).exists())


@override_settings(REQUIRE_OWNER_2FA=False)
class AccessTests(Chain):
    def user_with(self, *keys):
        u = User.objects.create_user(f"u{User.objects.count()}", password="x")
        UserAccess.objects.create(user=u, keys=list(keys))
        return logged_in_client(u)

    def test_grants_gate_each_group(self):
        runs = self.user_with("production_runs")
        self.assertEqual(runs.get("/production/runs/").status_code, 200)
        self.assertEqual(runs.get("/production/wip/").status_code, 200)
        self.assertEqual(runs.get("/production/machines/").status_code, 302)
        self.assertEqual(runs.get("/production/cost-sheet/").status_code, 302)
        masters = self.user_with("production_masters")
        self.assertEqual(masters.get("/production/machines/").status_code, 200)
        self.assertEqual(masters.get("/production/runs/").status_code, 302)
        cost = self.user_with("production_costing", "x_none")
        self.assertEqual(cost.get("/production/cost-sheet/").status_code, 200)
        self.assertEqual(cost.get("/production/cost-settings/").status_code, 200)

    def test_old_production_entry_grant_does_not_open_stage_runs(self):
        old = self.user_with("production")
        self.assertEqual(old.get("/production/").status_code, 200)
        self.assertEqual(old.get("/production/runs/").status_code, 302)

    def test_no_grant_no_access(self):
        nobody = self.user_with()
        for url in ("/production/runs/", "/production/plan/", "/production/api/bom/?product=1"):
            self.assertEqual(nobody.get(url).status_code, 302, url)

    def test_grants_are_in_the_user_manager_catalogue(self):
        from core.access import ALL_KEYS

        self.assertTrue({"production_runs", "production_masters", "production_costing"} <= ALL_KEYS)


class SeedTests(TestCase):
    def test_seed_builds_masters_and_two_weeks_of_runs(self):
        Unit.ensure_standards()
        User.objects.create_user("owner", password="x", is_superuser=True)
        call_command("seed_production", verbosity=0)
        counts = {s: Machine.objects.filter(stage=s).count() for s in ("compound", "drawing", "extrusion", "coiling")}
        self.assertEqual(counts, {"compound": 2, "drawing": 3, "extrusion": 3, "coiling": 2})
        self.assertGreater(Worker.objects.count(), 5)
        self.assertTrue(ScrapReason.objects.exists())
        self.assertEqual(CostSetting.objects.count(), 4)
        runs = ProductionRun.objects.all()
        self.assertEqual({r.stage for r in runs}, {"compound", "drawing", "extrusion", "coiling"})
        span = max(r.work_date for r in runs) - min(r.work_date for r in runs)
        self.assertGreaterEqual(span.days, 10)
        for r in runs:
            self.assertRegex(r.lot_no, r"^[CDEK]\d{6}-\d{3}$")
        for p in Product.objects.all():
            p.refresh_from_db()
            self.assertEqual(p.cached_stock, p.stock_qty, p.name)
        n = runs.count()
        call_command("seed_production", verbosity=0)
        self.assertEqual(ProductionRun.objects.count(), n)
