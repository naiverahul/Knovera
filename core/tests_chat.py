"""Chat: report tools plus app API proxy. Azure is always mocked."""

from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.utils import timezone

from core.chat import budgets, dates, serialize, tools
from core.chat_models import ChatUsage
from core.factory_stock import fy_start
from core.models import Bill, CompanyProfile, Party, Product, ProductionEntry, Purchase, Unit, UserAccess


class FakeFn:
    def __init__(self, name, arguments):
        self.name = name
        self.arguments = arguments


class FakeCall:
    def __init__(self, name, arguments, cid="call_1"):
        self.id = cid
        self.function = FakeFn(name, arguments)


class FakeMsg:
    def __init__(self, content=None, tool_calls=None):
        self.content = content
        self.tool_calls = tool_calls or []


class FakeChoice:
    def __init__(self, message):
        self.message = message


class FakeUsage:
    def __init__(self, prompt=12, completion=8):
        self.prompt_tokens = prompt
        self.completion_tokens = completion


class FakeResp:
    def __init__(self, message, prompt=12, completion=8):
        self.choices = [FakeChoice(message)]
        self.usage = FakeUsage(prompt, completion)


@override_settings(
    REQUIRE_OWNER_2FA=False,
    TWO_FACTOR_ENABLED=False,
    AZURE_OPENAI_ENDPOINT="https://example.openai.azure.com/",
    AZURE_OPENAI_API_KEY="test-key",
    AZURE_OPENAI_DEPLOYMENT="gpt-5-mini",
)
class ChatMvpTests(TestCase):
    def setUp(self):
        Unit.ensure_standards()
        self.nos = Unit.objects.get(code="NOS")
        CompanyProfile.objects.create(
            name="ORFLAX", gstin="27AAAAA0000A1Z5", state_code="27", fy_start_month=4,
        )
        self.today = timezone.localdate()
        self.abc1 = Party.objects.create(name="ABC Traders", party_type="customer", state_code="27")
        self.abc2 = Party.objects.create(name="ABC Enterprises", party_type="customer", state_code="27")
        self.supplier = Party.objects.create(name="Zinc Mills", party_type="supplier", state_code="27")
        self.product = Product.objects.create(
            name="1.5mm Wire", unit=self.nos, sale_rate=Decimal("100"),
            gst_percent=Decimal("18"), cached_stock=Decimal("12"),
        )
        self.owner = User.objects.create_user("boss", password="x", is_superuser=True)
        self.staff = User.objects.create_user("clerk", password="x")
        UserAccess.objects.create(user=self.staff, keys=["customers", "dashboard"])

    def test_staff_opens_chat(self):
        self.client.force_login(self.staff)
        r = self.client.get("/chat/")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Chat")
        self.assertContains(r, "ai-typing")
        self.assertContains(r, "ai-typing-dot")
        self.assertContains(r, "Thinking")
        self.assertNotContains(r, "What is the balance of ABC")
        self.assertNotContains(r, "ai-chip")
        self.assertContains(r, 'window.__CHAT_API_URL__ = "/chat/api/"')
        self.assertContains(r, "csrfmiddlewaretoken")

    def test_normalize_endpoint_strips_foundry_path(self):
        from core.chat.azure import normalize_endpoint

        self.assertEqual(
            normalize_endpoint("https://foo.cognitiveservices.azure.com/openai/v1"),
            "https://foo.cognitiveservices.azure.com",
        )
        self.assertEqual(
            normalize_endpoint("https://foo.openai.azure.com/"),
            "https://foo.openai.azure.com",
        )

    def test_anonymous_chat_redirects(self):
        r = self.client.get("/chat/")
        self.assertEqual(r.status_code, 302)

    def test_sales_tool_denied(self):
        out = tools.execute(self.staff, "sales_summary", {"period": "this month"})
        self.assertFalse(out.get("ok"))
        self.assertIn("access", out.get("error", "").lower())

    def test_sales_tool_allowed(self):
        clerk = User.objects.create_user("sales", password="x")
        UserAccess.objects.create(user=clerk, keys=["report.sales"])
        Bill.objects.create(party=self.abc1, grand_total=Decimal("500.00"), bill_date=self.today)
        out = tools.execute(clerk, "sales_summary", {"period": "this month"})
        self.assertTrue(out.get("ok"))
        self.assertGreaterEqual(out.get("invoice_count") or 0, 1)
        self.assertNotIn("rows", out)
        names = [p["name"] for p in out.get("top_parties") or []]
        self.assertIn("ABC Traders", names)
        self.assertNotIn("Gupta Steel", names)

    def test_supplier_id_hidden_from_customer_clerk(self):
        out = tools.execute(self.staff, "party_ledger_summary", {"party_id": self.supplier.pk})
        self.assertFalse(out.get("ok"))

    def test_find_party_ambiguous(self):
        out = tools.execute(self.staff, "find_party", {"query": "ABC"})
        self.assertTrue(out.get("ok"))
        self.assertTrue(out.get("needs_clarification"))
        self.assertEqual(len(out["matches"]), 2)

    def test_unknown_tool(self):
        out = tools.execute(self.staff, "run_sql", {"q": "select 1"})
        self.assertFalse(out.get("ok"))
        self.assertEqual(out.get("error"), "Unknown tool.")

    def test_invalid_args(self):
        out = tools.execute(self.staff, "find_party", None)
        self.assertFalse(out.get("ok"))

    def test_eight_core_plus_endpoint_tools(self):
        self.assertEqual(tools.REPORT_TOOL_COUNT, 7)
        self.assertEqual(tools.ENGINE_TOOL_COUNT, 2)
        self.assertEqual(tools.GENERIC_TOOL_NAME, "call_app")
        self.assertIn("call_app", tools.HANDLERS)
        names = [t["function"]["name"] for t in tools.OPENAI_TOOLS]
        self.assertEqual(names[:7], [
            "find_party", "party_ledger_summary", "stock_snapshot",
            "sales_summary", "purchase_summary", "ar_ap_totals", "dashboard_kpis",
        ])
        self.assertEqual(names[7:9], ["list_reports", "run_report"])
        self.assertEqual(names[9], "call_app")
        self.assertIn("run_report", tools.HANDLERS)
        self.assertIn("list_reports", tools.HANDLERS)
        # Engine-covered reads are no longer named api_* tools
        self.assertNotIn("api_mobile_production", tools.HANDLERS)
        self.assertNotIn("api_mobile_production", names)
        self.assertNotIn("api_mobile_bootstrap", names)
        self.assertNotIn("api_mobile_notifications", names)
        self.assertNotIn("api_gate_health", names)
        self.assertIn("api_gate_lookup", names)
        self.assertLessEqual(len(tools.OPENAI_TOOLS), 20)
        self.assertEqual(len(tools.HANDLERS), len(set(names)))
        # Security endpoints never become tools
        self.assertNotIn("api_mobile_users", names)
        self.assertNotIn("api_mobile_devices", names)
        self.assertNotIn("api_backup_report", names)

    def test_catalog_params_match_views(self):
        from core.chat import api_catalog

        by = {ep.name: ep for ep in api_catalog.ENDPOINTS}
        self.assertNotIn("api_backup_report", by)
        self.assertEqual(set(by["api_gate_lookup"].query), {"qr_token", "slip_no"})
        self.assertIn("factory", by["api_mobile_analytics"].query["section"])
        self.assertIn("profit", by["api_mobile_analytics"].query["section"])
        self.assertNotIn("page", by["api_mobile_notifications"].query)
        self.assertNotIn("limit", by["api_mobile_notifications"].query)
        self.assertIn("goods", by["api_mobile_products"].query)
        self.assertIn("active", by["api_mobile_products"].query)
        self.assertIn("date", by["api_mobile_stock_detail"].query)
        self.assertIn("from", by["api_mobile_stock_detail"].query)
        openai = {t["function"]["name"]: t["function"]["parameters"]["properties"] for t in api_catalog.openai_endpoint_tools()}
        self.assertIn("qr_token", openai["api_gate_lookup"])
        self.assertIn("slip_no", openai["api_gate_lookup"])
        self.assertNotIn("token", openai["api_gate_lookup"])
        self.assertNotIn("api_mobile_notifications", openai)
        self.assertNotIn("api_mobile_bootstrap", openai)
        # Engine reads excluded from named openai endpoint tools
        self.assertNotIn("api_mobile_production", openai)
        self.assertNotIn("api_mobile_bills", openai)

    def test_call_app_blocks_backup_report_write(self):
        out = tools.execute(self.owner, "call_app", {"path": "/api/backup/report/", "method": "POST"})
        self.assertFalse(out.get("ok"))
        self.assertIn("blocked", (out.get("error") or "").lower())

    def test_run_report_production_summary(self):
        from datetime import date

        ProductionEntry.objects.create(entry_date=date(2026, 9, 16), remarks="16 Sep batch")
        out = tools.execute(self.owner, "run_report", {
            "report_id": "production_entries",
            "filters": {"from": "2026-09-16", "to": "2026-09-16"},
            "mode": "summary",
        })
        self.assertIsInstance(out, str)
        self.assertIn("production_entries", out)
        self.assertIn("total_count", out)
        self.assertIn("mode: summary", out)

    def test_run_report_production_rows(self):
        from datetime import date

        ProductionEntry.objects.create(entry_date=date(2026, 9, 16), remarks="16 Sep batch")
        out = tools.execute(self.owner, "run_report", {
            "report_id": "production_entries",
            "filters": {"from": "2026-09-16", "to": "2026-09-16"},
            "mode": "rows",
        })
        self.assertIsInstance(out, str)
        self.assertIn("16 Sep batch", out)
        self.assertIn("rows[", out)

    def test_call_app_blocks_mobile_users(self):
        out = tools.execute(self.owner, "call_app", {"path": "/api/mobile/users/"})
        self.assertFalse(out.get("ok"))
        self.assertIn("blocked", (out.get("error") or "").lower())

    def test_system_prompt_lists_production_api(self):
        from core.chat import loop

        self.assertIn("run_report", loop.SYSTEM)
        self.assertIn("production_entries", loop.SYSTEM)
        self.assertIn("stock_day_book", loop.SYSTEM)
        self.assertIn("status=open", loop.SYSTEM)
        self.assertIn("open_count", loop.SYSTEM)
        self.assertIn("TOON", loop.SYSTEM)
        self.assertIn("entries:[]", loop.SYSTEM)
        self.assertNotIn("api_mobile_bootstrap", loop.SYSTEM)
        self.assertNotIn("Desktop / report paths", loop.SYSTEM)
        self.assertLess(len(loop.SYSTEM), 8000)

    def test_stock_row_cap(self):
        for i in range(55):
            Product.objects.create(
                name=f"1.5mm extra {i}", unit=self.nos, sale_rate=Decimal("1"),
                gst_percent=Decimal("18"), cached_stock=Decimal("1"),
            )
        out = tools.execute(self.staff, "stock_snapshot", {"query": "1.5mm"})
        self.assertTrue(out.get("ok"))
        self.assertLessEqual(len(out["items"]), serialize.max_rows())
        self.assertTrue(out.get("truncated"))

    def test_payload_cap(self):
        huge = {"ok": True, "blob": "x" * 20000}
        out = serialize.bounded(huge)
        self.assertFalse(out.get("ok"))
        self.assertTrue(out.get("truncated"))

    def test_ledger_line_cap(self):
        for i in range(25):
            Bill.objects.create(
                party=self.abc1, grand_total=Decimal("10.00"),
                bill_date=self.today - timedelta(days=i),
            )
        out = tools.execute(self.staff, "party_ledger_summary", {"party_id": self.abc1.pk})
        self.assertTrue(out.get("ok"))
        self.assertLessEqual(len(out["lines"]), 20)
        self.assertTrue(out.get("lines_capped"))

    def test_this_fy_uses_april(self):
        date_from, date_to, key = dates.resolve_period("this fy")
        self.assertEqual(date_from, fy_start(self.today, 4))
        self.assertEqual(date_to, self.today)
        self.assertEqual(key, "fy")

    def test_user_budget_blocks_azure(self):
        budgets.record(self.staff, 193000, 0, uuid4())
        self.client.force_login(self.staff)
        with patch("core.chat.loop.azure.complete") as complete:
            r = self.client.post(
                "/chat/api/",
                data='{"question": "balance of ABC"}',
                content_type="application/json",
            )
        self.assertEqual(r.status_code, 429)
        complete.assert_not_called()
        self.assertIn("midnight IST", r.json()["error"])

    def test_company_budget_blocks_azure(self):
        other = User.objects.create_user("other", password="x")
        UserAccess.objects.create(user=other, keys=["dashboard"])
        budgets.record(other, 970000, 0, uuid4())
        self.client.force_login(self.staff)
        with patch("core.chat.loop.azure.complete") as complete:
            r = self.client.post(
                "/chat/api/",
                data='{"question": "dashboard"}',
                content_type="application/json",
            )
        self.assertEqual(r.status_code, 429)
        complete.assert_not_called()

    def test_api_without_azure_config(self):
        self.client.force_login(self.staff)
        with override_settings(AZURE_OPENAI_ENDPOINT="", AZURE_OPENAI_API_KEY=""):
            r = self.client.post(
                "/chat/api/",
                data='{"question": "hello"}',
                content_type="application/json",
            )
        self.assertEqual(r.status_code, 503)

    def test_azure_error_is_safe(self):
        self.client.force_login(self.staff)
        with patch("core.chat.loop.azure.complete", side_effect=Exception("secret key leaked")):
            r = self.client.post(
                "/chat/api/",
                data='{"question": "hello"}',
                content_type="application/json",
            )
        self.assertEqual(r.status_code, 502)
        self.assertNotIn("secret", r.content.decode().lower())
        self.assertNotIn("traceback", r.content.decode().lower())

    def test_tool_then_answer(self):
        self.client.force_login(self.staff)
        first = FakeResp(FakeMsg(tool_calls=[FakeCall("find_party", '{"query":"ABC"}')]))
        second = FakeResp(FakeMsg(content="I found ABC Traders and ABC Enterprises. Which one?"))
        with patch("core.chat.loop.azure.complete", side_effect=[first, second]) as complete:
            r = self.client.post(
                "/chat/api/",
                data='{"question": "balance of ABC"}',
                content_type="application/json",
            )
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertTrue(body["ok"])
        self.assertIn("ABC Traders", body["answer"])
        self.assertEqual(complete.call_count, 2)
        self.assertTrue(ChatUsage.objects.filter(user=self.staff).exists())
        self.assertIn("find_party", body.get("tools") or [])
        self.assertIn("party search", body.get("sources") or [])

    def test_answer_without_tools_keeps_model_text(self):
        self.client.force_login(self.staff)
        fake = FakeResp(FakeMsg(content="Ask me about production on a date."))
        with patch("core.chat.loop.azure.complete", return_value=fake):
            r = self.client.post(
                "/chat/api/",
                data='{"question": "what can you do"}',
                content_type="application/json",
            )
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertIn("production", body["answer"])
        self.assertNotIn("Stockflow reports", body["answer"])
        self.assertEqual(body.get("tools"), [])

    def test_call_app_production_by_date(self):
        from datetime import date

        ProductionEntry.objects.create(entry_date=date(2026, 9, 16), remarks="16 Sep batch")
        ProductionEntry.objects.create(entry_date=date(2026, 9, 15), remarks="other day")
        out = tools.execute(self.owner, "call_app", {
            "path": "/api/mobile/production/",
            "query": {"from": "2026-09-16", "to": "2026-09-16"},
        })
        self.assertTrue(out.get("ok"), out)
        rows = (out.get("data") or {}).get("entries") or []
        remarks = [r.get("remarks") for r in rows]
        self.assertIn("16 Sep batch", remarks)
        self.assertNotIn("other day", remarks)

    def test_run_report_production_date_alias_backdated(self):
        yesterday = self.today - timedelta(days=1)
        ProductionEntry.objects.create(entry_date=yesterday, remarks="backdated")
        ProductionEntry.objects.create(entry_date=self.today, remarks="logged today")
        out = tools.execute(self.owner, "run_report", {
            "report_id": "production_entries",
            "filters": {"date": yesterday.isoformat()},
            "mode": "rows",
        })
        self.assertIsInstance(out, str)
        self.assertIn("backdated", out)
        self.assertNotIn("logged today", out)
        junk = tools.execute(self.owner, "run_report", {
            "report_id": "production_entries",
            "filters": {"from": "yesterday"},
            "mode": "summary",
        })
        # Invalid date → clear error string (not HTTP 400 JSON)
        self.assertIsInstance(junk, str)
        self.assertTrue("Invalid date" in junk or "aggregates" in junk or "production_entries" in junk)

    def test_call_app_blocks_user_edit(self):
        out = tools.execute(self.owner, "call_app", {
            "path": f"/settings/users/{self.staff.pk}/edit/",
            "method": "POST",
            "body": {"username": "hacked"},
        })
        self.assertFalse(out.get("ok"))
        self.assertIn("blocked", (out.get("error") or "").lower())
        self.staff.refresh_from_db()
        self.assertEqual(self.staff.username, "clerk")

    def test_call_app_blocks_chat_loop(self):
        out = tools.execute(self.staff, "call_app", {"path": "/chat/api/", "method": "POST"})
        self.assertFalse(out.get("ok"))

    def test_usage_page_hides_company_without_grant(self):
        self.client.force_login(self.staff)
        r = self.client.get("/reports/ai/")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Your usage today")
        self.assertNotContains(r, "Company today")

    def test_usage_page_company_with_grant(self):
        UserAccess.objects.filter(user=self.staff).update(
            keys=["customers", "dashboard", "report.ai"],
        )
        self.client.force_login(self.staff)
        r = self.client.get("/reports/ai/")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Company today")

    def test_purchase_denied_without_key(self):
        Purchase.objects.create(
            party=self.supplier, grand_total=Decimal("80.00"), purchase_date=self.today,
        )
        out = tools.execute(self.staff, "purchase_summary", {"period": "this month"})
        self.assertFalse(out.get("ok"))

    def test_purchase_summary_top_parties_from_books(self):
        clerk = User.objects.create_user("buyer", password="x")
        UserAccess.objects.create(user=clerk, keys=["report.purchase"])
        Purchase.objects.create(
            party=self.supplier, grand_total=Decimal("80.00"), purchase_date=self.today,
        )
        out = tools.execute(clerk, "purchase_summary", {"period": "this month"})
        self.assertTrue(out.get("ok"))
        self.assertEqual(out.get("kind"), "purchase")
        self.assertEqual(out.get("source"), "purchase book")
        names = [p["name"] for p in out.get("top_parties") or []]
        self.assertEqual(names, ["Zinc Mills"])
        self.assertNotIn("Gupta Steel", names)
        self.assertNotIn("Sarthak Sales Corporation", names)
