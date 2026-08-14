"""Bill → INV-01, the JSON the Invoice Registration Portal expects.

Pure functions: no database writes, no network. Two entry points —

    preflight(bill)      -> ["party has no PIN", …]   (empty list = ready)
    build_payload(bill)  -> dict

The portal is strict in ways that are easy to get wrong, so the rules it
enforces are spelled out where they are applied:

* every item's ``AssAmt`` is value after discount; ``TotItemVal`` is that plus
  its taxes and its own other-charges,
* header ``ValDtls`` must reconcile with the sum of the items within ±1 rupee,
* invoice numbers are at most 16 characters, alphanumeric plus ``/`` and ``-``,
  and cannot start with ``0``, ``/`` or ``-``,
* quantities carry government UQC codes, not our own unit names,
* dates go out as ``dd/mm/yyyy``.
"""
from __future__ import annotations

import re
from decimal import Decimal

from ..models import Bill, CompanyProfile, PurchaseChargeAccount

SCHEMA_VERSION = "1.1"

GSTIN_RE = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][0-9A-Z][Z][0-9A-Z]$")
DOC_NO_RE = re.compile(r"^[A-Za-z0-9/-]{1,16}$")
URP = "URP"  # unregistered person — the placeholder the portal wants for exports

# Supply types that are not a plain domestic B2B sale.
EXPORT_TYPES = {Bill.SupplyType.EXPWP, Bill.SupplyType.EXPWOP, Bill.SupplyType.DEXP}
SEZ_TYPES = {Bill.SupplyType.SEZWP, Bill.SupplyType.SEZWOP}


def _money(value) -> float:
    """Portal wants numbers, and never more than 2 decimals."""
    return float(Decimal(value or 0).quantize(Decimal("0.01")))


def _qty(value) -> float:
    return float(Decimal(value or 0).quantize(Decimal("0.001")))


def _rate(value) -> float:
    return float(Decimal(value or 0).quantize(Decimal("0.001")))


def _date(value) -> str:
    return value.strftime("%d/%m/%Y") if value else ""


def _clip(value, length: int) -> str:
    return (value or "").strip()[:length]


def _charge_split(bill) -> tuple:
    """Charge rows fall into two buckets on an e-invoice.

    Anything carrying GST of its own has to travel as a line item — the schema
    has no place for a taxable header charge. The rest is plain ``OthChrg``.
    """
    service_items, other_charges = [], Decimal("0")
    for charge in bill.charges.select_related("charge_account"):
        account = charge.charge_account
        if charge.is_tax_line:
            continue  # already absorbed into the line tax by recompute_totals()
        if account.einv_treatment == PurchaseChargeAccount.EinvTreatment.SERVICE_ITEM:
            service_items.append(charge)
        else:
            other_charges += charge.signed_amount
    return service_items, other_charges


def _buyer_state(bill, company) -> str:
    if bill.supply_type in EXPORT_TYPES:
        return "96"  # "other territory" — what the portal expects for exports
    return bill.party.state_code or company.state_code


# --------------------------------------------------------------- pre-flight

def preflight(bill) -> list:
    """Everything the portal would reject, in words the office can act on."""
    company = CompanyProfile.get()
    problems = []

    if not GSTIN_RE.match((company.gstin or "").upper()):
        problems.append("Company GSTIN is missing or malformed — set it in Company settings.")
    if not (company.address_line1 or "").strip():
        problems.append("Company address line 1 is empty — the portal will not take the free-text block.")
    if not (company.city or "").strip():
        problems.append("Company city is empty.")
    if not re.fullmatch(r"\d{6}", company.pin or ""):
        problems.append("Company PIN code must be 6 digits.")

    party = bill.party
    if bill.supply_type == Bill.SupplyType.B2B:
        if not GSTIN_RE.match((party.gstin or "").upper()):
            problems.append(f"{party.name} has no valid GSTIN — a B2B e-invoice needs one.")
        if not (party.state_code or "").strip():
            problems.append(f"{party.name} has no state code.")
        if not re.fullmatch(r"\d{6}", party.pin or ""):
            problems.append(f"{party.name} needs a 6-digit PIN code.")
    if not (party.address_line1 or party.address or "").strip():
        problems.append(f"{party.name} has no address.")

    if not DOC_NO_RE.match(bill.bill_no or ""):
        problems.append(
            f"Invoice number “{bill.bill_no}” is not portal-safe — up to 16 characters, "
            "letters, digits, / and - only."
        )
    if (bill.bill_no or "").startswith(("0", "/", "-")):
        problems.append("Invoice number cannot start with 0, / or -.")

    if bill.doc_type in (Bill.DocType.CREDIT_NOTE, Bill.DocType.DEBIT_NOTE):
        has_ref = bill.against_bill_id or (bill.against_bill_no and bill.against_bill_date)
        if not has_ref:
            problems.append("A credit / debit note must reference the original invoice number and date.")

    lines = list(bill.lines.select_related("product", "product__unit"))
    if not lines:
        problems.append("The invoice has no lines.")
    for n, line in enumerate(lines, start=1):
        if not (line.hsn_code or "").strip():
            problems.append(f"Line {n} ({line.description}) has no HSN code.")
        elif not re.fullmatch(r"\d{4}|\d{6}|\d{8}", line.hsn_code.strip()):
            problems.append(f"Line {n} HSN “{line.hsn_code}” must be 4, 6 or 8 digits.")
        if not _line_uqc(line):
            unit = line.unit_label or (line.product.unit.code if line.product and line.product.unit_id else "—")
            problems.append(f"Line {n} unit “{unit}” has no UQC — set it on the unit master.")
        expected = (line.taxable_amount * (line.gst_percent or Decimal("0")) / Decimal("100"))
        if abs(expected - line.tax_amount) > Decimal("1"):
            problems.append(
                f"Line {n} tax {line.tax_amount} does not match {line.gst_percent}% of "
                f"{line.taxable_amount} — the portal recomputes this and will reject it."
            )

    for charge in bill.charges.select_related("charge_account"):
        account = charge.charge_account
        if (account.einv_treatment == PurchaseChargeAccount.EinvTreatment.SERVICE_ITEM
                and not (account.einv_hsn or "").strip()):
            problems.append(f"Charge “{account.name}” goes out as its own line but has no HSN / SAC.")

    if bill.supply_type in EXPORT_TYPES and not bill.country_code:
        problems.append("An export invoice needs the buyer country code.")

    return problems


def _line_uqc(line) -> str:
    """UQC of the product's unit.

    Only lines with no product unit fall back to the typed label — substituting
    a different unit's code would report the wrong quantity to the government.
    """
    if line.product_id and line.product.unit_id:
        return line.product.unit.uqc
    from ..models import Unit

    label = (line.unit_label or "").strip().upper()
    if not label:
        return ""
    unit = Unit.objects.filter(code__iexact=label).first()
    return unit.uqc if unit else ""


# ------------------------------------------------------------------ payload

def build_payload(bill) -> dict:
    company = CompanyProfile.get()
    party = bill.party
    interstate = bill.is_interstate
    service_items, other_charges = _charge_split(bill)

    items = []
    for n, line in enumerate(bill.lines.select_related("product", "product__unit"), start=1):
        gross = (line.units * line.rate).quantize(Decimal("0.01"))
        discount = (gross - line.taxable_amount).quantize(Decimal("0.01"))
        items.append({
            "SlNo": str(n),
            "PrdDesc": _clip(line.description or (line.product.name if line.product_id else ""), 300),
            "IsServc": "N",
            "HsnCd": (line.hsn_code or "").strip(),
            "Qty": _qty(line.units),
            "Unit": _line_uqc(line),
            "UnitPrice": _rate(line.rate),
            "TotAmt": _money(gross),
            "Discount": _money(discount),
            "AssAmt": _money(line.taxable_amount),
            "GstRt": float(line.gst_percent or 0),
            "IgstAmt": _money(line.igst_amount),
            "CgstAmt": _money(line.cgst_amount),
            "SgstAmt": _money(line.sgst_amount),
            "CesRt": 0, "CesAmt": 0, "CesNonAdvlAmt": 0,
            "StateCesRt": 0, "StateCesAmt": 0, "StateCesNonAdvlAmt": 0,
            "OthChrg": 0,
            "TotItemVal": _money(line.total_with_tax),
        })

    # Taxable charges become their own items so the header still reconciles.
    for charge in service_items:
        account = charge.charge_account
        amount = charge.signed_amount.quantize(Decimal("0.01"))
        rate = account.einv_gst_percent or Decimal("0")
        tax = (amount * rate / Decimal("100")).quantize(Decimal("0.01"))
        igst = tax if interstate else Decimal("0")
        half = Decimal("0") if interstate else (tax / 2).quantize(Decimal("0.01"))
        items.append({
            "SlNo": str(len(items) + 1),
            "PrdDesc": _clip(account.name, 300),
            "IsServc": "Y",
            "HsnCd": (account.einv_hsn or "").strip(),
            "Qty": 0, "Unit": "OTH",
            "UnitPrice": _rate(amount),
            "TotAmt": _money(amount), "Discount": 0,
            "AssAmt": _money(amount),
            "GstRt": float(rate),
            "IgstAmt": _money(igst),
            "CgstAmt": _money(half),
            "SgstAmt": _money(tax - half if not interstate else Decimal("0")),
            "CesRt": 0, "CesAmt": 0, "CesNonAdvlAmt": 0,
            "StateCesRt": 0, "StateCesAmt": 0, "StateCesNonAdvlAmt": 0,
            "OthChrg": 0,
            "TotItemVal": _money(amount + tax),
        })

    assessable = sum(Decimal(str(item["AssAmt"])) for item in items)
    cgst = sum(Decimal(str(item["CgstAmt"])) for item in items)
    sgst = sum(Decimal(str(item["SgstAmt"])) for item in items)
    igst = sum(Decimal(str(item["IgstAmt"])) for item in items)
    total = assessable + cgst + sgst + igst + other_charges + (bill.round_off or Decimal("0"))

    payload = {
        "Version": SCHEMA_VERSION,
        "TranDtls": {
            "TaxSch": "GST",
            "SupTyp": bill.supply_type,
            "RegRev": "Y" if bill.reverse_charge else "N",
            "IgstOnIntra": "N",
        },
        "DocDtls": {
            "Typ": bill.doc_type,
            "No": bill.bill_no,
            "Dt": _date(bill.bill_date),
        },
        "SellerDtls": {
            "Gstin": (company.gstin or "").upper(),
            "LglNm": _clip(company.legal_name or company.name, 100),
            "TrdNm": _clip(company.name, 100),
            "Addr1": _clip(company.address_line1, 100),
            "Addr2": _clip(company.address_line2, 100) or None,
            "Loc": _clip(company.city, 50),
            "Pin": int(company.pin) if (company.pin or "").isdigit() else None,
            "Stcd": company.state_code,
            "Ph": _clip(company.phone, 12) or None,
            "Em": _clip(company.email, 100) or None,
        },
        "BuyerDtls": {
            "Gstin": (party.gstin or "").upper() if bill.supply_type == Bill.SupplyType.B2B else URP,
            "LglNm": _clip(party.name, 100),
            "TrdNm": _clip(party.name, 100),
            "Pos": _buyer_state(bill, company),
            "Addr1": _clip(party.address_line1 or party.address, 100),
            "Addr2": _clip(party.address_line2, 100) or None,
            "Loc": _clip(party.city, 50),
            "Pin": int(party.pin) if (party.pin or "").isdigit() else None,
            "Stcd": party.state_code or company.state_code,
            "Ph": _clip(party.mobile or party.phone, 12) or None,
            "Em": _clip(party.email, 100) or None,
        },
        "ItemList": items,
        "ValDtls": {
            "AssVal": _money(assessable),
            "CgstVal": _money(cgst),
            "SgstVal": _money(sgst),
            "IgstVal": _money(igst),
            "CesVal": 0, "StCesVal": 0, "Discount": 0,
            "OthChrg": _money(other_charges),
            "RndOffAmt": _money(bill.round_off),
            "TotInvVal": _money(total),
        },
    }

    if bill.consignee_name:
        payload["ShipDtls"] = {
            "Gstin": (bill.consignee_gstin or "").upper() or None,
            "LglNm": _clip(bill.consignee_name, 100),
            "TrdNm": _clip(bill.consignee_name, 100),
            "Addr1": _clip(bill.consignee_address, 100),
            "Loc": _clip(party.city, 50),
            "Pin": int(party.pin) if (party.pin or "").isdigit() else None,
            "Stcd": party.state_code or company.state_code,
        }

    if bill.doc_type in (Bill.DocType.CREDIT_NOTE, Bill.DocType.DEBIT_NOTE):
        original = bill.against_bill
        payload["RefDtls"] = {
            "PrecDocDtls": [{
                "InvNo": original.bill_no if original else bill.against_bill_no,
                "InvDt": _date(original.bill_date if original else bill.against_bill_date),
            }],
        }

    if bill.supply_type in EXPORT_TYPES or bill.supply_type in SEZ_TYPES:
        payload["ExpDtls"] = {
            "ShipBNo": None, "ShipBDt": None,
            "Port": _clip(bill.port_code, 10) or None,
            "RefClm": "Y" if bill.supply_type in (Bill.SupplyType.EXPWP, Bill.SupplyType.SEZWP) else "N",
            "ForCur": _clip(bill.foreign_currency, 3) or None,
            "CntCode": _clip(bill.country_code, 2) or None,
        }

    if bill.vehicle_number or bill.transporter_gstin:
        payload["EwbDtls"] = {
            "TransId": (bill.transporter_gstin or "").upper() or None,
            "TransName": _clip(bill.transporter, 100) or None,
            "Distance": int(bill.distance_km or 0),
            "TransDocNo": _clip(bill.gr_no, 15) or None,
            "TransDocDt": _date(bill.bill_date),
            "VehNo": _clip(bill.vehicle_number, 20) or None,
            "TransMode": bill.transport_mode or "1",
            "VehType": "R",
        }

    return _strip_nones(payload)


def _strip_nones(value):
    """The portal treats an explicit null as a value; drop empty optionals."""
    if isinstance(value, dict):
        return {k: _strip_nones(v) for k, v in value.items() if v is not None}
    if isinstance(value, list):
        return [_strip_nones(v) for v in value]
    return value
