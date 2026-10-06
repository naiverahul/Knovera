"""INTAC-style stock report calculations. Views parse GET and render."""

import re
from collections import defaultdict, deque
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation

from django.db.models import DateField, F, Q
from django.db.models.functions import Coalesce, TruncDate
from django.utils import timezone

from .models import (
    CompanyProfile,
    Dispatch,
    DispatchLine,
    PackingMaterial,
    Product,
    ProductCategory,
    Purchase,
    RawMaterialPrice,
    StockLedger,
)
from .returnable import normalize_packing_qty
from .stock import StockQty

ZERO = Decimal("0")
# Emergency output ceiling (chat/HTML token burn). See docs/report_catalog_audit.md Tier 0.
EMERGENCY_ROW_CAP = 300


def stock_doc_date_expr():
    """Business date: production voucher, credit bill, or purchase voucher, else ledger stamp."""
    return Coalesce(
        F("production_line__entry__entry_date"),
        F("bill__bill_date"),
        F("purchase__purchase_date"),
        TruncDate("created_at"),
        output_field=DateField(),
    )


def annotate_stock_doc_date(qs):
    return qs.annotate(doc_date=stock_doc_date_expr())


def _doc_date_q(lookup, value):
    """Match the voucher date. Ledger stamp only when the row has no voucher."""
    prod = {f"production_line__entry__entry_date__{lookup}": value}
    bill = {f"bill__bill_date__{lookup}": value}
    pur = {f"purchase__purchase_date__{lookup}": value}
    stamp = {f"created_at__date__{lookup}": value}
    return (
        Q(production_line__isnull=False, **prod)
        | Q(production_line__isnull=True, bill__isnull=False, **bill)
        | Q(production_line__isnull=True, bill__isnull=True, purchase__isnull=False, **pur)
        | Q(production_line__isnull=True, bill__isnull=True, purchase__isnull=True, **stamp)
    )


def filter_stock_dates(qs, *, before=None, date_from=None, date_to=None):
    if before is not None:
        qs = qs.filter(_doc_date_q("lt", before))
    if date_from is not None and date_to is not None:
        qs = qs.filter(_doc_date_q("range", (date_from, date_to)))
    else:
        if date_from is not None:
            qs = qs.filter(_doc_date_q("gte", date_from))
        if date_to is not None:
            qs = qs.filter(_doc_date_q("lte", date_to))
    return qs


def stock_row_day(row) -> date:
    day = getattr(row, "doc_date", None)
    if day:
        return day
    entry = getattr(getattr(row, "production_line", None), "entry", None)
    if entry is not None and getattr(entry, "entry_date", None):
        return entry.entry_date
    bill = getattr(row, "bill", None)
    if bill is not None and getattr(bill, "bill_date", None):
        return bill.bill_date
    purchase = getattr(row, "purchase", None)
    if purchase is not None and getattr(purchase, "purchase_date", None):
        return purchase.purchase_date
    when = row.created_at
    if when is None:
        return timezone.localdate()
    if timezone.is_aware(when):
        return timezone.localdate(when)
    return when.date() if hasattr(when, "date") else when


def _positive_packing(raw):
    """code → Decimal qty for positive packing counts only."""
    out = {}
    for code, value in normalize_packing_qty(raw).items():
        out[code] = Decimal(value)
    return out


def parse_period(request, *, fy=True, default_days=30):
    today = timezone.localdate()
    default_from = today - timedelta(days=default_days)
    if fy:
        month = 4
        profile = CompanyProfile.objects.first()
        if profile and profile.fy_start_month:
            month = profile.fy_start_month
        year = today.year if today.month >= month else today.year - 1
        try:
            default_from = date(year, month, 1)
        except ValueError:
            default_from = date(year, 4, 1)
    try:
        date_from = datetime.strptime(request.GET.get("from", ""), "%Y-%m-%d").date()
    except ValueError:
        date_from = default_from
    try:
        date_to = datetime.strptime(request.GET.get("to", ""), "%Y-%m-%d").date()
    except ValueError:
        date_to = today
    if date_from > date_to:
        date_from, date_to = date_to, date_from
    return date_from, date_to


def parse_as_of(request):
    raw = request.GET.get("as_of") or request.GET.get("date") or ""
    try:
        return datetime.strptime(raw, "%Y-%m-%d").date()
    except ValueError:
        return timezone.localdate()


def parse_decimal(raw, default=ZERO):
    try:
        return Decimal(str(raw).strip())
    except (InvalidOperation, AttributeError, TypeError):
        return default


def parse_buckets(request, defaults=(30, 60, 90, 120)):
    out = []
    for i, fallback in enumerate(defaults, start=1):
        raw = (request.GET.get(f"d{i}") or "").strip()
        try:
            n = int(raw)
        except ValueError:
            n = fallback
        if n < 1:
            n = fallback
        out.append(n)
    for i in range(1, 4):
        if out[i] < out[i - 1]:
            out[i] = out[i - 1]
    return tuple(out)


def categories():
    return ProductCategory.objects.filter(is_active=True).order_by("name")


def _products(category_id=None):
    qs = Product.objects.filter(is_active=True).select_related("unit", "category")
    if category_id:
        qs = qs.filter(category_id=category_id)
    return list(qs.order_by("name"))


def _qty(row) -> Decimal:
    return StockQty.from_deltas(row.product, row.delta_units, row.delta_kg)


def cancelled_dispatch_q():
    """Ledger rows tied to a cancelled slip (gate + reverse). Null dispatch kept."""
    return Q(dispatch__isnull=False, dispatch__status=Dispatch.Status.CANCELLED)


def _is_cancelled_dispatch_row(row) -> bool:
    dispatch = getattr(row, "dispatch", None)
    return bool(dispatch is not None and dispatch.status == Dispatch.Status.CANCELLED)


_PRODUCTION_NOTE = re.compile(r"^Production #(\d+)$")
_REVERSE_PRODUCTION_NOTE = re.compile(r"^Reverse production #(\d+)$")
# Purchase Invoice / legacy "Purchase NO", and Debit note. Optional MDB suffix ignored.
_PURCHASE_PAIR_NOTE = re.compile(
    r"^(Reverse )?(Purchase Invoice|Debit [Nn]ote|Purchase) (\S+)"
)


def _production_cancel_index(product_ids):
    """PKs of reversed production and reversed purchases, plus matching originals."""
    phantom = set()
    if not product_ids:
        return phantom
    rows = list(
        StockLedger.objects.filter(product_id__in=product_ids)
        .filter(
            Q(note__startswith="Production #")
            | Q(note__startswith="Reverse production #")
            | Q(
                reason=StockLedger.Reason.RAW_CONSUMPTION,
                production_line_id__isnull=True,
                weigh_line_id__isnull=True,
            )
        )
        .select_related("product", "product__unit")
        .order_by("created_at", "id")
    )
    by_pid = defaultdict(list)
    for row in rows:
        by_pid[row.product_id].append(row)
    for prow in by_pid.values():
        dead_prod = defaultdict(deque)
        dead_bom = deque()
        for row in prow:
            note = row.note or ""
            prod = _PRODUCTION_NOTE.match(note)
            rev = _REVERSE_PRODUCTION_NOTE.match(note)
            if prod and not row.production_line_id:
                dead_prod[prod.group(1)].append(row)
            elif (
                row.reason == StockLedger.Reason.RAW_CONSUMPTION
                and not row.production_line_id
                and not row.weigh_line_id
            ):
                dead_bom.append(row)
            elif rev:
                doc = rev.group(1)
                if dead_prod[doc]:
                    orig = dead_prod[doc].popleft()
                    phantom.add(orig.pk)
                    phantom.add(row.pk)
                    continue
                q = _qty(row)
                idx = next((i for i, bom in enumerate(dead_bom) if _qty(bom) == -q), None)
                if idx is not None:
                    orig = dead_bom[idx]
                    del dead_bom[idx]
                    phantom.add(orig.pk)
                    phantom.add(row.pk)
    phantom |= _purchase_cancel_index(product_ids)
    return phantom


def _purchase_cancel_index(product_ids):
    """PKs of a purchase (or debit note) and the reverse that undoes the same qty.

    An edited line posts a new live row after the reverse. Only the old qty and
    its reverse are cancelled, so the replacement stays on the ledger.
    """
    phantom = set()
    if not product_ids:
        return phantom
    rows = list(
        StockLedger.objects.filter(product_id__in=product_ids)
        .filter(
            Q(note__startswith="Purchase ")
            | Q(note__startswith="Reverse Purchase ")
            | Q(note__startswith="Debit note ")
            | Q(note__startswith="Debit Note ")
            | Q(note__startswith="Reverse Debit ")
        )
        .select_related("product", "product__unit")
        .order_by("created_at", "id")
    )
    by_pid = defaultdict(list)
    for row in rows:
        by_pid[row.product_id].append(row)
    for prow in by_pid.values():
        open_lots = defaultdict(deque)
        for row in prow:
            match = _PURCHASE_PAIR_NOTE.match(row.note or "")
            if not match:
                continue
            kind = "debit" if match.group(2).lower().startswith("debit") else "purchase"
            key = (kind, match.group(3))
            if match.group(1):
                q = _qty(row)
                bucket = open_lots[key]
                idx = next((i for i, orig in enumerate(bucket) if _qty(orig) == -q), None)
                if idx is None:
                    continue
                orig = bucket[idx]
                del bucket[idx]
                phantom.add(orig.pk)
                phantom.add(row.pk)
            else:
                open_lots[key].append(row)
    return phantom


def _is_production_reverse_note(note) -> bool:
    return bool(_REVERSE_PRODUCTION_NOTE.match(note or ""))


def _is_cancelled_stock_row(row, phantom_ids=None) -> bool:
    if _is_cancelled_dispatch_row(row):
        return True
    return bool(phantom_ids) and row.pk in phantom_ids


def _cached_qty_map(product_ids):
    """Current on-hand from Product.cached_stock — O(P), no ledger walk.

    Prefer this over ``_qty_maps`` when only live balances are needed.
    Historical opening/period/as-of still need ``_qty_maps``.
    """
    totals = defaultdict(lambda: ZERO)
    if not product_ids:
        return totals
    for pk, qty in Product.objects.filter(pk__in=product_ids).values_list("pk", "cached_stock"):
        totals[pk] = qty if qty is not None else ZERO
    return totals


def _qty_maps(product_ids, *, before=None, date_from=None, date_to=None, cancel_index=None):
    totals = defaultdict(lambda: ZERO)
    receipts = defaultdict(lambda: ZERO)
    issued = defaultdict(lambda: ZERO)
    if not product_ids:
        return totals, receipts, issued
    if cancel_index is None:
        cancel_index = _production_cancel_index(product_ids)
    phantom_ids = cancel_index
    qs = StockLedger.objects.filter(product_id__in=product_ids).select_related(
        "product", "product__unit", "dispatch", "production_line__entry", "bill", "purchase",
    )
    qs = filter_stock_dates(qs, before=before, date_from=date_from, date_to=date_to)
    for row in qs.iterator(chunk_size=2000):
        if _is_cancelled_stock_row(row, phantom_ids):
            continue
        q = _qty(row)
        totals[row.product_id] += q
        if q > 0:
            receipts[row.product_id] += q
        elif q < 0:
            issued[row.product_id] += -q
    return totals, receipts, issued


def _debit_note_no(note):
    if not note or not note.startswith("Debit note "):
        return ""
    rest = note[11:].strip()
    return rest.split()[0] if rest else ""


def _item_detail(line):
    parts = []
    prod = getattr(line, "product", None)
    if prod is not None:
        if prod.code:
            parts.append(prod.code)
        parts.append(prod.name)
        unit = prod.unit.code if getattr(prod, "unit_id", None) else ""
        if unit:
            parts.append(unit)
    desc = (getattr(line, "description", None) or "").strip()
    if desc and desc not in parts:
        parts.append(desc)
    return " · ".join(parts)


def _purchase_lines(pur):
    rows = []
    for ln in pur.lines.all():
        rows.append({
            "date": pur.purchase_date,
            "qty": ln.qty,
            "item": _item_detail(ln),
            "rate": ln.rate or ZERO,
            "amount": ln.amount,
        })
    return rows


def _purchase_index(notes):
    nos = set()
    for note in notes:
        if not note:
            continue
        if note.startswith("Purchase "):
            nos.add(note[9:].strip())
        elif note.startswith("Reverse purchase "):
            nos.add(note[17:].strip())
        token = _debit_note_no(note)
        if token:
            nos.add(token)
    if not nos:
        return {}
    out = {}
    qs = (
        Purchase.objects.filter(purchase_no__in=nos)
        .select_related("party")
        .prefetch_related("lines__product", "lines__product__unit")
    )
    for pur in qs:
        rates = {ln.product_id: ln.rate or ZERO for ln in pur.lines.all()}
        out[pur.purchase_no] = {
            "party": pur.party.name if pur.party_id else "",
            "party_id": pur.party_id,
            "rates": rates,
            "lines": _purchase_lines(pur),
        }
    return out


def _dispatch_rates(dispatch_ids):
    if not dispatch_ids:
        return {}
    out = {}
    for ln in DispatchLine.objects.filter(dispatch_id__in=dispatch_ids):
        out[(ln.dispatch_id, ln.product_id)] = ln.rate
    return out


def _dispatch_packing(dispatch_ids):
    """(dispatch_id, product_id) → packing_qty dict for ledger rows."""
    if not dispatch_ids:
        return {}
    out = {}
    qs = DispatchLine.objects.filter(dispatch_id__in=dispatch_ids).prefetch_related(
        "packing_lines__packing_material",
    )
    for ln in qs:
        qty_map = {}
        for pl in ln.packing_lines.all():
            if pl.qty and pl.qty > 0:
                qty_map[pl.packing_material.code] = format(pl.qty.normalize(), "f")
        out[(ln.dispatch_id, ln.product_id)] = qty_map
    return out


def _packaging_type_index():
    return {t.code: t for t in PackingMaterial.objects.all()}


def _sorted_packing_items(raw, types):
    items = list(_positive_packing(raw).items())
    items.sort(key=lambda pair: (
        types[pair[0]].sort_order if pair[0] in types else 999,
        types[pair[0]].name if pair[0] in types else pair[0],
    ))
    return items


def _fmt_pack_qty(qty):
    return str(int(qty)) if qty == qty.to_integral_value() else format(qty, "f")


def _packing_abbrev(ptype, code):
    """3–4 letter label; hover uses the full packing name."""
    name = (ptype.name if ptype else "") or str(code or "")
    letters = "".join(c for c in name if c.isalnum())
    if len(letters) >= 4:
        return letters[:4].upper()
    if len(letters) == 3:
        return letters.upper()
    extra = "".join(c for c in str(code or "") if c.isalnum())
    return (letters + extra)[:4].upper()


def _packing_rows(raw, types):
    rows = []
    for code, qty in _sorted_packing_items(raw, types):
        t = types.get(code)
        rows.append({
            "qty": _fmt_pack_qty(qty),
            "abbrev": _packing_abbrev(t, code),
            "name": t.name if t else str(code),
        })
    return rows


def _row_packing_qty(row, dispatch_packing):
    """Dispatch issue shows the reels that left. A production receipt shows the
    reels recorded on the voucher. That record does not move packing stock.
    Raw-material consumption rows stay blank.
    """
    if row.dispatch_id:
        return dispatch_packing.get((row.dispatch_id, row.product_id)) or {}
    line = getattr(row, "production_line", None)
    if (
        row.reason == StockLedger.Reason.PRODUCTION
        and line is not None
        and line.reel_qty
        and line.packing_material_id
    ):
        return {line.packing_material.code: str(line.reel_qty)}
    return {}


def _latest_rates(product_ids, as_of):
    if not product_ids:
        return {}
    rows = (
        RawMaterialPrice.objects.filter(
            product_id__in=product_ids, effective_from__lte=as_of,
        )
        .order_by("product_id", "-effective_from", "-id")
    )
    out = {}
    for row in rows:
        if row.product_id not in out:
            out[row.product_id] = row.rate or ZERO
    return out


def _ref(row, purchases, dispatch_rates):
    note = row.note or ""
    sale = row.product.sale_rate or ZERO
    if row.dispatch_id and row.dispatch:
        d = row.dispatch
        rate = dispatch_rates.get((d.pk, row.product_id)) or sale
        party = d.party.name if d.party_id else ""
        return d.slip_no or "", party, rate
    if row.bill_id and getattr(row, "bill", None):
        b = row.bill
        return b.bill_no or "", b.party.name if b.party_id else "", sale
    if row.production_line_id and getattr(row, "production_line", None) and row.production_line.entry_id:
        return str(row.production_line.entry.doc_no), "", sale
    if note.startswith("Purchase "):
        no = note[9:].strip()
        meta = purchases.get(no) or {}
        rate = (meta.get("rates") or {}).get(row.product_id, sale)
        return no, meta.get("party") or "", rate
    if note.startswith("Reverse purchase "):
        no = note[17:].strip()
        meta = purchases.get(no) or {}
        return f"Rev {no}", meta.get("party") or "", (meta.get("rates") or {}).get(row.product_id, sale)
    token = _debit_note_no(note)
    if token:
        meta = purchases.get(token) or {}
        rate = (meta.get("rates") or {}).get(row.product_id, sale)
        return note, meta.get("party") or "", rate
    if row.weigh_line_id and getattr(row, "weigh_line", None) and row.weigh_line.batch_id:
        return f"Batch {row.weigh_line.batch_id}", "", sale
    return note or row.get_reason_display(), "", sale


def product_nav(product):
    ids = list(
        Product.objects.filter(is_active=True).order_by("name").values_list("pk", flat=True)
    )
    if not product or product.pk not in ids:
        return None, None
    idx = ids.index(product.pk)
    prev_id = ids[idx - 1] if idx > 0 else None
    next_id = ids[idx + 1] if idx < len(ids) - 1 else None
    return prev_id, next_id


_LEDGER_SELECT = (
    "product", "product__unit",
    "dispatch", "dispatch__party",
    "bill", "bill__party",
    "purchase",
    "production_line", "production_line__entry",
    "production_line__packing_material",
    "weigh_line", "weigh_line__batch",
)


def _ledger_from_rows(
    product, opening, rows, purchases, dispatch_rates,
    cancel_index=None, dispatch_packing=None, packing_types=None,
):
    if cancel_index is None:
        cancel_index = _production_cancel_index([product.pk])
    phantom_ids = cancel_index
    if dispatch_packing is None:
        dispatch_packing = {}
    if packing_types is None:
        packing_types = _packaging_type_index()
    balance = opening
    out = []
    total_in = ZERO
    total_out = ZERO
    total_returned = ZERO
    for row in rows:
        q = _qty(row)
        cancelled = _is_cancelled_stock_row(row, phantom_ids)
        if cancelled and _is_production_reverse_note(row.note):
            continue
        is_return = (
            not cancelled
            and row.reason == StockLedger.Reason.PURCHASE_RETURN
            and q < 0
        )
        rec = q if q > 0 else ZERO
        iss = ZERO if is_return else (-q if q < 0 else ZERO)
        ret = -q if is_return else ZERO
        if not cancelled:
            balance += q
            total_in += rec
            total_out += iss
            total_returned += ret
        doc, party, rate = _ref(row, purchases, dispatch_rates)
        when = stock_row_day(row)
        token = _debit_note_no(row.note)
        meta = purchases.get(token) or {}
        return_lines = list(meta.get("lines") or []) if is_return else []
        if is_return and not return_lines:
            return_lines = [{
                "date": when,
                "qty": ret,
                "item": product.name,
                "rate": rate or ZERO,
                "amount": (ret * (rate or ZERO)).quantize(Decimal("0.01")),
            }]
        pack_qty = _row_packing_qty(row, dispatch_packing)
        out.append({
            "date": when,
            "doc_no": doc,
            "receipts": rec,
            "issue": iss,
            "returned": ret,
            "return_lines": return_lines,
            "balance": balance,
            "rate": ZERO if cancelled else (rate or ZERO),
            "packing": _packing_rows(pack_qty, packing_types),
            "party": party,
            "reason": row.get_reason_display(),
            "cancelled": cancelled,
        })
    return {
        "product": product,
        "opening": opening,
        "rows": out,
        "total_in": total_in,
        "total_out": total_out,
        "total_returned": total_returned,
        "closing": balance,
    }


def ledger_for_product(product, date_from, date_to):
    cancel_index = _production_cancel_index([product.pk])
    opening_map, _, _ = _qty_maps([product.pk], before=date_from, cancel_index=cancel_index)
    opening = opening_map[product.pk]
    rows = list(
        annotate_stock_doc_date(
            filter_stock_dates(
                StockLedger.objects.filter(product=product),
                date_from=date_from, date_to=date_to,
            )
        )
        .select_related(*_LEDGER_SELECT)
        .order_by("doc_date", "id")
    )
    purchases = _purchase_index(r.note for r in rows)
    dispatch_ids = {r.dispatch_id for r in rows if r.dispatch_id}
    dispatch_rates = _dispatch_rates(dispatch_ids)
    dispatch_packing = _dispatch_packing(dispatch_ids)
    packing_types = _packaging_type_index()
    return _ledger_from_rows(
        product, opening, rows, purchases, dispatch_rates,
        cancel_index=cancel_index,
        dispatch_packing=dispatch_packing,
        packing_types=packing_types,
    )


def ledgers_for_period(date_from, date_to):
    """One running ledger per active product that has opening stock or movement."""
    products = list(
        Product.objects.filter(is_active=True).select_related("unit").order_by("name")[:EMERGENCY_ROW_CAP]
    )
    ids = [p.pk for p in products]
    cancel_index = _production_cancel_index(ids)
    opening_map, _, _ = _qty_maps(ids, before=date_from, cancel_index=cancel_index)
    by_pid = defaultdict(list)
    period_rows = list(
        annotate_stock_doc_date(
            filter_stock_dates(
                StockLedger.objects.filter(product_id__in=ids),
                date_from=date_from, date_to=date_to,
            )
        )
        .select_related(*_LEDGER_SELECT)
        .order_by("doc_date", "id")
    )
    for row in period_rows:
        by_pid[row.product_id].append(row)
    purchases = _purchase_index(r.note for r in period_rows)
    dispatch_ids = {r.dispatch_id for r in period_rows if r.dispatch_id}
    dispatch_rates = _dispatch_rates(dispatch_ids)
    dispatch_packing = _dispatch_packing(dispatch_ids)
    packing_types = _packaging_type_index()
    out = []
    for product in products:
        rows = by_pid.get(product.pk, [])
        opening = opening_map[product.pk]
        if opening == 0 and not rows:
            continue
        out.append(_ledger_from_rows(
            product, opening, rows, purchases, dispatch_rates,
            cancel_index=cancel_index,
            dispatch_packing=dispatch_packing,
            packing_types=packing_types,
        ))
    return out


def stock_summary(date_from, date_to, category_id=None):
    products = _products(category_id)[:EMERGENCY_ROW_CAP]
    ids = [p.pk for p in products]
    cancel_index = _production_cancel_index(ids)
    op_map, _, _ = _qty_maps(ids, before=date_from, cancel_index=cancel_index)
    _, rec_map, iss_map = _qty_maps(
        ids, date_from=date_from, date_to=date_to, cancel_index=cancel_index,
    )
    rows = []
    tot_op = tot_in = tot_out = tot_bal = ZERO
    for p in products:
        op = op_map[p.pk]
        rec = rec_map[p.pk]
        iss = iss_map[p.pk]
        bal = op + rec - iss
        if op == 0 and rec == 0 and iss == 0:
            continue
        tot_op += op
        tot_in += rec
        tot_out += iss
        tot_bal += bal
        rows.append({
            "p": p,
            "unit": p.unit.code if p.unit_id else "NOS",
            "op": op, "receipts": rec, "issued": iss, "balance": bal,
        })
    return {
        "rows": rows,
        "tot_op": tot_op, "tot_in": tot_in, "tot_out": tot_out, "tot_bal": tot_bal,
    }


def day_book(date_from, date_to, category_id=None, party_id=None):
    qs = (
        annotate_stock_doc_date(
            filter_stock_dates(StockLedger.objects.all(), date_from=date_from, date_to=date_to)
        )
        .select_related(
            "product", "product__unit", "product__category",
            "dispatch", "dispatch__party",
            "production_line", "production_line__entry",
            "weigh_line", "weigh_line__batch",
            "bill", "bill__party",
        )
        .order_by("doc_date", "id")
    )
    if category_id:
        qs = qs.filter(product__category_id=category_id)
    rows = list(qs[:3000])
    phantom_ids = _production_cancel_index({r.product_id for r in rows})
    purchases = _purchase_index(r.note for r in rows)
    dispatch_rates = _dispatch_rates({r.dispatch_id for r in rows if r.dispatch_id})
    party_key = str(party_id) if party_id else ""
    out = []
    total_in = ZERO
    total_out = ZERO
    for row in rows:
        doc, party, rate = _ref(row, purchases, dispatch_rates)
        if party_key:
            matched = None
            if row.dispatch_id and row.dispatch:
                matched = str(row.dispatch.party_id)
            else:
                note = row.note or ""
                no = ""
                if note.startswith("Purchase "):
                    no = note[9:].strip()
                elif note.startswith("Reverse purchase "):
                    no = note[17:].strip()
                meta = purchases.get(no) or {}
                if meta.get("party_id"):
                    matched = str(meta["party_id"])
            if matched != party_key:
                continue
        q = _qty(row)
        cancelled = _is_cancelled_stock_row(row, phantom_ids)
        if cancelled and _is_production_reverse_note(row.note):
            continue
        rec = q if q > 0 else ZERO
        iss = -q if q < 0 else ZERO
        if not cancelled:
            total_in += rec
            total_out += iss
        when = stock_row_day(row)
        out.append({
            "date": when,
            "doc_no": doc,
            "product": row.product,
            "receipt": rec,
            "issue": iss,
            "rate": ZERO if cancelled else (rate or ZERO),
            "party": party,
            "remarks": "Cancelled" if cancelled else row.get_reason_display(),
            "cancelled": cancelled,
        })
    return {"rows": out, "total_in": total_in, "total_out": total_out}


def value_analysis(as_of, category_id=None):
    products = _products(category_id)
    ids = [p.pk for p in products]
    # Live as-of = denorm column; historical still walks ledger ≤ as_of.
    if as_of == timezone.localdate():
        qty_map = {
            p.pk: (p.cached_stock if p.cached_stock is not None else ZERO)
            for p in products
        }
    else:
        qty_map, _, _ = _qty_maps(ids, date_to=as_of)
    rates = _latest_rates(ids, as_of)
    rows = []
    tot_qty = tot_val = ZERO
    for p in products:
        qty = qty_map.get(p.pk, ZERO)
        if qty == 0:
            continue
        rate = rates.get(p.pk) or p.sale_rate or ZERO
        value = (qty * rate).quantize(Decimal("0.01"))
        tot_qty += qty
        tot_val += value
        rows.append({
            "p": p,
            "unit": p.unit.code if p.unit_id else "NOS",
            "qty": qty, "rate": rate, "value": value,
        })
    return {"rows": rows, "tot_qty": tot_qty, "tot_val": tot_val}


def under_stock(below, category_id=None):
    products = _products(category_id)
    rows = []
    for p in products:
        qty = p.cached_stock if p.cached_stock is not None else ZERO
        if qty < 0 or qty >= below:
            continue
        rows.append({
            "p": p,
            "unit": p.unit.code if p.unit_id else "NOS",
            "qty": qty,
        })
    rows.sort(key=lambda r: r["qty"])
    return rows


def over_stock(above, category_id=None):
    products = _products(category_id)
    rows = []
    for p in products:
        qty = p.cached_stock if p.cached_stock is not None else ZERO
        if qty <= above:
            continue
        rows.append({
            "p": p,
            "unit": p.unit.code if p.unit_id else "NOS",
            "qty": qty,
        })
    rows.sort(key=lambda r: r["qty"], reverse=True)
    return rows


def aging_report(as_of, buckets, category_id=None, value_wise=False):
    products = _products(category_id)[:EMERGENCY_ROW_CAP]
    ids = [p.pk for p in products]
    if not ids:
        return {"rows": [], "labels": _aging_labels(buckets), "tot": [], "tot_all": ZERO}
    rates = _latest_rates(ids, as_of) if value_wise else {}
    phantom_ids = _production_cancel_index(ids)
    qs = (
        annotate_stock_doc_date(
            filter_stock_dates(
                StockLedger.objects.filter(product_id__in=ids),
                date_to=as_of,
            )
        )
        .select_related(
            "product", "product__unit", "dispatch", "production_line__entry", "bill", "purchase",
        )
        .order_by("product_id", "doc_date", "id")
    )
    by_product = defaultdict(list)
    for row in qs.iterator(chunk_size=2000):
        if _is_cancelled_stock_row(row, phantom_ids):
            continue
        by_product[row.product_id].append((stock_row_day(row), _qty(row)))
    product_map = {p.pk: p for p in products}
    labels = _aging_labels(buckets)
    n = len(labels)
    tot = [ZERO] * n
    rows = []
    for pid, moves in by_product.items():
        lots = deque()
        for day, q in moves:
            if q > 0:
                lots.append([day, q])
            elif q < 0:
                need = -q
                while need > 0 and lots:
                    take = min(lots[0][1], need)
                    lots[0][1] -= take
                    need -= take
                    if lots[0][1] == 0:
                        lots.popleft()
        if not lots:
            continue
        p = product_map[pid]
        rate = rates.get(pid) or p.sale_rate or ZERO if value_wise else ZERO
        cells = [ZERO] * n
        for day, q in lots:
            if q <= 0:
                continue
            age = (as_of - day).days
            idx = n - 1
            for i, edge in enumerate(buckets):
                if age <= edge:
                    idx = i
                    break
            amt = (q * rate).quantize(Decimal("0.01")) if value_wise else q
            cells[idx] += amt
        if all(c == 0 for c in cells):
            continue
        for i, c in enumerate(cells):
            tot[i] += c
        rows.append({
            "p": p,
            "unit": p.unit.code if p.unit_id else "NOS",
            "cells": cells,
            "total": sum(cells, ZERO),
        })
    rows.sort(key=lambda r: r["p"].name)
    tot_all = sum(tot, ZERO)
    return {"rows": rows, "labels": labels, "tot": tot, "tot_all": tot_all}


def _aging_labels(buckets):
    labels = []
    prev = 0
    for b in buckets:
        if prev == 0:
            labels.append(f"0–{b}")
        else:
            labels.append(f"{prev + 1}–{b}")
        prev = b
    labels.append(f">{buckets[-1]}")
    return labels
