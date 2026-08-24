"""INTAC Access (.mdb) → Stockflow masters + opening balances.

INTAC has no dispatch slips, customised SKUs, or bill PDF layouts. This loader
maps what exists (parties, products, BOM, ledger closing, company, bill series)
and seeds Stockflow-only masters so the office can start work the same day.

Does **not** replay historical SALE/PURC/RECEIPT vouchers — those stay in the
.mdb as archive. Closing ledger figures become Party.opening_balance.
"""

from __future__ import annotations

from contextlib import redirect_stderr
from dataclasses import dataclass, field
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from io import StringIO
from pathlib import Path

from django.db import transaction

from core.models import (
    BillFormat,
    BomLine,
    CompanyProfile,
    EntryMode,
    Party,
    Product,
    PurchaseAccount,
    PurchaseChargeAccount,
    StockLedger,
    Unit,
    financial_year_label,
)

MONEY = Decimal("0.01")
QTY = Decimal("0.001")
BOM_QTY = Decimal("0.0001")

# INTAC chart of accounts → Stockflow party type. Everything else is a GL
# account (cash, VAT, purchase, sales, opening stock…) and is skipped.
CUSTOMER_GROUPS = frozenset({"BA025"})  # Sundry Debtors A/R (grpmst.cust = Y)
SUPPLIER_GROUPS = frozenset({"BL023"})  # Sundry Creditors (A/P)

CITY_GST_STATE = {
    "CHANDIGARH": "04",
    "DELHI": "07",
    "FARIDABAD": "06",
    "GURGAON": "06",
    "KASHIPUR": "05",
    "MEERUT": "09",
    "NOIDA": "09",
}

UNIT_ALIASES = {
    "KG": "KG",
    "KGS": "KG",
    "KILOGRAM": "KG",
    "KILOGRAMS": "KG",
    "G": "G",
    "GM": "G",
    "GMS": "G",
    "NOS": "NOS",
    "NO": "NOS",
    "PCS": "PCS",
    "PC": "PCS",
    "MTR": "MTR",
    "M": "MTR",
    "LTR": "LTR",
    "L": "LTR",
    "ROLL": "ROLL",
    "BAG": "BAG",
}


@dataclass
class ImportResult:
    customers: int = 0
    suppliers: int = 0
    products: int = 0
    bom_lines: int = 0
    stock_rows: int = 0
    skipped_gl: int = 0
    skipped_stock: int = 0
    receivables: Decimal = Decimal("0")
    payables: Decimal = Decimal("0")
    next_bill_no: str = ""
    warnings: list[str] = field(default_factory=list)

    def summary_lines(self) -> list[str]:
        return [
            f"Customers {self.customers}  receivables ₹{self.receivables:,.2f} Dr",
            f"Suppliers {self.suppliers}  payables ₹{self.payables:,.2f} Cr",
            f"Products {self.products} (all standard — INTAC has no customised SKUs)",
            f"BOM lines {self.bom_lines}",
            f"Opening stock rows {self.stock_rows} (skipped {self.skipped_stock})",
            f"GL accounts skipped {self.skipped_gl} (cash / VAT / purchase / sales)",
            f"Dispatch slips 0 — INTAC file has none; gate starts empty",
            f"Bill PDF format seeded (Standard A4)",
            f"Next sales bill {self.next_bill_no or '(unchanged)'}",
        ]


def cell(value) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "1" if value else ""
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    text = str(value).strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "'\"":
        text = text[1:-1].strip()
    if text.lower() in ("none", "null"):
        return ""
    return text


def dec(value, places: Decimal) -> Decimal:
    raw = cell(value)
    if not raw:
        return Decimal("0").quantize(places)
    try:
        return Decimal(str(raw)).quantize(places, rounding=ROUND_HALF_UP)
    except Exception:
        return Decimal("0").quantize(places)


def money(value) -> Decimal:
    return dec(value, MONEY)


def qty(value) -> Decimal:
    return dec(value, QTY)


def table_rows(tables: dict, name: str) -> list[dict]:
    raw = tables.get(name) or {}
    if not raw:
        return []
    cols = list(raw.keys())
    n = max((len(v) for v in raw.values()), default=0)
    rows = []
    for i in range(n):
        rows.append({c: raw[c][i] if i < len(raw[c]) else None for c in cols})
    return rows


def load_mdb(path: str | Path) -> dict:
    """Parse an INTAC .mdb into {table: {column: [values]}}."""
    try:
        from access_parser import AccessParser
    except ImportError as exc:
        raise RuntimeError(
            "access-parser is required. Install with: pip install access-parser"
        ) from exc
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(f"INTAC file not found: {path}")
    sink = StringIO()
    with redirect_stderr(sink):
        db = AccessParser(str(path))
        catalog = list(db.catalog.keys()) if db.catalog else []
        tables = {}
        for name in catalog:
            if name.startswith("MSys") or name.startswith("Temp") or name.startswith("temp"):
                continue
            try:
                parsed = db.parse_table(name)
            except Exception:
                parsed = None
            tables[name] = parsed or {}
    return tables


def _group_party_type(grpid: str) -> str | None:
    if grpid in CUSTOMER_GROUPS:
        return Party.Type.CUSTOMER
    if grpid in SUPPLIER_GROUPS:
        return Party.Type.SUPPLIER
    return None


def _city_index(tables: dict) -> dict[str, tuple[str, str]]:
    """CITYID → (city name, GST state code)."""
    out = {}
    for row in table_rows(tables, "City"):
        cid = cell(row.get("areaid") or row.get("CITYID"))
        name = cell(row.get("areaname") or row.get("CITY")).upper()
        if cid:
            out[cid] = (name.title(), CITY_GST_STATE.get(name, ""))
    return out


def ledger_closing(tables: dict) -> dict[str, Decimal]:
    """Per-Accid signed balance: Dr − Cr. Positive = they owe us."""
    bal: dict[str, Decimal] = {}
    for row in table_rows(tables, "ldgr"):
        accid = cell(row.get("accid") or row.get("Accid"))
        if not accid:
            continue
        delta = money(row.get("damount")) - money(row.get("camount"))
        bal[accid] = bal.get(accid, Decimal("0.00")) + delta
    for k, v in list(bal.items()):
        bal[k] = v.quantize(MONEY, rounding=ROUND_HALF_UP)
    return bal


def next_bill_serial(tables: dict) -> tuple[int, int]:
    """Return (digits, next_serial) from INTAC series / latest SALE bill.

    series.vchrno ``26-27/0025`` is the next unused number (4 digits → 25).
    """
    digits, serial = 4, 1
    for row in table_rows(tables, "series"):
        if cell(row.get("SerType") or row.get("sertype")).upper() != "SALE":
            continue
        token = cell(row.get("vchrno") or row.get("Vchrno"))
        if "/" in token:
            tail = token.split("/", 1)[1].strip()
            if tail.isdigit():
                digits = max(len(tail), 1)
                serial = int(tail) or 1
    return digits, serial


def map_unit_code(raw: str) -> str:
    key = cell(raw).upper().replace(".", "")
    if not key:
        return "KG"
    return UNIT_ALIASES.get(key, key[:16])


def _opening_from_signed(balance: Decimal) -> tuple[Decimal, str]:
    amt = abs(balance).quantize(MONEY, rounding=ROUND_HALF_UP)
    side = Party.OpeningSide.CR if balance < 0 else Party.OpeningSide.DR
    return amt, side


def apply_intac(
    tables: dict,
    *,
    stock_machine: str = "",
    include_negative_stock: bool = False,
) -> ImportResult:
    """Write INTAC masters into Stockflow. Caller wraps in a transaction."""
    result = ImportResult()

    Unit.ensure_standards()
    PurchaseAccount.ensure_defaults()
    PurchaseChargeAccount.ensure_defaults()
    BillFormat.get_default()

    cities = _city_index(tables)
    balances = ledger_closing(tables)
    digits, serial = next_bill_serial(tables)

    company_row = (table_rows(tables, "COMPANY") or [None])[0]
    profile = CompanyProfile.get()
    profile.fy_start_month = 4
    profile.bill_number_digits = digits
    profile.bill_number_start = serial
    if company_row:
        phone = cell(company_row.get("PHONE") or company_row.get("Phone"))
        if phone and not profile.phone:
            profile.phone = phone[:40]
        state_id = cell(company_row.get("State") or company_row.get("STATE"))
        city_name, gst_state = cities.get(state_id, ("", ""))
        if gst_state:
            profile.state_code = gst_state
        if city_name and not profile.city:
            profile.city = city_name
        if not profile.gstin:
            # INTAC stores old TIN / PAN here, not a 15-char GSTIN. Leave blank.
            tin = cell(company_row.get("TINNO")).replace(" ", "")
            if len(tin) == 15:
                profile.gstin = tin.upper()
                profile.state_code = profile.state_code or tin[:2]
    profile.save()
    result.next_bill_no = (
        f"{financial_year_label(start_month=profile.fy_start_month)}/{serial:0{digits}d}"
    )

    # --- parties ---
    for row in table_rows(tables, "ACCMST"):
        accid = cell(row.get("Accid") or row.get("ACCID"))
        name = cell(row.get("ACNAME") or row.get("AcName")).upper()
        grpid = cell(row.get("GRPID") or row.get("Grpid"))
        ptype = _group_party_type(grpid)
        if not accid or not name:
            continue
        if not ptype:
            result.skipped_gl += 1
            continue
        city_id = cell(row.get("CITYID") or row.get("CityId"))
        city_name, gst_state = cities.get(city_id, ("", ""))
        signed = balances.get(accid, Decimal("0.00"))
        amount, side = _opening_from_signed(signed)
        defaults = {
            "name": name,
            "party_type": ptype,
            "address_line1": cell(row.get("ADR1"))[:120],
            "address_line2": cell(row.get("ADR2"))[:120],
            "address_line3": cell(row.get("ADR3"))[:120],
            "phone": cell(row.get("TLNO"))[:30],
            "mobile": cell(row.get("MOBL"))[:30],
            "email": (cell(row.get("EMAIL"))[:254] if "@" in cell(row.get("EMAIL")) else ""),
            "fax": cell(row.get("FAXN"))[:30],
            "pan_no": cell(row.get("PAN"))[:20],
            "tin_no": cell(row.get("TINNO"))[:40],
            "cst_no": cell(row.get("CSTNO"))[:40],
            "bank": cell(row.get("BNKNM"))[:120],
            "contact_person": cell(row.get("CPER"))[:80],
            "city": city_name[:80],
            "state_code": gst_state,
            "opening_amount": amount,
            "opening_side": side,
            "is_active": True,
        }
        party = Party.objects.filter(intac_accid=accid).first()
        if party:
            for key, val in defaults.items():
                setattr(party, key, val)
            party.save()
        else:
            Party.objects.create(intac_accid=accid, **defaults)
        if ptype == Party.Type.CUSTOMER:
            result.customers += 1
            if signed > 0:
                result.receivables += signed
        else:
            result.suppliers += 1
            if signed < 0:
                result.payables += abs(signed)

    # --- products (all standard) ---
    prod_by_intac: dict[str, Product] = {}
    names_by_intac: dict[str, str] = {}
    for row in table_rows(tables, "Products"):
        prodid = cell(row.get("ProdId") or row.get("PRODID"))
        name = cell(row.get("ProdName") or row.get("PRODNAME"))
        if not prodid or not name:
            continue
        names_by_intac[prodid] = " ".join(name.split())
        unit = Unit.objects.filter(code=map_unit_code(row.get("UM"))).first()
        if unit is None:
            code = map_unit_code(row.get("UM"))
            unit = Unit.objects.create(
                code=code, name=code, is_weight=code in {"KG", "G"}, is_active=True,
            )
        discontinued = cell(row.get("Discontinue")).upper() in {"Y", "1", "TRUE"}
        defaults = {
            "name": name[:120],
            "product_type": Product.ProductType.STANDARD,
            "party": None,
            "unit": unit,
            "is_active": not discontinued,
        }
        product = Product.objects.filter(intac_prodid=prodid).first()
        if product:
            for key, val in defaults.items():
                setattr(product, key, val)
            product.save()
        else:
            product = Product.objects.create(intac_prodid=prodid, **defaults)
        prod_by_intac[prodid] = product
        result.products += 1

    # --- BOM (PRODDETS: PRODID finished, PRODID2 raw, PPCSQTY per unit) ---
    for row in table_rows(tables, "PRODDETS"):
        finished = prod_by_intac.get(cell(row.get("PRODID") or row.get("Prodid")))
        raw = prod_by_intac.get(cell(row.get("PRODID2") or row.get("Prodid2")))
        per = dec(row.get("PPCSQTY"), BOM_QTY)
        if not finished or not raw or per <= 0 or finished.pk == raw.pk:
            continue
        BomLine.objects.update_or_create(
            finished_product=finished,
            raw_material=raw,
            defaults={"qty_per_unit": per},
        )
        result.bom_lines += 1

    # --- optional opening stock ---
    if stock_machine:
        wanted = stock_machine.strip().upper()
        seen: dict[str, Decimal] = {}
        for row in table_rows(tables, "Stkval"):
            machine = cell(row.get("partname") or row.get("Partname")).upper()
            if machine != wanted:
                result.skipped_stock += 1
                continue
            prodid = cell(row.get("Prodid") or row.get("PRODID"))
            product = prod_by_intac.get(prodid)
            label = " ".join(cell(row.get("prodName") or row.get("ProdName")).split())
            expected = names_by_intac.get(prodid, "")
            if not product or (expected and label and label.upper() != expected.upper()):
                result.skipped_stock += 1
                continue
            seen[prodid] = seen.get(prodid, Decimal("0")) + qty(row.get("Qty"))
        for prodid, amount in seen.items():
            if amount == 0:
                continue
            if amount < 0 and not include_negative_stock:
                result.skipped_stock += 1
                result.warnings.append(
                    f"Skip negative stock {prodid} {names_by_intac.get(prodid)} = {amount}"
                )
                continue
            product = prod_by_intac[prodid]
            if product.unit_id and product.unit.is_weight:
                du, dk = Decimal("0"), amount
            else:
                du, dk = amount, Decimal("0")
            already = StockLedger.objects.filter(
                product=product, reason=StockLedger.Reason.ADJUSTMENT,
                note__startswith="INTAC opening",
            ).exists()
            if already:
                continue
            StockLedger.objects.create(
                product=product,
                delta_units=du,
                delta_kg=dk,
                reason=StockLedger.Reason.ADJUSTMENT,
                entry_mode=EntryMode.MANUAL,
                note=f"INTAC opening ({stock_machine})",
            )
            result.stock_rows += 1
    else:
        result.warnings.append(
            "Opening stock skipped — INTAC Stkval mixes machines/companies. "
            "Re-run with --stock-machine NTC-PC after a physical count, or enter adjustments."
        )

    if not result.customers and not result.suppliers:
        result.warnings.append("No sundry debtors/creditors found in ACCMST.")

    return result


def import_intac(
    path: str | Path,
    *,
    dry_run: bool = False,
    force: bool = False,
    stock_machine: str = "",
    include_negative_stock: bool = False,
) -> ImportResult:
    tables = load_mdb(path)
    existing = Party.objects.exists() or Product.objects.exists()
    keyed = Party.objects.filter(intac_accid__isnull=False).exists()
    if existing and not keyed and not force and not dry_run:
        raise RuntimeError(
            "Stockflow already has parties/products without INTAC keys. "
            "Pass --force to import alongside, or empty the DB first."
        )
    with transaction.atomic():
        result = apply_intac(
            tables,
            stock_machine=stock_machine,
            include_negative_stock=include_negative_stock,
        )
        if dry_run:
            transaction.set_rollback(True)
    return result
