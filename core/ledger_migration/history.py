"""Replay the legacy voucher history into Stockflow documents.

Every voucher in the old file becomes the Stockflow document that carries the
same meaning, so the party ledger, the stock ledger and the bill/purchase
registers all read as if the work had been done here:

    sales voucher      → Bill + BillLine + dispatch slip (already gated)
    purchase voucher   → Purchase + PurchaseLine (posts stock in)
    receipt / payment  → PartyVoucher + PartyVoucherLine
    credit / debit note→ PartyVoucher (non-cash) + stock adjustment
    production         → StockLedger production / consumption rows
    issue / receive    → StockLedger adjustments
    opening entries    → Party.opening_amount

Direction is always taken from the posting rows in the old ledger rather than
from the voucher type, because that is what the old package actually reported.
A voucher whose party leg is a debit becomes a debit here, whatever it is
called. That is what makes the replayed closing balance tie to the original.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, time
from decimal import Decimal

from django.utils import timezone

from core.models import (
    Bill,
    BillChargeLine,
    BillLine,
    Dispatch,
    DispatchLine,
    EntryMode,
    Party,
    PartyVoucher,
    PartyVoucherBillAdjust,
    PartyVoucherLine,
    Product,
    Purchase,
    PurchaseAccount,
    PurchaseChargeAccount,
    PurchaseChargeLine,
    PurchaseLine,
    StockLedger,
)

from .reader import MONEY, QTY, as_date, cell, dec, money, pick, qty, table_rows

SALES = "SALE"
PURCHASE = "PURC"
CASH_TYPES = frozenset({"RECEIPT", "PAYMENTS"})
NOTE_TYPES = frozenset({"CREDIT", "DEBIT"})
OPENING_TYPES = frozenset({"OP.BILL", "UPDT"})
STOCK_ONLY_TYPES = frozenset({"PROD", "ISSUE", "RECEIVE", "UPSTK"})

# Line direction flag on stock rows: issued out of stock vs received into it.
ISSUED = "I"

# Charge head that absorbs old other-charges and pre-GST tax on a replayed
# document, so the document total still matches what the old ledger posted.
CARRIED_CHARGE_NAME = "Carried-forward charges / tax"
NO_TAX_ACCOUNT_NAME = "PURCHASE (NO GST)"


@dataclass
class HistoryResult:
    bills: int = 0
    bill_lines: int = 0
    purchases: int = 0
    purchase_lines: int = 0
    receipts: int = 0
    payments: int = 0
    notes: int = 0
    allocations: int = 0
    stock_rows: int = 0
    opening_parties: int = 0
    opening_total: Decimal = Decimal("0")
    skipped_vouchers: int = 0
    first_date: object = None
    last_date: object = None
    warnings: list[str] = field(default_factory=list)

    def summary_lines(self) -> list[str]:
        span = ""
        if self.first_date and self.last_date:
            span = f"  {self.first_date:%d-%m-%Y} → {self.last_date:%d-%m-%Y}"
        return [
            f"Sales bills {self.bills} ({self.bill_lines} lines){span}",
            f"Purchases {self.purchases} ({self.purchase_lines} lines)",
            f"Receipts {self.receipts}   Payments {self.payments}   Credit/debit notes {self.notes}",
            f"Bill-wise allocations {self.allocations}",
            f"Stock movements {self.stock_rows}",
            f"Opening balances on {self.opening_parties} parties (₹{self.opening_total:,.2f} net Dr)",
            f"Vouchers skipped {self.skipped_vouchers}",
        ]


class SeriesCounter:
    """Hands out ``PREFIX0001`` style numbers, continuing past anything present."""

    def __init__(self, model, field_name: str):
        self.model = model
        self.field_name = field_name
        self._next: dict[str, int] = {}

    def take(self, prefix: str, digits: int = 4) -> str:
        if prefix not in self._next:
            highest = 0
            existing = self.model.objects.filter(
                **{f"{self.field_name}__startswith": prefix}
            ).values_list(self.field_name, flat=True)
            for value in existing:
                tail = (value or "")[len(prefix):]
                if tail.isdigit():
                    highest = max(highest, int(tail))
            self._next[prefix] = highest + 1
        while True:
            candidate = f"{prefix}{self._next[prefix]:0{digits}d}"
            self._next[prefix] += 1
            if not self.model.objects.filter(**{self.field_name: candidate}).exists():
                return candidate


def _aware(day) -> datetime:
    """Midday on the voucher date, in the project timezone — used for gate stamps."""
    return timezone.make_aware(datetime.combine(day, time(12, 0)))


def stock_deltas(product: Product, quantity: Decimal) -> tuple[Decimal, Decimal]:
    """Split a quantity into (units, kg) the way the product's unit implies."""
    if product.unit_id and product.unit.is_weight:
        return Decimal("0.00"), quantity.quantize(QTY)
    units = quantity.quantize(MONEY)
    weight = Decimal("0.000")
    if product.unit_weight_kg:
        weight = (quantity * product.unit_weight_kg).quantize(QTY)
    return units, weight


def _index_by_voucher(rows: list[dict], *names) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for row in rows:
        key = cell(pick(row, *names))
        if key:
            out.setdefault(key, []).append(row)
    return out


def _carried_charge_account() -> PurchaseChargeAccount:
    account, _ = PurchaseChargeAccount.objects.get_or_create(
        name=CARRIED_CHARGE_NAME,
        defaults={
            "percent": Decimal("0"),
            "before_after": PurchaseChargeAccount.BeforeAfter.AFTER,
            "add_less": PurchaseChargeAccount.AddLess.ADD,
            "is_tax": False,
            "is_active": False,  # historical only — keep it out of new vouchers
            "sort_order": 200,
        },
    )
    return account


def _reconcile(document, target: Decimal, result, label: str) -> None:
    """Make the document total equal what the old ledger posted, to the paisa.

    The old file carries no GST split and its other-charge rows have no usable
    master, so the gap between the line sum and the posted total is booked as a
    single carried-forward charge. Anything still left over (rupee rounding on
    sales bills) lands in the round-off field.
    """
    is_bill = isinstance(document, Bill)
    line_sum = sum(
        (line.amount for line in document.lines.all()), Decimal("0")
    ).quantize(MONEY)
    residual = (target - line_sum).quantize(MONEY)
    if residual:
        charge = BillChargeLine(bill=document) if is_bill else PurchaseChargeLine(purchase=document)
        charge.charge_account = _carried_charge_account()
        charge.before_after = PurchaseChargeAccount.BeforeAfter.AFTER
        charge.add_less = (
            PurchaseChargeAccount.AddLess.ADD if residual > 0
            else PurchaseChargeAccount.AddLess.LESS
        )
        charge.amount = abs(residual)
        charge.save()
    document.recompute_totals()
    if document.grand_total == target:
        return
    # Sales bills are always rounded to whole rupees; the old file was not.
    gap = (target - document.taxable - document.tax_amount - document.other_charges_at)
    gap = gap.quantize(MONEY)
    rounding_field = "round_off" if is_bill else "round_off_amount"
    type(document).objects.filter(pk=document.pk).update(
        grand_total=target, **{rounding_field: gap},
    )
    document.grand_total = target
    if abs(gap) > Decimal("1"):
        result.warnings.append(
            f"{label}: total adjusted by ₹{gap} to match the old ledger."
        )


class HistoryImporter:
    def __init__(self, tables: dict, parties: dict[str, Party], products: dict[str, Product]):
        self.tables = tables
        self.parties = parties
        self.products = products
        self.result = HistoryResult()

        self.headers = {
            cell(pick(row, "Vno", "VNO")): row
            for row in table_rows(tables, "masvoucher")
        }
        self.documents = {
            cell(pick(row, "vno", "Vno")): row for row in table_rows(tables, "SalePur")
        }
        self.lines = _index_by_voucher(table_rows(tables, "Invstk"), "vno", "Vno")
        self.charges = _index_by_voucher(table_rows(tables, "purotchrg"), "vno", "Vno")
        self.postings = _index_by_voucher(table_rows(tables, "ldgr"), "vno", "Vno")

        self.bill_numbers = SeriesCounter(Bill, "bill_no")
        self.purchase_numbers = SeriesCounter(Purchase, "purchase_no")
        self.voucher_numbers = SeriesCounter(PartyVoucher, "voucher_no")
        self.slip_numbers = SeriesCounter(Dispatch, "slip_no")

        self.bills_by_voucher: dict[str, Bill] = {}
        self.purchases_by_voucher: dict[str, Purchase] = {}
        self.vouchers_by_voucher: dict[str, PartyVoucher] = {}
        self.reference_numbers: dict[str, str] = {}

        # A re-run must not duplicate anything, so remember what is already here
        # and adopt it instead of writing it again.
        for bill in Bill.objects.filter(source_ref__isnull=False).select_related("dispatch"):
            self.bills_by_voucher[bill.source_ref] = bill
            self.reference_numbers[bill.source_ref] = bill.bill_no
        for purchase in Purchase.objects.filter(source_ref__isnull=False):
            self.purchases_by_voucher[purchase.source_ref] = purchase
            self.reference_numbers[purchase.source_ref] = purchase.purchase_no
        for voucher in PartyVoucher.objects.filter(source_ref__isnull=False):
            self.vouchers_by_voucher[voucher.source_ref] = voucher
        self.stock_refs = set(
            StockLedger.objects.exclude(source_ref="")
            .values_list("source_ref", flat=True)
            .distinct()
        )

    def already_imported(self, voucher_no: str) -> bool:
        return (
            voucher_no in self.bills_by_voucher
            or voucher_no in self.purchases_by_voucher
            or voucher_no in self.vouchers_by_voucher
            or voucher_no in self.stock_refs
        )

    # ------------------------------------------------------------------ helpers

    def voucher_type(self, voucher_no: str) -> str:
        return cell(pick(self.headers.get(voucher_no, {}), "Vtype", "VTYPE")).upper()

    def voucher_date(self, voucher_no: str):
        header = self.headers.get(voucher_no, {})
        return as_date(pick(header, "TRNDATE", "TrnDate"))

    def party_legs(self, voucher_no: str) -> list[tuple[Party, Decimal, str]]:
        """(party, signed amount, narration) for each posting that hits a party."""
        legs = []
        for row in self.postings.get(voucher_no, []):
            account_id = cell(pick(row, "accid", "Accid"))
            party = self.parties.get(account_id)
            if not party:
                continue
            signed = money(pick(row, "damount")) - money(pick(row, "camount"))
            if signed == 0:
                continue
            legs.append((party, signed, cell(pick(row, "Particulars"))))
        return legs

    def stock_lines(self, voucher_no: str) -> list[tuple[Product, Decimal, dict]]:
        rows = sorted(
            self.lines.get(voucher_no, []),
            key=lambda r: dec(pick(r, "SRNO", "Srno"), Decimal("1")),
        )
        out = []
        for row in rows:
            product = self.products.get(cell(pick(row, "prodid", "PRODID")))
            quantity = qty(pick(row, "qty", "Qty"))
            if not product or quantity <= 0:
                continue
            out.append((product, quantity, row))
        return out

    def write_stock(
        self, product: Product, quantity: Decimal, *, incoming: bool,
        reason: str, note: str, voucher_no: str, dispatch=None,
    ) -> None:
        units, weight = stock_deltas(product, quantity)
        sign = Decimal("1") if incoming else Decimal("-1")
        StockLedger.objects.create(
            product=product,
            delta_units=units * sign,
            delta_kg=weight * sign,
            reason=reason,
            entry_mode=EntryMode.MANUAL,
            dispatch=dispatch,
            note=note[:200],
            source_ref=voucher_no,
        )
        self.result.stock_rows += 1

    # ------------------------------------------------------------------ opening

    def apply_openings(self) -> None:
        """Opening vouchers are what the ledger held before day one — they stay
        as the party's opening balance instead of becoming documents."""
        signed_by_party: dict[int, Decimal] = {}
        parties: dict[int, Party] = {}
        for voucher_no in self.headers:
            if self.voucher_type(voucher_no) not in OPENING_TYPES:
                continue
            for party, signed, _ in self.party_legs(voucher_no):
                signed_by_party[party.pk] = signed_by_party.get(party.pk, Decimal("0")) + signed
                parties[party.pk] = party
        for pk, party in parties.items():
            signed = signed_by_party[pk].quantize(MONEY)
            party.opening_amount = abs(signed)
            party.opening_side = (
                Party.OpeningSide.CR if signed < 0 else Party.OpeningSide.DR
            )
            party.save()
            self.result.opening_parties += 1
            self.result.opening_total += signed
        # Parties with no opening voucher start from zero; masters may have set a
        # closing figure there, so clear it or history would be counted twice.
        for party in self.parties.values():
            if party.pk in parties:
                continue
            if party.opening_amount:
                party.opening_amount = Decimal("0")
                party.opening_side = Party.OpeningSide.DR
                party.save()

    # -------------------------------------------------------------------- sales

    def build_bill(self, voucher_no: str) -> bool:
        legs = self.party_legs(voucher_no)
        if not legs:
            return False
        party, signed, narration = legs[0]
        day = self.voucher_date(voucher_no)
        header = self.documents.get(voucher_no, {})
        if cell(pick(header, "cancl", "cancel")) in ("1", "True", "true"):
            return False

        printed = cell(pick(header, "billno", "BillNo"))[:24].strip()
        if not printed or Bill.objects.filter(bill_no=printed).exists():
            printed = self.bill_numbers.take(f"{Bill.fy_label_for(day)}/", digits=4)

        bill = Bill(
            source_ref=voucher_no,
            party=party,
            bill_no=printed,
            bill_date=day,
            gr_no=cell(pick(header, "grno"))[:40],
            transporter=cell(pick(header, "transport"))[:120],
            banker=cell(pick(header, "banker"))[:120],
            weight=cell(pick(header, "Weight"))[:40],
            bags=cell(pick(header, "Packet"))[:40],
            notes=narration[:200],
        )
        bill.save()  # attaches the stub slip Bill requires

        for order, (product, quantity, row) in enumerate(self.stock_lines(voucher_no)):
            BillLine.objects.create(
                bill=bill,
                product=product,
                description=(cell(pick(row, "ProdDesc")) or product.name)[:200],
                units=quantity,
                unit_label=product.unit.code if product.unit_id else "",
                rate=money(pick(row, "rate")),
                discount_percent=dec(pick(row, "disc")),
                sort_order=order,
            )
            self.result.bill_lines += 1

        _reconcile(bill, signed, self.result, f"Bill {bill.bill_no}")
        self.attach_slip(bill, voucher_no, day)
        self.bills_by_voucher[voucher_no] = bill
        self.reference_numbers[voucher_no] = bill.bill_no
        self.result.bills += 1
        return True

    def attach_slip(self, bill: Bill, voucher_no: str, day) -> None:
        """Give the bill its dispatch slip, already gated, and take stock out.

        Stock is written here rather than through the gate so that a weight
        product moves in kilograms both when bought and when sold.
        """
        slip = bill.dispatch
        slip.slip_no = self.slip_numbers.take(f"DS{day:%y%m}")
        slip.transport_name = bill.transporter or ""
        slip.status = Dispatch.Status.PUBLISHED
        slip.notes = f"Raised with bill {bill.bill_no}"
        slip.gated_at = _aware(day)
        slip.gate_confirm_method = Dispatch.GateConfirm.BILL
        slip.save()
        for line in bill.lines.select_related("product", "product__unit"):
            if not line.product_id or line.units <= 0:
                continue
            DispatchLine.objects.create(
                dispatch=slip,
                product=line.product,
                units=line.units.quantize(MONEY),
                rate=line.rate,
            )
            self.write_stock(
                line.product, line.units, incoming=False,
                reason=StockLedger.Reason.DISPATCH,
                note=f"Bill {bill.bill_no}",
                voucher_no=voucher_no,
                dispatch=slip,
            )

    # ----------------------------------------------------------------- purchase

    def build_purchase(self, voucher_no: str) -> bool:
        legs = self.party_legs(voucher_no)
        if not legs:
            return False
        party, signed, narration = legs[0]
        day = self.voucher_date(voucher_no)
        header = self.documents.get(voucher_no, {})
        if cell(pick(header, "cancl", "cancel")) in ("1", "True", "true"):
            return False

        purchase = Purchase(
            source_ref=voucher_no,
            purchase_no=self.purchase_numbers.take(f"PUR{day:%y%m}"),
            party=party,
            purchase_date=day,
            supplier_bill_no=cell(pick(header, "billno"))[:40],
            purchase_account=PurchaseAccount.objects.filter(
                name=NO_TAX_ACCOUNT_NAME
            ).first(),
            gst_percent=Decimal("0"),
            gr_no=cell(pick(header, "grno"))[:40],
            gr_date=as_date(pick(header, "grdate")),
            order_no=cell(pick(header, "ordno"))[:40],
            order_date=as_date(pick(header, "orddate")),
            challan_no=cell(pick(header, "chno"))[:40],
            challan_date=as_date(pick(header, "chdate")),
            transport=cell(pick(header, "transport"))[:120],
            banker=cell(pick(header, "banker"))[:120],
            due_date=as_date(pick(header, "duedate")),
            notes=narration[:200],
        )
        purchase.save()

        for product, quantity, row in self.stock_lines(voucher_no):
            line = PurchaseLine(
                purchase=purchase,
                product=product,
                qty=quantity,
                rate=money(pick(row, "rate")),
                discount_percent=dec(pick(row, "disc")),
                description=cell(pick(row, "ProdDesc"))[:200],
            )
            line.save()  # posts stock in and records the buying rate
            StockLedger.objects.filter(
                product=product, source_ref="", note=f"Purchase {purchase.purchase_no}",
            ).update(source_ref=voucher_no)
            self.result.purchase_lines += 1

        _reconcile(
            purchase, -signed, self.result, f"Purchase {purchase.purchase_no}",
        )
        self.purchases_by_voucher[voucher_no] = purchase
        self.reference_numbers[voucher_no] = purchase.purchase_no
        self.result.purchases += 1
        return True

    # ------------------------------------------------------- receipts, payments

    def build_party_voucher(self, voucher_no: str, *, cash: bool) -> bool:
        legs = self.party_legs(voucher_no)
        if not legs:
            return False
        party, signed, narration = legs[0]
        day = self.voucher_date(voucher_no)
        source_type = self.voucher_type(voucher_no)

        # A debit against the party moves money out; a credit moves it in.
        is_payment = signed > 0
        kind = PartyVoucher.Type.PAYMENT if is_payment else PartyVoucher.Type.RECEIPT
        prefix = "PMT" if is_payment else "RCT"
        cheque = cell(pick(self.postings.get(voucher_no, [{}])[0], "ChqNo"))

        voucher = PartyVoucher(
            source_ref=voucher_no,
            voucher_type=kind,
            voucher_no=self.voucher_numbers.take(f"{prefix}{day:%y%m}"),
            party=party,
            voucher_date=day,
            amount=abs(signed),
            # Notes never moved cash; keeping them off the cash side leaves the
            # cash book showing only real cash movement.
            deposit=PartyVoucher.Deposit.CASH if cash else PartyVoucher.Deposit.BANK,
            reference=cheque[:60],
            note=(narration or source_type.title())[:200],
        )
        voucher.save()
        PartyVoucherLine.objects.create(
            voucher=voucher, party=party, amount=abs(signed),
            narration=narration[:200],
        )
        self.vouchers_by_voucher[voucher_no] = voucher

        if cash:
            if is_payment:
                self.result.payments += 1
            else:
                self.result.receipts += 1
        else:
            self.result.notes += 1
            for product, quantity, _row in self.stock_lines(voucher_no):
                incoming = (
                    cell(pick(_row, "IssRec", "Issrec")).upper() != ISSUED
                )
                self.write_stock(
                    product, quantity, incoming=incoming,
                    reason=StockLedger.Reason.ADJUSTMENT,
                    note=f"{source_type.title()} note {voucher.voucher_no}",
                    voucher_no=voucher_no,
                )
        return True

    # -------------------------------------------------------------- stock only

    def build_stock_only(self, voucher_no: str) -> bool:
        source_type = self.voucher_type(voucher_no)
        produced = source_type == "PROD"
        written = 0
        for product, quantity, row in self.stock_lines(voucher_no):
            incoming = cell(pick(row, "IssRec", "Issrec")).upper() != ISSUED
            if produced:
                reason = (
                    StockLedger.Reason.PRODUCTION if incoming
                    else StockLedger.Reason.RAW_CONSUMPTION
                )
            else:
                reason = StockLedger.Reason.ADJUSTMENT
            self.write_stock(
                product, quantity, incoming=incoming, reason=reason,
                note=f"{source_type.title()} voucher", voucher_no=voucher_no,
            )
            written += 1
        return bool(written)

    # ------------------------------------------------------------- allocations

    def apply_allocations(self) -> None:
        """Receipt/payment ↔ bill links, so 'outstanding bills' stays truthful."""
        against: dict[int, list[str]] = {}
        existing = set(
            PartyVoucherBillAdjust.objects.values_list("voucher_id", "bill_no")
        )
        for row in table_rows(self.tables, "accrp"):
            settle_no = cell(pick(row, "Vno1"))
            target_no = cell(pick(row, "Vno2"))
            amount = money(pick(row, "Aamt"))
            voucher = self.vouchers_by_voucher.get(settle_no)
            if not voucher or amount == 0:
                continue
            bill = self.bills_by_voucher.get(target_no)
            purchase = self.purchases_by_voucher.get(target_no)
            number = self.reference_numbers.get(target_no)
            if not number:
                # Settles an opening bill that predates the file's own history.
                header = self.documents.get(target_no, {})
                number = cell(pick(header, "billno")) or f"Opening {target_no}"
            number = number[:40]
            if (voucher.pk, number) in existing:
                continue
            existing.add((voucher.pk, number))
            PartyVoucherBillAdjust.objects.create(
                voucher=voucher,
                bill=bill,
                purchase=purchase,
                bill_no=number,
                bill_date=bill.bill_date if bill else (
                    purchase.purchase_date if purchase else None
                ),
                bill_amt=bill.grand_total if bill else (
                    purchase.grand_total if purchase else Decimal("0")
                ),
                due_amt=amount,
                adjust_amt=amount,
            )
            against.setdefault(voucher.pk, []).append(number)
            self.result.allocations += 1

        for voucher_pk, numbers in against.items():
            text = ", ".join(dict.fromkeys(numbers))[:120]
            PartyVoucher.objects.filter(pk=voucher_pk).update(against=text)

    # -------------------------------------------------------------------- drive

    def run(self) -> HistoryResult:
        self.apply_openings()

        ordered = sorted(
            self.headers,
            key=lambda no: (
                self.voucher_date(no) or timezone.localdate(),
                int(no) if no.isdigit() else 0,
            ),
        )
        for voucher_no in ordered:
            source_type = self.voucher_type(voucher_no)
            day = self.voucher_date(voucher_no)
            if source_type in OPENING_TYPES:
                continue
            if not day or self.already_imported(voucher_no):
                self.result.skipped_vouchers += 1
                continue
            if source_type == SALES:
                produced = self.build_bill(voucher_no)
            elif source_type == PURCHASE:
                produced = self.build_purchase(voucher_no)
            elif source_type in CASH_TYPES:
                produced = self.build_party_voucher(voucher_no, cash=True)
            elif source_type in NOTE_TYPES:
                produced = self.build_party_voucher(voucher_no, cash=False)
            elif source_type in STOCK_ONLY_TYPES:
                produced = self.build_stock_only(voucher_no)
            else:
                produced = False
            if not produced:
                # Cancelled, empty, or posting nothing to a party — nothing to show.
                self.result.skipped_vouchers += 1
                continue
            if self.result.first_date is None or day < self.result.first_date:
                self.result.first_date = day
            if self.result.last_date is None or day > self.result.last_date:
                self.result.last_date = day

        self.apply_allocations()
        return self.result


def apply_history(
    tables: dict, parties: dict[str, Party], products: dict[str, Product],
) -> HistoryResult:
    return HistoryImporter(tables, parties, products).run()


def closing_balances(tables: dict) -> dict[str, Decimal]:
    """Signed closing balance per account straight from the old posting rows.

    The replay is correct exactly when every party's Stockflow balance equals
    this figure, so the tests and the command both check against it.
    """
    balances: dict[str, Decimal] = {}
    for row in table_rows(tables, "ldgr"):
        account_id = cell(pick(row, "accid", "Accid"))
        if not account_id:
            continue
        delta = money(pick(row, "damount")) - money(pick(row, "camount"))
        balances[account_id] = balances.get(account_id, Decimal("0.00")) + delta
    return {k: v.quantize(MONEY) for k, v in balances.items()}
