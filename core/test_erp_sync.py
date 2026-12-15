from decimal import Decimal as D

from django.test import TestCase, override_settings

from core import erp_sync
from core.models import Booking, EntryMode, Party, Product, StockLedger, Unit


class FakeErp:
    def __init__(self):
        self.party_rows = [
            {"id": 1, "code": "D-0001", "kind": "dealer", "name": "Sharma Electricals", "contact_person": "Ravi",
             "phone": "9811111111", "whatsapp": "", "email": "s@example.com", "gstin": "09ABCDE1234F1Z5",
             "pan": "ABCDE1234F", "address": "Plot 4, Noida", "city": "Noida", "state": "Uttar Pradesh",
             "pincode": "201301", "credit_days": 30, "is_active": True},
            {"id": 2, "code": "S-0001", "kind": "supplier", "name": "Hindalco", "contact_person": "",
             "phone": "", "whatsapp": "", "email": "", "gstin": "", "pan": "", "address": "", "city": "",
             "state": "", "pincode": "", "credit_days": 0, "is_active": True},
        ]
        self.product_rows = [
            self._product(10, "RM-0003", "Copper Rod 8mm", "raw", "raw_cu", "KG", can_sell=False),
            self._product(11, "FW-0007", "1.5 sqmm FR 90m", "finished", "finished", "COIL", can_sell=True),
        ]
        self.factory = {}
        self.mirrored = {}
        self.posted = []
        self.people_rows = {}
        self.booking_rows = []

    def bookings(self):
        return self.booking_rows

    def people(self):
        return self.people_rows

    @staticmethod
    def _product(pid, code, name, stage, category, unit, can_sell):
        return {"id": pid, "code": code, "name": name, "stage": stage, "category": category, "hsn": "8544",
                "gst_rate": D("18.0"), "metal": "copper", "size_sqmm": None, "cores": None,
                "coil_length_m": None, "cu_kg_per_km": None, "pack_qty": None, "std_cost": None,
                "std_rate": D("1450.00"), "min_cover_months": None, "can_sell": can_sell, "is_active": True,
                "unit_code": unit, "unit_name": unit.title()}

    def parties(self):
        return self.party_rows

    def products(self):
        return self.product_rows

    def factory_totals(self):
        return dict(self.factory)

    def mirrored_totals(self):
        return dict(self.mirrored)

    def post_moves(self, moves):
        self.posted.extend(moves)
        for pid, qty, reason in moves:
            self.mirrored[(pid, reason)] = self.mirrored.get((pid, reason), D(0)) + qty


class ErpSyncTests(TestCase):
    def setUp(self):
        self.erp = FakeErp()

    def test_masters_arrive_with_erp_codes_and_types(self):
        r = erp_sync.run(self.erp)
        self.assertEqual((r.parties_added, r.products_added), (2, 2))
        dealer = Party.objects.get(erp_id=1)
        self.assertEqual((dealer.code, dealer.party_type, dealer.state_code), ("D-0001", "customer", "09"))
        self.assertEqual(dealer.mobile, "9811111111")
        self.assertEqual(Party.objects.get(erp_id=2).party_type, "supplier")
        rod = Product.objects.get(erp_id=10)
        self.assertEqual((rod.code, rod.stage, rod.unit.code), ("RM-0003", "raw", "KG"))
        self.assertTrue(rod.can_buy)
        self.assertFalse(rod.can_sell)
        wire = Product.objects.get(erp_id=11)
        self.assertEqual((wire.code, wire.unit.code, wire.sale_rate), ("FW-0007", "COIL", D("1450.00")))

    def test_rerun_changes_nothing_and_edits_flow_through(self):
        erp_sync.run(self.erp)
        r = erp_sync.run(self.erp)
        self.assertEqual((r.parties_added, r.parties_updated, r.products_updated), (0, 0, 0))
        self.erp.party_rows[0]["name"] = "Sharma Electricals Pvt Ltd"
        self.erp.product_rows.pop()
        r = erp_sync.run(self.erp)
        self.assertEqual(Party.objects.get(erp_id=1).name, "Sharma Electricals Pvt Ltd")
        self.assertFalse(Product.objects.get(erp_id=11).is_active)

    def test_factory_stock_comes_in_by_difference(self):
        self.erp.factory = {(10, "opening"): D("500"), (11, "prod_in"): D("40")}
        erp_sync.run(self.erp)
        rod, wire = Product.objects.get(erp_id=10), Product.objects.get(erp_id=11)
        rod.refresh_from_db()
        wire.refresh_from_db()
        self.assertEqual((rod.cached_stock, wire.cached_stock), (D("500"), D("40")))
        self.assertEqual(StockLedger.objects.get(product=wire).reason, "production")

        self.erp.factory = {(10, "opening"): D("500"), (11, "prod_in"): D("30"), (10, "prod_out"): D("-25")}
        erp_sync.run(self.erp)
        erp_sync.run(self.erp)
        rod.refresh_from_db()
        wire.refresh_from_db()
        self.assertEqual((rod.cached_stock, wire.cached_stock), (D("475"), D("30")))
        self.assertEqual(StockLedger.objects.filter(product=wire).count(), 2)

    def test_voucher_stock_goes_to_erp_once(self):
        erp_sync.run(self.erp)
        wire = Product.objects.get(erp_id=11)
        StockLedger.objects.create(product=wire, delta_units=D("-6"), reason="dispatch", entry_mode=EntryMode.MANUAL)
        StockLedger.objects.create(product=wire, delta_units=D("50"), reason="raw_purchase", entry_mode=EntryMode.MANUAL)
        erp_sync.run(self.erp)
        erp_sync.run(self.erp)
        self.assertEqual(self.erp.posted, [(11, D("-6"), "dispatch")])
        StockLedger.objects.filter(product=wire, reason="dispatch").delete()
        erp_sync.run(self.erp)
        self.assertEqual(self.erp.posted[-1], (11, D("6"), "dispatch"))
        self.assertEqual(self.erp.mirrored[(11, "dispatch")], D("0"))

    def test_mirrored_rows_never_echo_back(self):
        self.erp.factory = {(11, "prod_in"): D("40")}
        erp_sync.run(self.erp)
        erp_sync.run(self.erp)
        self.assertEqual(self.erp.posted, [])

    def test_router_keeps_erp_db_unmigrated(self):
        self.assertFalse(erp_sync.ErpRouter().allow_migrate("erp", "core"))
        self.assertTrue(erp_sync.ErpRouter().allow_migrate("default", "core"))

    def test_people_follow_erp_status_and_ticks(self):
        from django.contrib.auth.models import User

        from core.models import UserAccess

        clerk = User.objects.create(username="pooja.accounts")
        boss = User.objects.create(username="director")
        local = User.objects.create(username="demo", is_superuser=True)
        self.erp.people_rows = {
            "pooja.accounts": {"active": True, "owner": False, "keys": {"bills", "dashboard"}},
            "director": {"active": True, "owner": True, "keys": set()},
        }
        erp_sync.run(self.erp)
        self.assertEqual(UserAccess.objects.get(user=clerk).keys, ["bills", "dashboard"])
        boss.refresh_from_db()
        self.assertTrue(boss.is_superuser)
        local.refresh_from_db()
        self.assertTrue(local.is_superuser)

        self.erp.people_rows["pooja.accounts"] = {"active": False, "owner": False, "keys": {"bills"}}
        self.erp.people_rows["director"] = {"active": True, "owner": False, "keys": set()}
        erp_sync.run(self.erp)
        clerk.refresh_from_db()
        boss.refresh_from_db()
        self.assertFalse(clerk.is_active)
        self.assertFalse(boss.is_active)
        self.assertFalse(boss.is_superuser)

    def test_coil_unit_is_created_once(self):
        erp_sync.run(self.erp)
        erp_sync.run(self.erp)
        self.assertEqual(Unit.objects.filter(code="COIL").count(), 1)


class SharedDatabaseTests(TestCase):
    """Both apps in one database: ERP tables are read from their schema on this connection."""

    def setUp(self):
        from django.db import connection

        with connection.cursor() as cur:
            cur.execute("CREATE SCHEMA erp_t")
            cur.execute(
                "CREATE TABLE erp_t.masters_party (id bigint PRIMARY KEY, code text, kind text, name text,"
                " contact_person text, phone text, whatsapp text, email text, gstin text, pan text,"
                " address text, city text, state text, pincode text, credit_days int, is_active bool)"
            )
            cur.execute(
                "INSERT INTO erp_t.masters_party VALUES (7, 'D-0007', 'dealer', 'Bansal Cables', '', '', '', '',"
                " '', '', '', 'Agra', '', '', 15, true)"
            )

    def test_source_reads_erp_schema_on_default_connection(self):
        from django.test import override_settings

        with override_settings(ERP_SCHEMA="erp_t"):
            self.assertTrue(erp_sync.configured())
            source = erp_sync.ErpSource()
            self.assertEqual(source.conn.alias, "default")
            self.assertEqual([r["name"] for r in source.parties()], ["Bansal Cables"])
            erp_sync.sync_parties(source, erp_sync.Result())
        self.assertEqual(Party.objects.get(erp_id=7).code, "D-0007")


class ErpBookingSyncTests(TestCase):
    def setUp(self):
        self.erp = FakeErp()
        erp_sync.run(self.erp)   # parties 1, 2 and products 10, 11 arrive
        self.row = {"id": 5, "supplier_id": 2, "product_id": 10, "qty": D("1000.000"), "rate": D("1495.00"),
                    "booked_on": __import__("datetime").date(2026, 12, 1), "note": "spot", "status": "open"}
        self.erp.booking_rows = [self.row]

    def test_erp_booking_becomes_open_purchase_order(self):
        r = erp_sync.run(self.erp)
        self.assertEqual(r.bookings_added, 1)
        b = Booking.objects.get(erp_id=5)
        self.assertEqual((b.kind, b.mode, b.status), ("purchase", "supplier", "confirmed"))
        self.assertEqual(b.party.erp_id, 2)
        ln = b.lines.get()
        self.assertEqual((ln.product.erp_id, ln.qty, ln.booked_rate), (10, D("1000"), D("1495")))
        self.assertTrue(b.booking_no.startswith("PO"))

    def test_second_run_changes_nothing(self):
        erp_sync.run(self.erp)
        r = erp_sync.run(self.erp)
        self.assertEqual((r.bookings_added, r.bookings_updated), (0, 0))
        self.assertEqual(Booking.objects.count(), 1)

    def test_erp_edit_flows_until_a_voucher_draws_it(self):
        erp_sync.run(self.erp)
        self.row.update(qty=D("1200.000"), rate=D("1500.00"))
        erp_sync.run(self.erp)
        ln = Booking.objects.get(erp_id=5).lines.get()
        self.assertEqual((ln.qty, ln.booked_rate), (D("1200"), D("1500")))

    def test_closed_in_erp_is_fulfilled_and_reopen_comes_back(self):
        self.row["status"] = "closed"
        erp_sync.run(self.erp)
        self.assertEqual(Booking.objects.get(erp_id=5).status, "fulfilled")
        self.row["status"] = "open"
        erp_sync.run(self.erp)
        self.assertEqual(Booking.objects.get(erp_id=5).status, "confirmed")

    def test_removed_in_erp_is_cancelled(self):
        erp_sync.run(self.erp)
        self.erp.booking_rows = []
        erp_sync.run(self.erp)
        self.assertEqual(Booking.objects.get(erp_id=5).status, "cancelled")
