"""Canonical stock quantity: one number in the product's own unit.

Ledger table still has delta_units + delta_kg (schema unchanged — rows are
never rewritten). Every writer fills the column that matches product.unit.
Every reader exposes qty + unit code.

Product.unit is the identity. ProductCategory is a rate-engine family, not
stock. Unit.ensure_standards() is the unit catalog. There is no Product or
Category singleton.
"""

from decimal import Decimal

ZERO = Decimal("0")


class StockQty:
    """Single mapping used by purchase, dispatch, BOM, on-hand, and reports."""

    @staticmethod
    def is_weight(product) -> bool:
        unit = getattr(product, "unit", None)
        return bool(unit is not None and getattr(unit, "is_weight", False))

    @staticmethod
    def is_kg(product) -> bool:
        """True only for kilogram units — dispatch tare/net applies here."""
        unit = getattr(product, "unit", None)
        if unit is None:
            return False
        code = (getattr(unit, "code", None) or "").upper()
        uqc = (getattr(unit, "uqc", None) or "").upper()
        return code in {"KG", "KGS"} or uqc == "KGS"

    @staticmethod
    def print_unit(product) -> str:
        unit = getattr(product, "unit", None)
        if unit is None:
            return "NOS"
        return (getattr(unit, "uqc", None) or unit.code or "NOS")

    @staticmethod
    def unit_code(product) -> str:
        unit = getattr(product, "unit", None)
        return unit.code if unit is not None else "NOS"

    @classmethod
    def to_deltas(cls, product, qty) -> tuple[Decimal, Decimal]:
        """Qty in product.unit → (delta_units, delta_kg) to store."""
        qty = Decimal(str(qty)) if not isinstance(qty, Decimal) else qty
        if cls.is_weight(product):
            return ZERO, qty
        dk = ZERO
        uw = getattr(product, "unit_weight_kg", None)
        if uw:
            dk = (qty * uw).quantize(Decimal("0.001"))
        return qty, dk

    @classmethod
    def from_deltas(cls, product, delta_units, delta_kg) -> Decimal:
        """Ledger columns → qty in product.unit.

        Weight products prefer delta_kg. If a legacy writer stuffed qty into
        delta_units and left kg at 0, use units so on-hand still matches the
        shop without mutating those rows.
        """
        du = Decimal(delta_units or 0)
        dk = Decimal(delta_kg or 0)
        if cls.is_weight(product):
            return dk if dk != 0 else du
        return du

    @classmethod
    def ledger_qty_sum(cls):
        """Per-row expression: weight SKU uses kg, else units; kg=0 falls back to units."""
        from django.db import models

        return models.Case(
            models.When(delta_kg=ZERO, then=models.F("delta_units")),
            default=models.F("delta_kg"),
            output_field=models.DecimalField(max_digits=14, decimal_places=3),
        )

    @classmethod
    def row_qty_expr(cls):
        """Ledger qty in product.unit — safe to aggregate across mixed SKUs."""
        from django.db import models

        return models.Case(
            models.When(
                models.Q(product__unit__is_weight=True) & ~models.Q(delta_kg=ZERO),
                then=models.F("delta_kg"),
            ),
            models.When(product__unit__is_weight=True, then=models.F("delta_units")),
            default=models.F("delta_units"),
            output_field=models.DecimalField(max_digits=14, decimal_places=3),
        )

    @classmethod
    def qty_map(cls, product_ids) -> dict:
        """{product_id: on-hand qty} — one grouped query, equals Product.stock_qty.

        Uses the same per-row expression as ``stock_qty`` so mixed weight/count
        SKUs aggregate correctly. Products with no ledger rows are absent (qty 0).
        """
        from django.db import models

        from .models import StockLedger

        ids = list(product_ids)
        if not ids:
            return {}
        rows = (
            StockLedger.objects.filter(product_id__in=ids)
            .values("product_id")
            .annotate(q=models.Sum(cls.row_qty_expr()))
        )
        return {r["product_id"]: (r["q"] or ZERO) for r in rows}


def refresh_cached_stock(product_id) -> None:
    """Rebuild Product.cached_stock from ledger for one SKU (idempotent)."""
    from .models import Product

    qty = StockQty.qty_map([product_id]).get(product_id, ZERO)
    Product.objects.filter(pk=product_id).update(cached_stock=qty)
