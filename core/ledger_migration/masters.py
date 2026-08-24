"""Masters and company setup from the legacy ledger file.

Maps what the old package held (accounts, products, compositions, company,
bill series) onto Stockflow's own models, and seeds the masters Stockflow has
that the old package never did, so the office can work the same day.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

from core.models import (
    BankAccount,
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

from .reader import MONEY, RATIO, cell, dec, money, pick, qty, table_rows

# Chart-of-accounts groups that are trading parties. Everything else in the
# account master is a general-ledger head (cash, tax, purchase, sales, opening)
# and is deliberately left behind — Stockflow keeps those as its own masters.
DEBTOR_GROUPS = frozenset({"BA025"})    # sundry debtors  → customers
CREDITOR_GROUPS = frozenset({"BL023"})  # sundry creditors → suppliers

# The old file keeps towns, not GST state codes.
CITY_STATE_CODE = {
    "CHANDIGARH": "04",
    "DELHI": "07",
    "FARIDABAD": "06",
    "GURGAON": "06",
    "KASHIPUR": "05",
    "MEERUT": "09",
    "NOIDA": "09",
}

UNIT_ALIASES = {
    "KG": "KG", "KGS": "KG", "KILOGRAM": "KG", "KILOGRAMS": "KG",
    "G": "G", "GM": "G", "GMS": "G",
    "NOS": "NOS", "NO": "NOS",
    "PCS": "PCS", "PC": "PCS",
    "MTR": "MTR", "M": "MTR",
    "LTR": "LTR", "L": "LTR",
    "ROLL": "ROLL", "BAG": "BAG",
}


def party_type_for_group(group_id: str) -> str | None:
    if group_id in DEBTOR_GROUPS:
        return Party.Type.CUSTOMER
    if group_id in CREDITOR_GROUPS:
        return Party.Type.SUPPLIER
    return None


def city_index(tables: dict) -> dict[str, tuple[str, str]]:
    """City id → (display name, GST state code)."""
    out: dict[str, tuple[str, str]] = {}
    for row in table_rows(tables, "City"):
        city_id = cell(pick(row, "areaid", "CITYID"))
        name = cell(pick(row, "areaname", "CITY")).upper()
        if city_id:
            out[city_id] = (name.title(), CITY_STATE_CODE.get(name, ""))
    return out


def unit_code_for(raw) -> str:
    key = cell(raw).upper().replace(".", "")
    if not key:
        return "KG"
    return UNIT_ALIASES.get(key, key[:16])


def resolve_unit(raw) -> Unit:
    code = unit_code_for(raw)
    unit = Unit.objects.filter(code=code).first()
    if unit:
        return unit
    return Unit.objects.create(
        code=code, name=code, is_weight=code in {"KG", "G"}, is_active=True,
    )


def account_balances(tables: dict) -> dict[str, Decimal]:
    """Account id → signed balance across the whole ledger (Dr − Cr).

    Positive means the account owes us.
    """
    balances: dict[str, Decimal] = {}
    for row in table_rows(tables, "ldgr"):
        account_id = cell(pick(row, "accid", "Accid"))
        if not account_id:
            continue
        delta = money(pick(row, "damount")) - money(pick(row, "camount"))
        balances[account_id] = balances.get(account_id, Decimal("0.00")) + delta
    return {
        k: v.quantize(MONEY, rounding=ROUND_HALF_UP) for k, v in balances.items()
    }


def next_sales_serial(tables: dict) -> tuple[int, int]:
    """(digits, next serial) from the sales bill series, e.g. ``26-27/0025`` → (4, 25)."""
    digits, serial = 4, 1
    for row in table_rows(tables, "series"):
        if cell(pick(row, "SerType", "sertype")).upper() != "SALE":
            continue
        token = cell(pick(row, "vchrno", "Vchrno"))
        if "/" in token:
            tail = token.split("/", 1)[1].strip()
            if tail.isdigit():
                digits = max(len(tail), 1)
                serial = int(tail) or 1
    return digits, serial


def opening_from_signed(balance: Decimal) -> tuple[Decimal, str]:
    amount = abs(balance).quantize(MONEY, rounding=ROUND_HALF_UP)
    side = Party.OpeningSide.CR if balance < 0 else Party.OpeningSide.DR
    return amount, side


def apply_company(tables: dict, result, cities: dict) -> None:
    row = (table_rows(tables, "COMPANY") or [None])[0]
    digits, serial = next_sales_serial(tables)
    profile = CompanyProfile.get()
    profile.fy_start_month = 4
    profile.bill_number_digits = digits
    profile.bill_number_start = serial
    if row:
        phone = cell(pick(row, "PHONE", "Phone"))
        if phone and not profile.phone:
            profile.phone = phone[:40]
        city_name, state_code = cities.get(cell(pick(row, "State", "STATE")), ("", ""))
        if state_code:
            profile.state_code = state_code
        if city_name and not profile.city:
            profile.city = city_name
        if not profile.gstin:
            # This field held the pre-GST TIN / PAN. Only adopt it if it is
            # actually a 15-character GSTIN.
            tin = cell(pick(row, "TINNO")).replace(" ", "")
            if len(tin) == 15:
                profile.gstin = tin.upper()
                profile.state_code = profile.state_code or tin[:2]
    profile.save()
    result.next_bill_no = (
        f"{financial_year_label(start_month=profile.fy_start_month)}/{serial:0{digits}d}"
    )


def apply_parties(tables: dict, result, cities: dict) -> dict[str, Party]:
    """Trading accounts → Party. Returns account id → Party."""
    balances = account_balances(tables)
    index: dict[str, Party] = {}
    for row in table_rows(tables, "ACCMST"):
        account_id = cell(pick(row, "Accid", "ACCID"))
        name = cell(pick(row, "ACNAME", "AcName")).upper()
        if not account_id or not name:
            continue
        party_type = party_type_for_group(cell(pick(row, "GRPID", "Grpid")))
        if not party_type:
            result.skipped_accounts += 1
            continue
        city_name, state_code = cities.get(cell(pick(row, "CITYID", "CityId")), ("", ""))
        signed = balances.get(account_id, Decimal("0.00"))
        amount, side = opening_from_signed(signed)
        email = cell(pick(row, "EMAIL"))
        fields = {
            "name": name,
            "party_type": party_type,
            "address_line1": cell(pick(row, "ADR1"))[:120],
            "address_line2": cell(pick(row, "ADR2"))[:120],
            "address_line3": cell(pick(row, "ADR3"))[:120],
            "phone": cell(pick(row, "TLNO"))[:30],
            "mobile": cell(pick(row, "MOBL"))[:30],
            "email": email[:254] if "@" in email else "",
            "fax": cell(pick(row, "FAXN"))[:30],
            "pan_no": cell(pick(row, "PAN"))[:20],
            "tin_no": cell(pick(row, "TINNO"))[:40],
            "cst_no": cell(pick(row, "CSTNO"))[:40],
            "bank": cell(pick(row, "BNKNM"))[:120],
            "contact_person": cell(pick(row, "CPER"))[:80],
            "city": city_name[:80],
            "state_code": state_code,
            "opening_amount": amount,
            "opening_side": side,
            "is_active": True,
        }
        party = Party.objects.filter(source_ref=account_id).first()
        if party:
            for key, value in fields.items():
                setattr(party, key, value)
            party.save()
        else:
            party = Party.objects.create(source_ref=account_id, **fields)
        index[account_id] = party
        if party_type == Party.Type.CUSTOMER:
            result.customers += 1
            if signed > 0:
                result.receivables += signed
        else:
            result.suppliers += 1
            if signed < 0:
                result.payables += abs(signed)
    return index


def apply_products(tables: dict, result) -> tuple[dict[str, Product], dict[str, str]]:
    """Product master → Product. Returns (id → Product, id → cleaned name)."""
    index: dict[str, Product] = {}
    names: dict[str, str] = {}
    for row in table_rows(tables, "Products"):
        product_id = cell(pick(row, "ProdId", "PRODID"))
        name = cell(pick(row, "ProdName", "PRODNAME"))
        if not product_id or not name:
            continue
        names[product_id] = " ".join(name.split())
        discontinued = cell(pick(row, "Discontinue")).upper() in {"Y", "1", "TRUE"}
        fields = {
            "name": names[product_id][:120],
            "product_type": Product.ProductType.STANDARD,
            "party": None,
            "unit": resolve_unit(pick(row, "UM")),
            "is_active": not discontinued,
        }
        product = Product.objects.filter(source_ref=product_id).first()
        if product:
            for key, value in fields.items():
                setattr(product, key, value)
            product.save()
        else:
            product = Product.objects.create(source_ref=product_id, **fields)
        index[product_id] = product
        result.products += 1
    return index, names


def apply_compositions(tables: dict, result, products: dict[str, Product]) -> None:
    """Product composition rows → BomLine (raw material per one finished unit)."""
    for row in table_rows(tables, "PRODDETS"):
        finished = products.get(cell(pick(row, "PRODID", "Prodid")))
        raw = products.get(cell(pick(row, "PRODID2", "Prodid2")))
        per_unit = dec(pick(row, "PPCSQTY"), RATIO)
        if not finished or not raw or per_unit <= 0 or finished.pk == raw.pk:
            continue
        BomLine.objects.update_or_create(
            finished_product=finished,
            raw_material=raw,
            defaults={"qty_per_unit": per_unit},
        )
        result.bom_lines += 1


def apply_cached_stock(
    tables: dict,
    result,
    products: dict[str, Product],
    names: dict[str, str],
    *,
    station: str,
    include_negative: bool,
) -> None:
    """Per-workstation stock cache → one opening adjustment per product.

    Only used when history is not being replayed: the cache is written per PC
    and is not reliable, so it must be pointed at a named station explicitly.
    """
    wanted = station.strip().upper()
    totals: dict[str, Decimal] = {}
    for row in table_rows(tables, "Stkval"):
        if cell(pick(row, "partname", "Partname")).upper() != wanted:
            result.skipped_stock += 1
            continue
        product_id = cell(pick(row, "Prodid", "PRODID"))
        product = products.get(product_id)
        label = " ".join(cell(pick(row, "prodName", "ProdName")).split())
        expected = names.get(product_id, "")
        if not product or (expected and label and label.upper() != expected.upper()):
            result.skipped_stock += 1
            continue
        totals[product_id] = totals.get(product_id, Decimal("0")) + qty(pick(row, "Qty"))

    for product_id, amount in totals.items():
        if amount == 0:
            continue
        if amount < 0 and not include_negative:
            result.skipped_stock += 1
            result.warnings.append(
                f"Skipped negative opening stock: {names.get(product_id)} = {amount}"
            )
            continue
        product = products[product_id]
        marker = f"opening:{station}:{product_id}"
        if StockLedger.objects.filter(source_ref=marker).exists():
            continue
        if product.unit_id and product.unit.is_weight:
            delta_units, delta_kg = Decimal("0"), amount
        else:
            delta_units, delta_kg = amount, Decimal("0")
        StockLedger.objects.create(
            product=product,
            delta_units=delta_units,
            delta_kg=delta_kg,
            reason=StockLedger.Reason.ADJUSTMENT,
            entry_mode=EntryMode.MANUAL,
            note=f"Opening stock ({station})",
            source_ref=marker,
        )
        result.stock_rows += 1


def apply_masters(
    tables: dict,
    result,
    *,
    stock_station: str = "",
    include_negative_stock: bool = False,
    seed_stock: bool = True,
) -> tuple[dict[str, Party], dict[str, Product], dict[str, str]]:
    """Write every master the old file holds, plus the Stockflow-only defaults."""
    Unit.ensure_standards()
    PurchaseAccount.ensure_defaults()
    PurchaseChargeAccount.ensure_defaults()
    BankAccount.ensure_defaults()
    BillFormat.get_default()

    cities = city_index(tables)
    apply_company(tables, result, cities)
    parties = apply_parties(tables, result, cities)
    products, names = apply_products(tables, result)
    apply_compositions(tables, result, products)

    if seed_stock:
        if stock_station:
            apply_cached_stock(
                tables, result, products, names,
                station=stock_station, include_negative=include_negative_stock,
            )
        else:
            result.warnings.append(
                "Opening stock skipped — the stock cache in the file is written per "
                "workstation and mixes them. Re-run with --stock-station NAME after a "
                "physical count, or replay history with --history to derive stock."
            )

    if not result.customers and not result.suppliers:
        result.warnings.append("No sundry debtor / creditor accounts found in the file.")

    return parties, products, names
