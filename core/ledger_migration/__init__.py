"""One-off data migration from a previous accounting package (Access .mdb).

Self-contained on purpose. Once the office is live on Stockflow this whole
package, the ``import_ledger`` command, its test module and migration
``0031_source_keys`` can be deleted without touching anything else.

    manage.py import_ledger path/to/file.mdb --dry-run
    manage.py import_ledger path/to/file.mdb --history

Masters only is the default. ``--history`` additionally replays every voucher
in the file, so the party ledger, stock ledger and registers show the real
past instead of a single opening line.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

from django.db import transaction

from core.models import Party, Product

from . import reader
from .history import HistoryResult, apply_history, closing_balances
from .masters import apply_masters

__all__ = ["ImportResult", "run", "verify_balances"]


@dataclass
class ImportResult:
    customers: int = 0
    suppliers: int = 0
    products: int = 0
    bom_lines: int = 0
    stock_rows: int = 0
    skipped_accounts: int = 0
    skipped_stock: int = 0
    receivables: Decimal = Decimal("0")
    payables: Decimal = Decimal("0")
    next_bill_no: str = ""
    history: HistoryResult | None = None
    mismatches: list[tuple[str, Decimal, Decimal]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def summary_lines(self) -> list[str]:
        lines = [
            f"Customers {self.customers}   receivables ₹{self.receivables:,.2f} Dr",
            f"Suppliers {self.suppliers}   payables ₹{self.payables:,.2f} Cr",
            f"Products {self.products}   composition lines {self.bom_lines}",
            f"Ledger heads left behind {self.skipped_accounts} (cash / tax / purchase / sales)",
            f"Bill print format seeded (Standard A4)",
            f"Next sales bill {self.next_bill_no or '(unchanged)'}",
        ]
        if self.history:
            lines.append("")
            lines.extend(self.history.summary_lines())
            lines.append("")
            if self.mismatches:
                lines.append(
                    f"✗ {len(self.mismatches)} party balance(s) do NOT match the old ledger"
                )
            else:
                lines.append("✓ Every party balance matches the old ledger to the paisa")
        else:
            lines.insert(4, f"Opening stock rows {self.stock_rows} (skipped {self.skipped_stock})")
        return lines


def verify_balances(tables: dict, parties: dict[str, Party]) -> list[tuple[str, Decimal, Decimal]]:
    """Compare each replayed party balance with the old file's own closing figure."""
    expected = closing_balances(tables)
    mismatches = []
    for account_id, party in parties.items():
        want = expected.get(account_id, Decimal("0.00"))
        got = party.current_balance.quantize(Decimal("0.01"))
        if got != want:
            mismatches.append((f"{party.name} ({party.code})", want, got))
    return mismatches


def run(
    path: str | Path,
    *,
    dry_run: bool = False,
    force: bool = False,
    with_history: bool = False,
    stock_station: str = "",
    include_negative_stock: bool = False,
) -> ImportResult:
    """Read the file and write it into Stockflow inside one transaction."""
    tables = reader.load(path)
    result = ImportResult()

    already = Party.objects.exists() or Product.objects.exists()
    keyed = Party.objects.filter(source_ref__isnull=False).exists()
    if already and not keyed and not force and not dry_run:
        raise RuntimeError(
            "This database already holds parties/products that did not come from "
            "a migration. Pass --force to import alongside them, or start from an "
            "empty database."
        )

    with transaction.atomic():
        parties, products, _names = apply_masters(
            tables, result,
            stock_station=stock_station,
            include_negative_stock=include_negative_stock,
            # With history the stock ledger is built from the vouchers, so the
            # per-workstation cache would double-count.
            seed_stock=not with_history,
        )
        if with_history:
            result.history = apply_history(tables, parties, products)
            result.warnings.extend(result.history.warnings)
            result.mismatches = verify_balances(tables, parties)
            result.stock_rows = result.history.stock_rows
        if dry_run:
            transaction.set_rollback(True)
    return result
