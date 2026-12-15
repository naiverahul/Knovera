"""The three booking types under the Book menu, and which products each carries.

On production (goods_type only):
    Supplier Booking / PO — raw material lines (purchase draws same product).
    Copper Booking — raw material as BookingMaterial; optional finished line.
    Customer Booking — finished goods lines (sale draws same product).

When ``erp_category`` / ``stage`` exist (ERP sync / later main), finer groups
apply: raw_cu, raw_al, chemical, packing, consumable, wip_bare, wip_compound,
finished.
"""

from django.core.exceptions import ValidationError

SUPPLIER = "supplier"
COPPER = "cust_full"
CUSTOMER = "cust_fg"

TYPES = (
    ("supplier", SUPPLIER, "Supplier Booking / PO"),
    ("copper", COPPER, "Copper Booking"),
    ("customer", CUSTOMER, "Customer Booking"),
)
MODE_FOR_SLUG = {slug: mode for slug, mode, _label in TYPES}
SLUG_FOR_MODE = {mode: slug for slug, mode, _label in TYPES}
LABEL_FOR_MODE = {mode: label for _slug, mode, label in TYPES}

CATEGORY_LABELS = {
    "raw_cu": "Raw copper rod",
    "raw_al": "Raw metal (except copper)",
    "chemical": "Chemicals",
    "wip_compound": "WIP: PVC compound",
    "wip_bare": "WIP: bare wire",
    "finished": "Finished wire / cable",
    "consumable": "Consumables / spares",
    "packing": "Packing material",
    "raw_material": "Raw material",
    "finished_goods": "Finished goods",
}
STAGE_CATEGORY = {
    "chemical": "chemical", "compound": "wip_compound", "bare": "wip_bare",
    "finished": "finished", "packing": "packing",
}
LINE_CATEGORIES = {
    SUPPLIER: ("raw_cu", "raw_al", "chemical", "packing", "consumable", "raw_material"),
    COPPER: ("wip_bare", "finished_goods"),
    CUSTOMER: ("wip_compound", "finished", "finished_goods"),
}
MATERIAL_CATEGORIES = ("raw_cu", "raw_material")
ALLOWED_TEXT = {
    SUPPLIER: "raw materials (copper rod, other metals, chemicals, packing, consumables)",
    COPPER: "raw material (finished info: bare / finished wire)",
    CUSTOMER: "finished goods (PVC compound or finished wire)",
}


def _guess(product) -> str:
    stage = getattr(product, "stage", "") or ""
    if stage == "raw":
        metal = getattr(product, "metal", "") or "copper"
        return "raw_cu" if metal == "copper" else "raw_al"
    if stage:
        return STAGE_CATEGORY.get(stage, "")
    goods = getattr(product, "goods_type", "") or ""
    if not goods and getattr(product, "category_id", None):
        goods = getattr(product.category, "goods_type", "") or ""
    return goods or ""


def category_of(product) -> str:
    return getattr(product, "erp_category", "") or _guess(product)


def category_label(product) -> str:
    return CATEGORY_LABELS.get(category_of(product), "")


def line_fits(mode, product) -> bool:
    cat = category_of(product)
    return not cat or cat in LINE_CATEGORIES.get(mode, ())


def material_fits(mode, product) -> bool:
    if mode != COPPER:
        return False
    cat = category_of(product)
    return not cat or cat in MATERIAL_CATEGORIES


def mode_for_product(product) -> str:
    cat = category_of(product)
    if cat in MATERIAL_CATEGORIES or cat == "raw_cu":
        return COPPER
    if cat in LINE_CATEGORIES[CUSTOMER]:
        return CUSTOMER
    if cat in LINE_CATEGORIES[SUPPLIER]:
        return SUPPLIER
    return COPPER


def check(mode, line_products, material_products=()):
    bad = [p for p in line_products if not line_fits(mode, p)]
    bad += [p for p in material_products if not material_fits(mode, p)]
    if not bad:
        return
    names = ", ".join(f"{p.name} ({p.code})" for p in bad)
    label = LABEL_FOR_MODE.get(mode, "This booking")
    raise ValidationError(f"{label} takes {ALLOWED_TEXT.get(mode, 'other products')}. Not allowed: {names}.")
