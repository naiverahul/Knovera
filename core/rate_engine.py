"""Rate engine — evaluates a ProductCategory's named variables + formulas.

No spreadsheet engine: rows are stored by *name* (RateVariable / RateFormula)
and evaluated with simpleeval (safe AST arithmetic) in dependency order, so
formulas read like the Excel sheets they replace::

    net_weight = gross_weight - reels_sr*0.150 - reels_br*0.190
    rate       = rod_rate + drawing

Math runs in floats (matching the Excel originals); the final bill rate is
quantized to Decimal("0.01") at the edge. ``^`` is accepted as power.
"""

from __future__ import annotations

import ast
import math
import re
from decimal import Decimal, InvalidOperation

from simpleeval import SimpleEval

CODE_RE = re.compile(r"^[a-z][a-z0-9_]{0,39}$")

FUNCTIONS = {
    "IF": lambda cond, a, b: a if cond else b,
    "ROUND": lambda x, n=0: round(x, int(n)),
    "MIN": min,
    "MAX": max,
    "ABS": abs,
    "FLOOR": math.floor,
    "CEIL": math.ceil,
    "SQRT": math.sqrt,
}


class RateEngineError(ValueError):
    pass


_PERCENT_RE = re.compile(r"\b([a-zA-Z_][a-zA-Z0-9_]*|\d+(?:\.\d+)?)\s*%")


def _prepare(expression: str) -> str:
    """^ → power; Excel-style postfix percent: ``x%`` / ``6%`` → ``(x/100)``."""
    s = (expression or "").strip().replace("^", "**")
    return _PERCENT_RE.sub(r"(\1/100)", s)


def referenced_names(expression: str) -> set[str]:
    """Variable/formula codes referenced by an expression. Raises SyntaxError."""
    tree = ast.parse(_prepare(expression), mode="eval")
    return {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)} - set(FUNCTIONS)


def _as_float(value, fallback=0.0) -> float:
    try:
        f = float(value)
    except (TypeError, ValueError):
        return fallback
    if math.isnan(f) or math.isinf(f):
        return fallback
    return f


def _clean_num(value: float) -> float:
    """Kill float noise for JSON/UI (0.30000000000000004 → 0.3)."""
    return round(value, 6)



def is_zero_print_value(value) -> bool:
    """True when a rate-sheet row should not occupy an invoice line."""
    if value is None or value == "":
        return True
    try:
        return Decimal(str(value)) == 0
    except (InvalidOperation, ValueError, TypeError):
        return True


def prints_on_bill(row: dict, show: dict | None = None) -> bool:
    """Print tick (or sheet default) and a non-zero value.

    Zero stays off even if Print is ticked — ``no of black reels = 0`` must
    not print. ``show`` keeps user intent so a later non-zero can tick again.
    """
    show = show or {}
    code = row.get("code")
    if not code:
        return False
    if not show.get(code, row.get("show_on_bill", False)):
        return False
    return not is_zero_print_value(row.get("value"))


# ---------------------------------------------------------------- definition


def validate_definition(variables: list[dict], formulas: list[dict]) -> list[str]:
    """Validate a whole rate sheet (as posted by the designer). Returns errors."""
    errors: list[str] = []
    seen: set[str] = set()

    for row in variables:
        code = (row.get("code") or "").strip()
        if not CODE_RE.match(code):
            errors.append(f"Variable code '{code}' invalid — lowercase letters, digits, underscores.")
            continue
        if code in seen:
            errors.append(f"Duplicate code '{code}'.")
        seen.add(code)
        try:
            Decimal(str(row.get("default_value") or "0"))
        except InvalidOperation:
            errors.append(f"Variable '{code}': default value is not a number.")

    formula_codes: set[str] = set()
    for row in formulas:
        code = (row.get("code") or "").strip()
        if not CODE_RE.match(code):
            errors.append(f"Formula code '{code}' invalid — lowercase letters, digits, underscores.")
            continue
        if code in seen or code in formula_codes:
            errors.append(f"Duplicate code '{code}'.")
        formula_codes.add(code)

    known = seen | formula_codes
    for row in formulas:
        code = (row.get("code") or "").strip()
        expr = row.get("expression") or ""
        try:
            names = referenced_names(expr)
        except SyntaxError:
            errors.append(f"Formula '{code}': cannot parse '{expr}'.")
            continue
        unknown = names - known
        if unknown:
            errors.append(f"Formula '{code}': unknown name(s) {', '.join(sorted(unknown))}.")

    rate_flags = [row for row in formulas if row.get("is_rate")]
    if len(rate_flags) > 1:
        errors.append("Only one formula can be marked as the bill rate.")
    qty_flags = [row for row in formulas if row.get("is_qty")]
    if len(qty_flags) > 1:
        errors.append("Only one formula can be marked as the bill quantity.")

    try:
        _ordered([(r.get("code"), r.get("expression")) for r in formulas])
    except RateEngineError as exc:
        errors.append(str(exc))
    except SyntaxError:
        pass  # already reported above

    return errors


def _ordered(code_expr_pairs: list[tuple[str, str]]) -> list[str]:
    """Topological order of formula codes (Kahn). Raises RateEngineError on cycles."""
    codes = [c for c, _ in code_expr_pairs]
    code_set = set(codes)
    deps: dict[str, set[str]] = {}
    for code, expr in code_expr_pairs:
        deps[code] = referenced_names(expr) & code_set

    order: list[str] = []
    ready = [c for c in codes if not deps[c]]
    pending = {c: set(d) for c, d in deps.items() if d}
    while ready:
        code = ready.pop(0)
        order.append(code)
        for other, d in list(pending.items()):
            d.discard(code)
            if not d:
                del pending[other]
                ready.append(other)
    if pending:
        cycle = ", ".join(sorted(pending))
        raise RateEngineError(f"Formulas reference each other in a loop: {cycle}.")
    return order


# ---------------------------------------------------------------- draft shim


class _Rows:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return self._rows


class _Draft:
    """Duck-typed category for evaluating an unsaved designer definition."""

    pk = None
    code = "draft"
    name = "Draft"

    def __init__(self, variables, formulas):
        self.variables = _Rows(variables)
        self.formulas = _Rows(formulas)


class _Row:
    def __init__(self, **kw):
        self.__dict__.update(kw)


def draft_category(variables: list[dict], formulas: list[dict]):
    """Build an in-memory category from designer JSON (for live test, no save)."""
    from .models import RateVariable

    vrows = []
    for i, r in enumerate(variables):
        scope = r.get("scope")
        if scope not in RateVariable.Scope.values:
            scope = RateVariable.Scope.PRODUCT
        pack_id = r.get("packaging_type") or None
        try:
            pack_id = int(pack_id) if pack_id not in (None, "") else None
        except (TypeError, ValueError):
            pack_id = None
        vrows.append(_Row(
            pk=None, code=(r.get("code") or "").strip(), name=r.get("name") or "",
            scope=scope, unit=r.get("unit") or "",
            default_value=_as_float(r.get("default_value")),
            show_on_bill=False, is_processing_cost=bool(r.get("is_processing_cost")),
            sort_order=i,
            packaging_type_id=pack_id, packaging_type=None,
        ))
    frows = []
    for i, r in enumerate(formulas):
        frows.append(_Row(
            pk=None, code=(r.get("code") or "").strip(), name=r.get("name") or "",
            expression=r.get("expression") or "", unit=r.get("unit") or "",
            is_rate=bool(r.get("is_rate")), is_qty=bool(r.get("is_qty")),
            show_on_bill=False, sort_order=i,
        ))
    return _Draft(vrows, frows)


# ---------------------------------------------------------------- evaluation


def resolve_inputs(category, product=None, overrides: dict | None = None):
    """Resolve every variable of a category to a number.

    constant → default; global → RateCardEntry by code; product →
    ProductRateValue; line → default. ``overrides`` (code → value) wins last —
    that's the voucher-time edit. Returns (values dict, meta list for UI).
    """
    from .models import RateCardEntry, RateVariable

    overrides = overrides or {}
    product_values: dict[int, Decimal] = {}
    if product is not None and product.pk:
        product_values = {
            pv.variable_id: pv.value for pv in product.rate_values.all()
        }
    card = dict(RateCardEntry.objects.values_list("code", "value"))

    values: dict[str, float] = {}
    meta: list[dict] = []
    for var in category.variables.all():
        if var.scope == RateVariable.Scope.GLOBAL:
            base = card.get(var.code, var.default_value)
        elif var.scope == RateVariable.Scope.PRODUCT:
            base = product_values.get(var.pk, var.default_value)
        else:
            base = var.default_value
        value = _as_float(base)
        if var.code in overrides:
            value = _as_float(overrides[var.code], fallback=value)
        value = _clean_num(value)
        values[var.code] = value
        meta.append({
            "code": var.code,
            "name": var.name,
            "scope": var.scope,
            "unit": var.unit,
            "value": value,
            "editable": var.scope != RateVariable.Scope.CONSTANT,
            "kind": "input",
            "is_processing_cost": bool(getattr(var, "is_processing_cost", False)),
            "is_packing": bool(getattr(var, "packaging_type_id", None)),
            "packing_type_id": getattr(var, "packaging_type_id", None) or "",
            "packing_name": (
                var.packaging_type.name
                if getattr(var, "packaging_type_id", None) and getattr(var, "packaging_type", None)
                else ""
            ),
        })
    return values, meta


def evaluate(category, values: dict[str, float]):
    """Run all formulas in dependency order.

    Returns (results list, errors dict). A failed formula gets value None and
    poisons its dependents with None too.
    """
    formulas = {f.code: f for f in category.formulas.all()}
    try:
        order = _ordered([(f.code, f.expression) for f in formulas.values()])
    except SyntaxError as exc:
        raise RateEngineError(f"Unparsable formula: {exc}") from exc

    namespace = dict(values)
    evaluator = SimpleEval(functions=dict(FUNCTIONS))
    results: list[dict] = []
    errors: dict[str, str] = {}
    computed: dict[str, float | None] = {}

    for code in order:
        f = formulas[code]
        value: float | None = None
        try:
            needed = referenced_names(f.expression)
            if any(namespace.get(n) is None for n in needed):
                raise RateEngineError("depends on a failed row")
            evaluator.names = namespace
            value = _clean_num(float(evaluator.eval(_prepare(f.expression))))
        except Exception as exc:  # noqa: BLE001 — every eval error must reach the UI
            errors[code] = str(exc)
        namespace[code] = value
        computed[code] = value
        results.append({
            "code": code,
            "name": f.name,
            "value": value,
            "unit": f.unit,
            "expression": f.expression,
            "is_rate": f.is_rate,
            "is_qty": bool(getattr(f, "is_qty", False)),
            "kind": "formula",
        })

    # Preserve the designer's row order for display (topo order only for math).
    display_order = {f.code: (f.sort_order, f.pk or 0) for f in formulas.values()}
    results.sort(key=lambda r: display_order.get(r["code"], (999, 0)))
    return results, errors


def _flagged_value(results: list[dict], flag: str):
    return next(
        (r["value"] for r in results if r.get(flag) and r["value"] is not None),
        None,
    )


def full_eval(category, product=None, overrides: dict | None = None) -> dict:
    """One-shot payload for the eval API / preview panels."""
    values, meta = resolve_inputs(category, product=product, overrides=overrides)
    results, errors = evaluate(category, values)
    rate = _flagged_value(results, "is_rate")
    qty = _flagged_value(results, "is_qty")
    if hasattr(category, "as_api"):
        cat_info = category.as_api()
    else:
        cat_info = {
            "id": category.pk,
            "code": category.code,
            "name": category.name,
            "goods_type": "",
        }
    return {
        "category": cat_info,
        "inputs": meta,
        "results": results,
        "rate": rate,
        "qty": qty,
        "errors": errors,
    }


# ---------------------------------------------------------------- bill lines


def build_snapshot(category, product=None, overrides: dict | None = None, show=None):
    """Resolved inputs + formula results. Same JSON shape as BillLine.rate_calc.

    Does not write ProductRateValue. Booking uses this so a later sheet edit
    cannot rewrite a historical booking rate. ``show`` is the per-line Print
    map from the voucher; omit it and reprints keep the old formula-only rule.
    """
    values, meta = resolve_inputs(category, product=product, overrides=overrides or {})
    results, errors = evaluate(category, values)
    snap = {
        "category": getattr(category, "pk", None),
        "inputs": {m["code"]: m["value"] for m in meta},
        "results": meta + results,
    }
    if show is not None:
        snap["show"] = {str(k): bool(v) for k, v in dict(show).items()}
    if errors:
        snap["error"] = "; ".join(f"{k}: {v}" for k, v in errors.items())
    rate = _flagged_value(results, "is_rate")
    return snap, rate, meta


def snapshot_bill_line(line, write_back: bool = True) -> None:
    """Recompute a voucher line's rate_calc server-side and set its rate.

    Called from BillLine.save() / PurchaseLine.save() when rate_calc has
    inputs. The stored snapshot (resolved inputs + all results) makes old
    vouchers immune to later rate-card or formula changes. On bills,
    product-scope values are written back to the product master — the latest
    bill becomes the new default. Purchases pass ``write_back=False`` so a
    vendor rate cannot overwrite the selling sheet.
    """
    from .models import ProductCategory

    calc = dict(line.rate_calc or {})
    calc.pop("error", None)
    posted = calc.get("inputs") or {}
    mill = {k: posted[k] for k in ("rod_rate", "drawing", "bunching") if k in posted}

    def _mill_total(values):
        if "drawing" not in mill or "bunching" not in mill:
            return None
        rod = _as_float(values.get("rod_rate"), fallback=0) or 0
        draw = _as_float(values.get("drawing"), fallback=0) or 0
        bunch = _as_float(values.get("bunching"), fallback=0) or 0
        return Decimal(str(rod + draw + bunch)).quantize(Decimal("0.01"))

    category_id = calc.get("category")
    category = (
        ProductCategory.objects.prefetch_related("variables__packaging_type", "formulas")
        .filter(pk=category_id)
        .first()
    )
    if category is None:
        if mill:
            line.rate_calc = calc
            total = _mill_total(posted)
            if total is not None:
                line.rate = total
        else:
            line.rate_calc = {**calc, "error": "Product category missing."}
        return

    snap, rate, meta = build_snapshot(
        category, product=line.product,
        overrides=calc.get("inputs") or {},
        show=calc.get("show") if "show" in calc else None,
    )
    if write_back:
        _write_back_product_values(line.product, category, meta)
    inputs = dict(snap.get("inputs") or {})
    for key, val in mill.items():
        inputs.setdefault(key, _as_float(val, fallback=val))
    snap["inputs"] = inputs
    line.rate_calc = snap
    total = _mill_total(inputs)
    if total is not None:
        line.rate = total
    elif rate is not None:
        line.rate = Decimal(str(rate)).quantize(Decimal("0.01"))
    qty = _flagged_value(snap.get("results") or [], "is_qty")
    _apply_line_qty(line, qty)


def _apply_line_qty(line, qty) -> None:
    """Fill blank voucher qty from the is_qty formula. Keep a posted/dispatch qty."""
    if qty is None:
        return
    attr = "units" if hasattr(line, "units") else "qty"
    current = getattr(line, attr, None) or Decimal("0")
    if current != 0:
        return
    setattr(line, attr, Decimal(str(qty)).quantize(Decimal("0.001")))


def _write_back_product_values(product, category, meta: list[dict]) -> None:
    """Persist billed product-scope inputs as the product's new defaults.

    Line-scope values stay per-line and global values keep following the
    Rate Card — only product-scope edits update the master. Writes only on
    actual change, so plain re-saves touch nothing.
    """
    from .models import ProductRateValue, RateVariable

    if product is None or not product.pk:
        return
    product_vars = {
        v.code: v for v in category.variables.all()
        if v.scope == RateVariable.Scope.PRODUCT and v.pk
    }
    if not product_vars:
        return
    existing = {pv.variable_id: pv for pv in product.rate_values.all()}
    for m in meta:
        var = product_vars.get(m["code"])
        if var is None or m["value"] is None:
            continue
        value = Decimal(str(m["value"])).quantize(Decimal("0.0001"))
        pv = existing.get(var.pk)
        if pv is None:
            ProductRateValue.objects.create(product=product, variable=var, value=value)
        elif pv.value != value:
            pv.value = value
            pv.save(update_fields=["value"])
