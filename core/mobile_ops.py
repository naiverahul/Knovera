"""Mobile list/detail/mutation JSON. Wraps existing models — no second ledger."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Q, Sum
from django.utils import timezone
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from . import costing, expense
from .access import granted_keys, has_access, has_any
from .api import _booking_payload
from .inr import inr_compact as _inr
from .mobile import _dec, _dispatch_row, _dispatch_status, _qty_str
from .models import (
    BackupRun,
    Bill,
    BillLine,
    BomLine,
    Booking,
    BookingLine,
    CompanyProfile,
    Dispatch,
    DispatchLine,
    PackingMaterial,
    Party,
    PartyVoucher,
    Product,
    ProductCategory,
    ProductionEntry,
    ProductionEntryLine,
    Purchase,
    PurchaseAccount,
    PurchaseLine,
    Unit,
    UserSession,
)
from .expense_models import (
    CommissionEntry,
    ElectricityBill,
    OtherExpense,
    PaymentStatus,
    SalaryEntry,
)
from .stock_reports import _cached_qty_map

ZERO = Decimal("0")


def _fail(msg, code=400, extra=None):
    body = {"ok": False, "error": str(msg)}
    if extra:
        body.update(extra)
    return Response(body, status=code)


def _pager(request, qs, default=30, max_limit=80):
    try:
        page = max(1, int(request.query_params.get("page") or 1))
    except (TypeError, ValueError):
        page = 1
    try:
        limit = int(request.query_params.get("limit") or default)
    except (TypeError, ValueError):
        limit = default
    limit = min(max(1, limit), max_limit)
    paginator = Paginator(qs, limit)
    page_obj = paginator.get_page(page)
    return page_obj, {
        "page": page_obj.number,
        "pages": paginator.num_pages,
        "count": paginator.count,
        "has_next": page_obj.has_next(),
        "has_prev": page_obj.has_previous(),
        "limit": limit,
    }


def _money_side(bal: Decimal) -> tuple[str, str]:
    if bal > 0:
        return _inr(abs(bal)), "Dr"
    if bal < 0:
        return _inr(abs(bal)), "Cr"
    return _inr(ZERO), ""


def _can_party(user, party: Party) -> bool:
    if party.is_customer and has_any(user, "customers", "report.customer_ledger"):
        return True
    if party.is_supplier and has_any(user, "suppliers", "report.supplier_ledger"):
        return True
    return False


def _party_row(party: Party, *, balance=None) -> dict:
    if balance is None:
        balance = party.current_balance
    money, side = _money_side(bal := balance)
    outstanding = (party.is_customer and bal > 0) or (party.is_supplier and bal < 0)
    return {
        "id": party.pk,
        "name": party.name,
        "code": party.code,
        "city": party.city or "",
        "phone": party.phone or party.mobile or "",
        "gstin": party.gstin or "",
        "type": party.party_type,
        "type_label": party.get_party_type_display(),
        "is_customer": party.is_customer,
        "is_supplier": party.is_supplier,
        "is_active": party.is_active,
        "balance": money,
        "balance_raw": str(bal),
        "side": side,
        "outstanding": outstanding,
        "status": "inactive" if not party.is_active else ("outstanding" if outstanding else "active"),
    }


def _incoming_map(product_ids: list[int]) -> dict:
    pids = list(product_ids)
    if not pids:
        return {}
    booked = {
        r["product_id"]: r["q"] or ZERO
        for r in BookingLine.objects.filter(
            product_id__in=pids,
            booking__status__in=Booking.COMMITTED_STATUSES,
            booking__kind=Booking.Kind.PURCHASE,
        ).values("product_id").annotate(q=Sum("qty"))
    }
    drawn = {
        r["booking_line__product_id"]: r["q"] or ZERO
        for r in PurchaseLine.objects.filter(
            booking_line__product_id__in=pids,
            booking_line__booking__status__in=Booking.COMMITTED_STATUSES,
            booking_line__booking__kind=Booking.Kind.PURCHASE,
        ).exclude(
            purchase__doc_type__in=Purchase.BOOKING_FREE_TYPES,
        ).values("booking_line__product_id").annotate(q=Sum("qty"))
    }
    out = {}
    for pid, qty in booked.items():
        rem = qty - drawn.get(pid, ZERO)
        if rem > 0:
            out[pid] = rem
    return out


def _parse_dec(raw, default="0"):
    try:
        return Decimal(str(raw if raw not in (None, "") else default))
    except (InvalidOperation, TypeError, ValueError):
        raise ValidationError("Invalid number.")


def _parse_date(raw):
    if not raw:
        return None
    try:
        return timezone.datetime.strptime(str(raw)[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


# Last 90 days when the request omits (or ignores-invalid) from/to/date/range.
# Unbounded (None, None) used to dump ALL history, paginated — token burn on
# every mobile list. Do not revert to unbounded. See docs/report_catalog_audit.md
# (Tier 0 stopgap: kill "omitted date = ALL history").
_DOC_DATE_DEFAULT_DAYS = 90


def _default_doc_window():
    today = timezone.localdate()
    return today - timedelta(days=_DOC_DATE_DEFAULT_DAYS), today


def _doc_date_window(request):
    """(from, to) from date / from / to / date_from / date_to / range.

    Omitted dates default to last 90 days. Invalid dates are still ignored
    (never 400) and fall through to that same bounded window — not ALL rows.
    Partial from-only / to-only windows stay as given.
    """
    raw_date = request.query_params.get("date")
    if raw_date:
        d = _parse_date(raw_date)
        if d:
            return d, d
        return _default_doc_window()
    range_key = (request.query_params.get("range") or "").strip().lower()
    if range_key and range_key not in {"custom", ""}:
        from .mobile import _period
        date_from, date_to, _ = _period(request)
        return date_from, date_to
    date_from = _parse_date(
        request.query_params.get("from") or request.query_params.get("date_from")
    )
    date_to = _parse_date(
        request.query_params.get("to") or request.query_params.get("date_to")
    )
    if date_from and date_to and date_from > date_to:
        date_from, date_to = date_to, date_from
    if date_from is None and date_to is None:
        return _default_doc_window()
    return date_from, date_to


def _apply_date_filter(qs, request, field):
    # Always a bounded window from _doc_date_window (90-day default if omitted).
    date_from, date_to = _doc_date_window(request)
    if date_from:
        qs = qs.filter(**{f"{field}__gte": date_from})
    if date_to:
        qs = qs.filter(**{f"{field}__lte": date_to})
    return qs


def _ve(exc) -> str:
    if hasattr(exc, "messages"):
        return "; ".join(exc.messages)
    if hasattr(exc, "message_dict"):
        parts = []
        for k, v in exc.message_dict.items():
            parts.append(f"{k}: {', '.join(str(x) for x in v)}")
        return "; ".join(parts)
    return str(exc)


# ---------------------------------------------------------------- parties


@api_view(["GET", "POST"])
@permission_classes([IsAuthenticated])
def mobile_parties(request):
    kind = (request.query_params.get("type") or request.data.get("type") or "customer").strip()
    if kind not in ("customer", "supplier"):
        kind = "customer"
    feat = "customers" if kind == "customer" else "suppliers"
    ledger = "report.customer_ledger" if kind == "customer" else "report.supplier_ledger"
    if not has_any(request.user, feat, ledger):
        return _fail("You do not have access to that.", 403)

    if request.method == "POST":
        if not has_access(request.user, feat):
            return _fail("You don't have permission to perform this action.", 403)
        return _party_save(request, None, kind)

    qs = Party.objects.all()
    if kind == "customer":
        qs = qs.filter(party_type__in=["customer", "both"])
    else:
        qs = qs.filter(party_type__in=["supplier", "both"])
    q = (request.query_params.get("q") or "").strip()
    if q:
        qs = qs.filter(
            Q(name__icontains=q) | Q(code__icontains=q) | Q(city__icontains=q)
            | Q(phone__icontains=q) | Q(mobile__icontains=q) | Q(gstin__icontains=q)
        )
    status_f = (request.query_params.get("filter") or "all").strip()
    if status_f == "inactive":
        qs = qs.filter(is_active=False)
    elif status_f in ("active", "outstanding", "all"):
        if status_f != "inactive":
            qs = qs.filter(is_active=True) if status_f == "active" else qs

    if status_f == "outstanding":
        if kind == "customer":
            qs = qs.filter(cached_balance__gt=0)
        else:
            qs = qs.filter(cached_balance__lt=0)
        rows = [_party_row(p, balance=p.cached_balance) for p in qs[:300]]
        return Response({"ok": True, "type": kind, "parties": rows, "page": 1, "pages": 1, "count": len(rows), "has_next": False})

    page_obj, meta = _pager(request, qs)
    parties = [_party_row(p, balance=p.cached_balance) for p in page_obj]
    return Response({"ok": True, "type": kind, "parties": parties, **meta})


def _party_save(request, pk, kind=None):
    data = request.data if hasattr(request, "data") else {}
    party = Party.objects.filter(pk=pk).first() if pk else None
    if pk and party is None:
        return _fail("No such party.", 404)
    if party:
        kind = "supplier" if party.party_type == Party.Type.SUPPLIER else "customer"
        feat = "suppliers" if party.is_supplier and not party.is_customer else "customers"
        if party.is_customer and not has_access(request.user, "customers"):
            if not (party.is_supplier and has_access(request.user, "suppliers")):
                return _fail("You don't have permission to perform this action.", 403)
        elif party.is_supplier and not party.is_customer and not has_access(request.user, "suppliers"):
            return _fail("You don't have permission to perform this action.", 403)
    else:
        feat = "customers" if kind == "customer" else "suppliers"
        if not has_access(request.user, feat):
            return _fail("You don't have permission to perform this action.", 403)

    name = (data.get("name") or "").strip()
    if not name:
        return _fail("Name is required.", 422)
    fields = {
        "name": name[:160],
        "phone": (data.get("phone") or "")[:30],
        "mobile": (data.get("mobile") or "")[:30],
        "email": (data.get("email") or "")[:254],
        "city": (data.get("city") or "")[:80],
        "state": (data.get("state") or "")[:80],
        "gstin": (data.get("gstin") or "")[:15],
        "state_code": (data.get("state_code") or "")[:2],
        "address_line1": (data.get("address_line1") or "")[:120],
        "address_line2": (data.get("address_line2") or "")[:120],
        "address_line3": (data.get("address_line3") or "")[:120],
        "contact_person": (data.get("contact_person") or "")[:80],
        "transport": (data.get("transport") or "")[:120],
        "pan_no": (data.get("pan_no") or "")[:20],
        "bank": (data.get("bank") or "")[:120],
    }
    try:
        if "credit_days" in data:
            fields["credit_days"] = int(data.get("credit_days") or 0)
        if "credit_limit" in data:
            fields["credit_limit"] = _parse_dec(data.get("credit_limit"))
        if "interest_percent" in data:
            fields["interest_percent"] = _parse_dec(data.get("interest_percent"))
        if "is_active" in data:
            fields["is_active"] = bool(data.get("is_active"))
    except (ValidationError, TypeError, ValueError) as exc:
        return _fail(_ve(exc), 422)
    if party is None:
        ptype = Party.Type.SUPPLIER if kind == "supplier" else Party.Type.CUSTOMER
        party = Party(party_type=ptype, **fields)
    else:
        for k, v in fields.items():
            setattr(party, k, v)
    try:
        party.save()
    except ValidationError as exc:
        return _fail(_ve(exc), 422)
    return Response({"ok": True, **_party_row(party)}, status=201 if pk is None else 200)


@api_view(["GET", "POST"])
@permission_classes([IsAuthenticated])
def mobile_party_save(request, pk: int):
    return _party_save(request, pk)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def mobile_party_ledger(request, pk: int):
    from core.report_engine import queries as report_queries

    date_from = date_to = None
    raw_from = (request.query_params.get("from") or "").strip()
    raw_to = (request.query_params.get("to") or "").strip()
    if raw_from:
        try:
            date_from = timezone.datetime.strptime(raw_from, "%Y-%m-%d").date()
        except ValueError:
            return _fail("Invalid from date (use YYYY-MM-DD).", 400)
    if raw_to:
        try:
            date_to = timezone.datetime.strptime(raw_to, "%Y-%m-%d").date()
        except ValueError:
            return _fail("Invalid to date (use YYYY-MM-DD).", 400)
    filters = {
        "pk": pk,
        "from": date_from,
        "to": date_to,
        "page": request.query_params.get("page"),
        "limit": request.query_params.get("limit"),
    }
    try:
        payload = report_queries.mobile_party_ledger(request.user, filters, mode="rows")
        return Response(_mobile_json(payload, list_key="rows"))
    except report_queries.QueryError as exc:
        return _fail(exc.message, exc.status)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def mobile_party_bills(request, pk: int):
    party = Party.objects.filter(pk=pk).first()
    if party is None:
        return _fail("No such party.", 404)
    if not _can_party(request.user, party):
        return _fail("You do not have access to that.", 403)
    qs = Bill.objects.filter(party=party).select_related("party")
    page_obj, meta = _pager(request, qs, default=20)
    return Response({"ok": True, "bills": [_bill_row(b) for b in page_obj], **meta})


# ---------------------------------------------------------------- products


def _product_row(p: Product, totals=None, reserved=None, incoming=None, threshold=None) -> dict:
    qty = (totals or {}).get(
        p.pk,
        p.cached_stock if p.cached_stock is not None else ZERO,
    )
    res = (reserved or {}).get(p.pk, ZERO)
    inc = (incoming or {}).get(p.pk, ZERO)
    avail = qty - res
    if avail < 0:
        avail = ZERO
    unit = p.unit.code if p.unit_id else "NOS"
    is_raw = p.effective_goods_type() == ProductCategory.GoodsType.RAW_MATERIAL
    rate = costing.average_raw_cost(p) if is_raw else (p.sale_rate or ZERO)
    if not is_raw and rate == 0:
        rate = costing.unit_cost(p)
    thr = threshold if threshold is not None else ZERO
    low = thr > 0 and qty < thr
    return {
        "id": p.pk,
        "name": p.name,
        "code": p.code,
        "category": p.category.name if p.category_id else "",
        "category_id": p.category_id,
        "unit": unit,
        "gst": _dec(p.gst_percent),
        "hsn": p.hsn_code or "",
        "sale_rate": _inr(p.sale_rate or 0),
        "sale_rate_raw": str(p.sale_rate or 0),
        "avg_cost": _inr(rate),
        "avg_cost_raw": str(rate),
        "qty": _dec(qty),
        "reserved": _dec(res),
        "available": _dec(avail),
        "incoming": _dec(inc),
        "value": _inr(qty * (rate or ZERO)),
        "status": "Low Stock" if low else "Healthy",
        "goods": "raw" if is_raw else "finished",
        "is_active": p.is_active,
    }


@api_view(["GET", "POST"])
@permission_classes([IsAuthenticated])
def mobile_products(request):
    if request.method == "POST":
        if not has_access(request.user, "products"):
            return _fail("You don't have permission to perform this action.", 403)
        return _product_save(request, None)
    if not has_any(request.user, "products", "report.stock", "dashboard"):
        return _fail("You do not have access to that.", 403)
    qs = Product.objects.filter().select_related("unit", "category")
    q = (request.query_params.get("q") or "").strip()
    if q:
        qs = qs.filter(Q(name__icontains=q) | Q(code__icontains=q) | Q(hsn_code__icontains=q))
    goods = (request.query_params.get("goods") or "").strip()
    if goods == "raw":
        qs = qs.filter(Product.goods_type_q(ProductCategory.GoodsType.RAW_MATERIAL))
    elif goods == "finished":
        qs = qs.filter(Product.goods_type_q(ProductCategory.GoodsType.FINISHED_GOODS))
    if request.query_params.get("active") == "1":
        qs = qs.filter(is_active=True)
    page_obj, meta = _pager(request, qs)
    ids = [p.pk for p in page_obj]
    totals = {p.pk: (p.cached_stock if p.cached_stock is not None else ZERO) for p in page_obj}
    reserved = Booking.reserved_qty_map(ids)
    incoming = _incoming_map(ids)
    threshold = CompanyProfile.get().low_stock_threshold or ZERO
    return Response({
        "ok": True,
        "products": [_product_row(p, totals, reserved, incoming, threshold) for p in page_obj],
        **meta,
    })


@api_view(["GET", "POST"])
@permission_classes([IsAuthenticated])
def mobile_product_detail(request, pk: int):
    if request.method == "POST":
        if not has_access(request.user, "products"):
            return _fail("You don't have permission to perform this action.", 403)
        return _product_save(request, pk)
    product = Product.objects.filter(pk=pk).select_related("unit", "category").first()
    if product is None:
        return _fail("No such product.", 404)
    if not has_any(request.user, "products", "report.stock", "dashboard", "gate"):
        return _fail("You do not have access to that.", 403)
    totals = {
        product.pk: (
            product.cached_stock if product.cached_stock is not None else ZERO
        ),
    }
    reserved = Booking.reserved_qty_map([product.pk])
    incoming = _incoming_map([product.pk])
    threshold = CompanyProfile.get().low_stock_threshold or ZERO
    row = _product_row(product, totals, reserved, incoming, threshold)
    bom = [
        {
            "id": ln.pk,
            "raw_id": ln.raw_material_id,
            "name": ln.raw_material.name,
            "code": ln.raw_material.code,
            "qty_per_unit": _dec(ln.qty_per_unit),
            "unit": ln.raw_material.unit.code if ln.raw_material.unit_id else "NOS",
        }
        for ln in product.bom_lines.select_related("raw_material__unit")
    ]
    prices = [
        {
            "date": r.effective_from.isoformat(),
            "qty": _dec(r.qty),
            "rate": _inr(r.rate),
            "source": r.source,
        }
        for r in product.price_history.all()[:12]
    ]
    row.update({
        "ok": True,
        "bom": bom,
        "prices": prices,
        "party_id": product.party_id,
        "product_type": product.product_type,
        "unit_id": product.unit_id,
        "unit_weight_kg": _dec(product.unit_weight_kg) if product.unit_weight_kg is not None else "",
    })
    return Response(row)


def _product_save(request, pk):
    data = request.data
    product = Product.objects.filter(pk=pk).first() if pk else None
    if pk and product is None:
        return _fail("No such product.", 404)
    name = (data.get("name") or "").strip()
    if not name:
        return _fail("Name is required.", 422)
    unit = None
    if data.get("unit_id"):
        unit = Unit.objects.filter(pk=data.get("unit_id")).first()
    cat = None
    if data.get("category_id"):
        cat = ProductCategory.objects.filter(pk=data.get("category_id")).first()
    try:
        gst = _parse_dec(data.get("gst_percent") if "gst_percent" in data else (product.gst_percent if product else 0))
        sale = _parse_dec(data.get("sale_rate") if "sale_rate" in data else (product.sale_rate if product else 0))
    except ValidationError as exc:
        return _fail(_ve(exc), 422)
    if product is None:
        product = Product(name=name[:120], unit=unit, category=cat, gst_percent=gst, sale_rate=sale)
        if data.get("hsn"):
            product.hsn_code = str(data.get("hsn"))[:10]
        try:
            product.save()
        except ValidationError as exc:
            return _fail(_ve(exc), 422)
    else:
        product.name = name[:120]
        if unit:
            product.unit = unit
        if "category_id" in data:
            product.category = cat
        product.gst_percent = gst
        product.sale_rate = sale
        if "hsn" in data:
            product.hsn_code = str(data.get("hsn") or "")[:10]
        if "is_active" in data:
            product.is_active = bool(data.get("is_active"))
        try:
            product.save()
        except ValidationError as exc:
            return _fail(_ve(exc), 422)
    if isinstance(data.get("bom"), list):
        product.bom_lines.all().delete()
        for raw in data["bom"]:
            rid = int(raw.get("raw_id") or raw.get("product_id") or 0)
            if rid <= 0:
                continue
            mat = Product.objects.filter(pk=rid).first()
            if mat is None:
                continue
            try:
                qty = _parse_dec(raw.get("qty_per_unit") or raw.get("qty") or "0")
            except ValidationError:
                continue
            if qty <= 0:
                continue
            BomLine.objects.create(finished_product=product, raw_material=mat, qty_per_unit=qty)
    return Response({"ok": True, "id": product.pk, "code": product.code, "name": product.name}, status=201 if pk is None else 200)


# ---------------------------------------------------------------- bills / sales


def _bill_row(b: Bill) -> dict:
    qty = sum((ln.units for ln in b.lines.all()), ZERO) if hasattr(b, "_prefetched_objects_cache") or True else ZERO
    try:
        lines = list(b.lines.all())
        qty = sum((ln.units for ln in lines), ZERO)
        unit = ""
        if lines and lines[0].unit_label:
            unit = lines[0].unit_label
        elif lines and lines[0].product_id and lines[0].product.unit_id:
            unit = lines[0].product.unit.code
    except Exception:
        qty, unit = ZERO, ""
    return {
        "id": b.pk,
        "no": b.bill_no,
        "date": b.bill_date.strftime("%d %b %Y") if b.bill_date else "",
        "date_iso": b.bill_date.isoformat() if b.bill_date else "",
        "party": b.party.name if b.party_id else "",
        "party_id": b.party_id,
        "kind": b.voucher_kind,
        "kind_label": b.voucher_title,
        "total": _inr(b.grand_total),
        "total_raw": str(b.grand_total),
        "tax": _inr(b.tax_amount),
        "qty": _qty_str(qty, unit),
        "dispatch_id": b.dispatch_id,
    }


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def mobile_bills(request):
    if not has_any(request.user, "bills", "report.sales"):
        return _fail("You do not have access to that.", 403)
    from core.report_engine import queries as report_queries
    from core.report_engine.request_filters import filters_from_request

    filters = filters_from_request(request)
    date_from, date_to = _doc_date_window(request)
    if date_from:
        filters["from"] = date_from
    if date_to:
        filters["to"] = date_to
    if "party" in filters or "customer" in filters:
        filters["party_id"] = filters.get("party") or filters.get("customer")
    try:
        payload = report_queries.mobile_bills(request.user, filters, mode="rows")
        return Response(_mobile_json(payload, list_key="bills"))
    except report_queries.QueryError as exc:
        return _fail(exc.message, exc.status)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def mobile_bill_detail(request, pk: int):
    if not has_any(request.user, "bills", "report.sales"):
        return _fail("You do not have access to that.", 403)
    bill = (
        Bill.objects.filter(pk=pk)
        .select_related("party", "dispatch")
        .prefetch_related("lines__product__unit", "charges")
        .first()
    )
    if bill is None:
        return _fail("No such invoice.", 404)
    lines = []
    for ln in bill.lines.all():
        lines.append({
            "id": ln.pk,
            "product_id": ln.product_id,
            "name": ln.description or (ln.product.name if ln.product_id else ""),
            "qty": _dec(ln.units),
            "unit": ln.unit_label or (ln.product.unit.code if ln.product_id and ln.product.unit_id else ""),
            "rate": _dec(ln.rate),
            "disc": _dec(ln.discount_percent),
            "gst": _dec(ln.gst_percent),
            "taxable": _inr(ln.taxable_amount),
            "total": _inr(ln.total_with_tax),
        })
    return Response({
        "ok": True,
        **_bill_row(bill),
        "gstin": bill.party.gstin if bill.party_id else "",
        "salesman": bill.salesman or "",
        "transporter": bill.transporter or "",
        "vehicle": bill.vehicle_number or "",
        "notes": bill.notes or bill.detail_notes or "",
        "sub_total": _inr(bill.sub_total),
        "taxable": _inr(bill.taxable),
        "cgst": _inr(bill.cgst),
        "sgst": _inr(bill.sgst),
        "igst": _inr(bill.igst),
        "round_off": str(bill.round_off),
        "grand_total": _inr(bill.grand_total),
        "next_bill_no": Bill.next_bill_no() if False else bill.bill_no,
        "lines": lines,
        "print_url": f"/bills/{bill.pk}/print/",
        "desktop_url": f"/bills/{bill.pk}/",
    })


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def mobile_bill_save(request):
    if not has_access(request.user, "bills"):
        return _fail("You don't have permission to perform this action.", 403)
    data = request.data
    kind = (data.get("kind") or "invoice").strip()
    party_id = data.get("party_id") or data.get("customer_id")
    dispatch_id = data.get("dispatch_id")
    try:
        party_id = int(party_id or 0)
    except (TypeError, ValueError):
        party_id = 0
    dispatch = None
    if dispatch_id:
        try:
            dispatch = Dispatch.objects.select_related("party").prefetch_related("lines__product").get(pk=int(dispatch_id))
        except (Dispatch.DoesNotExist, TypeError, ValueError):
            return _fail("Unknown dispatch.", 404)
        if dispatch.is_billed:
            return _fail("This dispatch is already billed.", 409, {"code": "conflict"})
        if not party_id:
            party_id = dispatch.party_id
    party = Party.objects.filter(pk=party_id, is_active=True).first()
    if party is None:
        return _fail("Customer is required.", 422)
    if not party.is_customer:
        return _fail("Party is not a customer.", 422)
    lines_in = data.get("lines") or []
    if not isinstance(lines_in, list):
        return _fail("lines must be a list.", 422)

    if dispatch and not lines_in:
        try:
            bill = Bill.from_dispatch(dispatch, user=request.user)
        except ValidationError as exc:
            return _fail(_ve(exc), 409)
        return Response({"ok": True, "id": bill.pk, "no": bill.bill_no, "total": _inr(bill.grand_total)}, status=201)

    if not lines_in:
        return _fail("Add at least one product line.", 422)

    try:
        with transaction.atomic():
            bill = Bill(
                party=party,
                created_by=request.user,
                doc_type=Bill.kind_to_doc_type(kind),
                sales_account=Bill.default_sales_account(kind),
                apply_round_off=bool(data.get("apply_round_off", True)),
                salesman=(data.get("salesman") or "")[:80],
                transporter=(data.get("transporter") or "")[:120],
                vehicle_number=(data.get("vehicle") or data.get("vehicle_number") or "")[:20],
                notes=(data.get("notes") or "")[:200],
                detail_notes=(data.get("detail_notes") or "")[:],
            )
            bill_date = _parse_date(data.get("bill_date") or data.get("date"))
            if bill_date:
                bill.bill_date = bill_date
            if kind == "export":
                bill.supply_type = Bill.SupplyType.EXPWP
            claimed = None
            if data.get("link_slip") and not dispatch:
                from .views import _claim_existing_slip

                claimed = _claim_existing_slip(bill, data.get("link_slip"))
            elif dispatch:
                bill.dispatch = dispatch
                bill.transporter = bill.transporter or dispatch.transport_name
                bill.vehicle_number = bill.vehicle_number or dispatch.vehicle_number
            bill.save()
            for i, raw in enumerate(lines_in):
                pid = int(raw.get("product_id") or 0)
                product = Product.objects.filter(pk=pid).select_related("unit").first() if pid else None
                qty = _parse_dec(raw.get("qty") or raw.get("units"))
                if qty <= 0:
                    raise ValidationError("Each line needs qty > 0.")
                rate = _parse_dec(raw.get("rate") or (product.sale_rate if product else 0))
                disc = _parse_dec(raw.get("disc") or raw.get("discount_percent") or 0)
                gst = _parse_dec(raw.get("gst") or (product.gst_percent if product else 0))
                BillLine.objects.create(
                    bill=bill,
                    product=product,
                    description=(raw.get("name") or (product.name if product else ""))[:200],
                    units=qty,
                    unit_label=(product.unit.code if product and product.unit_id else "")[:16],
                    rate=rate,
                    discount_percent=disc,
                    gst_percent=gst,
                    hsn_code=(product.hsn_code if product else "") or "",
                    sort_order=i,
                    booking_line_id=(
                        int(raw["booking_line_id"])
                        if raw.get("booking_line_id") and not bill.ignores_booking_ledger
                        else None
                    ),
                )
            bill.recompute_totals()
            if bill.grand_total <= 0:
                raise ValidationError("Voucher amount must be greater than zero.")
            if claimed is not None:
                from .notify import on_dispatch_billed

                on_dispatch_billed(claimed.pk)
            elif bill.needs_dispatch and bill.dispatch_id:
                if bill.lines.filter(product__isnull=False).exists():
                    bill.ensure_dispatch_slip(user=request.user)
            elif dispatch:
                dispatch.mark_billed()
    except ValidationError as exc:
        return _fail(_ve(exc), 422)
    return Response({"ok": True, "id": bill.pk, "no": bill.bill_no, "total": _inr(bill.grand_total)}, status=201)


# ---------------------------------------------------------------- purchases


def _purchase_row(p: Purchase) -> dict:
    return {
        "id": p.pk,
        "no": p.purchase_no,
        "date": p.purchase_date.strftime("%d %b %Y") if p.purchase_date else "",
        "party": p.party.name if p.party_id else "",
        "party_id": p.party_id,
        "kind": p.voucher_kind,
        "kind_label": p.voucher_title,
        "total": _inr(p.grand_total),
        "total_raw": str(p.grand_total),
    }


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def mobile_purchases(request):
    if not has_any(request.user, "purchases", "report.purchase"):
        return _fail("You do not have access to that.", 403)
    qs = Purchase.objects.select_related("party")
    qs = _apply_date_filter(qs, request, "purchase_date")
    q = (request.query_params.get("q") or "").strip()
    if q:
        qs = qs.filter(Q(purchase_no__icontains=q) | Q(party__name__icontains=q))
    party_id = request.query_params.get("supplier") or request.query_params.get("party")
    if party_id and str(party_id).isdigit():
        qs = qs.filter(party_id=int(party_id))
    page_obj, meta = _pager(request, qs)
    return Response({"ok": True, "purchases": [_purchase_row(p) for p in page_obj], **meta})


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def mobile_purchase_detail(request, pk: int):
    if not has_any(request.user, "purchases", "report.purchase"):
        return _fail("You do not have access to that.", 403)
    obj = Purchase.objects.filter(pk=pk).select_related("party").prefetch_related("lines__product__unit").first()
    if obj is None:
        return _fail("No such purchase.", 404)
    lines = [{
        "id": ln.pk,
        "product_id": ln.product_id,
        "name": ln.description or (ln.product.name if ln.product_id else ""),
        "qty": _dec(ln.qty),
        "unit": ln.product.unit.code if ln.product_id and ln.product.unit_id else "",
        "rate": _dec(ln.rate),
        "disc": _dec(ln.discount_percent),
        "gst": _dec(ln.gst_percent),
        "total": _inr(ln.amount),
    } for ln in obj.lines.all()]
    return Response({
        "ok": True, **_purchase_row(obj),
        "gstin": obj.party.gstin if obj.party_id else "",
        "supplier_bill_no": obj.supplier_bill_no or "",
        "tax": _inr(obj.tax_amount),
        "taxable": _inr(obj.taxable),
        "grand_total": _inr(obj.grand_total),
        "lines": lines,
        "print_url": f"/purchases/{obj.pk}/print/",
        "desktop_url": f"/purchases/{obj.pk}/",
    })


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def mobile_purchase_save(request):
    if not has_access(request.user, "purchases"):
        return _fail("You don't have permission to perform this action.", 403)
    data = request.data
    kind = (data.get("kind") or "invoice").strip()
    try:
        party_id = int(data.get("party_id") or data.get("supplier_id") or 0)
    except (TypeError, ValueError):
        party_id = 0
    party = Party.objects.filter(pk=party_id, is_active=True).first()
    if party is None:
        return _fail("Supplier is required.", 422)
    if not party.is_supplier:
        return _fail("Party is not a supplier.", 422)
    lines_in = data.get("lines") or []
    if not isinstance(lines_in, list) or not lines_in:
        return _fail("Add at least one product line.", 422)
    PurchaseAccount.ensure_defaults()
    acct = PurchaseAccount.objects.filter(is_active=True).order_by("sort_order", "name").first()
    try:
        with transaction.atomic():
            obj = Purchase(
                party=party,
                created_by=request.user,
                doc_type=Purchase.kind_to_doc_type(kind),
                purchase_account=acct,
                gst_percent=acct.gst_percent if acct else ZERO,
                supplier_bill_no=(data.get("supplier_bill_no") or "")[:40],
            )
            purchase_date = _parse_date(data.get("purchase_date") or data.get("date"))
            if purchase_date:
                obj.purchase_date = purchase_date
            obj.save()
            for raw in lines_in:
                pid = int(raw.get("product_id") or 0)
                product = Product.objects.filter(pk=pid).select_related("unit").first() if pid else None
                qty = _parse_dec(raw.get("qty") or raw.get("units"))
                if qty <= 0:
                    raise ValidationError("Each line needs qty > 0.")
                rate = _parse_dec(raw.get("rate") or 0)
                disc = _parse_dec(raw.get("disc") or 0)
                gst = _parse_dec(raw.get("gst") or (product.gst_percent if product else 0))
                PurchaseLine.objects.create(
                    purchase=obj,
                    product=product,
                    description=(raw.get("name") or (product.name if product else ""))[:200],
                    qty=qty,
                    rate=rate,
                    discount_percent=disc,
                    gst_percent=gst,
                    hsn_code=(product.hsn_code if product else "") or "",
                    booking_line_id=(
                        int(raw["booking_line_id"])
                        if raw.get("booking_line_id") and not obj.ignores_booking_ledger
                        else None
                    ),
                )
            obj.recompute_totals()
            if obj.hits_ledger and obj.grand_total <= 0:
                raise ValidationError("Voucher amount must be greater than zero.")
    except ValidationError as exc:
        return _fail(_ve(exc), 422)
    return Response({"ok": True, "id": obj.pk, "no": obj.purchase_no, "total": _inr(obj.grand_total)}, status=201)


# ---------------------------------------------------------------- bookings / production / vouchers / dispatch create


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def mobile_bookings(request):
    if not has_access(request.user, "bookings"):
        return _fail("You do not have access to that.", 403)
    qs = Booking.objects.select_related("party").prefetch_related("lines__product")
    qs = _apply_date_filter(qs, request, "booking_date")
    q = (request.query_params.get("q") or "").strip()
    if q:
        qs = qs.filter(Q(booking_no__icontains=q) | Q(party__name__icontains=q))
    status_f = (request.query_params.get("status") or "").strip()
    if status_f:
        qs = qs.filter(status=status_f)
    page_obj, meta = _pager(request, qs)
    rows = []
    for b in page_obj:
        first = b.lines.first()
        rows.append({
            "id": b.pk,
            "no": b.booking_no,
            "party": b.party.name,
            "party_id": b.party_id,
            "status": b.status.upper(),
            "kind": b.kind,
            "date": b.booking_date.strftime("%d %b %Y") if b.booking_date else "",
            "product": first.product.name if first else "",
            "qty": _dec(first.qty) if first else "0",
            "rate": _inr(first.booked_rate) if first else "",
            "dispatch_id": b.dispatch_id,
        })
    return Response({"ok": True, "bookings": rows, **meta})


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def mobile_booking_detail(request, pk: int):
    if not has_access(request.user, "bookings"):
        return _fail("You do not have access to that.", 403)
    booking = Booking.objects.filter(pk=pk).select_related("party").prefetch_related("lines__product").first()
    if booking is None:
        return _fail("No such booking.", 404)
    return Response(_booking_payload(booking))


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def mobile_booking_dispatch(request, pk: int):
    if not has_access(request.user, "bookings") or not has_access(request.user, "dispatch"):
        return _fail("You don't have permission to perform this action.", 403)
    booking = Booking.objects.filter(pk=pk).select_related("party").first()
    if booking is None:
        return _fail("No such booking.", 404)
    try:
        dispatch = booking.to_dispatch(user=request.user)
    except ValidationError as exc:
        return _fail(_ve(exc), 409)
    return Response({"ok": True, "dispatch_id": dispatch.pk, "slip_no": dispatch.slip_no})


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def mobile_booking_action(request, pk: int):
    if not has_access(request.user, "bookings"):
        return _fail("You don't have permission to perform this action.", 403)
    booking = Booking.objects.filter(pk=pk).first()
    if booking is None:
        return _fail("No such booking.", 404)
    action = (request.data.get("action") or "").strip()
    try:
        if action == "confirm":
            booking.confirm()
        elif action == "cancel":
            booking.cancel_booking()
        else:
            return _fail("Unknown action.", 422)
    except ValidationError as exc:
        return _fail(_ve(exc), 409)
    booking.refresh_from_db()
    return Response(_booking_payload(
        Booking.objects.select_related("party").prefetch_related("lines__product").get(pk=booking.pk)
    ))


def _parse_production_lines(lines_in):
    if not isinstance(lines_in, list) or not lines_in:
        raise ValidationError("Add at least one product line.")
    parsed = []
    for i, raw in enumerate(lines_in):
        if not isinstance(raw, dict):
            raise ValidationError("Unknown product.")
        try:
            pid = int(raw.get("product_id") or 0)
        except (TypeError, ValueError):
            raise ValidationError("Unknown product.")
        product = Product.objects.filter(pk=pid).first()
        if product is None:
            raise ValidationError("Unknown product.")
        qty = _parse_dec(raw.get("qty") or raw.get("units"))
        if qty <= 0:
            raise ValidationError("Qty must be greater than zero.")
        remarks = str(raw.get("remarks") or "")[:200]
        material, reel_qty = _parse_reel(raw)
        parsed.append((product, qty, remarks, i, material, reel_qty))
    return parsed


def _parse_reel(raw):
    """Optional reel type + whole-number count. Neither moves packing stock."""
    mid = raw.get("packing_material_id") or raw.get("reel_type_id") or ""
    qty_raw = raw.get("reel_qty")
    if mid in (None, "", 0, "0") and qty_raw in (None, ""):
        return None, None
    try:
        material = PackingMaterial.objects.filter(pk=int(mid or 0), size__isnull=True, is_active=True).first()
    except (TypeError, ValueError):
        material = None
    if material is None:
        raise ValidationError("Pick the packing material.")
    if isinstance(qty_raw, bool) or isinstance(qty_raw, float) and not qty_raw.is_integer():
        raise ValidationError("Number of packing material must be a whole number.")
    if isinstance(qty_raw, str) and not qty_raw.strip().isdigit():
        raise ValidationError("Number of packing material must be a whole number.")
    try:
        reel_qty = int(qty_raw)
    except (TypeError, ValueError):
        reel_qty = 0
    if reel_qty < 1:
        raise ValidationError("Number of packing material must be a whole number.")
    return material, reel_qty


def _apply_production_header(obj, data):
    obj.remarks = (data.get("remarks") or "")[:200]
    if data.get("entry_date"):
        d = _parse_date(data.get("entry_date"))
        if d:
            obj.entry_date = d


def _replace_production_lines(entry, parsed):
    for ln in list(entry.lines.all()):
        ln.delete()
    for product, qty, remarks, i, material, reel_qty in parsed:
        ProductionEntryLine.objects.create(
            entry=entry, product=product, qty=qty, remarks=remarks, sort_order=i,
            packing_material=material, reel_qty=reel_qty,
        )


def _production_list_row(e):
    lines = list(e.lines.all())
    first = lines[0] if lines else None
    qty = sum((ln.qty for ln in lines), ZERO)
    return {
        "id": e.pk,
        "doc_no": e.doc_no,
        "date": e.entry_date.strftime("%d %b %Y") if e.entry_date else "",
        "entry_date": e.entry_date.isoformat() if e.entry_date else "",
        "product": first.product.name if first else "",
        "qty": _dec(qty),
        "remarks": e.remarks or "",
        "status": "POSTED",
    }


def _production_detail_payload(e):
    lines = []
    for ln in e.lines.all():
        bom = [
            {
                "name": b.raw_material.name,
                "qty": _dec(b.qty_per_unit * ln.qty),
                "per": _dec(b.qty_per_unit),
                "unit": b.raw_material.unit.code if b.raw_material.unit_id else "",
            }
            for b in ln.product.bom_lines.select_related("raw_material__unit")
        ]
        lines.append({
            "id": ln.pk,
            "product_id": ln.product_id,
            "name": ln.product.name,
            "qty": _dec(ln.qty),
            "remarks": ln.remarks or "",
            "unit": ln.product.unit.code if ln.product.unit_id else "",
            "stock": _dec(ln.product.cached_stock if ln.product.cached_stock is not None else ZERO),
            "packing_material_id": ln.packing_material_id,
            "reel_qty": ln.reel_qty,
            "reel": ln.packing_material.name if ln.packing_material_id else "",
            "posted": ln.stock_posted,
            "bom": bom,
        })
    return {
        "ok": True, "id": e.pk, "doc_no": e.doc_no,
        "date": e.entry_date.strftime("%d %b %Y") if e.entry_date else "",
        "entry_date": e.entry_date.isoformat() if e.entry_date else "",
        "remarks": e.remarks or "",
        "lines": lines,
        "print_url": f"/production/{e.pk}/print/",
    }


def _load_production(pk):
    return ProductionEntry.objects.filter(pk=pk).prefetch_related(
        "lines__product__unit", "lines__product__bom_lines__raw_material__unit",
        "lines__packing_material",
    ).first()


def _mobile_json(payload: dict, *, list_key: str | None = None) -> dict:
    """Strip engine-only keys so /api/mobile JSON stays app-compatible."""
    skip = {"aggregates", "row_count", "total_count", "truncated", "detail"}
    body = {k: v for k, v in payload.items() if k not in skip}
    if list_key and list_key not in body and "rows" in payload:
        body[list_key] = payload["rows"]
    # Prefer domain list key over generic rows when both present
    if list_key and list_key in body and "rows" in body and list_key != "rows":
        body.pop("rows", None)
    return body


@api_view(["GET", "POST"])
@permission_classes([IsAuthenticated])
def mobile_production(request):
    if request.method == "POST":
        if not has_access(request.user, "production"):
            return _fail("You don't have permission to perform this action.", 403)
        data = request.data
        try:
            parsed = _parse_production_lines(data.get("lines") or [])
            with transaction.atomic():
                obj = ProductionEntry(created_by=request.user)
                _apply_production_header(obj, data)
                obj.save()
                _replace_production_lines(obj, parsed)
        except ValidationError as exc:
            return _fail(_ve(exc), 422)
        return Response({"ok": True, "id": obj.pk, "doc_no": obj.doc_no}, status=201)

    if not has_access(request.user, "production"):
        return _fail("You do not have access to that.", 403)
    from core.report_engine import queries as report_queries
    from core.report_engine.request_filters import filters_from_request

    filters = filters_from_request(request)
    date_from, date_to = _doc_date_window(request)
    if date_from:
        filters["from"] = date_from
    if date_to:
        filters["to"] = date_to
    try:
        payload = report_queries.production_entries(request.user, filters, mode="rows")
        return Response(_mobile_json(payload, list_key="entries"))
    except report_queries.QueryError as exc:
        return _fail(exc.message, exc.status)


@api_view(["GET", "POST", "DELETE"])
@permission_classes([IsAuthenticated])
def mobile_production_detail(request, pk: int):
    if not has_access(request.user, "production"):
        return _fail("You do not have access to that.", 403)
    e = _load_production(pk)
    if e is None:
        return _fail("No such production entry.", 404)
    if request.method == "GET":
        return Response(_production_detail_payload(e))
    if request.method == "DELETE":
        no = e.doc_no
        e.delete()
        return Response({"ok": True, "doc_no": no})
    data = request.data
    try:
        parsed = _parse_production_lines(data.get("lines") or [])
        with transaction.atomic():
            _apply_production_header(e, data)
            e.save()
            _replace_production_lines(e, parsed)
    except ValidationError as exc:
        return _fail(_ve(exc), 422)
    return Response(_production_detail_payload(_load_production(e.pk)))


@api_view(["GET", "POST"])
@permission_classes([IsAuthenticated])
def mobile_vouchers(request):
    vtype = (request.query_params.get("vtype") or request.data.get("vtype") or "receipt").strip()
    if vtype not in ("receipt", "payment"):
        vtype = "receipt"
    feat = "receipts" if vtype == "receipt" else "payments"
    if request.method == "POST":
        if not has_access(request.user, feat):
            return _fail("You don't have permission to perform this action.", 403)
        data = request.data
        try:
            party_id = int(data.get("party_id") or 0)
            amount = _parse_dec(data.get("amount"))
        except (TypeError, ValueError, ValidationError) as exc:
            return _fail(_ve(exc) if isinstance(exc, ValidationError) else "Invalid amount.", 422)
        if amount <= 0:
            return _fail("Amount must be greater than zero.", 422)
        party = Party.objects.filter(pk=party_id, is_active=True).first() if party_id else None
        if party is None:
            return _fail("Party is required.", 422)
        obj = PartyVoucher(
            voucher_type=vtype,
            party=party,
            amount=amount,
            deposit=data.get("deposit") or PartyVoucher.Deposit.CASH,
            reference=(data.get("reference") or "")[:60],
            against=(data.get("against") or "")[:120],
            note=(data.get("note") or "")[:200],
            created_by=request.user,
        )
        if data.get("voucher_date"):
            d = _parse_date(data.get("voucher_date"))
            if d:
                obj.voucher_date = d
        try:
            obj.save()
        except ValidationError as exc:
            return _fail(_ve(exc), 422)
        return Response({"ok": True, "id": obj.pk, "no": obj.voucher_no, "amount": _inr(obj.amount)}, status=201)

    if not has_access(request.user, feat):
        return _fail("You do not have access to that.", 403)
    qs = PartyVoucher.objects.filter(voucher_type=vtype).select_related("party")
    qs = _apply_date_filter(qs, request, "voucher_date")
    q = (request.query_params.get("q") or "").strip()
    if q:
        qs = qs.filter(Q(voucher_no__icontains=q) | Q(party__name__icontains=q))
    page_obj, meta = _pager(request, qs)
    rows = [{
        "id": v.pk,
        "no": v.voucher_no,
        "date": v.voucher_date.strftime("%d %b %Y") if v.voucher_date else "",
        "party": v.party.name if v.party_id else v.display_account,
        "party_id": v.party_id,
        "amount": _inr(v.amount),
        "mode": v.get_mode_display(),
        "against": v.against or "",
    } for v in page_obj]
    return Response({"ok": True, "vtype": vtype, "vouchers": rows, **meta})


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def mobile_voucher_detail(request, pk: int):
    obj = PartyVoucher.objects.filter(pk=pk).select_related("party", "bank").first()
    if obj is None:
        return _fail("No such voucher.", 404)
    feat = "receipts" if obj.voucher_type == PartyVoucher.Type.RECEIPT else "payments"
    if not has_access(request.user, feat):
        return _fail("You do not have access to that.", 403)
    route = "/receipts" if obj.voucher_type == PartyVoucher.Type.RECEIPT else "/payments"
    return Response({
        "ok": True,
        "id": obj.pk,
        "no": obj.voucher_no,
        "vtype": obj.voucher_type,
        "date": obj.voucher_date.strftime("%d %b %Y") if obj.voucher_date else "",
        "party": obj.party.name if obj.party_id else "",
        "party_id": obj.party_id,
        "amount": _inr(obj.amount),
        "amount_raw": str(obj.amount),
        "deposit": obj.deposit,
        "mode": obj.get_mode_display(),
        "reference": obj.reference or "",
        "against": obj.against or "",
        "note": obj.note or "",
        "print_url": f"/vouchers/{obj.voucher_type}/{obj.pk}/print/",
        "list_route": route,
    })


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def mobile_dispatch_save(request):
    if not has_access(request.user, "dispatch"):
        return _fail("You don't have permission to perform this action.", 403)
    data = request.data
    try:
        party_id = int(data.get("party_id") or 0)
    except (TypeError, ValueError):
        party_id = 0
    party = Party.objects.filter(pk=party_id, is_active=True).first()
    if party is None:
        return _fail("Customer is required.", 422)
    lines_in = data.get("lines") or []
    if not isinstance(lines_in, list) or not lines_in:
        return _fail("Add at least one product line.", 422)
    booking_id = data.get("booking_id")
    booking = None
    if booking_id:
        try:
            booking = Booking.objects.filter(pk=int(booking_id)).first()
        except (TypeError, ValueError):
            return _fail("Unknown booking.", 404)
        if booking and booking.dispatch_id:
            return Response({"ok": True, "id": booking.dispatch_id, "slip_no": booking.dispatch.slip_no})
        if booking:
            try:
                dispatch = booking.to_dispatch(user=request.user)
            except ValidationError as exc:
                return _fail(_ve(exc), 409)
            return Response({"ok": True, "id": dispatch.pk, "slip_no": dispatch.slip_no}, status=201)
    try:
        with transaction.atomic():
            obj = Dispatch(
                party=party,
                transport_name=(data.get("transport") or data.get("transporter") or "")[:120],
                vehicle_number=(data.get("vehicle") or data.get("vehicle_number") or "")[:12],
                notes=(data.get("notes") or "")[:],
                created_by=request.user,
            )
            obj.save()
            for raw in lines_in:
                pid = int(raw.get("product_id") or 0)
                product = Product.objects.filter(pk=pid).first()
                if product is None:
                    raise ValidationError("Unknown product.")
                units = _parse_dec(raw.get("qty") or raw.get("units"))
                if units <= 0:
                    raise ValidationError("Qty must be greater than zero.")
                wt = raw.get("weight_kg")
                DispatchLine.objects.create(
                    dispatch=obj, product=product, units=units,
                    weight_kg=_parse_dec(wt) if wt not in (None, "") else None,
                )
    except ValidationError as exc:
        return _fail(_ve(exc), 422)
    return Response({"ok": True, "id": obj.pk, "slip_no": obj.slip_no}, status=201)


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def mobile_dispatch_cancel(request, pk: int):
    if not has_access(request.user, "dispatch"):
        return _fail("You don't have permission to perform this action.", 403)
    d = Dispatch.objects.filter(pk=pk).first()
    if d is None:
        return _fail("Unknown slip.", 404)
    try:
        d.cancel(user=request.user)
    except ValidationError as exc:
        return _fail(_ve(exc), 409)
    return Response({"ok": True})


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def mobile_dispatch_link_bill(request, pk: int):
    """Store a bill number on the slip. Does not copy slip lines onto the bill."""
    if not has_access(request.user, "bills"):
        return _fail("You don't have permission to perform this action.", 403)
    dispatch = Dispatch.objects.select_related("linked_bill").filter(pk=pk).first()
    if dispatch is None:
        return _fail("Unknown slip.", 404)
    if dispatch.status == Dispatch.Status.CANCELLED:
        return _fail("Slip is cancelled.", 409)
    if dispatch.owned_bill is not None:
        return _fail("This slip already has a bill.", 409)
    raw = request.data.get("bill_id") or request.data.get("bill")
    try:
        bill_id = int(raw or 0)
    except (TypeError, ValueError):
        bill_id = 0
    bill = Bill.objects.filter(pk=bill_id).first()
    if bill is None:
        return _fail("Pick a bill number.", 422)
    dispatch.linked_bill = bill
    dispatch.save(update_fields=["linked_bill"])
    from .notify import on_dispatch_billed

    on_dispatch_billed(dispatch.pk)
    return Response({"ok": True, "bill_no": bill.bill_no, "bill_id": bill.pk})


# ---------------------------------------------------------------- expenses / lookups / admin


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def mobile_expenses(request):
    if not has_any(request.user, "expenses", "electricity", "employees", "sales_persons", "report.expenses"):
        return _fail("You do not have access to that.", 403)
    kind = (request.query_params.get("kind") or "").strip()
    today = timezone.localdate()
    if not kind:
        kpis = expense.dashboard_kpis(today)
        return Response({
            "ok": True,
            "kpis": {
                "today": _inr(kpis["total_today"]),
                "month": _inr(kpis["total_month"]),
                "pending": _inr(kpis["pending"]),
                "overdue": _inr(kpis["overdue"]),
                "electricity": _inr(kpis["electricity"]),
                "salary": _inr(kpis["salary"]),
                "dihadi": _inr(kpis["dihadi"]),
                "commission": _inr(kpis["commission"]),
            },
            "can": {
                "electricity": has_access(request.user, "electricity"),
                "salary": has_access(request.user, "employees"),
                "commission": has_access(request.user, "sales_persons"),
                "other": has_access(request.user, "expenses"),
            },
        })
    if kind == "electricity":
        if not has_access(request.user, "electricity"):
            return _fail("You do not have access to that.", 403)
        qs = _apply_date_filter(ElectricityBill.objects.all(), request, "bill_date")
        page_obj, meta = _pager(request, qs)
        rows = [{
            "id": r.pk, "no": r.bill_no, "period": r.provider or "",
            "amount": _inr(r.bill_amount), "status": r.get_payment_status_display(),
            "due": r.due_date.strftime("%d %b %Y") if r.due_date else "",
            "can_pay": r.payment_status not in (PaymentStatus.PAID, PaymentStatus.CANCELLED),
        } for r in page_obj]
        return Response({"ok": True, "kind": kind, "rows": rows, **meta})
    if kind in ("salary", "dihadi"):
        if not has_access(request.user, "employees"):
            return _fail("You do not have access to that.", 403)
        qs = SalaryEntry.objects.select_related("employee")
        if kind == "dihadi":
            qs = qs.filter(kind=SalaryEntry.Kind.DIHADI)
        else:
            qs = qs.filter(kind=SalaryEntry.Kind.MONTHLY)
        qs = _apply_date_filter(qs, request, "period_start")
        page_obj, meta = _pager(request, qs)
        rows = [{
            "id": r.pk,
            "name": r.employee.name if r.employee_id else "",
            "amount": _inr(getattr(r, "net_salary", None) or getattr(r, "amount", 0)),
            "status": r.get_payment_status_display(),
            "due": r.due_date.strftime("%d %b %Y") if r.due_date else "",
            "can_pay": r.payment_status not in (PaymentStatus.PAID, PaymentStatus.CANCELLED),
        } for r in page_obj]
        return Response({"ok": True, "kind": kind, "rows": rows, **meta})
    if kind == "commission":
        if not has_access(request.user, "sales_persons"):
            return _fail("You do not have access to that.", 403)
        qs = _apply_date_filter(
            CommissionEntry.objects.select_related("salesperson"), request, "sale_date",
        )
        page_obj, meta = _pager(request, qs)
        rows = [{
            "id": r.pk,
            "name": r.salesperson.name if r.salesperson_id else "",
            "amount": _inr(r.commission_amount),
            "status": r.get_payment_status_display(),
            "can_pay": r.payment_status not in (PaymentStatus.PAID, PaymentStatus.CANCELLED),
        } for r in page_obj]
        return Response({"ok": True, "kind": kind, "rows": rows, **meta})
    if kind == "other":
        if not has_access(request.user, "expenses"):
            return _fail("You do not have access to that.", 403)
        qs = _apply_date_filter(OtherExpense.objects.all(), request, "expense_date")
        page_obj, meta = _pager(request, qs)
        rows = [{
            "id": r.pk,
            "name": r.detail or r.expense_no,
            "amount": _inr(r.amount),
            "status": r.get_payment_status_display() if hasattr(r, "get_payment_status_display") else "",
        } for r in page_obj]
        return Response({"ok": True, "kind": kind, "rows": rows, **meta})
    return _fail("Unknown expense kind.", 422)


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def mobile_expense_action(request):
    kind = (request.data.get("kind") or "").strip()
    try:
        pk = int(request.data.get("id") or 0)
    except (TypeError, ValueError):
        pk = 0
    action = (request.data.get("action") or "pay").strip()
    model = {
        "electricity": (ElectricityBill, "electricity"),
        "salary": (SalaryEntry, "employees"),
        "dihadi": (SalaryEntry, "employees"),
        "commission": (CommissionEntry, "sales_persons"),
        "other": (OtherExpense, "expenses"),
    }.get(kind)
    if not model:
        return _fail("Unknown kind.", 422)
    cls, feat = model
    if not has_access(request.user, feat):
        return _fail("You don't have permission to perform this action.", 403)
    obj = cls.objects.filter(pk=pk).first()
    if obj is None:
        return _fail("Not found.", 404)
    try:
        if action == "pay" and hasattr(obj, "mark_paid"):
            obj.mark_paid(timezone.localdate())
        elif action == "cancel" and hasattr(obj, "cancel"):
            obj.cancel(user=request.user)
        else:
            return _fail("Unknown action.", 422)
    except ValidationError as exc:
        return _fail(_ve(exc), 409)
    return Response({"ok": True})


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def mobile_lookups(request):
    kind = (request.query_params.get("kind") or "").strip()
    q = (request.query_params.get("q") or "").strip()
    if kind in ("customers", "customer"):
        if not has_any(request.user, "customers", "bills", "dispatch", "bookings", "receipts"):
            return _fail("You do not have access to that.", 403)
        qs = Party.objects.filter(is_active=True, party_type__in=["customer", "both"])
        if q:
            qs = qs.filter(Q(name__icontains=q) | Q(code__icontains=q))
        items = [{"id": p.pk, "name": p.name, "code": p.code, "city": p.city or ""} for p in qs[:40]]
        return Response({"ok": True, "items": items})
    if kind in ("suppliers", "supplier"):
        if not has_any(request.user, "suppliers", "purchases", "payments"):
            return _fail("You do not have access to that.", 403)
        qs = Party.objects.filter(is_active=True, party_type__in=["supplier", "both"])
        if q:
            qs = qs.filter(Q(name__icontains=q) | Q(code__icontains=q))
        items = [{"id": p.pk, "name": p.name, "code": p.code, "city": p.city or ""} for p in qs[:40]]
        return Response({"ok": True, "items": items})
    if kind in ("products", "product"):
        if not has_any(request.user, "products", "bills", "purchases", "dispatch", "production", "bookings"):
            return _fail("You do not have access to that.", 403)
        want_bom = (request.query_params.get("with") or "") == "bom"
        qs = Product.objects.filter(is_active=True).select_related("unit", "category")
        if want_bom:
            qs = qs.prefetch_related("bom_lines__raw_material__unit")
        if q:
            qs = qs.filter(Q(name__icontains=q) | Q(code__icontains=q))
        ids = list(qs.values_list("id", flat=True)[:40])
        totals = _cached_qty_map(ids)
        reserved = Booking.reserved_qty_map(ids)
        items = []
        for p in qs[:40]:
            qty = totals.get(p.pk, ZERO)
            res = reserved.get(p.pk, ZERO)
            avail = qty - res
            if avail < 0:
                avail = ZERO
            item = {
                "id": p.pk, "name": p.name, "code": p.code,
                "unit": p.unit.code if p.unit_id else "NOS",
                "gst": _dec(p.gst_percent),
                "hsn": p.hsn_code or "",
                "rate": str(p.sale_rate or 0),
                "qty": _dec(qty),
                "available": _dec(avail),
            }
            if want_bom:
                item["bom"] = [
                    {
                        "name": b.raw_material.name,
                        "qty_per_unit": _dec(b.qty_per_unit),
                        "unit": b.raw_material.unit.code if b.raw_material.unit_id else "",
                    }
                    for b in p.bom_lines.all()
                ]
            items.append(item)
        return Response({"ok": True, "items": items})
    if kind == "packing":
        if not has_any(request.user, "production", "dispatch", "products", "bills", "purchases"):
            return _fail("You do not have access to that.", 403)
        qs = PackingMaterial.choosable()
        if q:
            qs = qs.filter(Q(name__icontains=q) | Q(code__icontains=q))
        items = [{"id": m.pk, "name": m.name, "code": m.code} for m in qs[:40]]
        return Response({"ok": True, "items": items})
    if kind == "bills":
        if not has_access(request.user, "bills"):
            return _fail("You do not have access to that.", 403)
        qs = (
            Bill.objects.select_related("party")
            .exclude(doc_type__in=Bill.NOTE_TYPES)
            .order_by("-bill_date", "-id")
        )
        if q:
            qs = qs.filter(Q(bill_no__icontains=q) | Q(party__name__icontains=q))
        items = [
            {
                "id": b.pk,
                "bill_no": b.bill_no or "",
                "party": b.party.name,
                "date": b.bill_date.strftime("%d/%m/%Y") if b.bill_date else "",
                "amount": _inr(b.grand_total),
            }
            for b in qs[:40]
        ]
        return Response({"ok": True, "items": items})
    if kind == "unbilled":
        if not has_any(request.user, "bills", "dispatch"):
            return _fail("You do not have access to that.", 403)
        qs = (
            Dispatch.objects.filter(Dispatch.unbilled_q())
            .exclude(status=Dispatch.Status.CANCELLED)
            .select_related("party")
            .prefetch_related("lines__product__unit", "bill")
        )
        party_id = request.query_params.get("party")
        if party_id and str(party_id).isdigit():
            qs = qs.filter(party_id=int(party_id))
        items = [_dispatch_row(d) for d in qs[:40]]
        return Response({"ok": True, "items": items})
    if kind == "units":
        items = [{"id": u.pk, "code": u.code, "name": u.name} for u in Unit.objects.all()[:40]]
        return Response({"ok": True, "items": items})
    if kind == "categories":
        items = [{"id": c.pk, "name": c.name, "goods": c.goods_type} for c in ProductCategory.objects.all()[:80]]
        return Response({"ok": True, "items": items})
    return _fail("Unknown lookup kind.", 422)


@api_view(["GET", "POST"])
@permission_classes([IsAuthenticated])
def mobile_company(request):
    if not has_access(request.user, "company"):
        return _fail("You do not have access to that.", 403)
    co = CompanyProfile.get()
    if request.method == "POST":
        data = request.data
        for field in ("name", "legal_name", "gstin", "address", "phone", "email", "city", "pin", "state_code"):
            if field in data:
                setattr(co, field, str(data.get(field) or "")[:160] if field != "address" else str(data.get(field) or ""))
        if "low_stock_threshold" in data:
            try:
                co.low_stock_threshold = _parse_dec(data.get("low_stock_threshold"))
            except ValidationError as exc:
                return _fail(_ve(exc), 422)
        co.save()
    last = BackupRun.objects.filter(result=BackupRun.Result.SUCCESS).first()
    backup_age_h = None
    if last:
        backup_age_h = int((timezone.now() - last.started_at).total_seconds() // 3600)
    return Response({
        "ok": True,
        "name": co.name,
        "legal_name": co.legal_name or "",
        "gstin": co.gstin or "",
        "address": co.address or "",
        "phone": co.phone or "",
        "email": co.email or "",
        "city": co.city or "",
        "pin": co.pin or "",
        "state_code": co.state_code or "",
        "low_stock_threshold": _dec(co.low_stock_threshold or 0),
        "backup_age_h": backup_age_h,
    })


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def mobile_users(request):
    if not has_access(request.user, "users"):
        return _fail("You do not have access to that.", 403)
    rows = []
    for u in User.objects.order_by("username"):
        keys = sorted(granted_keys(u)) if not u.is_superuser else ["*"]
        rows.append({
            "id": u.pk,
            "username": u.get_username(),
            "name": u.get_full_name() or u.get_username(),
            "active": u.is_active,
            "is_owner": u.is_superuser,
            "keys": keys[:12],
        })
    return Response({"ok": True, "users": rows})


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def mobile_devices(request):
    if has_access(request.user, "devices") or request.user.is_superuser:
        qs = UserSession.objects.select_related("user")
    else:
        qs = UserSession.objects.filter(user=request.user)
    rows = [{
        "id": s.pk,
        "user": s.user.get_username(),
        "label": s.label or "Browser",
        "ip": s.ip_address or "",
        "at": timezone.localtime(s.last_seen_at).strftime("%d %b %H:%M") if getattr(s, "last_seen_at", None) else "",
        "current": s.session_key == request.session.session_key,
    } for s in qs[:40]]
    return Response({"ok": True, "sessions": rows, "desktop_url": "/settings/devices/"})


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def mobile_materials(request):
    if not has_any(request.user, "report.stock", "products", "production"):
        return _fail("You do not have access to that.", 403)
    from .mobile import _factory_block
    day = _parse_date(request.query_params.get("date") or request.query_params.get("from"))
    if day is None:
        day = timezone.localdate()
    return Response({
        "ok": True,
        "raw": _factory_block(ProductCategory.GoodsType.RAW_MATERIAL, day),
        "finished": _factory_block(ProductCategory.GoodsType.FINISHED_GOODS, day),
    })
