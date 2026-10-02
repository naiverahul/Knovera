"""Mobile PWA: shell, host routing, APIs. Stock still goes through Dispatch.gate_scan."""

from datetime import timedelta
from decimal import Decimal

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.utils import timezone

from .expense_models import (
    CommissionEntry,
    ElectricityBill,
    Employee,
    OtherExpense,
    SalaryEntry,
    SalesPerson,
)
from .models import (
    AppNotification,
    Bill,
    Booking,
    Dispatch,
    DispatchLine,
    Party,
    PartyVoucher,
    Product,
    ProductCategory,
    BomLine,
    PackingMaterial,
    ProductionEntry,
    ProductionEntryLine,
    Purchase,
    StockLedger,
    Unit,
    UserAccess,
)


@override_settings(TWO_FACTOR_ENABLED=False, ALLOWED_HOSTS=["testserver", "app.voltxresources.com", "localhost"])
class MobilePwaTests(TestCase):
    def setUp(self):
        Unit.ensure_standards()
        self.nos = Unit.objects.get(code="NOS")
        self.kg = Unit.objects.get(code="KG")
        self.owner = User.objects.create_user("owner-m", password="x", is_superuser=True)
        self.gate = User.objects.create_user("gate-m", password="x")
        UserAccess.objects.create(user=self.gate, keys=["gate", "notif.dispatch"])
        self.office = User.objects.create_user("office-m", password="x")
        UserAccess.objects.create(
            user=self.office,
            keys=["dashboard", "report.sales", "report.stock", "products", "customers", "notif.stock"],
        )
        self.party = Party.objects.create(name="ABC Cables", state_code="27")
        self.raw_cat = ProductCategory.objects.create(
            name="Raw", code="raw-m", goods_type=ProductCategory.GoodsType.RAW_MATERIAL,
        )
        self.fg_cat = ProductCategory.objects.create(
            name="FG", code="fg-m", goods_type=ProductCategory.GoodsType.FINISHED_GOODS,
        )
        self.wire = Product.objects.create(
            name="PVC Copper Wire 2.5mm", unit=self.kg, category=self.fg_cat, sale_rate=Decimal("400"),
        )
        self.rod = Product.objects.create(
            name="Copper Rod", unit=self.kg, category=self.raw_cat,
        )
        StockLedger.objects.create(
            product=self.wire, delta_kg=Decimal("4250"), reason=StockLedger.Reason.PRODUCTION,
        )
        self.slip = Dispatch.objects.create(party=self.party, vehicle_number="MH12AB1234")
        DispatchLine.objects.create(dispatch=self.slip, product=self.wire, units=Decimal("1250"))

    def test_app_requires_login(self):
        r = self.client.get("/app/")
        self.assertEqual(r.status_code, 302)
        self.assertIn("/login/", r.url)
        self.assertIn("next=/app/", r.url)

    def test_login_next_does_not_skip_chooser(self):
        r = self.client.get("/login/?next=/app/")
        self.assertEqual(r.status_code, 200)
        self.assertNotContains(r, "mobile command center")
        self.assertContains(r, 'name="next"')
        r = self.client.post(
            "/login/",
            {"username": "office-m", "password": "x", "next": "/app/"},
        )
        self.assertRedirects(r, "/choose/", fetch_redirect_response=False)

    def test_shell_renders_for_staff(self):
        self.client.force_login(self.office)
        r = self.client.get("/app/")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "KNOVERA")
        self.assertContains(r, "/app/app.js")
        self.assertContains(r, "core/inr.js")
        self.assertContains(r, "tabbar")
        csp = r.headers["Content-Security-Policy"]
        self.assertIn("wasm-unsafe-eval", csp)
        self.assertIn("worker-src 'self'", csp)

    def test_desktop_root_stays_dashboard(self):
        self.client.force_login(self.owner)
        r = self.client.get("/")
        self.assertEqual(r.status_code, 200)
        self.assertNotContains(r, 'id="tabbar"')

    def test_phone_ua_on_desktop_host_stays_erp(self):
        self.client.force_login(self.office)
        r = self.client.get(
            "/",
            HTTP_USER_AGENT="Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1",
        )
        self.assertEqual(r.status_code, 200)
        self.assertNotContains(r, 'id="tabbar"')

    def test_phone_login_is_not_forced_mobile(self):
        r = self.client.get(
            "/login/",
            HTTP_USER_AGENT="Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Mobile Safari/537.36",
        )
        self.assertEqual(r.status_code, 200)
        self.assertNotContains(r, "mobile command center")
        self.assertContains(r, "Login")

    def test_shell_theme_is_desktop_blue_not_terracotta(self):
        self.client.force_login(self.office)
        r = self.client.get("/app/")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "--accent: #0071e3")
        self.assertNotContains(r, "#b46a46")
        self.assertContains(r, "max-width: 430px")
        self.assertNotContains(r, "location.replace")
        css = self.client.get("/app/app.css")
        self.assertEqual(css.status_code, 200)
        self.assertIn(b"#0071e3", css.content)
        self.assertNotIn(b"#b46a46", css.content)
        self.assertIn("no-store", css["Cache-Control"])
        js = self.client.get("/app/app.js")
        self.assertEqual(js.status_code, 200)
        self.assertIn(b"brandbar", js.content)
        self.assertIn(b"/api/mobile/", js.content)
        self.assertIn(b"/api/gate/lookup/", js.content)
        from pathlib import Path
        gate_js = (Path(__file__).resolve().parent / "static" / "core" / "mobile" / "gate_offline.js").read_bytes()
        self.assertIn(b"/api/gate/scan/", gate_js)
        self.assertNotIn(b"Sharma Electricals", js.content)
        self.assertNotIn(b"INV26090618", js.content)

    def test_mobile_shell_scrolls_inside_app_root(self):
        css = self.client.get("/app/app.css").content.decode()
        self.assertNotRegex(css, r"html,\s*body\s*\{[^}]*overflow-x:\s*hidden")
        self.assertRegex(css, r"body\.app\s*\{[^}]*overflow:\s*hidden")
        self.assertRegex(css, r"#app\s*\{[^}]*overflow-y:\s*auto")
        self.assertRegex(css, r"#app\s*\{[^}]*-webkit-overflow-scrolling:\s*touch")
        self.assertRegex(css, r"\.nav\s*\{[^}]*position:\s*relative")
        self.assertRegex(css, r"\.sticky-save\s*\{[^}]*bottom:\s*8px")
        js = self.client.get("/app/app.js").content
        self.assertIn(b"root.scrollTop = 0", js)
        self.assertIn(b"scrollIntoView", js)
        self.assertIn(b"visualViewport", js)

    def test_mobile_avoids_flash_between_usage(self):
        js = self.client.get("/app/app.js").content.decode()
        nav = js[js.find("function navigate"):js.find("function go(")]
        self.assertIn("if (!same) tick()", nav)
        self.assertIn("if (options.force) tick()", nav)
        self.assertNotIn("if (!options.skipRender) tick(); return", nav)
        online = js[js.find('addEventListener("online"'):js.find('addEventListener("offline"')]
        self.assertNotIn("tick()", online)
        pop = js[js.find('addEventListener("popstate"'):js.find('addEventListener("hashchange"')]
        self.assertIn("skipPopTick", pop)
        self.assertIn('addEventListener("resize", fitKeyboard)', js)
        self.assertNotIn('addEventListener("scroll", fitKeyboard)', js)
        self.assertIn("(window.innerHeight - vv.height) > 120", js)
        self.assertIn('if (opts.method && opts.method !== "GET") setNet("synced")', js)
        scan = js[js.find("async function renderScan"):js.find("async function renderStock")]
        self.assertIn("scanVideo", scan)
        self.assertIn("state.scan.stream", scan)
        css = self.client.get("/app/app.css").content.decode()
        self.assertRegex(css, r"\.net\s*\{[^}]*position:\s*fixed")
        self.assertRegex(css, r"\.net\s*\{[^}]*z-index:\s*90")
        self.client.force_login(self.office)
        shell = self.client.get("/app/")
        self.assertContains(shell, 'data-od-id="topbar"')
        sw = self.client.get("/app/sw.js").content.decode()
        self.assertIn("knovera-app-v15", sw)
        self.assertIn("caches.match(key)", sw)
        self.assertIn("if (hit)", sw)
        self.assertNotIn("knovera-app-v10", sw)

    def test_global_search_icon_home_only(self):
        js = self.client.get("/app/app.js").content.decode()
        chrome = js[js.find("function chromeIcons"):js.find("function esc(")]
        self.assertIn("opts.search === true", chrome)
        self.assertNotIn("opts.search !== false", chrome)
        home = js[js.find("async function renderHome"):js.find("function stopCamera")]
        self.assertIn("chromeIcons({ search: true })", home)
        stock = js[js.find("async function renderStock"):js.find("async function renderDispatches")]
        self.assertNotIn("chromeIcons({ search: true })", stock)
        self.assertNotIn("iconSearch", stock)

    def test_stock_search_refreshes_cards_not_page(self):
        js = self.client.get("/app/app.js").content.decode()
        stock = js[js.find("async function renderStock"):js.find("async function renderDispatches")]
        self.assertIn('id="stockList"', stock)
        self.assertIn("skipRender: true", stock)
        self.assertNotIn('setTimeout(() => go(withQuery("/stock"', stock)
        self.assertIn("list.innerHTML = listSkel", stock)
        self.assertIn("list.innerHTML = listHtml(d)", stock)
        disp = js[js.find("async function renderDispatches"):js.find("async function renderDispatch(id)")]
        self.assertIn('id="dispList"', disp)
        self.assertIn("skipRender: true", disp)
        self.assertNotIn('setTimeout(() => go(withQuery("/dispatches"', disp)

    def test_mobile_search_menu_chrome(self):
        css = self.client.get("/app/app.css").content.decode()
        self.assertIn(".search-bar:focus-within", css)
        self.assertIn(".pick-name", css)
        self.assertIn(".hit-code", css)
        self.assertIn(".sheet-results", css)
        js = self.client.get("/app/app.js").content
        self.assertIn(b"searchBarHtml", js)
        self.assertIn(b"openSearchMenu", js)
        self.assertIn(b"pickHtml", js)
        self.assertNotIn(b'class="search"', js)
        self.assertNotIn(b'id="pq"', js)

    def test_mobile_js_hides_ungranted_create_actions(self):
        js = self.client.get("/app/app.js").content
        self.assertIn(b'if (can("dispatch")) qa.push(["/dispatch/new"', js)
        self.assertNotIn(b'can("dispatches") || can("dispatch")', js)
        self.assertIn(b"function hasNav", js)
        self.assertIn(b'n.devices && ["/settings/devices"', js)
        self.assertIn(b'n.users && ["/scan/debug"', js)

    def test_production_entry_shows_unit_stock_and_add_on_top(self):
        js = self.client.get("/app/app.js").content.decode()
        self.assertNotIn("Weighing-machine PRINT", js)
        start = js.find("function isoDateLocal")
        self.assertGreater(start, 0)
        chunk = js[start:js.find("async function renderMaterials", start)]
        self.assertIn('id="addProduct"', chunk)
        self.assertIn('aria-label="Add product"', chunk)
        self.assertIn("Add product</button>", chunk)
        self.assertNotIn("right: addBtn", chunk)
        self.assertNotIn("lineCardsHtml", chunk)
        self.assertIn("productLine", chunk)
        self.assertIn("p.qty", chunk)
        self.assertIn("confirmLines", chunk)
        self.assertIn("Packing material", chunk)
        self.assertIn("No. of PM", chunk)
        self.assertIn("This line consumes", chunk)
        self.assertIn("packing_material_id", chunk)
        self.assertIn("with=bom", chunk)
        self.assertIn("kind=packing", chunk)
        self.assertNotIn('id="btnPrint"', chunk)
        self.assertNotIn("Print slip", chunk)
        self.assertIn('id="vchErr"', chunk)
        self.assertIn("data-info", chunk)
        self.assertIn('dateFieldHtml("prDate"', chunk)
        self.assertIn("date-wrap", chunk)
        self.assertIn("date-face", chunk)
        self.assertIn("function fmtIsoDate", chunk)
        form_start = js.find("function renderProductionForm")
        form = js[form_start:js.find("async function renderMaterials", form_start)]
        self.assertNotIn("actions: true", form)
        css = self.client.get("/app/app.css").content.decode()
        self.assertIn(".qty-meta", css)
        self.assertIn(".card-head", css)
        self.assertIn(".line-remove", css)
        self.assertIn(".confirm-lines", css)
        self.assertIn(".date-wrap", css)
        self.assertIn(".date-face", css)
        self.assertIn("opacity: 0", css)
        self.assertIn(".date-wrap:focus-within", css)
        self.assertIn(".vch-group", css)
        self.assertIn(".vch-qty", css)
        self.assertIn(".vch-pop", css)
        self.assertIn("#app:has(.vch)", css)

    def test_line_cards_shared_across_draft_vouchers(self):
        js = self.client.get("/app/app.js").content.decode()
        self.assertIn("function productLine", js)
        self.assertIn("function lineCardHtml", js)
        self.assertIn("function lineCardsHtml", js)
        self.assertIn("function bindLineCards", js)
        self.assertIn("function confirmLines", js)
        self.assertIn('aria-label="Remove product"', js)
        self.assertIn("Check before save", js)
        chunks = [
            ("async function renderDispatchNew", "function renderMore"),
            ("async function renderBillForm", "async function renderPurchases"),
            ("async function renderPurchaseForm", "async function renderVoucher"),
            ("function renderBookingForm", "async function renderProduction"),
        ]
        for start_token, end_token in chunks:
            start = js.find(start_token)
            self.assertGreater(start, 0, start_token)
            chunk = js[start:js.find(end_token, start)]
            self.assertIn("lineCardsHtml", chunk, start_token)
            self.assertIn("bindLineCards", chunk, start_token)
            self.assertIn("confirmLines", chunk, start_token)
            self.assertIn("productLine", chunk, start_token)

    def test_mobile_production_ledger_sorted_modify_delete(self):
        js = self.client.get("/app/app.js").content.decode()
        self.assertIn("function sortProductionEntries", js)
        self.assertIn("function productionCardHtml", js)
        self.assertIn("function bindProductionDeletes", js)
        self.assertIn('qa.push(["/production", "Production"])', js)
        self.assertIn('method: "DELETE"', js)
        self.assertIn("#/production/${id}/edit", js)
        self.assertIn("#/production/${x.id}/edit", js)
        start = js.find("async function renderProduction")
        chunk = js[start:js.find("async function renderMaterials", start)]
        self.assertIn("Modify", chunk)
        self.assertIn("Delete", chunk)
        self.assertIn("Voucher", chunk)
        self.assertIn("This line consumes", chunk)

    def test_mobile_production_api_sort_update_delete(self):
        self.client.force_login(self.owner)
        older = ProductionEntry.objects.create(
            doc_no=50, entry_date=timezone.localdate() - timedelta(days=8), created_by=self.owner,
        )
        newer = ProductionEntry.objects.create(
            doc_no=9, entry_date=timezone.localdate(), created_by=self.owner,
        )
        ProductionEntryLine.objects.create(entry=older, product=self.wire, qty=Decimal("1"))
        ProductionEntryLine.objects.create(entry=newer, product=self.wire, qty=Decimal("4"))
        listed = self.client.get("/api/mobile/production/")
        self.assertEqual(listed.status_code, 200)
        ids = [row["id"] for row in listed.json()["entries"]]
        self.assertEqual(ids[:2], [newer.pk, older.pk])
        self.assertTrue(listed.json()["entries"][0]["entry_date"])

        r = self.client.post(
            f"/api/mobile/production/{newer.pk}/",
            {
                "remarks": "rewound",
                "entry_date": newer.entry_date.isoformat(),
                "lines": [{"product_id": self.wire.pk, "qty": "2"}],
            },
            content_type="application/json",
        )
        self.assertEqual(r.status_code, 200, r.content)
        data = r.json()
        self.assertEqual(data["remarks"], "rewound")
        self.assertEqual(data["lines"][0]["qty"], "2")
        self.wire.refresh_from_db()
        # older 1 + updated newer 2; setup also posted 4250 kg on wire via StockLedger
        self.assertEqual(ProductionEntryLine.objects.get(entry=newer).qty, Decimal("2.000"))

        gone = self.client.delete(f"/api/mobile/production/{newer.pk}/")
        self.assertEqual(gone.status_code, 200, gone.content)
        self.assertFalse(ProductionEntry.objects.filter(pk=newer.pk).exists())
        self.assertTrue(ProductionEntry.objects.filter(pk=older.pk).exists())

    def test_mobile_production_voucher_wires_packing_bom_and_stock(self):
        self.client.force_login(self.owner)
        PackingMaterial.ensure_defaults()
        white = PackingMaterial.objects.get(code="white")
        BomLine.objects.create(
            finished_product=self.wire, raw_material=self.rod, qty_per_unit=Decimal("1"),
        )
        self.wire.refresh_from_db()
        made = self.client.post(
            "/api/mobile/production/",
            {
                "remarks": "cover",
                "entry_date": timezone.localdate().isoformat(),
                "lines": [{
                    "product_id": self.wire.pk,
                    "qty": "2.5",
                    "remarks": "line note",
                    "packing_material_id": white.pk,
                    "reel_qty": "3",
                }],
            },
            content_type="application/json",
        )
        self.assertEqual(made.status_code, 201, made.content)
        detail = self.client.get(f"/api/mobile/production/{made.json()['id']}/")
        self.assertEqual(detail.status_code, 200, detail.content)
        line = detail.json()["lines"][0]
        self.assertEqual(line["packing_material_id"], white.pk)
        self.assertEqual(line["reel"], "White")
        self.assertEqual(line["reel_qty"], 3)
        self.assertEqual(line["remarks"], "line note")
        self.assertEqual(line["bom"][0]["name"], "Copper Rod")
        self.assertEqual(line["bom"][0]["per"], "1")
        self.assertEqual(line["bom"][0]["qty"], "2.5")
        self.assertTrue(line["stock"] != "")
        bare = self.client.post(
            "/api/mobile/production/",
            {"lines": [{"product_id": self.wire.pk, "qty": "1", "reel_qty": "2"}]},
            content_type="application/json",
        )
        self.assertEqual(bare.status_code, 422, bare.content)
        self.assertIn("packing material", bare.json()["error"].lower())
        listed = self.client.get("/api/mobile/production/?limit=1")
        self.assertIn("next_doc_no", listed.json())
        packs = self.client.get("/api/mobile/lookups/?kind=packing")
        self.assertEqual(packs.status_code, 200, packs.content)
        self.assertIn("White", [row["name"] for row in packs.json()["items"]])
        sized = PackingMaterial.objects.create(code="reel-16", name="Reel 16", size=16)
        names = [row["name"] for row in self.client.get("/api/mobile/lookups/?kind=packing").json()["items"]]
        self.assertNotIn(sized.name, names)
        found = self.client.get("/api/mobile/lookups/?kind=products&with=bom&q=PVC")
        self.assertEqual(found.status_code, 200, found.content)
        hit = found.json()["items"][0]
        self.assertEqual(hit["bom"][0]["name"], "Copper Rod")
        self.assertEqual(hit["bom"][0]["qty_per_unit"], "1")
        plain = self.client.get("/api/mobile/lookups/?kind=products&q=PVC")
        self.assertNotIn("bom", plain.json()["items"][0])

    def test_mobile_production_date_filter_uses_entry_date(self):
        self.client.force_login(self.owner)
        today = timezone.localdate()
        yesterday = today - timedelta(days=1)
        backdated = ProductionEntry.objects.create(
            doc_no=77, entry_date=yesterday, created_by=self.owner, remarks="yesterday batch",
        )
        ProductionEntryLine.objects.create(entry=backdated, product=self.wire, qty=Decimal("3"))
        same_day = ProductionEntry.objects.create(
            doc_no=78, entry_date=today, created_by=self.owner, remarks="today batch",
        )
        ProductionEntryLine.objects.create(entry=same_day, product=self.wire, qty=Decimal("1"))

        y = self.client.get("/api/mobile/production/", {"date": yesterday.isoformat()})
        self.assertEqual(y.status_code, 200, y.content)
        remarks = [row["remarks"] for row in y.json()["entries"]]
        self.assertEqual(remarks, ["yesterday batch"])

        t = self.client.get("/api/mobile/production/", {"from": today.isoformat(), "to": today.isoformat()})
        self.assertEqual(t.status_code, 200, t.content)
        remarks = [row["remarks"] for row in t.json()["entries"]]
        self.assertEqual(remarks, ["today batch"])

        junk = self.client.get("/api/mobile/production/", {"from": "not-a-date", "date": "also-bad"})
        self.assertEqual(junk.status_code, 200, junk.content)
        self.assertTrue(junk.json().get("ok"))
        # Invalid dates are ignored (not 400) and fall back to last 90 days.
        self.assertIn("today batch", [row["remarks"] for row in junk.json()["entries"]])

        future = today + timedelta(days=3)
        ahead = ProductionEntry.objects.create(
            doc_no=79, entry_date=future, created_by=self.owner, remarks="future batch",
        )
        ProductionEntryLine.objects.create(entry=ahead, product=self.wire, qty=Decimal("1"))
        f = self.client.get("/api/mobile/production/", {"from": future.isoformat(), "to": future.isoformat()})
        self.assertEqual(f.status_code, 200, f.content)
        self.assertEqual([row["remarks"] for row in f.json()["entries"]], ["future batch"])

        stock = self.client.get(f"/api/mobile/stock/{self.wire.pk}/", {"date": yesterday.isoformat()})
        self.assertEqual(stock.status_code, 200, stock.content)
        self.assertTrue(stock.json().get("ok"))
        self.assertEqual(stock.json()["today"]["produced"], "3")

    def test_booking_line_payload_includes_unit(self):
        self.client.force_login(self.owner)
        booking = Booking.create_reserved(
            party=self.party,
            lines=[{"product_id": self.wire.pk, "qty": "5", "rate": "400"}],
        )
        r = self.client.get(f"/api/mobile/booking/{booking.pk}/")
        self.assertEqual(r.status_code, 200)
        line = r.json()["lines"][0]
        self.assertEqual(line["unit"], "KG")
        self.assertEqual(line["name"], "PVC Copper Wire 2.5mm")

    def test_desktop_client_hint_keeps_erp(self):
        self.client.force_login(self.office)
        r = self.client.get("/", HTTP_SEC_CH_UA_MOBILE="?0")
        self.assertEqual(r.status_code, 200)
        self.assertNotContains(r, 'id="tabbar"')

    def test_phone_client_hint_does_not_open_pwa(self):
        self.client.force_login(self.office)
        r = self.client.get("/", HTTP_SEC_CH_UA_MOBILE="?1")
        self.assertEqual(r.status_code, 200)
        self.assertNotContains(r, 'id="tabbar"')

    def test_ipad_root_stays_dashboard(self):
        self.client.force_login(self.office)
        r = self.client.get(
            "/",
            HTTP_USER_AGENT="Mozilla/5.0 (iPad; CPU OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1",
        )
        self.assertEqual(r.status_code, 200)
        self.assertNotContains(r, 'id="tabbar"')

    def test_app_host_root_is_desktop_erp(self):
        self.client.force_login(self.office)
        r = self.client.get("/", HTTP_HOST="app.voltxresources.com")
        self.assertEqual(r.status_code, 200)
        self.assertNotContains(r, 'id="tabbar"')

    def test_chooser_after_login(self):
        r = self.client.post("/login/", {"username": "office-m", "password": "x"})
        self.assertRedirects(r, "/choose/", fetch_redirect_response=False)
        page = self.client.get("/choose/")
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Welcome to")
        self.assertContains(page, "Mobile Experience")
        self.assertContains(page, "Desktop Experience")
        self.assertContains(page, "Remember my choice")

    def test_chooser_mobile_without_remember_stays_session_only(self):
        self.client.force_login(self.office)
        r = self.client.post("/choose/", {"experience": "mobile"})
        self.assertRedirects(r, "/app/", fetch_redirect_response=False)
        self.assertNotIn("knovera_experience", self.client.cookies)
        r = self.client.get("/app/")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "tabbar")

    def test_chooser_desktop_with_remember_skips_next_login(self):
        self.client.force_login(self.office)
        r = self.client.post("/choose/", {"experience": "desktop", "remember": "1"})
        self.assertRedirects(r, "/", fetch_redirect_response=False)
        self.assertEqual(self.client.cookies["knovera_experience"].value, "desktop")
        self.client.post("/logout/")
        r = self.client.post("/login/", {"username": "office-m", "password": "x"})
        self.assertRedirects(r, "/", fetch_redirect_response=False)

    def test_remembered_mobile_skips_chooser(self):
        self.client.force_login(self.office)
        self.client.post("/choose/", {"experience": "mobile", "remember": "1"})
        self.client.post("/logout/")
        r = self.client.post("/login/", {"username": "office-m", "password": "x"})
        self.assertRedirects(r, "/app/", fetch_redirect_response=False)

    def test_gate_nav_hides_analytics(self):
        self.client.force_login(self.gate)
        r = self.client.get("/api/mobile/bootstrap/")
        self.assertEqual(r.status_code, 200)
        nav = r.json()["nav"]
        self.assertTrue(nav["scan"])
        self.assertTrue(nav["home"])
        self.assertTrue(nav["dispatches"])
        self.assertFalse(nav["analytics"])
        self.assertFalse(nav["reports"])
        self.assertFalse(nav["stock"])
        self.assertFalse(nav["products"])
        self.assertFalse(nav["bills"])
        self.assertFalse(nav["bookings"])
        self.assertFalse(nav["devices"])
        self.assertEqual(self.client.get("/api/mobile/stock/").status_code, 403)

    def test_office_nav_has_home_not_scan(self):
        self.client.force_login(self.office)
        nav = self.client.get("/api/mobile/bootstrap/").json()["nav"]
        self.assertTrue(nav["home"])
        self.assertTrue(nav["analytics"])
        self.assertFalse(nav["scan"])
        self.assertTrue(nav["stock"])

    def test_gate_forbidden_on_analytics(self):
        self.client.force_login(self.gate)
        r = self.client.get("/api/mobile/analytics/?section=sales")
        self.assertEqual(r.status_code, 403)

    def test_home_kpis_and_factory(self):
        self.client.force_login(self.office)
        r = self.client.get("/api/mobile/home/")
        self.assertEqual(r.status_code, 200)
        data = r.json()
        self.assertTrue(data["ok"])
        keys = [k["key"] for k in data["kpis"]]
        self.assertIn("sales", keys)
        self.assertIsNotNone(data["factory"])
        self.assertIn("raw", data["factory"])
        self.assertIn("finished", data["factory"])
        closing = [row for row in data["factory"]["finished"]["rows"] if row["label"] == "Closing Stock"]
        self.assertTrue(closing)

    def test_lookup_includes_stock_impact_without_reducing(self):
        self.client.force_login(self.gate)
        r = self.client.post("/api/gate/lookup/", {"qr_token": self.slip.qr_token})
        self.assertEqual(r.status_code, 200)
        d = r.json()
        self.assertTrue(d["ok"])
        self.assertFalse(d["gated"])
        self.assertTrue(d["can_dispatch"])
        self.assertTrue(d["stock_impact"])
        row = d["stock_impact"][0]
        self.assertEqual(Decimal(row["before"]), Decimal("4250"))
        self.assertEqual(Decimal(row["dispatch"]), Decimal("1250"))
        self.assertEqual(Decimal(row["after"]), Decimal("3000"))
        self.slip.refresh_from_db()
        self.assertIsNone(self.slip.gated_at)
        self.assertEqual(self.wire.on_hand, Decimal("4250"))

    def test_confirm_reduces_once_duplicate_blocked(self):
        self.client.force_login(self.gate)
        r = self.client.post("/api/gate/scan/", {"qr_token": self.slip.qr_token})
        self.assertEqual(r.status_code, 200)
        d = r.json()
        self.assertTrue(d["stock_reduced"])
        self.assertEqual(self.wire.on_hand, Decimal("3000"))
        r2 = self.client.post("/api/gate/scan/", {"qr_token": self.slip.qr_token})
        self.assertEqual(r2.status_code, 200)
        d2 = r2.json()
        self.assertTrue(d2["already_gated"])
        self.assertFalse(d2["stock_reduced"])
        self.assertTrue(d2["gated"])
        self.assertEqual(self.wire.on_hand, Decimal("3000"))
        self.assertTrue(d2["gated_by"])

    def test_search_finds_slip_and_product(self):
        self.client.force_login(self.office)
        r = self.client.get("/api/mobile/search/", {"q": "PVC"})
        self.assertEqual(r.status_code, 200)
        groups = {g["key"] for g in r.json()["groups"]}
        self.assertIn("product", groups)
        self.client.force_login(self.gate)
        r = self.client.get("/api/mobile/search/", {"q": self.slip.slip_no})
        groups = {g["key"]: g for g in r.json()["groups"]}
        self.assertIn("dispatch", groups)
        self.assertEqual(groups["dispatch"]["items"][0]["title"], self.slip.slip_no)

    def test_stock_lists_split_by_goods_type(self):
        self.client.force_login(self.office)
        r = self.client.get("/api/mobile/stock/")
        self.assertEqual(r.status_code, 200)
        names_raw = [p["name"] for p in r.json()["raw"]]
        names_fg = [p["name"] for p in r.json()["finished"]]
        self.assertIn("Copper Rod", names_raw)
        self.assertIn("PVC Copper Wire 2.5mm", names_fg)

    def test_today_dispatches_ready_status(self):
        self.client.force_login(self.gate)
        r = self.client.get("/api/mobile/dispatches/")
        self.assertEqual(r.status_code, 200)
        data = r.json()
        self.assertEqual(data["filter"], "all")
        row = data["dispatches"][0]
        self.assertEqual(row["status"], "READY")
        self.assertEqual(row["party"], "ABC Cables")
        today = self.client.get("/api/mobile/dispatches/", {"filter": "today"}).json()
        self.assertEqual(today["filter"], "today")
        self.assertEqual(today["dispatches"][0]["party"], "ABC Cables")

    def test_lookup_accepts_uuid_without_dashes(self):
        self.client.force_login(self.gate)
        compact = self.slip.qr_token.replace("-", "")
        self.assertNotIn("-", compact)
        r = self.client.post("/api/gate/lookup/", {"qr_token": compact})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["id"], self.slip.pk)
        self.slip.refresh_from_db()
        self.assertIsNone(self.slip.gated_at)

    def test_dispatch_qr_png_matches_token(self):
        from core.qr import png_bytes

        denied = self.client.get(f"/api/mobile/dispatch/{self.slip.pk}/qr/")
        self.assertIn(denied.status_code, (401, 403))
        self.client.force_login(self.gate)
        r = self.client.get(f"/api/mobile/dispatch/{self.slip.pk}/qr/")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r["Content-Type"].startswith("image/png"))
        self.assertTrue(r.content.startswith(b"\x89PNG"))
        self.assertEqual(r.content, png_bytes(self.slip.qr_token))
        self.assertIn(self.slip.slip_no, r["Content-Disposition"])
        self.client.force_login(self.office)
        blocked = self.client.get(f"/api/mobile/dispatch/{self.slip.pk}/qr/")
        self.assertEqual(blocked.status_code, 403)
        self.client.force_login(self.gate)
        missing = self.client.get("/api/mobile/dispatch/999999/qr/")
        self.assertEqual(missing.status_code, 404)

    def test_dispatch_detail_shows_code_not_confirm(self):
        js = self.client.get("/app/app.js").content.decode()
        start = js.find("async function renderDispatch(id)")
        self.assertGreater(start, 0)
        chunk = js[start:js.find("async function renderDispatchNew", start)]
        self.assertIn("showCode: true", chunk)
        self.assertIn("shareQr", chunk)
        self.assertIn("showQr", chunk)
        self.assertIn("Show code", js)
        self.assertNotIn("CONFIRM DISPATCH", chunk)
        self.assertNotIn("/api/gate/scan/", chunk)
        scan_start = js.find("function paintScan")
        scan = js[scan_start:js.find("async function startCamera", scan_start)]
        self.assertIn("CONFIRM DISPATCH", scan)
        css = self.client.get("/app/app.css").content.decode()
        self.assertIn(".slip-head", css)
        self.assertIn(".qr-frame", css)

    def test_dispatch_list_all_first_and_scan_gap(self):
        css = self.client.get("/app/app.css").content.decode()
        self.assertIn(".btn + .search-wrap", css)
        js = self.client.get("/app/app.js").content.decode()
        start = js.find("async function renderDispatches")
        self.assertGreater(start, 0)
        chunk = js[start:js.find("async function renderDispatch(", start)]
        self.assertIn('qs().filter || "all"', chunk)
        self.assertIn(
            '["all","All"],["today","Today"],["pending","Pending gate"],["unbilled","Unbilled"]',
            chunk,
        )

    def test_notifications_and_prefs(self):
        AppNotification.objects.create(
            kind=AppNotification.Kind.DISPATCH,
            title="Dispatch DSP-1 confirmed",
            message="stock out",
            entity_type="dispatch",
            entity_id=str(self.slip.pk),
            action="VIEW_DISPATCH",
        )
        self.client.force_login(self.gate)
        r = self.client.get("/api/mobile/notifications/")
        self.assertEqual(r.status_code, 200)
        notes = r.json()["notifications"]
        self.assertEqual(notes[0]["title"], "Dispatch DSP-1 confirmed")
        self.assertEqual(notes[0]["route"], f"/dispatch/{self.slip.pk}")
        r = self.client.post(
            "/api/mobile/notifications/prefs/",
            {"channels": {"dispatch": {"in_app": False, "sound": True, "push": True}}},
            content_type="application/json",
        )
        self.assertEqual(r.status_code, 200)
        hidden = self.client.get("/api/mobile/notifications/").json()["notifications"]
        self.assertEqual(hidden, [])

    def test_gate_and_bill_reminder_routes(self):
        self.client.force_login(self.gate)
        r = self.client.get("/api/mobile/notifications/")
        self.assertEqual(r.status_code, 200)
        by_action = {n["action"]: n for n in r.json()["notifications"]}
        self.assertEqual(by_action["CONFIRM_GATE"]["route"], "/scan")
        self.assertEqual(
            by_action["CREATE_BILL"]["route"],
            f"/sales/new?source=blank&slip={self.slip.pk}",
        )

    def test_office_cannot_gate_scan(self):
        self.client.force_login(self.office)
        r = self.client.post("/api/gate/scan/", {"qr_token": self.slip.qr_token})
        self.assertEqual(r.status_code, 403)
        self.slip.refresh_from_db()
        self.assertIsNone(self.slip.gated_at)

    def test_manifest_and_sw_public(self):
        r = self.client.get("/app/manifest.json")
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"standalone", r.content)
        self.assertIn(b'"theme_color": "#000000"', r.content)
        r = self.client.get("/app/sw.js")
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"knovera-app-v15", r.content)
        self.assertIn("no-store", r["Cache-Control"])
        self.assertNotIn(b"jsQR.js", r.content)
        self.assertIn(b"gate_offline.js", r.content)

    def test_scan_engine_lazy_and_shared(self):
        from pathlib import Path

        scan_dir = Path(__file__).resolve().parent / "static" / "core" / "mobile" / "scanner"
        self.assertTrue((scan_dir / "zxing_reader.wasm").read_bytes().startswith(b"\x00asm"))
        host = (scan_dir / "host.js").read_text(encoding="utf-8")
        self.assertIn("KnoveraScanner", host)
        self.assertIn("decodeVideo", host)
        self.assertIn("createLoop", host)
        self.assertIn("FPS_MS = 80", host)
        self.assertIn("NO_HIT_MS = 5000", host)
        self.assertIn("COOLDOWN_MS = 1500", host)
        self.assertIn("advanced: [{ torch:", host)
        worker = (scan_dir / "worker.js").read_text(encoding="utf-8")
        self.assertIn("zxing-wasm-reader.js", worker)
        self.assertIn("jsQR", worker)
        self.assertIn("grayContrast", worker)
        self.assertIn("sharpen", worker)
        self.assertIn("adaptiveThreshold", worker)
        self.assertIn("lowLight", worker)
        self.client.force_login(self.gate)
        shell = self.client.get("/app/")
        self.assertEqual(shell.status_code, 200)
        self.assertNotContains(shell, "jsQR.js")
        self.assertNotContains(shell, "zxing-wasm-reader.js")
        js = self.client.get("/app/app.js").content.decode()
        self.assertIn("/static/core/mobile/scanner/host.js", js)
        self.assertIn("function loadScanner", js)
        self.assertIn("KnoveraScanner.createLoop", js)
        self.assertIn("QR not detected", js)
        self.assertIn("try the torch", js)
        self.assertIn("id=\"torchBtn\"", js)
        self.assertIn("canTorch", js)
        self.assertNotIn("window.jsQR", js)
        self.assertIn('replace(/-/g, "")', js)
        start = js.find("async function startCamera")
        cam = js[start:js.find("async function renderScan", start)]
        self.assertNotIn("setTorch(video, true)", cam)
        self.client.force_login(self.owner)
        gate = self.client.get("/gate/")
        self.assertEqual(gate.status_code, 200)
        self.assertContains(gate, "scanner/host.js")
        self.assertContains(gate, "KnoveraScanner.createLoop")
        self.assertContains(gate, "QR not detected")
        self.assertContains(gate, "torchBtn")
        self.assertNotContains(gate, "BarcodeDetector")

    def test_offline_queue_and_signed_cache_wired(self):
        from pathlib import Path

        self.client.force_login(self.gate)
        shell = self.client.get("/app/")
        self.assertContains(shell, "gate_offline.js")
        off = (
            Path(__file__).resolve().parent / "static" / "core" / "mobile" / "gate_offline.js"
        ).read_text(encoding="utf-8")
        self.assertIn("idempotencyKey", off)
        self.assertIn("localEventId", off)
        self.assertIn("onlineAtScan", off)
        self.assertIn("Ed25519", off)
        self.assertIn("QR read. Cannot confirm — no slip data on this phone.", off)
        self.assertIn("waiting for sync", off)
        self.assertIn("CACHE_MS", off)
        self.assertIn("Idempotency-Key", off)
        self.assertIn("BACKOFF_MS", off)
        self.assertIn("/api/gate/health/", off)
        self.assertIn("5000, 30000, 120000, 600000", off)
        js = self.client.get("/app/app.js").content.decode()
        self.assertIn("KnoveraGateOffline", js)
        self.assertIn("startRefresh", js)
        self.assertIn("startNetwork", js)
        self.assertIn("lookupOffline", js)
        self.assertIn("queueOfflineConfirm", js)
        self.assertIn("waiting for sync", js)
        self.assertIn("mode === \"queued\"", js)
        scan = js[js.find("function paintScan"):js.find("async function startCamera")]
        self.assertIn("STOCK UPDATED", scan)
        queued = scan[scan.find("queued"):]
        self.assertIn("waiting for sync", queued)
        self.assertIn("RECORDED", queued)
        self.assertNotIn("STOCK UPDATED", queued)
        self.assertIn("ALREADY PROCESSED", scan)
        self.assertIn("This slip was already dispatched (recorded on another device). No action needed.", scan)
        self.assertNotIn("ALREADY PROCESSED", scan[scan.find("other_device"):])
        self.assertIn("scans waiting — sign in to sync.", js)
        self.assertIn("Camera permission denied", js)
        self.assertIn("navigator.vibrate", js)
        css = self.client.get("/app/app.css").content.decode()
        self.assertIn(".net.session", css)
        self.assertIn("min-height: min(72vh, 560px)", css)
        gate = self.client.get("/gate/")
        self.assertContains(gate, "Camera permission denied")

    def test_scan_debug_gated_like_users(self):
        js = self.client.get("/app/app.js").content.decode()
        self.assertIn('head === "scan" && p[1] === "debug"', js)
        self.assertIn("async function renderScanDebug", js)
        self.assertIn('if (!can("users"))', js)
        self.assertIn("Scan diagnostics", js)
        self.assertIn('empty("No access")', js)
        start = js.find("async function renderScanDebug")
        chunk = js[start:js.find("async function renderScan()", start)]
        self.assertIn("pendingEvents", chunk)
        self.assertIn("FPS_MS", chunk)
        self.assertIn("Decoder", chunk)
        self.assertNotIn("CONFIRM DISPATCH", chunk)


    def test_reports_cards_respect_grants(self):
        self.client.force_login(self.office)
        r = self.client.get("/api/mobile/reports/")
        keys = [c["key"] for c in r.json()["cards"]]
        self.assertIn("sales", keys)
        self.assertIn("stock", keys)
        self.client.force_login(self.gate)
        r = self.client.get("/api/mobile/reports/")
        self.assertEqual(r.status_code, 403)

    def test_parties_list_for_office(self):
        self.client.force_login(self.office)
        r = self.client.get("/api/mobile/parties/?type=customer")
        self.assertEqual(r.status_code, 200)
        names = [p["name"] for p in r.json()["parties"]]
        self.assertIn("ABC Cables", names)
        self.assertIn("has_next", r.json())

    def test_party_ledger_paginates_without_full_list(self):
        from .models import Bill

        self.client.force_login(self.office)
        today = timezone.localdate()
        for i in range(5):
            Bill.objects.create(
                party=self.party,
                grand_total=Decimal("10.00") + Decimal(i),
                bill_date=today - timedelta(days=4 - i),
            )
        r = self.client.get(
            f"/api/mobile/party/{self.party.pk}/ledger/",
            {"limit": 2, "page": 2},
        )
        self.assertEqual(r.status_code, 200)
        data = r.json()
        self.assertEqual(data["count"], 5)
        self.assertEqual(data["limit"], 2)
        self.assertEqual(data["page"], 2)
        self.assertEqual(len(data["rows"]), 2)
        self.assertTrue(data["has_next"])
        self.assertTrue(data["has_prev"])
        full = self.party.ledger_rows()
        self.assertEqual(data["rows"][0]["debit_raw"], str(full[2]["debit"]))

    def test_gate_forbidden_on_parties_and_bills(self):
        self.client.force_login(self.gate)
        r = self.client.get("/api/mobile/parties/?type=customer")
        self.assertEqual(r.status_code, 403)
        r = self.client.post(
            "/api/mobile/bill/",
            {"party_id": self.party.pk, "lines": [{"product_id": self.wire.pk, "qty": "1", "rate": "1"}]},
            content_type="application/json",
        )
        self.assertEqual(r.status_code, 403)

    def test_owner_creates_bill_and_dispatch(self):
        self.client.force_login(self.owner)
        r = self.client.post(
            "/api/mobile/bill/",
            {
                "party_id": self.party.pk,
                "kind": "invoice",
                "lines": [{"product_id": self.wire.pk, "qty": "2", "rate": "400", "gst": "18"}],
            },
            content_type="application/json",
        )
        self.assertEqual(r.status_code, 201, r.content)
        data = r.json()
        self.assertTrue(data["ok"])
        self.assertTrue(data["no"])
        detail = self.client.get(f"/api/mobile/bill/{data['id']}/")
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(detail.json()["party"], "ABC Cables")
        r = self.client.post(
            "/api/mobile/dispatch/",
            {
                "party_id": self.party.pk,
                "vehicle": "MH12XY9999",
                "lines": [{"product_id": self.wire.pk, "qty": "10"}],
            },
            content_type="application/json",
        )
        self.assertEqual(r.status_code, 201, r.content)
        self.assertTrue(r.json()["slip_no"].startswith("DS"))
        created = Dispatch.objects.get(pk=r.json()["id"])
        self.assertEqual(created.status, Dispatch.Status.PUBLISHED)
        self.assertIsNone(created.gated_at)
        pending = self.client.get("/api/mobile/dispatches/?filter=pending")
        self.assertEqual(pending.status_code, 200)
        ids = [x["id"] for x in pending.json()["dispatches"]]
        self.assertIn(created.pk, ids)

    def test_products_paginated_and_lookups(self):
        self.client.force_login(self.office)
        r = self.client.get("/api/mobile/products/?limit=1")
        self.assertEqual(r.status_code, 200)
        data = r.json()
        self.assertEqual(len(data["products"]), 1)
        self.assertTrue(data["has_next"])
        r = self.client.get("/api/mobile/lookups/?kind=customers&q=ABC")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["items"])
        r = self.client.get("/api/mobile/lookups/?kind=products&q=PVC")
        self.assertEqual(r.status_code, 200)
        item = next(i for i in r.json()["items"] if i["name"] == "PVC Copper Wire 2.5mm")
        self.assertEqual(item["unit"], "KG")
        self.assertTrue("qty" in item)
        r = self.client.get("/api/mobile/product/%s/" % self.wire.pk)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["name"], "PVC Copper Wire 2.5mm")

    def _assert_default_window_excludes_old(self, url, params, key, recent_id, old_id):
        r = self.client.get(url, params)
        self.assertEqual(r.status_code, 200, r.content)
        data = r.json()
        self.assertTrue(data.get("ok"))
        ids = [row["id"] for row in data[key]]
        self.assertIn(recent_id, ids)
        self.assertNotIn(old_id, ids)

    def test_mobile_production_omitted_date_is_last_90_days(self):
        self.client.force_login(self.owner)
        today = timezone.localdate()
        old = ProductionEntry.objects.create(
            doc_no=201, entry_date=today - timedelta(days=91), created_by=self.owner,
        )
        recent = ProductionEntry.objects.create(
            doc_no=202, entry_date=today - timedelta(days=1), created_by=self.owner,
        )
        ProductionEntryLine.objects.create(entry=old, product=self.wire, qty=Decimal("1"))
        ProductionEntryLine.objects.create(entry=recent, product=self.wire, qty=Decimal("1"))
        self._assert_default_window_excludes_old(
            "/api/mobile/production/", {}, "entries", recent.pk, old.pk,
        )

    def test_mobile_bills_omitted_date_is_last_90_days(self):
        self.client.force_login(self.owner)
        today = timezone.localdate()
        old = Bill.objects.create(
            party=self.party, bill_date=today - timedelta(days=91), grand_total=Decimal("10"),
        )
        recent = Bill.objects.create(
            party=self.party, bill_date=today - timedelta(days=1), grand_total=Decimal("10"),
        )
        self._assert_default_window_excludes_old(
            "/api/mobile/bills/", {}, "bills", recent.pk, old.pk,
        )

    def test_mobile_purchases_omitted_date_is_last_90_days(self):
        self.client.force_login(self.owner)
        today = timezone.localdate()
        supplier = Party.objects.create(
            name="Cap Supplier", party_type=Party.Type.SUPPLIER, state_code="27",
        )
        old = Purchase.objects.create(
            party=supplier, purchase_date=today - timedelta(days=91),
        )
        recent = Purchase.objects.create(
            party=supplier, purchase_date=today - timedelta(days=1),
        )
        self._assert_default_window_excludes_old(
            "/api/mobile/purchases/", {}, "purchases", recent.pk, old.pk,
        )

    def test_mobile_vouchers_omitted_date_is_last_90_days(self):
        self.client.force_login(self.owner)
        today = timezone.localdate()
        old = PartyVoucher.objects.create(
            party=self.party, voucher_type=PartyVoucher.Type.RECEIPT,
            amount=Decimal("10"), voucher_date=today - timedelta(days=91),
        )
        recent = PartyVoucher.objects.create(
            party=self.party, voucher_type=PartyVoucher.Type.RECEIPT,
            amount=Decimal("10"), voucher_date=today - timedelta(days=1),
        )
        self._assert_default_window_excludes_old(
            "/api/mobile/vouchers/", {"vtype": "receipt"}, "vouchers", recent.pk, old.pk,
        )

    def test_mobile_bookings_omitted_date_is_last_90_days(self):
        self.client.force_login(self.owner)
        today = timezone.localdate()
        old = Booking.create_reserved(
            party=self.party,
            lines=[{"product_id": self.wire.pk, "qty": "1", "rate": "10"}],
            booking_date=today - timedelta(days=91),
        )
        recent = Booking.create_reserved(
            party=self.party,
            lines=[{"product_id": self.wire.pk, "qty": "1", "rate": "10"}],
            booking_date=today - timedelta(days=1),
        )
        self._assert_default_window_excludes_old(
            "/api/mobile/bookings/", {}, "bookings", recent.pk, old.pk,
        )

    def test_mobile_expenses_omitted_date_is_last_90_days(self):
        self.client.force_login(self.owner)
        today = timezone.localdate()
        old_day = today - timedelta(days=91)
        recent_day = today - timedelta(days=1)
        emp = Employee.objects.create(name="Cap Emp", joining_date=today - timedelta(days=400))
        sp = SalesPerson.objects.create(name="Cap SP", commission_rate=Decimal("1"))

        old_el = ElectricityBill.objects.create(
            bill_amount=Decimal("10"), due_date=old_day, bill_date=old_day,
        )
        recent_el = ElectricityBill.objects.create(
            bill_amount=Decimal("10"), due_date=recent_day, bill_date=recent_day,
        )
        old_sal = SalaryEntry.objects.create(
            employee=emp, period_start=old_day, period_end=old_day, due_date=old_day,
            gross_salary=Decimal("10"),
        )
        recent_sal = SalaryEntry.objects.create(
            employee=emp, period_start=recent_day, period_end=recent_day, due_date=recent_day,
            gross_salary=Decimal("10"),
        )
        old_com = CommissionEntry.objects.create(
            salesperson=sp, sale_date=old_day, sale_amount=Decimal("10"),
            commission_amount=Decimal("1"),
        )
        recent_com = CommissionEntry.objects.create(
            salesperson=sp, sale_date=recent_day, sale_amount=Decimal("10"),
            commission_amount=Decimal("1"),
        )
        old_ox = OtherExpense.objects.create(
            detail="old tea", amount=Decimal("10"), expense_date=old_day,
        )
        recent_ox = OtherExpense.objects.create(
            detail="recent tea", amount=Decimal("10"), expense_date=recent_day,
        )
        cases = [
            ("electricity", old_el.pk, recent_el.pk),
            ("salary", old_sal.pk, recent_sal.pk),
            ("commission", old_com.pk, recent_com.pk),
            ("other", old_ox.pk, recent_ox.pk),
        ]
        for kind, old_id, recent_id in cases:
            with self.subTest(kind=kind):
                self._assert_default_window_excludes_old(
                    "/api/mobile/expenses/", {"kind": kind}, "rows", recent_id, old_id,
                )


@override_settings(
    TWO_FACTOR_ENABLED=True,
    REQUIRE_OWNER_2FA=True,
    ALLOWED_HOSTS=["testserver", "app.voltxresources.com", "localhost"],
)
class MobileTwoFactorTests(TestCase):
    """Same 2FA policy as desktop: every account must set up Authenticator."""

    def setUp(self):
        from . import totp
        from .models import TwoFactorDevice

        self.totp = totp
        self.owner = User.objects.create_user("owner-2fa-m", password="pw-secret-123", is_superuser=True)
        self.gate = User.objects.create_user("gate-2fa-m", password="x")
        UserAccess.objects.create(user=self.gate, keys=["gate"])
        self.device = TwoFactorDevice.objects.create(
            user=self.owner, secret=totp.random_secret(), confirmed_at=timezone.now()
        )
        self.party = Party.objects.create(name="2FA Party", state_code="27")
        Unit.ensure_standards()
        self.product = Product.objects.create(
            name="2FA Cable", unit=Unit.objects.get(code="NOS"),
        )
        self.slip = Dispatch.objects.create(party=self.party)
        DispatchLine.objects.create(dispatch=self.slip, product=self.product, units=Decimal("1"))

    def current_code(self):
        return self.totp.code_at(self.device.secret, self.totp.current_counter())

    def test_password_then_code_reaches_app(self):
        r = self.client.post(
            "/login/",
            {"username": "owner-2fa-m", "password": "pw-secret-123", "next": "/app/"},
        )
        self.assertRedirects(r, "/login/2fa/", fetch_redirect_response=False)
        page = self.client.get("/login/2fa/")
        self.assertContains(page, "Remember this")
        r = self.client.post("/login/2fa/", {"code": self.current_code()})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(r.url, "/choose/")

    def test_owner_without_2fa_cannot_use_app_or_apis(self):
        fresh = User.objects.create_user("owner-new-m", password="pw-secret-123", is_superuser=True)
        self.client.force_login(fresh)
        r = self.client.get("/app/")
        self.assertRedirects(r, "/security/2fa/setup/?next=/app/", fetch_redirect_response=False)
        r = self.client.get("/security/2fa/setup/?next=/app/")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Authenticator")
        r = self.client.get("/api/mobile/bootstrap/")
        self.assertEqual(r.status_code, 403)
        self.assertEqual(r.json()["code"], "2fa_setup")
        r = self.client.post("/api/gate/scan/", {"qr_token": self.slip.qr_token})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(r.json()["code"], "2fa_setup")
        self.slip.refresh_from_db()
        self.assertIsNone(self.slip.gated_at)

    def test_owner_setup_unlocks_mobile_apis(self):
        from .models import TwoFactorDevice

        fresh = User.objects.create_user("owner-setup-m", password="pw-secret-123", is_superuser=True)
        self.client.force_login(fresh)
        self.client.get("/security/2fa/setup/?next=/app/")
        pending = TwoFactorDevice.objects.get(user=fresh)
        code = self.totp.code_at(pending.secret, self.totp.current_counter())
        r = self.client.post(
            "/security/2fa/setup/",
            {"code": code, "next": "/app/"},
        )
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Recovery codes")
        self.assertContains(r, "/choose/")
        pending.refresh_from_db()
        self.assertIsNotNone(pending.confirmed_at)
        r = self.client.get("/api/mobile/bootstrap/")
        self.assertEqual(r.status_code, 200)
        r = self.client.get("/app/")
        self.assertEqual(r.status_code, 200)

    def test_staff_without_2fa_is_sent_to_setup(self):
        self.client.force_login(self.gate)
        r = self.client.get("/app/")
        self.assertRedirects(r, "/security/2fa/setup/?next=/app/", fetch_redirect_response=False)
        r = self.client.get("/api/mobile/bootstrap/")
        self.assertEqual(r.status_code, 403)
        self.assertEqual(r.json()["code"], "2fa_setup")

    def test_app_host_owner_without_2fa_is_sent_to_setup(self):
        fresh = User.objects.create_user("owner-host-m", password="pw-secret-123", is_superuser=True)
        self.client.force_login(fresh)
        r = self.client.get("/", HTTP_HOST="app.voltxresources.com")
        self.assertRedirects(r, "/security/2fa/setup/", fetch_redirect_response=False)
