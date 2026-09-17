"""Reset YTNA_DEV demo data. Refuses any database that is not named ytna_dev.

Keeps company, bill formats, units, PUR A/c, rate sheets, bank accounts.
Wipes users and transactional rows, then loads demo masters + vouchers.

    set -a; . /etc/ytna-dev/app.env; set +a
    python manage.py seed_ytna_dev --username ytna_dev --password '…'
"""

from __future__ import annotations

import secrets
from datetime import timedelta
from decimal import Decimal

from django.apps import apps
from django.contrib.auth.models import User
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction
from django.utils import timezone

from core.models import (
    BankAccount,
    Bill,
    BillFormat,
    BillFormatAsset,
    BillLine,
    CompanyProfile,
    PackagingType,
    Party,
    Product,
    ProductCategory,
    Purchase,
    PurchaseAccount,
    PurchaseChargeAccount,
    PurchaseLine,
    RateCardEntry,
    RateFormula,
    RateVariable,
    Unit,
)
from core.party_balance import rebuild_all

ALLOWED_DB = "ytna_dev"
FORBIDDEN_DB = frozenset({"stockflow", "orflax", "postgres", "orflax-stockflow"})

KEEP_TABLES = frozenset({
    "django_migrations",
    "django_content_type",
    "auth_permission",
    "auth_group",
    "auth_group_permissions",
    CompanyProfile._meta.db_table,
    BillFormat._meta.db_table,
    BillFormatAsset._meta.db_table,
    Unit._meta.db_table,
    PurchaseAccount._meta.db_table,
    PurchaseChargeAccount._meta.db_table,
    ProductCategory._meta.db_table,
    RateVariable._meta.db_table,
    RateFormula._meta.db_table,
    RateCardEntry._meta.db_table,
    PackagingType._meta.db_table,
    BankAccount._meta.db_table,
})

CUSTOMERS = [
    ("Sharma Traders", "Pune", "27"),
    ("Mehta Wire Works", "Ahmedabad", "24"),
    ("Gupta Cables", "Noida", "09"),
    ("Patel Electricals", "Surat", "24"),
    ("Singh Copper House", "Jaipur", "08"),
    ("Reddy Conductors", "Hyderabad", "36"),
    ("Iyer Wires", "Chennai", "33"),
    ("Khan Cable Mart", "Lucknow", "09"),
    ("Nair Traders", "Kochi", "32"),
    ("Das Metal Works", "Kolkata", "19"),
    ("Joshi Industries", "Nagpur", "27"),
    ("Kapoor Cable Co", "Delhi", "07"),
    ("Pillai Agencies", "Coimbatore", "33"),
    ("Verma Electricals", "Indore", "23"),
    ("Bose Wire Depot", "Howrah", "19"),
]

SUPPLIERS = [
    ("Hindustan Copper Supply", "Mumbai", "27"),
    ("National Rod Mills", "Silvassa", "26"),
    ("Pacific PVC Resin", "Vapi", "24"),
    ("Eastern Aluminium Rod", "Angul", "21"),
    ("Western Compounders", "Ankleshwar", "24"),
    ("Deccan Metal Traders", "Pune", "27"),
    ("Ganga Copper Depot", "Kanpur", "09"),
    ("South Coast Scrap", "Chennai", "33"),
    ("North India Rod Co", "Bhiwadi", "08"),
    ("Coastal Polymer", "Hazira", "24"),
    ("Midwest Steel & Copper", "Raipur", "22"),
    ("Valley Non-Ferrous", "Vadodara", "24"),
    ("Plainland Metals", "Nashik", "27"),
    ("Summit Ingots", "Jamnagar", "24"),
    ("Orbit Raw Material", "Bhiwandi", "27"),
]

COPPER_SKUS = [
    "Copper 16 No.",
    "Copper 232",
    "Copper 223/8.8",
    "Copper 195/7.7",
    "Copper 011",
    "Copper 248",
    "Copper 232 Charak",
    "Copper 248 Charak",
]

EXTRA_PACKING = [
    ("wooden-reel", "Wooden reel", "WR", "1.200"),
    ("steel-drum", "Steel drum", "SD", "8.500"),
    ("plastic-drum", "Plastic drum", "PD", "3.200"),
    ("pallet", "Pallet", "PLT", "12.000"),
    ("carton", "Carton", "CTN", "0.450"),
    ("hdpe-bag", "HDPE bag", "BAG", "0.080"),
    ("jumbo-bag", "Jumbo bag", "JMB", "1.800"),
]


def _gstin(state: str, n: int) -> str:
    return f"{state}AAAAA{n:04d}A1Z5"


class Command(BaseCommand):
    help = "Wipe YTNA_DEV users + transactions, then load demo data. Never touches stockflow."

    def add_arguments(self, parser):
        parser.add_argument("--username", default="ytna_dev")
        parser.add_argument("--password", default="")
        parser.add_argument(
            "--skip-wipe", action="store_true",
            help="Seed on top of current rows (unsafe). Default wipes transactions.",
        )

    def handle(self, *args, **options):
        self._assert_dev_db()
        username = options["username"].strip()
        password = options["password"] or secrets.token_urlsafe(12)
        if not options["skip_wipe"]:
            self._wipe()
        user = self._superuser(username, password)
        self._seed_masters()
        customers, suppliers, products = self._seed_masters_rows()
        self._seed_vouchers(user, customers, suppliers, products)
        call_command("seed_demo_reels", verbosity=options["verbosity"])
        rebuild_all()
        self._report(username, password)

    def _assert_dev_db(self):
        name = (connection.settings_dict.get("NAME") or "").strip()
        with connection.cursor() as cur:
            cur.execute("SELECT current_database()")
            live = cur.fetchone()[0]
        if name in FORBIDDEN_DB or live in FORBIDDEN_DB:
            raise CommandError(f"Refusing: connected to {name!r} / live {live!r}")
        if name != ALLOWED_DB or live != ALLOWED_DB:
            raise CommandError(
                f"Refusing: want {ALLOWED_DB}, settings={name!r} live={live!r}"
            )
        self.stdout.write(f"DB ok: {live}")

    def _wipe(self):
        self._null_keep_user_fks()
        tables = []
        for model in apps.get_models():
            table = model._meta.db_table
            if table in KEEP_TABLES:
                continue
            if model._meta.proxy:
                continue
            tables.append(table)
        # User last via ORM so SET_NULL keep-rows survive.
        user_tables = {
            User._meta.db_table,
            "auth_user_groups",
            "auth_user_user_permissions",
        }
        tables = [t for t in dict.fromkeys(tables) if t not in user_tables]
        if tables:
            quoted = ", ".join(self._quote(t) for t in tables)
            with connection.cursor() as cur:
                # identifiers from Django meta only, passed through quote_name
                cur.execute(
                    f"TRUNCATE TABLE {quoted} RESTART IDENTITY CASCADE"  # nosec B608
                )
        User.objects.all().delete()
        self.stdout.write(f"Wiped {len(tables)} tables + users.")

    def _null_keep_user_fks(self):
        with connection.cursor() as cur:
            for table, col in (
                (BillFormat._meta.db_table, "updated_by_id"),
                (RateCardEntry._meta.db_table, "updated_by_id"),
            ):
                # table/col from model meta; quote_name escapes identifiers
                cur.execute(
                    f"UPDATE {self._quote(table)} SET {self._quote(col)} = NULL"  # nosec B608
                )

    def _quote(self, ident: str) -> str:
        return connection.ops.quote_name(ident)

    def _superuser(self, username, password):
        user, created = User.objects.get_or_create(
            username=username,
            defaults={"email": "ytna_dev@localhost", "is_staff": True, "is_superuser": True},
        )
        user.is_staff = True
        user.is_superuser = True
        user.set_password(password)
        user.save()
        self.stdout.write(f"Superuser {'created' if created else 'reset'}: {username}")
        return user

    def _seed_masters(self):
        Unit.ensure_standards()
        PackagingType.ensure_defaults()
        call_command("seed_rate_categories", verbosity=0)
        call_command("bootstrap_roles", verbosity=0)
        for spec in EXTRA_PACKING:
            code, name, short, tare = spec
            PackagingType.objects.get_or_create(
                code=code,
                defaults={
                    "name": name, "short_label": short,
                    "tare_kg": Decimal(tare), "sort_order": 40,
                },
            )
        if PackagingType.objects.filter(is_active=True).count() < 10:
            raise CommandError("Need 10 packing types after seed.")

    def _seed_masters_rows(self):
        kg = Unit.objects.get(code="KG")
        nos = Unit.objects.get(code="NOS")
        raw = ProductCategory.objects.filter(code="copper").first()
        fin = ProductCategory.objects.filter(code="copper-finished").first()
        chk = ProductCategory.objects.filter(code="copper-charak-finished").first()
        copper_cat = {
            "Copper 16 No.": raw,
            "Copper 232": fin,
            "Copper 223/8.8": fin,
            "Copper 195/7.7": fin,
            "Copper 011": fin,
            "Copper 248": fin,
            "Copper 232 Charak": chk,
            "Copper 248 Charak": chk,
        }

        customers = []
        for i, (name, city, state) in enumerate(CUSTOMERS, start=1):
            customers.append(Party.objects.create(
                name=name, party_type=Party.Type.CUSTOMER,
                city=city, state=city, state_code=state,
                gstin=_gstin(state, i),
                address_line1=f"{city} Industrial Area, Plot {i}",
                mobile=f"98{i:08d}",
            ))
        suppliers = []
        for i, (name, city, state) in enumerate(SUPPLIERS, start=1):
            suppliers.append(Party.objects.create(
                name=name, party_type=Party.Type.SUPPLIER,
                city=city, state=city, state_code=state,
                gstin=_gstin(state, 100 + i),
                address_line1=f"{city} Warehouse {i}",
                mobile=f"97{i:08d}",
            ))

        products = []
        for name in COPPER_SKUS:
            cat = copper_cat.get(name)
            products.append(Product.objects.create(
                name=name, category=cat, unit=kg,
                hsn_code="7408", gst_percent=Decimal("18"),
            ))
        for i in range(1, 93):
            products.append(Product.objects.create(
                name=f"Demo Cable {i:03d}", unit=nos,
                hsn_code="8544", gst_percent=Decimal("18"),
            ))
        if len(products) != 100:
            raise CommandError(f"Want 100 products, got {len(products)}")
        return customers, suppliers, products

    def _seed_vouchers(self, user, customers, suppliers, products):
        acct = (
            PurchaseAccount.objects.filter(is_active=True, gst_percent=Decimal("18")).first()
            or PurchaseAccount.objects.filter(is_active=True).first()
        )
        gst = acct.gst_percent if acct else Decimal("18")
        today = timezone.localdate()
        simple = [p for p in products if p.name.startswith("Demo Cable")]
        if len(simple) < 1:
            raise CommandError("No simple products to bill.")

        for i in range(200):
            day = today - timedelta(days=(i % 120))
            supplier = suppliers[i % len(suppliers)]
            product = products[i % len(products)]
            with transaction.atomic():
                pur = Purchase.objects.create(
                    party=supplier,
                    purchase_date=day,
                    supplier_bill_no=f"DEMO-IN/{i + 1:04d}",
                    purchase_account=acct,
                    gst_percent=gst,
                    created_by=user,
                    notes="YTNA_DEV demo purchase",
                )
                PurchaseLine.objects.create(
                    purchase=pur,
                    product=product,
                    qty=Decimal("500"),
                    rate=Decimal("80") + Decimal(i % 40),
                    gst_percent=product.gst_percent,
                )
                pur.recompute_totals()
            if (i + 1) % 50 == 0:
                self.stdout.write(f"  purchases {i + 1}/200")

        for i in range(200):
            day = today - timedelta(days=(i % 90))
            customer = customers[i % len(customers)]
            product = simple[i % len(simple)]
            with transaction.atomic():
                bill = Bill.objects.create(
                    party=customer,
                    bill_date=day,
                    created_by=user,
                    transporter="Self",
                    vehicle_number="MH12AB1234",
                    notes="YTNA_DEV demo bill",
                )
                BillLine.objects.create(
                    bill=bill,
                    product=product,
                    description=product.name,
                    units=Decimal("5") + Decimal(i % 8),
                    rate=Decimal("120") + Decimal(i % 50),
                    gst_percent=product.gst_percent,
                    hsn_code=product.hsn_code,
                )
                bill.recompute_totals()
                bill.ensure_dispatch_slip(user=user)
            if (i + 1) % 50 == 0:
                self.stdout.write(f"  bills {i + 1}/200")

    def _report(self, username, password):
        self.stdout.write(self.style.SUCCESS(
            "YTNA_DEV demo ready\n"
            f"  users={User.objects.count()} super={User.objects.filter(is_superuser=True).count()}\n"
            f"  customers={Party.objects.filter(party_type=Party.Type.CUSTOMER).count()}\n"
            f"  suppliers={Party.objects.filter(party_type=Party.Type.SUPPLIER).count()}\n"
            f"  products={Product.objects.count()}\n"
            f"  packing={PackagingType.objects.filter(is_active=True).count()}\n"
            f"  purchases={Purchase.objects.count()}\n"
            f"  bills={Bill.objects.count()}\n"
            f"USERNAME={username}\n"
            f"PASSWORD={password}"
        ))
