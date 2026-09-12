"""Query-count regression for the aggregate-in-loop reports (Tier 2).

Each report used to fire per-product aggregates (1+N). After remediation the
query count must stay flat as the number of products grows — adding 6 more
SKUs must not add ~6× the queries.
"""

from decimal import Decimal

from django.contrib.auth.models import Group, User
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from .models import (
    BomLine, CompanyProfile, EntryBatch, EntryMode, Party, Product,
    ProductCategory, RawMaterialPrice, StockLedger, Unit, WeighLine,
)


@override_settings(REQUIRE_OWNER_2FA=False)
class ReportQueryCountTests(TestCase):
    def setUp(self):
        Unit.ensure_standards()
        self.kg = Unit.objects.get(code="KG")
        CompanyProfile.objects.create(
            name="ORFLAX", gstin="27AAAAA0000A1Z5", state_code="27",
        )
        self.cat = ProductCategory.objects.create(
            name="FG", code="fg",
            goods_type=ProductCategory.GoodsType.FINISHED_GOODS,
        )
        Group.objects.get_or_create(name="Owner")
        self.user = User.objects.create_user("owner", password="x", is_superuser=True)
        self.user.is_staff = True
        self.user.save()
        self.client.force_login(self.user)
        self._i = 0

    def _seed_one(self):
        i = self._i
        self._i += 1
        rod = Product.objects.create(name=f"Rod {i}", unit=self.kg, sale_rate=Decimal("10"))
        wire = Product.objects.create(
            name=f"Wire {i}", unit=self.kg, category=self.cat, sale_rate=Decimal("50"),
        )
        BomLine.objects.create(
            finished_product=wire, raw_material=rod, qty_per_unit=Decimal("1.1"),
        )
        RawMaterialPrice.objects.create(
            product=rod, effective_from="2026-01-01", qty=Decimal("10"), rate=Decimal("12"),
        )
        # one negative product too, so report_negative_stock has rows to build
        StockLedger.objects.create(
            product=wire, delta_kg=Decimal("100"), delta_units=Decimal("0"),
            reason=StockLedger.Reason.PRODUCTION, entry_mode=EntryMode.MANUAL,
        )
        StockLedger.objects.create(
            product=rod, delta_kg=Decimal("-5"), delta_units=Decimal("0"),
            reason=StockLedger.Reason.DISPATCH, entry_mode=EntryMode.MANUAL,
        )

    def _count(self, url):
        with CaptureQueriesContext(connection) as ctx:
            resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200)
        return len(ctx.captured_queries)

    def _assert_flat(self, url):
        for _ in range(2):
            self._seed_one()
        small = self._count(url)
        for _ in range(6):
            self._seed_one()
        big = self._count(url)
        # 6 extra product pairs must not add ~6× the queries.
        self.assertLess(
            big - small, 6,
            f"{url}: {small} q for 2, {big} q for 8 (delta {big - small})",
        )

    def test_report_stock_flat(self):
        self._assert_flat(reverse("report-stock"))

    def test_report_negative_stock_flat(self):
        self._assert_flat(reverse("report-negative-stock"))

    def test_report_loss_flat(self):
        self._assert_flat(reverse("report-loss"))

    def test_report_cost_margin_flat(self):
        self._assert_flat(reverse("report-cost-margin"))

    # Django admin is not URL-mounted (a custom user manager replaces /admin/),
    # so exercise the ModelAdmin.get_queryset annotation directly: iterate the
    # changelist queryset and call the calculated-column display methods. The
    # annotations resolve in the main query, so scaling rows adds no queries.
    def _admin_display_qcount(self, admin_cls, model, display_names):
        from django.contrib.admin.sites import AdminSite
        from django.test import RequestFactory

        ma = admin_cls(model, AdminSite())
        req = RequestFactory().get("/")
        req.user = self.user
        qs = ma.get_queryset(req).select_related(*ma.list_select_related)
        with CaptureQueriesContext(connection) as ctx:
            for obj in list(qs):
                for name in display_names:
                    getattr(ma, name)(obj)
        return len(ctx.captured_queries)

    def test_product_admin_annotation_flat(self):
        from .admin import ProductAdmin

        for _ in range(2):
            self._seed_one()
        small = self._admin_display_qcount(ProductAdmin, Product, ["stock_qty_display"])
        for _ in range(6):
            self._seed_one()
        big = self._admin_display_qcount(ProductAdmin, Product, ["stock_qty_display"])
        self.assertLess(big - small, 6, f"product admin: {small} -> {big}")

    def test_entrybatch_admin_annotation_flat(self):
        from .admin import EntryBatchAdmin

        def _seed_batches(n):
            for _ in range(n):
                self._seed_one()
            for p in Product.objects.filter(entry_batches__isnull=True):
                batch = EntryBatch.objects.create(product=p, station=f"S{p.pk}")
                WeighLine.objects.create(
                    batch=batch, units=Decimal("1"), weight_kg=Decimal("5"),
                    entry_mode=EntryMode.MANUAL,
                )

        _seed_batches(2)
        small = self._admin_display_qcount(
            EntryBatchAdmin, EntryBatch, ["total_units_display", "total_kg_display"],
        )
        _seed_batches(6)
        big = self._admin_display_qcount(
            EntryBatchAdmin, EntryBatch, ["total_units_display", "total_kg_display"],
        )
        self.assertLess(big - small, 6, f"entrybatch admin: {small} -> {big}")
