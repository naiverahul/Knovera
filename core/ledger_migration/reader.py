"""Read-only access to a legacy Access (.mdb) ledger file.

Nothing here touches Django models — it hands back plain dicts so the mapping
layers can be tested without a database.
"""

from __future__ import annotations

from contextlib import redirect_stderr
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from io import StringIO
from pathlib import Path

MONEY = Decimal("0.01")
QTY = Decimal("0.001")
RATIO = Decimal("0.0001")


def cell(value) -> str:
    """Normalise one raw cell to a trimmed string ('' for every flavour of null)."""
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


def dec(value, places: Decimal = MONEY) -> Decimal:
    raw = cell(value)
    if not raw:
        return Decimal("0").quantize(places)
    try:
        return Decimal(raw).quantize(places, rounding=ROUND_HALF_UP)
    except Exception:
        return Decimal("0").quantize(places)


def money(value) -> Decimal:
    return dec(value, MONEY)


def qty(value) -> Decimal:
    return dec(value, QTY)


def as_date(value) -> date | None:
    """Parse a legacy date cell. The file uses 1900-01-01 / 2000-01-01 as 'unset'."""
    raw = cell(value)
    if not raw:
        return None
    if isinstance(value, datetime):
        parsed = value.date()
    else:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%d/%m/%Y", "%m/%d/%Y %H:%M:%S"):
            try:
                parsed = datetime.strptime(raw, fmt).date()
                break
            except ValueError:
                continue
        else:
            return None
    if parsed.year <= 2000 and (parsed.month, parsed.day) == (1, 1):
        return None
    return parsed


def table_rows(tables: dict, name: str) -> list[dict]:
    """Column-major parse output → list of row dicts."""
    raw = tables.get(name) or {}
    if not raw:
        return []
    cols = list(raw.keys())
    height = max((len(v) for v in raw.values()), default=0)
    return [
        {c: (raw[c][i] if i < len(raw[c]) else None) for c in cols}
        for i in range(height)
    ]


def pick(row: dict, *names):
    """First present value among ``names`` — the file is inconsistent about case."""
    for name in names:
        if name in row and row[name] is not None:
            return row[name]
    lowered = {k.lower(): v for k, v in row.items()}
    for name in names:
        value = lowered.get(name.lower())
        if value is not None:
            return value
    return None


def load(path: str | Path) -> dict:
    """Parse the whole file into ``{table: {column: [values]}}``.

    The parser logs recoverable complaints about system tables to stderr; they
    are swallowed so command output stays readable.
    """
    try:
        from access_parser import AccessParser
    except ImportError as exc:
        raise RuntimeError(
            "access-parser is required to read .mdb files. "
            "Install it with: pip install access-parser"
        ) from exc
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(f"Ledger file not found: {path}")
    with redirect_stderr(StringIO()):
        db = AccessParser(str(path))
        catalog = list(db.catalog.keys()) if db.catalog else []
        tables: dict = {}
        for name in catalog:
            if name.startswith("MSys"):
                continue
            try:
                tables[name] = db.parse_table(name) or {}
            except Exception:
                tables[name] = {}
    return tables
