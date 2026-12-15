"""The three booking types under the Book menu, and which products each carries.

Rules key off the ERP product category (``Product.erp_category``, synced from
the ERP master). Products without one are not restricted; stage + metal only
guess their label and default booking type.

Supplier booking / PO (mode ``supplier``)
    Raw copper rod, raw metal (every metal except copper), chemicals,
    packing material, consumables. A purchase of that same product draws
    the PO line (raw to raw).
Copper booking (mode ``cust_full``)
    Customer books raw copper rod. Bare wire sales draw it by weight through
    the FIFO engine (raw to finished). Optional finished-product info is
    bare wire.
Customer booking (mode ``cust_fg``)
    PVC compound and finished wire. A sale of that same product draws it
    (finished to finished).
"""

from django.core.exceptions import ValidationError

SUPPLIER = "supplier"
COPPER = "cust_full"
CUSTOMER = "cust_fg"

# (url slug, booking mode, label)
TYPES = (
    ("supplier", SUPPLIER, "Supplier Booking / PO"),
    ("copper", COPPER, "Copper Booking"),
    ("customer", CUSTOMER, "Customer Booking"),
)
MODE_FOR_SLUG = {slug: mode for slug, mode, _label in TYPES}
SLUG_FOR_MODE = {mode: slug for slug, mode, _label in TYPES}
LABEL_FOR_MODE = {mode: label for _slug, mode, label in TYPES}

# Mirror of the ERP ``masters.Product.Category`` choices.
CATEGORY_LABELS = {
    "raw_cu": "Raw copper rod",
    "raw_al": "Raw metal (except copper)",
    "chemical": "Chemicals",
    "wip_compound": "WIP: PVC compound",
    "wip_bare": "WIP: bare wire",
    "finished": "Finished wire / cable",
    "consumable": "Consumables / spares",
    "packing": "Packing material",
}
STAGE_CATEGORY = {
    "chemical": "chemical", "compound": "wip_compound", "bare": "wip_bare",
    "finished": "finished", "packing": "packing",
}

LINE_CATEGORIES = {
    SUPPLIER: ("raw_cu", "raw_al", "chemical", "packing", "consumable"),
    COPPER: ("wip_bare",),
    CUSTOMER: ("wip_compound", "finished"),
}
MATERIAL_CATEGORIES = ("raw_cu",)
ALLOWED_TEXT = {
    SUPPLIER: "raw copper rod, raw metal, chemicals, packing material or consumables",
    COPPER: "raw copper rod (finished info: bare wire)",
    CUSTOMER: "PVC compound or finished wire",
}


def category_of(product) -> str:
    """ERP category. Blank (product not from the ERP yet) means no restriction."""
    return getattr(product, "erp_category", "") or ""


def _guess(product) -> str:
    cat = category_of(product)
    if cat:
        return cat
    stage = product.stage or ""
    if stage == "raw":
        return "raw_cu" if (product.metal or "copper") == "copper" else "raw_al"
    return STAGE_CATEGORY.get(stage, "")


def category_label(product) -> str:
    return CATEGORY_LABELS.get(_guess(product), "")


def line_fits(mode, product) -> bool:
    """May a booking line (``BookingLine``) of this mode carry the product?"""
    cat = category_of(product)
    return not cat or cat in LINE_CATEGORIES.get(mode, ())


def material_fits(mode, product) -> bool:
    """May a raw-material row (``BookingMaterial``) carry it? Copper booking only."""
    if mode != COPPER:
        return False
    cat = category_of(product)
    return not cat or cat in MATERIAL_CATEGORIES


def mode_for_product(product) -> str:
    """Which booking type the product-list Book link opens."""
    cat = _guess(product)
    if cat in MATERIAL_CATEGORIES:
        return COPPER
    if cat in LINE_CATEGORIES[CUSTOMER]:
        return CUSTOMER
    if cat in LINE_CATEGORIES[SUPPLIER]:
        return SUPPLIER
    return COPPER


def check(mode, line_products, material_products=()):
    """Raise ValidationError naming every product the booking type does not take."""
    bad = [p for p in line_products if not line_fits(mode, p)]
    bad += [p for p in material_products if not material_fits(mode, p)]
    if not bad:
        return
    names = ", ".join(f"{p.name} ({p.code})" for p in bad)
    label = LABEL_FOR_MODE.get(mode, "This booking")
    raise ValidationError(f"{label} takes {ALLOWED_TEXT.get(mode, 'other products')}. Not allowed: {names}.")
