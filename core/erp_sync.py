"""Keep this Accounts app and Orflax ERP on one set of masters and one stock.

Who owns what:
- ERP owns dealers, suppliers and products. They are copied here (erp_id) and
  overwritten on every run; edit them in the ERP.
- ERP owns factory stock: opening, production in/out, adjustments, counts,
  and the gate (the ERP gate scans Accounts challans; Accounts posts the stock out).
  Those totals are mirrored here as StockLedger rows tagged with erp_reason.
- Accounts owns what its vouchers move: dispatches against sale bills, sales
  returns and purchase returns. Those totals are mirrored into the ERP as
  stock moves with source "acc:<reason>".
- ERP owns people: Accounts users with an ERP username follow its active flag,
  owner flag and Accounts ticks (acc/<key> on Team & Access).
- Goods coming in from suppliers are counted on each side by its own document
  (ERP goods receipt, Accounts purchase voucher), so neither is mirrored.

Stock is synced by totals per product and reason, never row by row, so a
cancelled document on either side is picked up as a difference and a rerun
changes nothing.

Both apps share one Postgres database: ERP tables in STOCKFLOW_ERP_DB_SCHEMA
("erp"), these in STOCKFLOW_DB_SCHEMA ("books"). A run reads and writes both
in one transaction. Table triggers on both sides NOTIFY orflax_sync, and
`manage.py sync_erp --listen` runs within a second of any change.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from django.conf import settings
from django.db import DEFAULT_DB_ALIAS, connections, models, transaction
from django.utils import timezone

ZERO = Decimal("0")

ERP_ALIAS = "erp"

PARTY_TYPE = {"dealer": "customer", "supplier": "supplier", "both": "both"}

# ERP stock reason -> Accounts StockLedger reason.
FROM_ERP = {
    "opening": "adjustment",
    "prod_in": "production",
    "prod_out": "raw_consumption",
    "adjust": "adjustment",
    "count": "adjustment",
    "sale": "dispatch",
}
FROM_ERP_LABEL = {
    "opening": "Opening stock", "prod_in": "Produced", "prod_out": "Used in production",
    "adjust": "Adjustment", "count": "Stock count", "sale": "ERP challan out at gate",
}

# Accounts StockLedger reason -> ERP stock reason.
TO_ERP = {
    "dispatch": "sale",
    "sales_return": "return",
    "purchase_return": "return",
}

# ERP stock.models.DEFAULT_BY_CATEGORY: where a product's stock sits by default.
ERP_DEFAULT_LOCATION = {
    "raw_cu": "raw", "raw_al": "raw", "chemical": "raw", "wip_compound": "wip", "wip_bare": "wip",
    "finished": "fg", "consumable": "raw", "packing": "packing",
}

UNIT_NAMES = {"COIL": "Coil"}


class ErpRouter:
    """The ERP database is never migrated from here."""

    def allow_migrate(self, db, app_label, **hints):
        return db != ERP_ALIAS


def schema() -> str:
    """ERP schema when both apps share one database, else ""."""
    return getattr(settings, "ERP_SCHEMA", "") or ""


def configured() -> bool:
    return bool(schema()) or ERP_ALIAS in connections.databases


class ErpSource:
    """Plain-SQL access to the ERP tables.

    In the shared database they are read and written on this app's own
    connection, so a sync is one transaction across both apps.
    """

    def __init__(self, alias=None):
        if alias is None:
            alias = DEFAULT_DB_ALIAS if schema() else ERP_ALIAS
        self.conn = connections[alias]
        self.prefix = f"{schema()}." if schema() and alias == DEFAULT_DB_ALIAS else ""

    def _rows(self, sql, params=()):
        with self.conn.cursor() as cur:
            cur.execute(sql.replace("{erp}", self.prefix), params)
            cols = [c[0] for c in cur.description]
            return [dict(zip(cols, r)) for r in cur.fetchall()]

    def parties(self):
        return self._rows(
            "SELECT id, code, kind, name, contact_person, phone, whatsapp, email, gstin, pan,"
            " address, city, state, pincode, credit_days, is_active FROM {erp}masters_party ORDER BY id"
        )

    def products(self):
        return self._rows(
            "SELECT p.id, p.code, p.name, p.stage, p.category, p.hsn, p.gst_rate, p.metal, p.size_sqmm,"
            " p.cores, p.coil_length_m, p.cu_kg_per_km, p.pack_qty, p.std_cost, p.std_rate,"
            " p.min_cover_months, p.can_sell, p.is_active, u.code AS unit_code, u.name AS unit_name"
            " FROM {erp}masters_product p JOIN {erp}masters_unit u ON u.id = p.unit_id ORDER BY p.id"
        )

    def bookings(self):
        """ERP supplier bookings: one product per booking."""
        return self._rows(
            "SELECT id, supplier_id, product_id, qty, rate, booked_on, note, status"
            " FROM {erp}purchasing_booking ORDER BY id"
        )

    def people(self):
        """{username: {"active", "owner", "keys"}} with Accounts ticks (acc/<key>)."""
        users = self._rows("SELECT id, username, is_active, is_owner, is_superuser FROM {erp}accounts_user")
        ticks = {}
        for r in self._rows("SELECT user_id, module FROM {erp}accounts_access WHERE module LIKE 'acc/%%'"):
            ticks.setdefault(r["user_id"], set()).add(r["module"][4:])
        out = {}
        for u in users:
            keys = ticks.get(u["id"], set())
            out[u["username"]] = {
                "active": bool(u["is_active"]),
                "owner": bool(u["is_owner"] or u["is_superuser"]),
                "keys": keys | {"dashboard"} if keys else set(),
            }
        return out

    def factory_totals(self):
        """{(erp_product_id, reason): qty} for the reasons the ERP owns."""
        rows = self._rows(
            "SELECT product_id, reason, SUM(qty) AS qty FROM {erp}stock_stockmove"
            " WHERE reason = ANY(%s) AND source NOT LIKE 'acc:%%' GROUP BY 1, 2",
            (list(FROM_ERP),),
        )
        return {(r["product_id"], r["reason"]): r["qty"] or ZERO for r in rows}

    def mirrored_totals(self):
        """{(erp_product_id, accounts_reason): qty} already posted from here."""
        rows = self._rows(
            "SELECT product_id, substr(source, 5) AS reason, SUM(qty) AS qty FROM {erp}stock_stockmove"
            " WHERE source LIKE 'acc:%%' GROUP BY 1, 2"
        )
        return {(r["product_id"], r["reason"]): r["qty"] or ZERO for r in rows}

    def post_moves(self, moves):
        """Append stock moves: [(erp_product_id, qty, accounts_reason)]."""
        if not moves:
            return
        locs = {r["key"]: r["id"] for r in self._rows("SELECT key, id FROM {erp}stock_location WHERE key <> ''")}
        cats = {r["id"]: r["category"] for r in self._rows(
            "SELECT id, category FROM {erp}masters_product WHERE id = ANY(%s)", ([m[0] for m in moves],),
        )}
        today, now = timezone.localdate(), timezone.now()
        with transaction.atomic(using=self.conn.alias), self.conn.cursor() as cur:
            for pid, qty, reason in moves:
                loc = locs.get(ERP_DEFAULT_LOCATION.get(cats.get(pid) or "", "fg"))
                cur.execute(
                    f"INSERT INTO {self.prefix}stock_stockmove (product_id, location_id, qty, reason, moved_on, note,"
                    " lot_no, source, created_by_id, created_at) VALUES (%s, %s, %s, %s, %s, %s, '', %s, NULL, %s)",
                    (pid, loc, qty, TO_ERP[reason], today, f"From Accounts: {reason.replace('_', ' ')}",
                     f"acc:{reason}", now),
                )


@dataclass
class Result:
    parties_added: int = 0
    parties_updated: int = 0
    products_added: int = 0
    products_updated: int = 0
    stock_in: int = 0
    stock_out: int = 0
    people_updated: int = 0
    bookings_added: int = 0
    bookings_updated: int = 0
    notes: list = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return any((self.parties_added, self.parties_updated, self.products_added, self.products_updated,
                    self.stock_in, self.stock_out, self.people_updated,
                    self.bookings_added, self.bookings_updated))

    def __str__(self):
        return (
            f"parties +{self.parties_added} ~{self.parties_updated}, "
            f"products +{self.products_added} ~{self.products_updated}, "
            f"people ~{self.people_updated}, "
            f"bookings +{self.bookings_added} ~{self.bookings_updated}, "
            f"stock rows from ERP {self.stock_in}, to ERP {self.stock_out}"
        )


def _changed(obj, values) -> bool:
    dirty = False
    for k, v in values.items():
        if getattr(obj, k) != v:
            setattr(obj, k, v)
            dirty = True
    return dirty


def _take_code(model, obj, code, result):
    """Give the row the ERP code unless another Accounts row already holds it."""
    if not code or obj.code == code:
        return
    if model.objects.filter(code=code).exclude(pk=obj.pk).exists():
        result.notes.append(f"{model.__name__} {code} kept code {obj.code}: code already used here")
        return
    model.objects.filter(pk=obj.pk).update(code=code)
    obj.code = code


def sync_parties(source, result):
    from .models import Party

    seen = set()
    have = {p.erp_id: p for p in Party.objects.filter(erp_id__isnull=False)}
    for r in source.parties():
        seen.add(r["id"])
        addr = (r["address"] or "").strip()
        gstin = (r["gstin"] or "").strip().upper()
        values = {
            "name": (r["name"] or "")[:160],
            "party_type": PARTY_TYPE.get(r["kind"], "customer"),
            "contact_person": (r["contact_person"] or "")[:80],
            "phone": (r["phone"] or "")[:30],
            "mobile": (r["whatsapp"] or r["phone"] or "")[:30],
            "email": r["email"] or "",
            "gstin": gstin[:15],
            "pan_no": (r["pan"] or "")[:20],
            "address_line1": addr[:120],
            "address_line2": addr[120:240],
            "city": (r["city"] or "")[:80],
            "state": (r["state"] or "")[:80],
            "pin": (r["pincode"] or "")[:10],
            "credit_days": r["credit_days"] or 0,
            "is_active": bool(r["is_active"]),
        }
        if len(gstin) == 15:
            values["state_code"] = gstin[:2]
        party = have.get(r["id"])
        if party is None:
            party = Party(erp_id=r["id"], **values)
            party.save()
            result.parties_added += 1
        elif _changed(party, values):
            party.save()
            result.parties_updated += 1
        _take_code(Party, party, r["code"], result)
    gone = Party.objects.filter(erp_id__isnull=False, is_active=True).exclude(erp_id__in=seen)
    result.parties_updated += gone.update(is_active=False)


def _unit(code, name, cache):
    from .models import Unit

    code = (code or "NOS").upper()
    if code not in cache:
        cache[code] = Unit.objects.filter(code=code).first() or Unit.objects.create(
            code=code, name=UNIT_NAMES.get(code, name or code)[:40], is_weight=False,
        )
    return cache[code]


def sync_products(source, result):
    from .models import Product, Unit

    Unit.ensure_standards()
    units = {}
    seen = set()
    have = {p.erp_id: p for p in Product.objects.filter(erp_id__isnull=False)}
    for r in source.products():
        seen.add(r["id"])
        stage = r["stage"] or "finished"
        values = {
            "name": (r["name"] or "")[:120],
            "stage": stage,
            **{k: v for k, v in Product.stage_defaults(stage).items() if k != "can_sell"},
            "can_sell": bool(r["can_sell"]),
            "unit": _unit(r["unit_code"], r["unit_name"], units),
            "sale_rate": r["std_rate"] or ZERO,
            "hsn_code": (r["hsn"] or "")[:10],
            "gst_percent": r["gst_rate"] or ZERO,
            "metal": r["metal"] or "",
            "erp_category": (r.get("category") or "")[:14],
            "size_sqmm": r["size_sqmm"],
            "cores": r["cores"],
            "coil_length_m": r["coil_length_m"],
            "cu_kg_per_km": r["cu_kg_per_km"],
            "pack_qty": r["pack_qty"],
            "std_cost": r["std_cost"],
            "min_cover_months": r["min_cover_months"],
            "is_active": bool(r["is_active"]),
        }
        product = have.get(r["id"])
        if product is None:
            product = Product(erp_id=r["id"], **values)
            product.save()
            result.products_added += 1
        elif _changed(product, values):
            product.save()
            result.products_updated += 1
        _take_code(Product, product, r["code"], result)
    gone = Product.objects.filter(erp_id__isnull=False, is_active=True).exclude(erp_id__in=seen)
    result.products_updated += gone.update(is_active=False)


def _ledger_totals(qs, key):
    from .stock import StockQty

    rows = qs.values("product__erp_id", key).annotate(q=models.Sum(StockQty.row_qty_expr()))
    return {(r["product__erp_id"], r[key]): r["q"] or ZERO for r in rows}


def sync_stock(source, result):
    from .models import EntryMode, Product, StockLedger
    from .stock import StockQty

    products = {p.erp_id: p for p in Product.objects.filter(erp_id__isnull=False).select_related("unit")}

    # ERP factory stock -> here.
    want = source.factory_totals()
    have = _ledger_totals(StockLedger.objects.exclude(erp_reason=""), "erp_reason")
    for key in set(want) | set(have):
        diff = want.get(key, ZERO) - have.get(key, ZERO)
        product = products.get(key[0])
        if not diff or product is None:
            continue
        du, dk = StockQty.to_deltas(product, diff)
        StockLedger.objects.create(
            product=product, delta_units=du, delta_kg=dk, reason=FROM_ERP[key[1]],
            entry_mode=EntryMode.MANUAL, erp_reason=key[1],
            note=f"From ERP: {FROM_ERP_LABEL[key[1]]}",
        )
        result.stock_in += 1

    # Accounts voucher stock -> ERP.
    want = _ledger_totals(
        StockLedger.objects.filter(erp_reason="", reason__in=list(TO_ERP), product__erp_id__isnull=False),
        "reason",
    )
    have = source.mirrored_totals()
    moves = []
    for key in set(want) | set(have):
        diff = want.get(key, ZERO) - have.get(key, ZERO)
        if diff and key[1] in TO_ERP:
            moves.append((key[0], diff, key[1]))
    source.post_moves(moves)
    result.stock_out += len(moves)


def sync_people(source, result):
    """Accounts users who came over from the ERP follow their ERP status and ticks.

    Only usernames that exist in the ERP are touched. Blocked or removed access
    in the ERP signs the person out here within one sync.
    """
    from django.contrib.auth.models import User

    from . import security
    from .access import ALL_KEYS
    from .models import UserAccess

    people = source.people()
    for user in User.objects.filter(username__in=list(people)):
        p = people[user.username]
        keys = sorted(k for k in p["keys"] if k in ALL_KEYS)
        allowed = p["active"] and (p["owner"] or bool(keys))
        changed = _changed(user, {"is_active": allowed, "is_superuser": p["owner"], "is_staff": p["owner"]})
        if changed:
            user.save(update_fields=["is_active", "is_superuser", "is_staff"])
            result.people_updated += 1
        if not p["owner"]:
            row, _ = UserAccess.objects.get_or_create(user=user)
            if sorted(row.keys or []) != keys:
                row.keys = keys
                row.save(update_fields=["keys"])
                result.people_updated += 1
        if not allowed:
            security.end_all_sessions(user)


def sync_bookings(source, result):
    """ERP supplier bookings -> Accounts purchase orders (kind purchase, mode supplier).

    The ERP owns the order (party, product, qty, rate, date, open/closed).
    Accounts owns what is drawn against it: purchase vouchers pick the PO line,
    so qty and rate stop following the ERP once a voucher has drawn it, and a
    PO the ERP closes is fulfilled here. Nothing is deleted: a booking the ERP
    removed is cancelled unless a voucher already drew it.
    """
    from .models import Booking, BookingLine, Party, Product, PurchaseLine

    reader = getattr(source, "bookings", None)
    if reader is None:
        return
    parties = {p.erp_id: p for p in Party.objects.filter(erp_id__isnull=False)}
    products = {p.erp_id: p for p in Product.objects.filter(erp_id__isnull=False)}
    have = {b.erp_id: b for b in Booking.objects.filter(erp_id__isnull=False).prefetch_related("lines")}
    seen, reopened = set(), []
    for r in reader():
        seen.add(r["id"])
        party, product = parties.get(r["supplier_id"]), products.get(r["product_id"])
        if party is None or product is None:
            result.notes.append(f"ERP booking {r['id']} skipped: supplier or product not synced yet")
            continue
        closed = r["status"] == "closed"
        booking = have.get(r["id"])
        if booking is None:
            booking = Booking.objects.create(
                party=party, kind=Booking.Kind.PURCHASE, mode=Booking.Mode.SUPPLIER,
                booking_date=r["booked_on"], notes=(r["note"] or "")[:200], erp_id=r["id"],
                status=Booking.Status.FULFILLED if closed else Booking.Status.CONFIRMED,
                reserved_at=timezone.now(),
            )
            BookingLine.objects.create(
                booking=booking, product=product, qty=r["qty"], booked_rate=r["rate"],
                default_rate=r["rate"],
            )
            result.bookings_added += 1
            continue
        line = booking.lines.first()
        drawn = line is not None and PurchaseLine.objects.filter(booking_line=line).exists()
        dirty = False
        if not drawn and line is not None:
            lv = {"product": product, "qty": r["qty"], "booked_rate": r["rate"], "default_rate": r["rate"]}
            if _changed(line, lv):
                line.save()
                dirty = True
        if not drawn and _changed(booking, {"party": party, "booking_date": r["booked_on"],
                                            "notes": (r["note"] or "")[:200]}):
            booking.save()
            dirty = True
        if booking.status != Booking.Status.CANCELLED:
            if closed and booking.status != Booking.Status.FULFILLED:
                booking.status = Booking.Status.FULFILLED
                booking.fulfilled_at = timezone.now()
                booking.save(update_fields=["status", "fulfilled_at"])
                dirty = True
            elif not closed and booking.status == Booking.Status.FULFILLED:
                booking.status = Booking.Status.CONFIRMED
                booking.fulfilled_at = None
                booking.save(update_fields=["status", "fulfilled_at"])
                reopened.append(booking.pk)
                dirty = True
        if dirty:
            result.bookings_updated += 1
    for erp_id, booking in have.items():
        if erp_id in seen or booking.status == Booking.Status.CANCELLED:
            continue
        line = booking.lines.first()
        if line is not None and PurchaseLine.objects.filter(booking_line=line).exists():
            result.notes.append(f"{booking.booking_no}: removed in the ERP but already drawn here, kept")
            continue
        booking.status = Booking.Status.CANCELLED
        booking.save(update_fields=["status"])
        result.bookings_updated += 1
    Booking.refresh_status_ids(reopened)


def run(source=None, *, stock=True) -> Result:
    source = source or ErpSource()
    result = Result()
    with transaction.atomic():
        sync_parties(source, result)
        sync_products(source, result)
        sync_people(source, result)
        sync_bookings(source, result)
        if stock:
            sync_stock(source, result)
    return result
