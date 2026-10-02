"""Shared mobile report queries (no HTTP). Used by report_engine and mobile views."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from django.core.paginator import Paginator
from django.db.models import Count, Q, Sum
from django.utils import timezone

from core.access import has_access, has_any
from core.models import (
    Bill,
    Booking,
    BookingLine,
    CommissionEntry,
    CompanyProfile,
    Dispatch,
    ElectricityBill,
    OtherExpense,
    Party,
    PartyVoucher,
    Product,
    ProductCategory,
    ProductionEntry,
    Purchase,
    PurchaseLine,
    SalaryEntry,
    StockLedger,
)
from core import costing, expense, stock_reports
ZERO = Decimal("0")


class QueryError(Exception):
    """User-facing query error with optional HTTP status for mobile adapters."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status


def _dec(val) -> str:
    if val is None:
        return "0"
    if isinstance(val, Decimal):
        s = format(val, "f")
    else:
        s = str(val)
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s or "0"


def _inr(val) -> str:
    from core.inr import inr_amount
    if val is None:
        val = ZERO
    if not isinstance(val, Decimal):
        val = Decimal(str(val))
    return inr_amount(val)


def _iso(val) -> str:
    if val is None:
        return ""
    if hasattr(val, "isoformat"):
        return val.isoformat()
    return str(val)


def page_slice(qs, *, page=1, limit=30, max_limit=80, default=30):
    try:
        page = max(1, int(page or 1))
    except (TypeError, ValueError):
        page = 1
    try:
        limit = int(limit if limit not in (None, "") else default)
    except (TypeError, ValueError):
        limit = default
    limit = min(max(1, limit), max_limit)
    paginator = Paginator(qs, limit)
    page_obj = paginator.get_page(page)
    meta = {
        "page": page_obj.number,
        "pages": paginator.num_pages,
        "count": paginator.count,
        "has_next": page_obj.has_next(),
        "has_prev": page_obj.has_previous(),
        "limit": limit,
    }
    return page_obj, meta


def doc_window(filters: dict, *, default_days: int | None = 90):
    """(from, to) from filters. Mirrors mobile_ops._doc_date_window."""
    from datetime import date as date_cls

    def as_date(raw):
        if raw in (None, ""):
            return None
        if isinstance(raw, date_cls):
            return raw
        text = str(raw).strip()[:10]
        try:
            return date_cls.fromisoformat(text)
        except ValueError:
            return None

    raw_date = as_date(filters.get("date"))
    if raw_date:
        return raw_date, raw_date
    range_key = str(filters.get("range") or "").strip().lower()
    if range_key and range_key not in {"custom", ""}:
        today = timezone.localdate()
        if range_key == "today":
            return today, today
        if range_key == "yesterday":
            d = today - timedelta(days=1)
            return d, d
        if range_key == "week":
            return today - timedelta(days=6), today
        if range_key == "month":
            return today.replace(day=1), today
    date_from = as_date(filters.get("from") or filters.get("date_from"))
    date_to = as_date(filters.get("to") or filters.get("date_to"))
    if date_from and date_to and date_from > date_to:
        date_from, date_to = date_to, date_from
    if date_from is None and date_to is None:
        if default_days is None:
            return None, None
        today = timezone.localdate()
        return today - timedelta(days=default_days), today
    return date_from, date_to


def _iso(d) -> str:
    if d in (None, ""):
        return ""
    if hasattr(d, "isoformat") and not isinstance(d, str):
        return d.isoformat()
    return str(d)[:10]


def apply_date(qs, filters, field, *, default_days=90):
    date_from, date_to = doc_window(filters, default_days=default_days)
    if date_from:
        qs = qs.filter(**{f"{field}__gte": date_from})
    if date_to:
        qs = qs.filter(**{f"{field}__lte": date_to})
    return qs, date_from, date_to


def _result(*, rows, total_count, aggregates=None, truncated=False, page=1, limit=20, extra=None):
    out = {
        "ok": True,
        "rows": rows,
        "row_count": len(rows),
        "total_count": total_count,
        "truncated": bool(truncated),
        "page": page,
        "limit": limit,
        "aggregates": aggregates or {"count": total_count},
    }
    if extra:
        out.update(extra)
    return out


def _deny(msg="You do not have access to that.", status=403):
    raise QueryError(msg, status=status)


# —— production ——

def production_entries(user, filters: dict, *, mode: str = "rows") -> dict:
    from core.mobile_ops import _production_list_row

    if not has_access(user, "production"):
        _deny()
    qs = (
        ProductionEntry.objects.prefetch_related("lines__product__unit")
        .order_by("-entry_date", "-doc_no", "-pk")
    )
    qs, date_from, date_to = apply_date(qs, filters, "entry_date")
    q = str(filters.get("q") or "").strip()
    if q:
        qf = Q(remarks__icontains=q) | Q(lines__product__name__icontains=q)
        if q.isdigit():
            qf |= Q(doc_no=int(q))
        qs = qs.filter(qf).distinct()
    product_id = filters.get("product_id")
    if product_id:
        qs = qs.filter(lines__product_id=product_id).distinct()

    total = qs.count()
    qty_agg = (
        ProductionEntry.objects.filter(pk__in=qs.values("pk"))
        .aggregate(n=Count("pk", distinct=True))
    )
    line_qty = (
        qs.aggregate(total_qty=Sum("lines__qty")) if mode == "summary" else {"total_qty": None}
    )
    aggregates = {
        "count": total,
        "total_qty": _dec(line_qty.get("total_qty") or 0),
        "from": _iso(date_from),
        "to": _iso(date_to),
    }
    if mode == "summary":
        return _result(rows=[], total_count=total, aggregates=aggregates, truncated=False)

    page_obj, meta = page_slice(
        qs, page=filters.get("page"), limit=filters.get("limit") or 20, max_limit=80,
    )
    rows = [_production_list_row(e) for e in page_obj]
    return _result(
        rows=rows,
        total_count=meta["count"],
        aggregates=aggregates,
        truncated=meta["count"] > len(rows),
        page=meta["page"],
        limit=meta["limit"],
        extra={"next_doc_no": ProductionEntry.next_doc_no(), "entries": rows, **meta},
    )


def production_entry_detail(user, filters: dict, *, mode: str = "rows") -> dict:
    from core.mobile_ops import _load_production, _production_detail_payload

    if not has_access(user, "production"):
        _deny()
    e = _load_production(filters["pk"])
    if e is None:
        raise QueryError("No such production entry.", status=404)
    payload = _production_detail_payload(e)
    lines = payload.get("lines") or []
    flat_lines = []
    for ln in lines:
        flat_lines.append({
            "id": ln.get("id"),
            "product_id": ln.get("product_id"),
            "name": ln.get("name"),
            "qty": ln.get("qty"),
            "unit": ln.get("unit"),
            "remarks": ln.get("remarks"),
            "posted": ln.get("posted"),
            "bom_count": len(ln.get("bom") or []),
        })
    aggregates = {
        "id": payload.get("id"),
        "doc_no": payload.get("doc_no"),
        "entry_date": payload.get("entry_date"),
        "line_count": len(flat_lines),
        "remarks": payload.get("remarks") or "",
    }
    if mode == "summary":
        return _result(rows=[], total_count=1, aggregates=aggregates, truncated=False)
    return _result(
        rows=flat_lines,
        total_count=len(flat_lines),
        aggregates=aggregates,
        truncated=False,
        extra={"detail": {k: v for k, v in payload.items() if k != "lines"}},
    )


# —— bills ——

def mobile_bills(user, filters: dict, *, mode: str = "rows") -> dict:
    from core.mobile_ops import _bill_row

    if not has_any(user, "bills", "report.sales"):
        _deny()
    qs = Bill.objects.select_related("party").prefetch_related("lines__product__unit")
    qs, date_from, date_to = apply_date(qs, filters, "bill_date")
    q = str(filters.get("q") or "").strip()
    if q:
        qs = qs.filter(Q(bill_no__icontains=q) | Q(party__name__icontains=q))
    kind = str(filters.get("kind") or filters.get("filter") or "all").strip()
    if kind and kind != "all":
        if kind == "export":
            qs = qs.filter(supply_type__in=Bill.EXPORT_SUPPLY)
        else:
            dt = Bill.kind_to_doc_type(kind)
            qs = qs.filter(doc_type=dt)
            if kind == "invoice":
                qs = qs.exclude(supply_type__in=Bill.EXPORT_SUPPLY)
    party_id = filters.get("party_id") or filters.get("party") or filters.get("customer")
    if party_id:
        qs = qs.filter(party_id=int(party_id))
    total = qs.count()
    money = qs.aggregate(grand=Sum("grand_total"))
    aggregates = {
        "count": total,
        "grand_total": _dec(money.get("grand") or 0),
        "from": _iso(date_from),
        "to": _iso(date_to),
    }
    if mode == "summary":
        return _result(rows=[], total_count=total, aggregates=aggregates, truncated=False)
    page_obj, meta = page_slice(
        qs, page=filters.get("page"), limit=filters.get("limit") or 20, max_limit=80,
    )
    rows = [_bill_row(b) for b in page_obj]
    return _result(
        rows=rows, total_count=meta["count"], aggregates=aggregates,
        truncated=meta["count"] > len(rows), page=meta["page"], limit=meta["limit"],
        extra={"bills": rows, **meta},
    )


def mobile_bill_detail(user, filters: dict, *, mode: str = "rows") -> dict:
    from core.mobile_ops import _bill_row

    if not has_any(user, "bills", "report.sales"):
        _deny()
    bill = (
        Bill.objects.filter(pk=filters["pk"])
        .select_related("party", "dispatch")
        .prefetch_related("lines__product__unit", "charges")
        .first()
    )
    if bill is None:
        raise QueryError("No such invoice.", status=404)
    lines = []
    for ln in bill.lines.all():
        lines.append({
            "id": ln.pk,
            "product_id": ln.product_id,
            "name": ln.description or (ln.product.name if ln.product_id else ""),
            "qty": _dec(ln.units),
            "unit": ln.unit_label or (ln.product.unit.code if ln.product_id and ln.product.unit_id else ""),
            "rate": _dec(ln.rate),
            "total": _inr(ln.total_with_tax),
        })
    header = _bill_row(bill)
    aggregates = {
        **{k: header.get(k) for k in ("id", "no", "date", "party", "kind", "total")},
        "line_count": len(lines),
        "grand_total": _inr(bill.grand_total),
    }
    if mode == "summary":
        return _result(rows=[], total_count=1, aggregates=aggregates, truncated=False)
    return _result(rows=lines, total_count=len(lines), aggregates=aggregates, truncated=False)


# —— purchases ——

def mobile_purchases(user, filters: dict, *, mode: str = "rows") -> dict:
    from core.mobile_ops import _purchase_row

    if not has_any(user, "purchases", "report.purchase"):
        _deny()
    qs = Purchase.objects.select_related("party")
    qs, date_from, date_to = apply_date(qs, filters, "purchase_date")
    q = str(filters.get("q") or "").strip()
    if q:
        qs = qs.filter(Q(purchase_no__icontains=q) | Q(party__name__icontains=q))
    party_id = filters.get("party_id") or filters.get("supplier") or filters.get("party")
    if party_id:
        qs = qs.filter(party_id=int(party_id))
    total = qs.count()
    money = qs.aggregate(grand=Sum("grand_total"))
    aggregates = {
        "count": total,
        "grand_total": _dec(money.get("grand") or 0),
        "from": _iso(date_from),
        "to": _iso(date_to),
    }
    if mode == "summary":
        return _result(rows=[], total_count=total, aggregates=aggregates, truncated=False)
    page_obj, meta = page_slice(
        qs, page=filters.get("page"), limit=filters.get("limit") or 20, max_limit=80,
    )
    rows = [_purchase_row(p) for p in page_obj]
    return _result(
        rows=rows, total_count=meta["count"], aggregates=aggregates,
        truncated=meta["count"] > len(rows), page=meta["page"], limit=meta["limit"],
        extra={"purchases": rows, **meta},
    )


def mobile_purchase_detail(user, filters: dict, *, mode: str = "rows") -> dict:
    from core.mobile_ops import _purchase_row

    if not has_any(user, "purchases", "report.purchase"):
        _deny()
    obj = (
        Purchase.objects.filter(pk=filters["pk"])
        .select_related("party")
        .prefetch_related("lines__product__unit")
        .first()
    )
    if obj is None:
        raise QueryError("No such purchase.", status=404)
    lines = [{
        "id": ln.pk,
        "product_id": ln.product_id,
        "name": ln.description or (ln.product.name if ln.product_id else ""),
        "qty": _dec(ln.qty),
        "unit": ln.product.unit.code if ln.product_id and ln.product.unit_id else "",
        "rate": _dec(ln.rate),
        "total": _inr(ln.amount),
    } for ln in obj.lines.all()]
    header = _purchase_row(obj)
    aggregates = {
        **{k: header.get(k) for k in ("id", "no", "date", "party", "kind", "total")},
        "line_count": len(lines),
        "grand_total": _inr(obj.grand_total),
    }
    if mode == "summary":
        return _result(rows=[], total_count=1, aggregates=aggregates, truncated=False)
    return _result(rows=lines, total_count=len(lines), aggregates=aggregates, truncated=False)


# —— stock ——

def mobile_stock(user, filters: dict, *, mode: str = "rows") -> dict:
    from core.mobile import _product_ids

    threshold = CompanyProfile.get().low_stock_threshold or ZERO
    products = list(
        Product.objects.filter(is_active=True).select_related("unit", "category").order_by("name")[:400]
    )
    ids = [p.pk for p in products]
    reserved_map = Booking.reserved_qty_map(ids)
    incoming = {
        r["product_id"]: r["q"] or ZERO
        for r in BookingLine.objects.filter(
            product_id__in=ids,
            booking__status__in=Booking.COMMITTED_STATUSES,
            booking__kind=Booking.Kind.PURCHASE,
        ).values("product_id").annotate(q=Sum("qty"))
    }
    drawn_in = {
        r["booking_line__product_id"]: r["q"] or ZERO
        for r in PurchaseLine.objects.filter(
            booking_line__product_id__in=ids,
            booking_line__booking__status__in=Booking.COMMITTED_STATUSES,
            booking_line__booking__kind=Booking.Kind.PURCHASE,
        ).exclude(
            purchase__doc_type__in=Purchase.BOOKING_FREE_TYPES,
        ).values("booking_line__product_id").annotate(q=Sum("qty"))
    }
    q = str(filters.get("q") or "").strip().lower()
    want_low = str(filters.get("filter") or "") == "low"
    raw_ids = set(_product_ids(ProductCategory.GoodsType.RAW_MATERIAL))
    items = []
    raw_n = fin_n = 0
    raw_val = fin_val = ZERO
    for p in products:
        if q and q not in p.name.lower() and q not in (p.code or "").lower():
            continue
        qty = p.cached_stock if p.cached_stock is not None else ZERO
        if want_low and not (threshold > 0 and qty < threshold):
            continue
        unit = p.unit.code if p.unit_id else "NOS"
        is_raw = p.pk in raw_ids
        rate = costing.average_raw_cost(p) if is_raw else (p.sale_rate or ZERO)
        if not is_raw and rate == 0:
            rate = costing.unit_cost(p)
        value = qty * rate
        res = reserved_map.get(p.pk, ZERO)
        inc = (incoming.get(p.pk, ZERO) - drawn_in.get(p.pk, ZERO))
        if inc < 0:
            inc = ZERO
        avail = qty - res
        if avail < 0:
            avail = ZERO
        status = "Low Stock" if threshold > 0 and qty < threshold else "Healthy"
        row = {
            "id": p.pk,
            "name": p.name,
            "code": p.code or "",
            "kind": "raw" if is_raw else "finished",
            "qty": _dec(qty),
            "reserved": _dec(res),
            "available": _dec(avail),
            "incoming": _dec(inc),
            "unit": unit,
            "value": _inr(value),
            "status": status,
        }
        items.append(row)
        if is_raw:
            raw_n += 1
            raw_val += value
        else:
            fin_n += 1
            fin_val += value
    aggregates = {
        "count": len(items),
        "raw_count": raw_n,
        "finished_count": fin_n,
        "raw_value": _inr(raw_val),
        "finished_value": _inr(fin_val),
        "threshold": _dec(threshold) if threshold else "",
    }
    if mode == "summary":
        return _result(rows=[], total_count=len(items), aggregates=aggregates, truncated=False)

    # paginate in-memory
    try:
        page = max(1, int(filters.get("page") or 1))
    except (TypeError, ValueError):
        page = 1
    try:
        limit = min(max(1, int(filters.get("limit") or 20)), 80)
    except (TypeError, ValueError):
        limit = 20
    start = (page - 1) * limit
    slice_rows = items[start:start + limit]
    return _result(
        rows=slice_rows,
        total_count=len(items),
        aggregates=aggregates,
        truncated=len(items) > len(slice_rows),
        page=page,
        limit=limit,
        extra={"items": slice_rows, "raw": [r for r in slice_rows if r["kind"] == "raw"],
               "finished": [r for r in slice_rows if r["kind"] == "finished"]},
    )


def mobile_stock_detail(user, filters: dict, *, mode: str = "rows") -> dict:
    from core.mobile import _reason_totals, _dec as mdec, _inr as minr

    product = Product.objects.filter(pk=filters["pk"], is_active=True).select_related("unit", "category").first()
    if product is None:
        raise QueryError("No such product.", status=404)
    today = timezone.localdate()
    day = filters.get("date") or filters.get("from") or today
    reasons = _reason_totals([product.pk], day)
    recent = list(
        StockLedger.objects.filter(product=product)
        .exclude(stock_reports.cancelled_dispatch_q())
        .select_related("created_by")[:12]
    )
    unit = product.unit.code if product.unit_id else "NOS"
    qty = product.on_hand
    reserved = Booking.reserved_qty_map([product.pk]).get(product.pk, ZERO)
    avail = qty - reserved
    if avail < 0:
        avail = ZERO
    aggregates = {
        "id": product.pk,
        "name": product.name,
        "code": product.code or "",
        "qty": _dec(qty),
        "available": _dec(avail),
        "unit": unit,
        "day": day.isoformat() if hasattr(day, "isoformat") else str(day),
    }
    rows = [{
        "date": (r.created_at.date().isoformat() if r.created_at else ""),
        "reason": r.reason or "",
        "qty": _dec(r.delta_units),
        "by": (r.created_by.get_username() if r.created_by_id else ""),
    } for r in recent]
    if mode == "summary":
        return _result(rows=[], total_count=1, aggregates=aggregates, truncated=False)
    return _result(rows=rows, total_count=len(rows), aggregates=aggregates, truncated=False)


# —— parties ——

def mobile_parties(user, filters: dict, *, mode: str = "rows") -> dict:
    from core.mobile_ops import _party_row

    kind = str(filters.get("type") or "customer").strip()
    if kind not in ("customer", "supplier"):
        kind = "customer"
    feat = "customers" if kind == "customer" else "suppliers"
    ledger = "report.customer_ledger" if kind == "customer" else "report.supplier_ledger"
    if not has_any(user, feat, ledger):
        _deny()
    qs = Party.objects.all()
    if kind == "customer":
        qs = qs.filter(party_type__in=["customer", "both"])
    else:
        qs = qs.filter(party_type__in=["supplier", "both"])
    q = str(filters.get("q") or "").strip()
    if q:
        qs = qs.filter(
            Q(name__icontains=q) | Q(code__icontains=q) | Q(city__icontains=q)
            | Q(phone__icontains=q) | Q(mobile__icontains=q) | Q(gstin__icontains=q)
        )
    status_f = str(filters.get("filter") or "all").strip()
    if status_f == "inactive":
        qs = qs.filter(is_active=False)
    elif status_f == "active":
        qs = qs.filter(is_active=True)
    if status_f == "outstanding":
        if kind == "customer":
            qs = qs.filter(cached_balance__gt=0)
        else:
            qs = qs.filter(cached_balance__lt=0)
        parties = list(qs[:300])
        rows = [_party_row(p, balance=p.cached_balance) for p in parties]
        # flatten for TOON
        flat = [{
            "id": r["id"], "name": r["name"], "code": r["code"], "city": r["city"],
            "phone": r["phone"], "type": r["type"], "balance_raw": r["balance_raw"],
            "side": r["side"], "status": r["status"],
        } for r in rows]
        aggregates = {"count": len(flat), "type": kind, "filter": status_f}
        if mode == "summary":
            return _result(rows=[], total_count=len(flat), aggregates=aggregates, truncated=False)
        return _result(rows=flat, total_count=len(flat), aggregates=aggregates, truncated=False,
                       extra={"parties": rows, "type": kind})

    total = qs.count()
    aggregates = {"count": total, "type": kind, "filter": status_f}
    if mode == "summary":
        return _result(rows=[], total_count=total, aggregates=aggregates, truncated=False)
    page_obj, meta = page_slice(
        qs, page=filters.get("page"), limit=filters.get("limit") or 20, max_limit=80,
    )
    rows = [_party_row(p, balance=p.cached_balance) for p in page_obj]
    flat = [{
        "id": r["id"], "name": r["name"], "code": r["code"], "city": r["city"],
        "phone": r["phone"], "type": r["type"], "balance_raw": r["balance_raw"],
        "side": r["side"], "status": r["status"],
    } for r in rows]
    return _result(
        rows=flat, total_count=meta["count"], aggregates=aggregates,
        truncated=meta["count"] > len(flat), page=meta["page"], limit=meta["limit"],
        extra={"parties": rows, "type": kind, **meta},
    )


def mobile_party(user, filters: dict, *, mode: str = "rows") -> dict:
    from core.mobile_ops import _can_party

    party = Party.objects.filter(pk=filters["pk"]).first()
    if party is None:
        raise QueryError("No such party.", status=404)
    if not _can_party(user, party):
        _deny()
    bal = party.cached_balance
    side = "Dr" if bal > 0 else ("Cr" if bal < 0 else "")
    aggregates = {
        "id": party.pk,
        "name": party.name,
        "code": party.code or "",
        "type": party.party_type,
        "city": party.city or "",
        "phone": party.phone or party.mobile or "",
        "gstin": party.gstin or "",
        "balance_raw": str(bal),
        "side": side,
        "is_active": party.is_active,
    }
    return _result(rows=[], total_count=1, aggregates=aggregates, truncated=False)


def mobile_party_ledger(user, filters: dict, *, mode: str = "rows") -> dict:
    from core.mobile_ops import _can_party, _inr as ops_inr

    party = Party.objects.filter(pk=filters["pk"]).first()
    if party is None:
        raise QueryError("No such party.", status=404)
    if not _can_party(user, party):
        _deny()
    date_from = filters.get("from")
    date_to = filters.get("to")
    if filters.get("date") and not date_from and not date_to:
        date_from = date_to = filters["date"]
    # Invalid dates already rejected by validate_filters (FilterError).
    try:
        page = max(1, int(filters.get("page") or 1))
    except (TypeError, ValueError):
        page = 1
    try:
        limit = int(filters.get("limit") or 40)
    except (TypeError, ValueError):
        limit = 40
    limit = min(max(1, limit), 80)
    count = party.ledger_row_count(date_from=date_from, date_to=date_to)
    pages = max(1, (count + limit - 1) // limit) if count else 1
    if page > pages:
        page = pages
    aggregates = {
        "count": count,
        "party_id": party.pk,
        "party": party.name,
        "from": _iso(date_from),
        "to": _iso(date_to),
        "pages": pages,
    }
    if mode == "summary":
        return _result(rows=[], total_count=count, aggregates=aggregates, truncated=False)
    offset = (page - 1) * limit
    rows_raw = party.ledger_rows(
        date_from=date_from, date_to=date_to, limit=limit, offset=offset,
    )
    out = []
    for r in rows_raw:
        obj = r.get("obj")
        route = ""
        if obj is not None:
            name = obj.__class__.__name__
            if name == "Bill":
                route = f"/sales/{obj.pk}"
            elif name == "Purchase":
                route = f"/purchases/{obj.pk}"
            elif name == "PartyVoucher":
                route = (
                    f"/receipts/{obj.pk}"
                    if obj.voucher_type == PartyVoucher.Type.RECEIPT
                    else f"/payments/{obj.pk}"
                )
        out.append({
            "date": r["date"].strftime("%d %b %Y") if r.get("date") else "",
            "particular": r.get("particular") or "",
            "debit": ops_inr(r.get("debit") or 0) if r.get("debit") else "",
            "credit": ops_inr(r.get("credit") or 0) if r.get("credit") else "",
            "debit_raw": str(r.get("debit") or 0),
            "credit_raw": str(r.get("credit") or 0),
            "balance": ops_inr(abs(r.get("balance") or 0)),
            "side": "Dr" if (r.get("balance") or 0) > 0 else ("Cr" if (r.get("balance") or 0) < 0 else ""),
            "route": route,
        })
    return _result(
        rows=out, total_count=count, aggregates=aggregates,
        truncated=count > len(out), page=page, limit=limit,
        extra={
            "id": party.pk,
            "rows": out,
            "page": page,
            "pages": pages,
            "count": count,
            "has_next": page < pages,
            "has_prev": page > 1,
            "limit": limit,
        },
    )


def mobile_party_bills(user, filters: dict, *, mode: str = "rows") -> dict:
    from core.mobile_ops import _bill_row, _can_party

    party = Party.objects.filter(pk=filters["pk"]).first()
    if party is None:
        raise QueryError("No such party.", status=404)
    if not _can_party(user, party):
        _deny()
    qs = Bill.objects.filter(party=party).select_related("party")
    total = qs.count()
    aggregates = {"count": total, "party_id": party.pk, "party": party.name}
    if mode == "summary":
        return _result(rows=[], total_count=total, aggregates=aggregates, truncated=False)
    page_obj, meta = page_slice(
        qs, page=filters.get("page"), limit=filters.get("limit") or 20, default=20, max_limit=80,
    )
    rows = [_bill_row(b) for b in page_obj]
    return _result(
        rows=rows, total_count=meta["count"], aggregates=aggregates,
        truncated=meta["count"] > len(rows), page=meta["page"], limit=meta["limit"],
        extra={"bills": rows, **meta},
    )


# —— bookings ——

# Chat says "open"; DB does not. Standing = confirmed + partial (dashboard pending_bookings).
BOOKING_OPEN_ALIASES = frozenset({"open", "pending", "standing"})
BOOKING_CLOSED_ALIASES = frozenset({"closed", "complete", "completed", "done"})
BOOKING_STANDING_KEYS = BOOKING_OPEN_ALIASES | {
    Booking.Status.CONFIRMED,
    Booking.Status.PARTIAL,
}


def _booking_status_filter(qs, status_f: str):
    s = str(status_f or "").strip().lower()
    if not s:
        return qs, ""
    if s in BOOKING_OPEN_ALIASES:
        return qs.filter(status__in=Booking.COMMITTED_STATUSES), "open"
    if s in BOOKING_CLOSED_ALIASES:
        return qs.filter(
            status__in=(Booking.Status.FULFILLED, Booking.Status.CANCELLED),
        ), "closed"
    if s in Booking.Status.values:
        return qs.filter(status=s), s
    raise QueryError(
        f"Unknown booking status {status_f!r}. Use open (confirmed+partial), "
        "closed, draft, confirmed, partial, fulfilled, cancelled."
    )


def mobile_bookings(user, filters: dict, *, mode: str = "rows") -> dict:
    if not has_access(user, "bookings"):
        _deny()
    status_f = str(filters.get("status") or "").strip().lower()
    # Standing orders are current position. Silent 90-day booking_date window
    # hides older confirmed/partial rows and made chat claim "no open bookings".
    if status_f in BOOKING_STANDING_KEYS and filters.get("_default_window"):
        filters = dict(filters)
        for k in ("from", "to", "date", "_default_window"):
            filters.pop(k, None)
    qs = Booking.objects.select_related("party").prefetch_related("lines__product")
    qs, date_from, date_to = apply_date(qs, filters, "booking_date", default_days=None)
    q = str(filters.get("q") or "").strip()
    if q:
        qs = qs.filter(Q(booking_no__icontains=q) | Q(party__name__icontains=q))
    qs, applied_status = _booking_status_filter(qs, status_f)
    total = qs.count()
    status_counts = {
        row["status"]: row["n"]
        for row in qs.values("status").annotate(n=Count("pk"))
    }
    open_count = Booking.objects.filter(status__in=Booking.COMMITTED_STATUSES).count()
    aggregates = {
        "count": total,
        "from": _iso(date_from) or "all",
        "to": _iso(date_to) or "all",
        "open_count": open_count,
        "open_means": "confirmed+partial standing (not date-windowed)",
        "window_confirmed": status_counts.get(Booking.Status.CONFIRMED, 0),
        "window_partial": status_counts.get(Booking.Status.PARTIAL, 0),
        "window_fulfilled": status_counts.get(Booking.Status.FULFILLED, 0),
        "window_cancelled": status_counts.get(Booking.Status.CANCELLED, 0),
        "window_draft": status_counts.get(Booking.Status.DRAFT, 0),
        "status_filter": applied_status or "all",
    }
    if mode == "summary":
        return _result(rows=[], total_count=total, aggregates=aggregates, truncated=False)
    page_obj, meta = page_slice(
        qs, page=filters.get("page"), limit=filters.get("limit") or 20, max_limit=80,
    )
    rows = []
    for b in page_obj:
        first = b.lines.first()
        rows.append({
            "id": b.pk,
            "no": b.booking_no,
            "party": b.party.name,
            "party_id": b.party_id,
            "status": b.status,
            "kind": b.kind,
            "date": b.booking_date.strftime("%d %b %Y") if b.booking_date else "",
            "product": first.product.name if first else "",
            "qty": _dec(first.qty) if first else "0",
        })
    return _result(
        rows=rows, total_count=meta["count"], aggregates=aggregates,
        truncated=meta["count"] > len(rows), page=meta["page"], limit=meta["limit"],
        extra={"bookings": rows, **meta},
    )


def mobile_booking_detail(user, filters: dict, *, mode: str = "rows") -> dict:
    from core.api import _booking_payload

    if not has_access(user, "bookings"):
        _deny()
    booking = (
        Booking.objects.filter(pk=filters["pk"])
        .select_related("party")
        .prefetch_related("lines__product")
        .first()
    )
    if booking is None:
        raise QueryError("No such booking.", status=404)
    payload = _booking_payload(booking)
    lines = []
    for ln in booking.lines.all():
        lines.append({
            "id": ln.pk,
            "product_id": ln.product_id,
            "name": ln.product.name if ln.product_id else "",
            "qty": _dec(ln.qty),
            "rate": _inr(ln.booked_rate),
        })
    aggregates = {
        "id": booking.pk,
        "booking_no": booking.booking_no,
        "status": booking.status,
        "party": booking.party.name if booking.party_id else "",
        "line_count": len(lines),
    }
    if mode == "summary":
        return _result(rows=[], total_count=1, aggregates=aggregates, truncated=False)
    return _result(rows=lines, total_count=len(lines), aggregates=aggregates, truncated=False)


# —— vouchers ——

def mobile_vouchers(user, filters: dict, *, mode: str = "rows") -> dict:
    vtype = str(filters.get("vtype") or "receipt").strip()
    if vtype not in ("receipt", "payment"):
        vtype = "receipt"
    feat = "receipts" if vtype == "receipt" else "payments"
    if not has_access(user, feat):
        _deny()
    qs = PartyVoucher.objects.filter(voucher_type=vtype).select_related("party")
    qs, date_from, date_to = apply_date(qs, filters, "voucher_date")
    q = str(filters.get("q") or "").strip()
    if q:
        qs = qs.filter(Q(voucher_no__icontains=q) | Q(party__name__icontains=q))
    total = qs.count()
    money = qs.aggregate(amt=Sum("amount"))
    aggregates = {
        "count": total,
        "vtype": vtype,
        "total_amount": _dec(money.get("amt") or 0),
        "from": _iso(date_from),
        "to": _iso(date_to),
    }
    if mode == "summary":
        return _result(rows=[], total_count=total, aggregates=aggregates, truncated=False)
    page_obj, meta = page_slice(
        qs, page=filters.get("page"), limit=filters.get("limit") or 20, max_limit=80,
    )
    rows = [{
        "id": v.pk,
        "no": v.voucher_no,
        "date": v.voucher_date.strftime("%d %b %Y") if v.voucher_date else "",
        "party": v.party.name if v.party_id else "",
        "party_id": v.party_id,
        "amount": _inr(v.amount),
        "mode": v.deposit,
    } for v in page_obj]
    return _result(
        rows=rows, total_count=meta["count"], aggregates=aggregates,
        truncated=meta["count"] > len(rows), page=meta["page"], limit=meta["limit"],
        extra={"vouchers": rows, "vtype": vtype, **meta},
    )


def mobile_voucher_detail(user, filters: dict, *, mode: str = "rows") -> dict:
    v = PartyVoucher.objects.filter(pk=filters["pk"]).select_related("party").first()
    if v is None:
        raise QueryError("No such voucher.", status=404)
    feat = "receipts" if v.voucher_type == PartyVoucher.Type.RECEIPT else "payments"
    if not has_access(user, feat):
        _deny()
    aggregates = {
        "id": v.pk,
        "no": v.voucher_no,
        "vtype": v.voucher_type,
        "date": v.voucher_date.isoformat() if v.voucher_date else "",
        "party": v.party.name if v.party_id else "",
        "party_id": v.party_id,
        "amount": _inr(v.amount),
        "deposit": v.deposit,
        "reference": v.reference or "",
        "against": v.against or "",
        "note": v.note or "",
    }
    return _result(rows=[], total_count=1, aggregates=aggregates, truncated=False)


# —— dispatches ——

def mobile_dispatches(user, filters: dict, *, mode: str = "rows") -> dict:
    from core.mobile import _dispatch_row

    today = timezone.localdate()
    filt = str(filters.get("filter") or "all").strip()
    q = str(filters.get("q") or "").strip()
    qs = Dispatch.objects.select_related("party").prefetch_related("lines__product__unit", "bill")
    if filt == "pending":
        qs = qs.filter(status=Dispatch.Status.PUBLISHED, gated_at__isnull=True)
    elif filt == "unbilled":
        qs = qs.filter(bill__isnull=True).exclude(status=Dispatch.Status.CANCELLED)
    elif filt == "today":
        qs = qs.filter(
            Q(gated_at__date=today) | Q(created_at__date=today) | Q(
                status=Dispatch.Status.PUBLISHED, gated_at__isnull=True,
            )
        ).exclude(status=Dispatch.Status.CANCELLED)
    else:
        qs = qs.exclude(status=Dispatch.Status.CANCELLED)
    if q:
        qs = qs.filter(Q(slip_no__icontains=q) | Q(party__name__icontains=q) | Q(vehicle_number__icontains=q))
    qs = qs.distinct()
    # Match mobile hard cap of 80 before materializing for summary count of visible set
    capped = list(qs[:80])
    aggregates = {"count": len(capped), "filter": filt}
    if mode == "summary":
        return _result(rows=[], total_count=len(capped), aggregates=aggregates, truncated=False)
    rows = [_dispatch_row(d) for d in capped]
    flat = [{
        "id": r.get("id"),
        "slip_no": r.get("slip_no"),
        "party": r.get("party"),
        "product": r.get("product"),
        "quantity": r.get("quantity"),
        "vehicle": r.get("vehicle"),
        "status": r.get("status"),
        "billed": r.get("billed"),
    } for r in rows]
    return _result(
        rows=flat, total_count=len(flat), aggregates=aggregates, truncated=False,
        extra={"dispatches": rows, "filter": filt},
    )


def mobile_dispatch_detail(user, filters: dict, *, mode: str = "rows") -> dict:
    from core.api import _dispatch_payload
    from core.mobile import _dispatch_status

    dispatch = (
        Dispatch.objects.filter(pk=filters["pk"])
        .select_related("party", "gated_by")
        .prefetch_related("lines__product__unit")
        .first()
    )
    if dispatch is None:
        raise QueryError("Unknown slip.", status=404)
    payload = _dispatch_payload(dispatch)
    payload["mobile_status"] = _dispatch_status(dispatch)
    lines = []
    for ln in dispatch.lines.all():
        lines.append({
            "id": ln.pk,
            "product_id": ln.product_id,
            "name": ln.product.name if ln.product_id else "",
            "qty": _dec(ln.qty),
            "unit": ln.product.unit.code if ln.product_id and ln.product.unit_id else "",
        })
    aggregates = {
        "id": dispatch.pk,
        "slip_no": dispatch.slip_no,
        "party": dispatch.party.name if dispatch.party_id else "",
        "status": payload.get("mobile_status") or dispatch.status,
        "line_count": len(lines),
    }
    if mode == "summary":
        return _result(rows=[], total_count=1, aggregates=aggregates, truncated=False)
    return _result(rows=lines, total_count=len(lines), aggregates=aggregates, truncated=False)


# —— expenses ——

def mobile_expenses(user, filters: dict, *, mode: str = "rows") -> dict:
    if not has_any(user, "expenses", "electricity", "employees", "sales_persons", "report.expenses"):
        _deny()
    kind = str(filters.get("kind") or "").strip()
    today = timezone.localdate()
    if not kind:
        kpis = expense.dashboard_kpis(today)
        aggregates = {
            "today": _inr(kpis["total_today"]),
            "month": _inr(kpis["total_month"]),
            "pending": _inr(kpis["pending"]),
            "overdue": _inr(kpis["overdue"]),
            "electricity": _inr(kpis["electricity"]),
            "salary": _inr(kpis["salary"]),
            "dihadi": _inr(kpis["dihadi"]),
            "commission": _inr(kpis["commission"]),
        }
        return _result(rows=[], total_count=0, aggregates=aggregates, truncated=False)

    if kind == "electricity":
        if not has_access(user, "electricity"):
            _deny()
        qs, _, _ = apply_date(ElectricityBill.objects.all(), filters, "bill_date")
        row_fn = lambda r: {
            "id": r.pk, "no": r.bill_no, "period": r.provider or "",
            "amount": _inr(r.bill_amount), "status": r.get_payment_status_display(),
        }
    elif kind in ("salary", "dihadi"):
        if not has_access(user, "employees"):
            _deny()
        qs = SalaryEntry.objects.select_related("employee")
        qs = qs.filter(kind=SalaryEntry.Kind.DIHADI if kind == "dihadi" else SalaryEntry.Kind.MONTHLY)
        qs, _, _ = apply_date(qs, filters, "period_start")
        row_fn = lambda r: {
            "id": r.pk,
            "name": r.employee.name if r.employee_id else "",
            "amount": _inr(getattr(r, "net_salary", None) or getattr(r, "amount", 0)),
            "status": r.get_payment_status_display(),
        }
    elif kind == "commission":
        if not has_access(user, "sales_persons"):
            _deny()
        qs, _, _ = apply_date(
            CommissionEntry.objects.select_related("salesperson"), filters, "sale_date",
        )
        row_fn = lambda r: {
            "id": r.pk,
            "name": r.salesperson.name if r.salesperson_id else "",
            "amount": _inr(r.commission_amount),
            "status": r.get_payment_status_display(),
        }
    elif kind == "other":
        if not has_access(user, "expenses"):
            _deny()
        qs, _, _ = apply_date(OtherExpense.objects.all(), filters, "expense_date")
        row_fn = lambda r: {
            "id": r.pk,
            "name": r.detail or r.expense_no,
            "amount": _inr(r.amount),
            "status": r.get_payment_status_display() if hasattr(r, "get_payment_status_display") else "",
        }
    else:
        raise QueryError("Unknown expense kind.", status=422)

    total = qs.count()
    aggregates = {"count": total, "kind": kind}
    if mode == "summary":
        return _result(rows=[], total_count=total, aggregates=aggregates, truncated=False)
    page_obj, meta = page_slice(
        qs, page=filters.get("page"), limit=filters.get("limit") or 20, max_limit=80,
    )
    rows = [row_fn(r) for r in page_obj]
    return _result(
        rows=rows, total_count=meta["count"], aggregates=aggregates,
        truncated=meta["count"] > len(rows), page=meta["page"], limit=meta["limit"],
        extra={"kind": kind, **meta},
    )


# —— products ——

def mobile_products(user, filters: dict, *, mode: str = "rows") -> dict:
    from core.mobile_ops import _incoming_map, _product_row

    if not has_any(user, "products", "report.stock", "dashboard"):
        _deny()
    qs = Product.objects.filter().select_related("unit", "category")
    q = str(filters.get("q") or "").strip()
    if q:
        qs = qs.filter(Q(name__icontains=q) | Q(code__icontains=q) | Q(hsn_code__icontains=q))
    goods = str(filters.get("goods") or "").strip()
    if goods == "raw":
        qs = qs.filter(Product.goods_type_q(ProductCategory.GoodsType.RAW_MATERIAL))
    elif goods == "finished":
        qs = qs.filter(Product.goods_type_q(ProductCategory.GoodsType.FINISHED_GOODS))
    if str(filters.get("active") or "") == "1":
        qs = qs.filter(is_active=True)
    total = qs.count()
    aggregates = {"count": total, "goods": goods or "all"}
    if mode == "summary":
        return _result(rows=[], total_count=total, aggregates=aggregates, truncated=False)
    page_obj, meta = page_slice(
        qs, page=filters.get("page"), limit=filters.get("limit") or 20, max_limit=80,
    )
    ids = [p.pk for p in page_obj]
    totals = {p.pk: (p.cached_stock if p.cached_stock is not None else ZERO) for p in page_obj}
    reserved = Booking.reserved_qty_map(ids)
    incoming = _incoming_map(ids)
    threshold = CompanyProfile.get().low_stock_threshold or ZERO
    full = [_product_row(p, totals, reserved, incoming, threshold) for p in page_obj]
    rows = [{
        "id": r["id"], "name": r["name"], "code": r.get("code") or "",
        "qty": r.get("qty"), "unit": r.get("unit"), "sale_rate": r.get("sale_rate"),
        "category": r.get("category") or "",
    } for r in full]
    return _result(
        rows=rows, total_count=meta["count"], aggregates=aggregates,
        truncated=meta["count"] > len(rows), page=meta["page"], limit=meta["limit"],
        extra={"products": full, **meta},
    )


def mobile_product_detail(user, filters: dict, *, mode: str = "rows") -> dict:
    from core.mobile_ops import _incoming_map, _product_row

    if not has_any(user, "products", "report.stock", "dashboard", "gate"):
        _deny()
    product = Product.objects.filter(pk=filters["pk"]).select_related("unit", "category").first()
    if product is None:
        raise QueryError("No such product.", status=404)
    totals = {product.pk: (product.cached_stock if product.cached_stock is not None else ZERO)}
    reserved = Booking.reserved_qty_map([product.pk])
    incoming = _incoming_map([product.pk])
    threshold = CompanyProfile.get().low_stock_threshold or ZERO
    row = _product_row(product, totals, reserved, incoming, threshold)
    aggregates = {
        "id": row["id"],
        "name": row["name"],
        "code": row.get("code") or "",
        "qty": row.get("qty"),
        "unit": row.get("unit"),
        "sale_rate": row.get("sale_rate"),
        "category": row.get("category") or "",
    }
    return _result(rows=[], total_count=1, aggregates=aggregates, truncated=False)


# —— desktop stock movement reports (chat engine; HTML views unchanged) ——

STOCK_LEDGER_MAX_DAYS = 90
STOCK_DAY_BOOK_MAX_DAYS = 14


def _stock_report_access(user) -> None:
    if not has_any(user, "products", "report.stock", "report.stock_ledger", "dashboard"):
        _deny()


def _party_text(party) -> str:
    if party in (None, ""):
        return ""
    return getattr(party, "name", None) or str(party)


def _require_window(filters: dict, *, max_days: int):
    date_from, date_to = doc_window(filters, default_days=None)
    if date_from is None or date_to is None:
        raise QueryError("Need from and to (YYYY-MM-DD).")
    span = (date_to - date_from).days
    if span > max_days:
        raise QueryError(
            f"Date window too wide ({span} days; max {max_days}). Narrow from/to."
        )
    return date_from, date_to


def stock_ledger(user, filters: dict, *, mode: str = "rows") -> dict:
    _stock_report_access(user)
    pid = filters.get("product_id") or filters.get("pk")
    if not pid:
        raise QueryError("stock_ledger needs product_id.")
    product = Product.objects.filter(pk=pid, is_active=True).select_related("unit").first()
    if product is None:
        raise QueryError("No such product.", status=404)
    date_from, date_to = _require_window(filters, max_days=STOCK_LEDGER_MAX_DAYS)
    data = stock_reports.ledger_for_product(product, date_from, date_to)
    unit = product.unit.code if product.unit_id else "NOS"
    flat = []
    for row in data.get("rows") or []:
        when = row.get("date")
        flat.append({
            "date": _iso(when)[:10] if when else "",
            "doc_no": str(row.get("doc_no") or ""),
            "receipts": _dec(row.get("receipts")),
            "issue": _dec(row.get("issue")),
            "returned": _dec(row.get("returned")),
            "balance": _dec(row.get("balance")),
            "party": _party_text(row.get("party")),
            "reason": str(row.get("reason") or ""),
            "cancelled": bool(row.get("cancelled")),
        })
    aggregates = {
        "product_id": product.pk,
        "name": product.name,
        "code": product.code or "",
        "unit": unit,
        "from": _iso(date_from)[:10],
        "to": _iso(date_to)[:10],
        "opening": _dec(data.get("opening")),
        "total_in": _dec(data.get("total_in")),
        "total_out": _dec(data.get("total_out")),
        "total_returned": _dec(data.get("total_returned")),
        "closing": _dec(data.get("closing")),
        "move_count": len(flat),
    }
    if mode == "summary":
        return _result(rows=[], total_count=len(flat), aggregates=aggregates, truncated=False)
    page_obj, meta = page_slice(
        flat, page=filters.get("page") or 1, limit=filters.get("limit") or 20,
        max_limit=80, default=20,
    )
    slice_rows = list(page_obj)
    return _result(
        rows=slice_rows,
        total_count=len(flat),
        aggregates=aggregates,
        truncated=len(flat) > len(slice_rows),
        page=meta["page"],
        limit=meta["limit"],
    )


def stock_ledger_summary(user, filters):
    return stock_ledger(user, filters, mode="summary")


def stock_day_book(user, filters: dict, *, mode: str = "rows") -> dict:
    _stock_report_access(user)
    date_from, date_to = _require_window(filters, max_days=STOCK_DAY_BOOK_MAX_DAYS)
    data = stock_reports.day_book(
        date_from, date_to,
        category_id=filters.get("category_id"),
        party_id=filters.get("party_id"),
    )
    flat = []
    for row in data.get("rows") or []:
        product = row.get("product")
        when = row.get("date")
        flat.append({
            "date": _iso(when)[:10] if when else "",
            "doc_no": str(row.get("doc_no") or ""),
            "product_id": getattr(product, "pk", None) or 0,
            "product": getattr(product, "name", None) or str(product or ""),
            "receipt": _dec(row.get("receipt")),
            "issue": _dec(row.get("issue")),
            "party": _party_text(row.get("party")),
            "remarks": str(row.get("remarks") or ""),
            "cancelled": bool(row.get("cancelled")),
        })
    aggregates = {
        "from": _iso(date_from)[:10],
        "to": _iso(date_to)[:10],
        "move_count": len(flat),
        "total_in": _dec(data.get("total_in")),
        "total_out": _dec(data.get("total_out")),
    }
    if mode == "summary":
        return _result(rows=[], total_count=len(flat), aggregates=aggregates, truncated=False)
    page_obj, meta = page_slice(
        flat, page=filters.get("page") or 1, limit=filters.get("limit") or 20,
        max_limit=80, default=20,
    )
    slice_rows = list(page_obj)
    return _result(
        rows=slice_rows,
        total_count=len(flat),
        aggregates=aggregates,
        truncated=len(flat) > len(slice_rows),
        page=meta["page"],
        limit=meta["limit"],
    )


def stock_day_book_summary(user, filters):
    return stock_day_book(user, filters, mode="summary")


# —— summary aliases (registry expects separate summary callables) ——

def production_entries_summary(user, filters):
    return production_entries(user, filters, mode="summary")

def mobile_bills_summary(user, filters):
    return mobile_bills(user, filters, mode="summary")

def mobile_purchases_summary(user, filters):
    return mobile_purchases(user, filters, mode="summary")

def mobile_stock_summary(user, filters):
    return mobile_stock(user, filters, mode="summary")

def mobile_parties_summary(user, filters):
    return mobile_parties(user, filters, mode="summary")

def mobile_party_ledger_summary(user, filters):
    return mobile_party_ledger(user, filters, mode="summary")

def mobile_party_bills_summary(user, filters):
    return mobile_party_bills(user, filters, mode="summary")

def mobile_bookings_summary(user, filters):
    return mobile_bookings(user, filters, mode="summary")

def mobile_vouchers_summary(user, filters):
    return mobile_vouchers(user, filters, mode="summary")

def mobile_dispatches_summary(user, filters):
    return mobile_dispatches(user, filters, mode="summary")

def mobile_expenses_summary(user, filters):
    return mobile_expenses(user, filters, mode="summary")

def mobile_products_summary(user, filters):
    return mobile_products(user, filters, mode="summary")
