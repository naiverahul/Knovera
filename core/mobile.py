"""Mobile PWA JSON APIs. Wrap existing models/services — no second ledger."""

from __future__ import annotations

import re
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

from django.contrib.auth.decorators import login_required
from django.db.models import Q, Sum
from django.http import HttpResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from . import access, costing, expense, stock_reports
from .access import granted_keys, has_access, has_any, notification_kinds
from .gate_cache import public_key_b64
from .inr import inr_compact as _inr
from .models import (
    AppNotification,
    BackupRun,
    Bill,
    Booking,
    BookingLine,
    CompanyProfile,
    Dispatch,
    NotificationPreference,
    Party,
    Product,
    ProductCategory,
    Purchase,
    PurchaseLine,
    StockLedger,
)
from .stock import StockQty

ZERO = Decimal("0")
STATIC_MOBILE = Path(__file__).resolve().parent / "static" / "core" / "mobile"

KIND_LABEL = {
    "entry": "Production",
    "dispatch": "Dispatch",
    "backup": "System",
    "stock": "Inventory",
    "electricity": "Expenses",
    "salary": "Approvals",
}

REPORT_CARDS = (
    ("sales", "Sales", "report.sales", "report-sales"),
    ("purchase", "Purchase", "report.purchase", "report-purchase"),
    ("stock", "Stock", "report.stock", "report-stock"),
    ("raw_movement", "Raw Material Movement", "report.stock", "report-stock-day-book"),
    ("fg_movement", "Finished Goods Movement", "report.stock", "report-stock-day-book"),
    ("dispatch", "Dispatch", "report.dispatch", "report-dispatch"),
    ("pending_gate", "Gate Entry", "report.pending_slips", "report-pending-slips"),
    ("loss", "Wastage / Loss", "report.loss", "report-loss"),
    ("returns", "Returns", "report.sales", "report-sales-credit-book"),
    ("expenses", "Expenses", "report.expenses", "expense-report"),
    ("profit", "Profitability", "report.cost_margin", "report-cost-margin"),
    ("receivables", "Receivables", "report.customer_ledger", "report-receivable-summary"),
    ("payables", "Payables", "report.supplier_ledger", "report-payable-summary"),
    ("backups", "Backup health", "report.backups", "report-backups"),
)


def _dec(v) -> str:
    if v is None:
        return "0"
    q = Decimal(str(v))
    s = f"{q:.3f}".rstrip("0").rstrip(".")
    return s or "0"


def _qty_str(v, unit="") -> str:
    body = _dec(v)
    return f"{body} {unit}".strip()


def _period(request):
    """today | yesterday | week | month | custom. Returns (from, to, key)."""
    today = timezone.localdate()
    key = (request.query_params.get("range") or request.GET.get("range") or "today").strip().lower()
    if key == "yesterday":
        d = today - timedelta(days=1)
        return d, d, key
    if key == "week":
        start = today - timedelta(days=today.weekday())
        return start, today, key
    if key == "month":
        return today.replace(day=1), today, key
    if key == "custom":
        raw_from = request.query_params.get("from") or request.GET.get("from") or ""
        raw_to = request.query_params.get("to") or request.GET.get("to") or ""
        try:
            date_from = timezone.datetime.strptime(raw_from, "%Y-%m-%d").date()
            date_to = timezone.datetime.strptime(raw_to, "%Y-%m-%d").date()
            return date_from, date_to, key
        except ValueError:
            return today, today, "today"
    return today, today, "today"


def _money_sum(qs, expr) -> Decimal:
    return qs.aggregate(t=Sum(expr)).get("t") or ZERO


def _receivables_payables():
    from .party_balance import ar_ap_totals
    return ar_ap_totals()


def _product_ids(goods_type: str) -> list[int]:
    ids = set(
        Product.objects.filter(is_active=True).filter(Product.goods_type_q(goods_type)).values_list("id", flat=True)
    )
    if goods_type == ProductCategory.GoodsType.RAW_MATERIAL:
        ids |= set(
            Product.objects.filter(is_active=True, used_in_boms__isnull=False).values_list("id", flat=True)
        )
    return list(ids)


def _reason_totals(product_ids, day) -> dict:
    if not product_ids:
        return {}
    rows = (
        stock_reports.filter_stock_dates(
            StockLedger.objects.filter(product_id__in=product_ids),
            date_from=day, date_to=day,
        )
        .exclude(stock_reports.cancelled_dispatch_q())
        .values("reason")
        .annotate(qty=Sum(StockQty.row_qty_expr()))
    )
    return {r["reason"]: (r["qty"] or ZERO) for r in rows}


def _factory_block(goods_type: str, day) -> dict:
    ids = _product_ids(goods_type)
    opening_map, _, _ = stock_reports._qty_maps(ids, before=day)
    closing_map = stock_reports._cached_qty_map(ids)
    opening = sum(opening_map.values(), ZERO)
    closing = sum(closing_map.values(), ZERO)
    reasons = _reason_totals(ids, day)
    yesterday = _reason_totals(ids, day - timedelta(days=1))

    def abs_reason(key):
        return abs(reasons.get(key) or ZERO)

    if goods_type == ProductCategory.GoodsType.RAW_MATERIAL:
        received = abs_reason(StockLedger.Reason.RAW_PURCHASE)
        consumed = abs_reason(StockLedger.Reason.RAW_CONSUMPTION)
        returned = abs_reason(StockLedger.Reason.PURCHASE_RETURN)
        rows = [
            ("Opening Stock", opening, None),
            ("Material Received", received, StockLedger.Reason.RAW_PURCHASE),
            ("Material Consumed", consumed, StockLedger.Reason.RAW_CONSUMPTION),
            ("Material Returned", returned, StockLedger.Reason.PURCHASE_RETURN),
            ("Wastage", ZERO, None),
            ("Closing Stock", closing, None),
        ]
    else:
        produced = abs_reason(StockLedger.Reason.PRODUCTION)
        returned = abs_reason(StockLedger.Reason.SALES_RETURN)
        dispatched = abs_reason(StockLedger.Reason.DISPATCH)
        rows = [
            ("Opening Stock", opening, None),
            ("Production", produced, StockLedger.Reason.PRODUCTION),
            ("Finished Goods Returned", returned, StockLedger.Reason.SALES_RETURN),
            ("Dispatch", dispatched, StockLedger.Reason.DISPATCH),
            ("Wastage", ZERO, None),
            ("Closing Stock", closing, None),
        ]
    out = []
    for label, value, reason_key in rows:
        prev = abs(yesterday.get(reason_key) or ZERO) if reason_key else None
        trend = ""
        if prev is not None:
            if value > prev:
                trend = "up"
            elif value < prev:
                trend = "down"
            else:
                trend = "flat"
        out.append({"label": label, "qty": _dec(value), "trend": trend})
    return {"opening": _dec(opening), "closing": _dec(closing), "rows": out}


def _nav_for(user) -> dict:
    keys = granted_keys(user)
    home = has_any(user, "dashboard", "gate", "dispatch")
    analytics = has_any(
        user, "report.sales", "report.purchase", "report.stock",
        "report.cost_margin", "bills", "purchases", "products", "production",
    )
    scan = has_access(user, "gate")
    reports = has_any(
        user, "report.sales", "report.purchase", "report.stock", "report.dispatch",
        "report.pending_slips", "report.loss", "report.cost_margin", "report.expenses",
        "report.customer_ledger", "report.supplier_ledger",
    )
    stock = has_any(user, "report.stock", "products")
    search = has_any(
        user, "dashboard", "customers", "suppliers", "products", "dispatch",
        "gate", "bills", "purchases",
    )
    notifs = bool(keys & access.NOTIF_KEYS) or user.is_superuser
    return {
        "home": home,
        "analytics": analytics,
        "scan": scan,
        "reports": reports,
        "more": True,
        "stock": stock,
        "search": search,
        "notifications": notifs,
        "dispatches": has_any(user, "dispatch", "report.dispatch", "gate"),
        "customers": has_any(user, "customers", "report.customer_ledger"),
        "suppliers": has_any(user, "suppliers", "report.supplier_ledger"),
        "products": has_access(user, "products"),
        "bills": has_access(user, "bills"),
        "purchases": has_access(user, "purchases"),
        "bookings": has_access(user, "bookings"),
        "production": has_access(user, "production"),
        "receipts": has_access(user, "receipts"),
        "payments": has_access(user, "payments"),
        "expenses": has_any(user, "expenses", "electricity", "employees", "sales_persons"),
        "company": has_access(user, "company"),
        "users": has_access(user, "users"),
        "devices": has_access(user, "devices"),
        "einvoice": has_access(user, "einvoice"),
    }


def _link_entity(note: AppNotification) -> tuple[str, str, str]:
    entity_type = note.entity_type
    entity_id = note.entity_id
    action = note.action
    link = note.link or ""
    if not entity_id:
        m = re.search(r"/dispatch/(\d+)/", link)
        if m:
            entity_type, entity_id, action = "dispatch", m.group(1), "VIEW_DISPATCH"
        else:
            m = re.search(r"/products/(\d+)/", link)
            if m:
                entity_type, entity_id, action = "product", m.group(1), "VIEW_STOCK"
    if not action:
        action = {
            "dispatch": "VIEW_DISPATCH",
            "stock": "VIEW_STOCK",
            "electricity": "VIEW_EXPENSE",
            "salary": "VIEW_EXPENSE",
            "entry": "VIEW_PRODUCTION",
            "backup": "VIEW_BACKUP",
        }.get(note.kind, "")
    return entity_type, entity_id, action


def _priority_bucket(note: AppNotification) -> str:
    if note.priority == AppNotification.Priority.MAX:
        return "critical"
    if note.kind == AppNotification.Kind.STOCK or note.priority == AppNotification.Priority.HIGH:
        return "warning" if note.kind == AppNotification.Kind.STOCK else "action"
    return "information"


def _note_route(entity_type: str, entity_id: str, action: str, kind: str) -> str:
    if action == "CONFIRM_GATE":
        return "/scan"
    if action == "CREATE_BILL" and entity_id:
        return f"/sales/new?source=blank&slip={entity_id}"
    if action == "VIEW_DISPATCH" and entity_id:
        return f"/dispatch/{entity_id}"
    if action == "VIEW_STOCK" and entity_id:
        return f"/stock/{entity_id}"
    if action == "VIEW_CUSTOMER" and entity_id:
        return f"/customers/{entity_id}"
    if kind == "salary":
        return "/expenses/salary"
    if kind == "electricity":
        return "/expenses/electricity"
    if kind == "backup":
        return "/reports/backups"
    if kind == "entry":
        return "/production"
    return {"dispatch": "/dispatches", "stock": "/stock"}.get(kind, "/notifications")


def _prefs_for(user) -> dict:
    try:
        raw = user.notif_preference.channels or {}
    except NotificationPreference.DoesNotExist:
        raw = {}
    kinds = notification_kinds(user)
    out = {}
    for kind in kinds:
        row = raw.get(kind) or {}
        out[kind] = {
            "in_app": bool(row.get("in_app", True)),
            "sound": bool(row.get("sound", True)),
            "push": bool(row.get("push", True)),
        }
    return out


def _muted_kinds(user) -> set[str]:
    prefs = _prefs_for(user)
    return {k for k, v in prefs.items() if not v.get("in_app", True)}


def _dispatch_status(d: Dispatch) -> str:
    if d.status == Dispatch.Status.CANCELLED:
        return "CANCELLED"
    if d.gated_at:
        return "CONFIRMED"
    return "READY"


def _dispatch_row(d: Dispatch) -> dict:
    lines = list(d.lines.all())
    first = lines[0] if lines else None
    qty = sum((ln.units for ln in lines), ZERO)
    unit = ""
    product = ""
    if first:
        product = first.product.name
        unit = first.product.unit.code if first.product.unit_id else ""
        if len(lines) > 1:
            product = f"{product} +{len(lines) - 1}"
    st = _dispatch_status(d)
    when = d.gated_at or d.created_at
    return {
        "id": d.pk,
        "slip_no": d.slip_no,
        "party": d.party.name,
        "product": product,
        "quantity": _qty_str(qty, unit),
        "vehicle": d.vehicle_number or "—",
        "status": st,
        "time": timezone.localtime(when).strftime("%H:%M") if when else "",
        "gated": d.gated_at is not None,
        "party_id": d.party_id,
        "billed": d.is_billed,
        "billing": d.billing_label,
        "transport": d.transport_name or "",
    }


# ---------------------------------------------------------------- views


def _nocache_file(name: str, content_type: str) -> HttpResponse:
    resp = HttpResponse((STATIC_MOBILE / name).read_bytes(), content_type=content_type)
    resp["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    resp["Pragma"] = "no-cache"
    resp["Expires"] = "0"
    return resp


@login_required
@never_cache
def mobile_app(request):
    return render(request, "core/mobile/app.html", {
        "nav": _nav_for(request.user),
        "display_name": request.user.get_full_name() or request.user.get_username(),
    })


@require_GET
def mobile_manifest(request):
    path = STATIC_MOBILE / "manifest.json"
    return HttpResponse(path.read_text(encoding="utf-8"), content_type="application/manifest+json")


@require_GET
@never_cache
def mobile_css(request):
    return _nocache_file("app.css", "text/css")


@require_GET
@never_cache
def mobile_js(request):
    return _nocache_file("app.js", "application/javascript")


@require_GET
@never_cache
def mobile_sw(request):
    resp = _nocache_file("sw.js", "application/javascript")
    resp["Service-Worker-Allowed"] = "/app/"
    return resp


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def mobile_bootstrap(request):
    user = request.user
    kinds = notification_kinds(user)
    muted = _muted_kinds(user)
    unread = 0
    if kinds:
        unread = AppNotification.objects.filter(
            is_read=False, kind__in=kinds,
        ).exclude(kind__in=muted).count()
    today = timezone.localdate()
    hour = timezone.localtime().hour
    if hour < 12:
        greet = "Good morning"
    elif hour < 17:
        greet = "Good afternoon"
    else:
        greet = "Good evening"
    return Response({
        "ok": True,
        "user": {
            "id": user.pk,
            "name": user.get_full_name() or user.get_username(),
            "username": user.get_username(),
            "is_owner": user.is_superuser,
        },
        "company": CompanyProfile.get().name,
        "greeting": greet,
        "date": today.strftime("%d %b %Y"),
        "date_iso": today.isoformat(),
        "unread": unread,
        "nav": _nav_for(user),
        "keys": sorted(granted_keys(user)),
        "gate_cache_pubkey": public_key_b64(),
    })


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def mobile_home(request):
    user = request.user
    today = timezone.localdate()
    payload = {"ok": True, "kpis": [], "factory": None, "attention": [], "dispatches": []}
    if has_any(user, "dashboard", "bills", "report.sales"):
        sales = _money_sum(Bill.objects.filter(bill_date=today), Bill.signed_total_expr())
        payload["kpis"].append({"key": "sales", "label": "Today's Sales", "value": _inr(sales), "raw": str(sales), "route": "/sales"})
    if has_any(user, "dashboard", "purchases", "report.purchase"):
        purch = _money_sum(Purchase.objects.filter(purchase_date=today), Purchase.signed_expr("grand_total"))
        payload["kpis"].append({"key": "purchase", "label": "Today's Purchase", "value": _inr(purch), "raw": str(purch), "route": "/purchases"})
    if has_any(user, "dashboard", "dispatch", "gate", "report.dispatch"):
        n = Dispatch.objects.filter(gated_at__date=today).count()
        payload["kpis"].append({"key": "dispatch", "label": "Today's Dispatch", "value": str(n), "raw": str(n), "route": "/dispatches?filter=today"})
    if has_access(user, "dashboard"):
        recv, pay = _receivables_payables()
        payload["kpis"].append({"key": "receivables", "label": "Receivables", "value": _inr(recv), "raw": str(recv), "route": "/reports/receivable-statement"})
        payload["kpis"].append({"key": "payables", "label": "Payables", "value": _inr(pay), "raw": str(pay), "route": "/reports/payable-statement"})
    if has_any(user, "dashboard", "expenses"):
        today_exp = expense.dashboard_kpis(today)["total_today"]
        payload["kpis"].append({"key": "expenses", "label": "Today's Expenses", "value": _inr(today_exp), "raw": str(today_exp), "route": "/expenses"})
    if has_any(user, "dashboard", "production"):
        prod = stock_reports.filter_stock_dates(
            StockLedger.objects.filter(reason=StockLedger.Reason.PRODUCTION),
            date_from=today, date_to=today,
        ).aggregate(kg=Sum("delta_kg"), units=Sum("delta_units"))
        kg = prod.get("kg") or ZERO
        units = prod.get("units") or ZERO
        payload["kpis"].insert(0, {
            "key": "production", "label": "Production Today",
            "value": f"{_dec(kg)} kg" if kg else _dec(units),
            "raw": str(kg or units),
            "route": "/production",
        })
    if has_any(user, "dashboard", "report.stock", "products"):
        finished = list(Product.objects.filter(is_active=True).select_related("unit")[:400])
        stock_value = sum((p.on_hand * (p.sale_rate or ZERO) for p in finished), ZERO)
        payload["kpis"].append({
            "key": "stock_value", "label": "Stock Value", "value": _inr(stock_value), "raw": str(stock_value),
            "route": "/stock",
        })
    if has_any(user, "dashboard", "report.stock", "production"):
        payload["factory"] = {
            "raw": _factory_block(ProductCategory.GoodsType.RAW_MATERIAL, today),
            "finished": _factory_block(ProductCategory.GoodsType.FINISHED_GOODS, today),
        }
    if has_any(user, "gate", "dispatch", "report.pending_slips", "dashboard"):
        pending = Dispatch.pending_gate().count()
        if pending:
            payload["attention"].append({
                "kind": "dispatch",
                "priority": "action",
                "title": f"{pending} Gate Entries are waiting for verification.",
                "action": "REVIEW",
                "route": "/dispatches?filter=pending",
            })
    if has_any(user, "bills", "dispatch", "report.dispatch"):
        unbilled = Dispatch.pending_bill().count()
        if unbilled:
            payload["attention"].append({
                "kind": "dispatch",
                "priority": "action",
                "title": f"{unbilled} slip(s) waiting for bill.",
                "action": "BILL",
                "route": "/dispatches?filter=unbilled",
            })
    if has_any(user, "dashboard", "report.stock", "products"):
        threshold = CompanyProfile.get().low_stock_threshold or ZERO
        if threshold > 0:
            ids = list(Product.objects.filter(is_active=True).values_list("id", flat=True)[:500])
            totals = stock_reports._cached_qty_map(ids)
            low_n = sum(1 for q in totals.values() if q < threshold)
            if low_n:
                payload["attention"].append({
                    "kind": "stock",
                    "priority": "warning",
                    "title": f"{low_n} product(s) below minimum level.",
                    "action": "VIEW STOCK",
                    "route": "/stock?filter=low",
                })
            lows = []
            for pid, qv in totals.items():
                if qv < threshold:
                    lows.append(pid)
            low_products = Product.objects.filter(pk__in=lows[:8]).select_related("unit")
            payload["low_stock"] = [{
                "id": p.pk, "name": p.name, "qty": _dec(totals.get(p.pk, ZERO)),
                "unit": p.unit.code if p.unit_id else "NOS",
            } for p in low_products]
    last_backup = BackupRun.objects.filter(result=BackupRun.Result.SUCCESS).first()
    if last_backup and has_any(user, "dashboard", "report.backups"):
        age_h = int((timezone.now() - last_backup.started_at).total_seconds() // 3600)
        payload["backup"] = {"age_h": age_h, "ok": age_h < 36}
        payload["attention"].append({
            "kind": "backup",
            "priority": "warning" if age_h >= 36 else "information",
            "title": f"Backup verified {age_h} hour(s) ago." if age_h else "Backup verified just now.",
            "action": "VIEW",
            "route": "/reports/backups",
        })
    if has_any(user, "dashboard", "report.stock", "production", "gate"):
        recent = (
            StockLedger.objects.select_related("product", "product__unit")
            .exclude(stock_reports.cancelled_dispatch_q())[:8]
        )
        payload["recent"] = [{
            "title": r.product.name,
            "sub": f"{r.get_reason_display()} · {_dec(r.qty)}",
            "at": timezone.localtime(r.created_at).strftime("%d %b %H:%M"),
            "route": f"/stock/{r.product_id}",
        } for r in recent]
    if has_any(user, "dispatch", "gate", "report.dispatch"):
        slips = (
            Dispatch.objects.filter(
                Q(gated_at__date=today) | Q(created_at__date=today) | Q(
                    status=Dispatch.Status.PUBLISHED, gated_at__isnull=True,
                )
            )
            .select_related("party")
            .prefetch_related("lines__product__unit")
            .distinct()[:12]
        )
        payload["dispatches"] = [_dispatch_row(d) for d in slips]
    return Response(payload)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def mobile_stock(request):
    threshold = CompanyProfile.get().low_stock_threshold or ZERO
    products = list(
        Product.objects.filter(is_active=True).select_related("unit", "category").order_by("name")[:400]
    )
    ids = [p.pk for p in products]
    totals = {
        p.pk: (p.cached_stock if p.cached_stock is not None else ZERO) for p in products
    }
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
    q = (request.query_params.get("q") or "").strip().lower()
    want_low = (request.query_params.get("filter") or "") == "low"
    raw_ids = set(_product_ids(ProductCategory.GoodsType.RAW_MATERIAL))
    raw, finished = [], []
    for p in products:
        if q and q not in p.name.lower() and q not in (p.code or "").lower():
            continue
        qty = totals.get(p.pk, ZERO)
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
            "code": p.code,
            "qty": _dec(qty),
            "reserved": _dec(res),
            "available": _dec(avail),
            "incoming": _dec(inc),
            "avg_cost": _inr(rate),
            "unit": unit,
            "value": _inr(value),
            "value_raw": str(value),
            "status": status,
            "min": _dec(threshold) if threshold else "",
        }
        (raw if is_raw else finished).append(row)
    return Response({"ok": True, "raw": raw, "finished": finished, "threshold": _dec(threshold)})


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def mobile_stock_detail(request, pk: int):
    product = Product.objects.filter(pk=pk, is_active=True).select_related("unit", "category").first()
    if product is None:
        return Response({"ok": False, "error": "No such product."}, status=404)
    today = timezone.localdate()
    raw_day = request.query_params.get("date") or request.query_params.get("from") or ""
    try:
        day = timezone.datetime.strptime(str(raw_day)[:10], "%Y-%m-%d").date() if raw_day else today
    except ValueError:
        day = today
    reasons = _reason_totals([product.pk], day)
    recent = (
        StockLedger.objects.filter(product=product)
        .exclude(stock_reports.cancelled_dispatch_q())
        .select_related("created_by")[:12]
    )
    unit = product.unit.code if product.unit_id else "NOS"
    qty = product.on_hand
    threshold = CompanyProfile.get().low_stock_threshold or ZERO
    reserved = Booking.reserved_qty_map([product.pk]).get(product.pk, ZERO)
    avail = qty - reserved
    if avail < 0:
        avail = ZERO
    return Response({
        "ok": True,
        "id": product.pk,
        "name": product.name,
        "code": product.code,
        "unit": unit,
        "qty": _dec(qty),
        "reserved": _dec(reserved),
        "available": _dec(avail),
        "avg_cost": _inr(costing.unit_cost(product)),
        "sale_rate": _inr(product.sale_rate or 0),
        "gst": _dec(product.gst_percent),
        "hsn": product.hsn_code or "",
        "category": product.category.name if product.category_id else "",
        "status": "Low Stock" if threshold > 0 and qty < threshold else "Healthy",
        "today": {
            "received": _dec(abs(reasons.get(StockLedger.Reason.RAW_PURCHASE) or ZERO)),
            "consumed": _dec(abs(reasons.get(StockLedger.Reason.RAW_CONSUMPTION) or ZERO)),
            "produced": _dec(abs(reasons.get(StockLedger.Reason.PRODUCTION) or ZERO)),
            "dispatched": _dec(abs(reasons.get(StockLedger.Reason.DISPATCH) or ZERO)),
            "returned": _dec(
                abs(reasons.get(StockLedger.Reason.SALES_RETURN) or ZERO)
                + abs(reasons.get(StockLedger.Reason.PURCHASE_RETURN) or ZERO)
            ),
            "wastage": "0",
        },
        "recent": [
            {
                "at": timezone.localtime(r.created_at).strftime("%d %b %H:%M"),
                "reason": r.get_reason_display(),
                "qty": _dec(r.qty),
                "note": r.note,
            }
            for r in recent
        ],
    })


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def mobile_dispatches(request):
    today = timezone.localdate()
    filt = (request.query_params.get("filter") or "all").strip()
    q = (request.query_params.get("q") or "").strip()
    qs = Dispatch.objects.select_related("party").prefetch_related("lines__product__unit", "bill")
    if filt == "pending":
        qs = qs.filter(status=Dispatch.Status.PUBLISHED, gated_at__isnull=True)
    elif filt == "unbilled":
        qs = qs.filter(Dispatch.unbilled_q()).exclude(status=Dispatch.Status.CANCELLED)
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
    qs = qs.distinct()[:80]
    return Response({"ok": True, "filter": filt, "dispatches": [_dispatch_row(d) for d in qs]})


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def mobile_dispatch_detail(request, pk: int):
    from .api import _dispatch_payload

    dispatch = (
        Dispatch.objects.filter(pk=pk)
        .select_related("party", "gated_by", "linked_bill", "bill")
        .prefetch_related("lines__product__unit")
        .first()
    )
    if dispatch is None:
        return Response({"ok": False, "error": "Unknown slip."}, status=404)
    payload = _dispatch_payload(dispatch)
    payload["mobile_status"] = _dispatch_status(dispatch)
    return Response(payload)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def mobile_dispatch_qr(request, pk: int):
    """PNG of the gate QR (token encoded). Same image print slip uses."""
    dispatch = Dispatch.objects.filter(pk=pk).only("pk", "slip_no", "qr_token").first()
    if dispatch is None or not dispatch.qr_token:
        return Response({"ok": False, "error": "Unknown slip."}, status=404)
    from .qr import png_bytes

    png = png_bytes(dispatch.qr_token)
    name = "".join(ch for ch in (dispatch.slip_no or "dispatch") if ch.isalnum() or ch in "-_") or "dispatch"
    resp = HttpResponse(png, content_type="image/png")
    resp["Content-Disposition"] = f'inline; filename="{name}-gate-qr.png"'
    resp["Cache-Control"] = "private, no-store"
    return resp


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def mobile_party(request, pk: int):
    party = Party.objects.filter(pk=pk).first()
    if party is None:
        return Response({"ok": False, "error": "No such party."}, status=404)
    if party.is_customer and not has_any(request.user, "customers", "report.customer_ledger"):
        if not (party.is_supplier and has_any(request.user, "suppliers", "report.supplier_ledger")):
            return Response({"detail": "You do not have access to that."}, status=403)
    bal = party.cached_balance
    side = "Dr" if bal > 0 else ("Cr" if bal < 0 else "")
    return Response({
        "ok": True,
        "id": party.pk,
        "name": party.name,
        "code": party.code,
        "city": party.city or "",
        "phone": party.phone or party.mobile or "",
        "mobile": party.mobile or "",
        "email": party.email or "",
        "gstin": party.gstin or "",
        "state": party.state or "",
        "state_code": party.state_code or "",
        "address": party.address or "",
        "address_line1": party.address_line1 or "",
        "address_line2": party.address_line2 or "",
        "address_line3": party.address_line3 or "",
        "contact_person": party.contact_person or "",
        "credit_days": party.credit_days,
        "credit_limit": _inr(party.credit_limit or 0),
        "credit_limit_raw": str(party.credit_limit or 0),
        "pan_no": party.pan_no or "",
        "transport": party.transport or "",
        "is_active": party.is_active,
        "is_customer": party.is_customer,
        "is_supplier": party.is_supplier,
        "type": party.party_type,
        "type_label": party.get_party_type_display(),
        "balance": _inr(abs(bal)),
        "balance_raw": str(bal),
        "side": side,
        "outstanding": (party.is_customer and bal > 0) or (party.is_supplier and bal < 0),
    })


def _top_customers(date_from, date_to, limit=5):
    return list(
        Bill.objects.filter(bill_date__gte=date_from, bill_date__lte=date_to)
        .values("party__name")
        .annotate(total=Sum(Bill.signed_total_expr()))
        .order_by("-total")[:limit]
    )


def _top_products(date_from, date_to, limit=5):
    from .models import BillLine

    return list(
        BillLine.objects.filter(bill__bill_date__gte=date_from, bill__bill_date__lte=date_to)
        .values("product__name")
        .annotate(qty=Sum("units"), amount=Sum("taxable_amount"))
        .order_by("-amount")[:limit]
    )


def _month_trend(model, date_field, expr, months=6):
    today = timezone.localdate()
    start = (today.replace(day=1) - timedelta(days=31 * (months - 1))).replace(day=1)
    from django.db.models.functions import TruncMonth

    rows = (
        model.objects.filter(**{f"{date_field}__gte": start, f"{date_field}__lte": today})
        .annotate(m=TruncMonth(date_field))
        .values("m")
        .annotate(total=Sum(expr))
        .order_by("m")
    )
    return {
        "labels": [r["m"].strftime("%b") for r in rows if r["m"]],
        "values": [float(r["total"] or 0) for r in rows if r["m"]],
    }


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def mobile_analytics(request):
    section = (request.query_params.get("section") or "sales").strip()
    today = timezone.localdate()
    month_start = today.replace(day=1)
    data = {"ok": True, "section": section}
    if section == "sales" and has_any(request.user, "dashboard", "report.sales", "bills"):
        data["today"] = _inr(_money_sum(Bill.objects.filter(bill_date=today), Bill.signed_total_expr()))
        data["month"] = _inr(_money_sum(Bill.objects.filter(bill_date__gte=month_start, bill_date__lte=today), Bill.signed_total_expr()))
        data["trend"] = _month_trend(Bill, "bill_date", Bill.signed_total_expr())
        data["customers"] = [
            {"name": r["party__name"], "total": _inr(r["total"])} for r in _top_customers(month_start, today)
        ]
        data["products"] = [
            {"name": r["product__name"], "qty": _dec(r["qty"]), "total": _inr(r["amount"])}
            for r in _top_products(month_start, today)
        ]
    elif section == "purchase" and has_any(request.user, "dashboard", "report.purchase", "purchases"):
        data["today"] = _inr(_money_sum(Purchase.objects.filter(purchase_date=today), Purchase.signed_expr("grand_total")))
        data["month"] = _inr(_money_sum(
            Purchase.objects.filter(purchase_date__gte=month_start, purchase_date__lte=today),
            Purchase.signed_expr("grand_total"),
        ))
        data["trend"] = _month_trend(Purchase, "purchase_date", Purchase.signed_expr("grand_total"))
        suppliers = (
            Purchase.objects.filter(purchase_date__gte=month_start, purchase_date__lte=today)
            .values("party__name")
            .annotate(total=Sum(Purchase.signed_expr("grand_total")))
            .order_by("-total")[:5]
        )
        data["suppliers"] = [{"name": r["party__name"], "total": _inr(r["total"])} for r in suppliers]
    elif section == "inventory" and has_any(request.user, "dashboard", "report.stock", "products"):
        ids = list(Product.objects.filter(is_active=True).values_list("id", flat=True)[:400])
        totals = stock_reports._cached_qty_map(ids)
        raw_ids = set(_product_ids(ProductCategory.GoodsType.RAW_MATERIAL))
        fg_ids = set(_product_ids(ProductCategory.GoodsType.FINISHED_GOODS))
        data["raw_qty"] = _dec(sum((totals.get(i, ZERO) for i in raw_ids), ZERO))
        data["finished_qty"] = _dec(sum((totals.get(i, ZERO) for i in fg_ids), ZERO))
        threshold = CompanyProfile.get().low_stock_threshold or ZERO
        data["low"] = sum(1 for q in totals.values() if threshold > 0 and q < threshold)
        reasons = _reason_totals(ids, today)
        data["movement"] = [
            {"label": "Received", "qty": _dec(abs(reasons.get(StockLedger.Reason.RAW_PURCHASE) or ZERO))},
            {"label": "Produced", "qty": _dec(abs(reasons.get(StockLedger.Reason.PRODUCTION) or ZERO))},
            {"label": "Dispatched", "qty": _dec(abs(reasons.get(StockLedger.Reason.DISPATCH) or ZERO))},
        ]
    elif section == "factory" and has_any(request.user, "dashboard", "report.stock", "production"):
        data["raw"] = _factory_block(ProductCategory.GoodsType.RAW_MATERIAL, today)
        data["finished"] = _factory_block(ProductCategory.GoodsType.FINISHED_GOODS, today)
    elif section == "profit" and has_any(request.user, "dashboard", "report.cost_margin", "report.sales"):
        revenue = _money_sum(Bill.objects.filter(bill_date__gte=month_start, bill_date__lte=today), Bill.signed_total_expr())
        cost = _money_sum(
            Purchase.objects.filter(purchase_date__gte=month_start, purchase_date__lte=today),
            Purchase.signed_expr("grand_total"),
        )
        exp = expense.dashboard_kpis(today)["total_month"]
        gross = revenue - cost
        margin = (gross / revenue * 100) if revenue else ZERO
        neg = StockLedger.objects.filter().values("product").annotate(q=Sum(StockQty.row_qty_expr()))
        leak = sum(1 for r in neg if (r["q"] or 0) < 0)
        data.update({
            "revenue": _inr(revenue),
            "cost": _inr(cost + exp),
            "gross": _inr(gross),
            "margin": f"{margin:.1f}%",
            "wastage": "0",
            "leakage": str(leak),
            "note": "Operational snapshot from billed sales, purchases and expenses — not a statutory P&L.",
        })
    else:
        return Response({"ok": False, "error": "Unknown or unauthorized section."}, status=403)
    return Response(data)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def mobile_reports(request):
    date_from, date_to, key = _period(request)
    kind = (request.query_params.get("kind") or "").strip()
    user = request.user
    cards = []
    for ckey, label, feat, url_name in REPORT_CARDS:
        if not has_access(user, feat) and not (feat == "report.pending_slips" and has_access(user, "gate")):
            continue
        try:
            view_url = reverse(url_name)
        except Exception:
            view_url = ""
        q = f"?from={date_from.isoformat()}&to={date_to.isoformat()}"
        cards.append({
            "key": ckey,
            "label": label,
            "view_url": f"{view_url}{q}" if view_url else "",
            "csv_url": f"{view_url}{q}&csv=1" if view_url else "",
        })
    kind_alias = {
        "receivable-statement": "receivables",
        "payable-statement": "payables",
        "sales-book": "sales",
        "purchase-book": "purchase",
    }
    kind = kind_alias.get(kind, kind)
    summary = {}
    rows = []
    if kind == "sales" and has_any(user, "report.sales", "bills", "dashboard"):
        bills = (
            Bill.objects.filter(bill_date__gte=date_from, bill_date__lte=date_to)
            .select_related("party")[:40]
        )
        summary = {
            "title": "Sales",
            "total": _inr(_money_sum(
                Bill.objects.filter(bill_date__gte=date_from, bill_date__lte=date_to),
                Bill.signed_total_expr(),
            )),
        }
        rows = [{
            "id": b.pk, "title": b.bill_no, "sub": f"{b.party.name} · {b.bill_date.strftime('%d %b')}",
            "value": _inr(b.grand_total), "route": f"/sales/{b.pk}",
        } for b in bills]
    elif kind == "purchase" and has_any(user, "report.purchase", "purchases", "dashboard"):
        purs = (
            Purchase.objects.filter(purchase_date__gte=date_from, purchase_date__lte=date_to)
            .select_related("party")[:40]
        )
        summary = {
            "title": "Purchase",
            "total": _inr(_money_sum(
                Purchase.objects.filter(purchase_date__gte=date_from, purchase_date__lte=date_to),
                Purchase.signed_expr("grand_total"),
            )),
        }
        rows = [{
            "id": p.pk, "title": p.purchase_no, "sub": f"{p.party.name} · {p.purchase_date.strftime('%d %b')}",
            "value": _inr(p.grand_total), "route": f"/purchases/{p.pk}",
        } for p in purs]
    elif kind == "dispatch" and has_any(user, "report.dispatch", "dispatch", "gate"):
        slips = (
            Dispatch.objects.filter(gated_at__date__gte=date_from, gated_at__date__lte=date_to)
            .select_related("party")[:40]
        )
        n = Dispatch.objects.filter(gated_at__date__gte=date_from, gated_at__date__lte=date_to).count()
        summary = {"title": "Dispatch", "total": str(n)}
        rows = [{
            "id": d.pk, "title": d.slip_no, "sub": d.party.name,
            "value": _dispatch_status(d), "route": f"/dispatch/{d.pk}",
        } for d in slips]
    elif kind == "expenses" and has_any(user, "expenses", "report.expenses"):
        from .expense_models import ExpenseLedger

        total = ExpenseLedger.objects.filter(
            expense_date__gte=date_from, expense_date__lte=date_to,
        ).aggregate(t=Sum("amount")).get("t") or ZERO
        summary = {"title": "Expenses", "total": _inr(total)}
    elif kind in {"receivables", "payables"} and has_any(user, "dashboard", "report.customer_ledger", "report.supplier_ledger"):
        recv, pay = _receivables_payables()
        summary = {"title": kind.title(), "total": _inr(recv if kind == "receivables" else pay)}
    elif kind == "backups" and has_any(user, "report.backups", "dashboard"):
        last = BackupRun.objects.filter(result=BackupRun.Result.SUCCESS).first()
        age = int((timezone.now() - last.started_at).total_seconds() // 3600) if last else None
        summary = {"title": "Backup", "total": f"{age}h ago" if age is not None else "No backup"}
    return Response({
        "ok": True,
        "range": key,
        "from": date_from.isoformat(),
        "to": date_to.isoformat(),
        "cards": cards,
        "summary": summary,
        "rows": rows,
    })


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def mobile_search(request):
    q = (request.query_params.get("q") or "").strip()
    if len(q) < 1:
        return Response({"ok": True, "q": q, "groups": []})
    user = request.user
    groups = []

    if has_any(user, "dispatch", "gate", "report.dispatch"):
        slips = (
            Dispatch.objects.filter(
                Q(slip_no__icontains=q) | Q(vehicle_number__icontains=q) | Q(party__name__icontains=q)
            )
            .select_related("party")
            .prefetch_related("lines__product__unit")[:8]
        )
        items = []
        for d in slips:
            items.append({
                "id": d.pk,
                "title": d.slip_no,
                "subtitle": f"{d.party.name} · {_dispatch_status(d)}",
                "route": f"/dispatch/{d.pk}",
            })
        if items:
            groups.append({"key": "dispatch", "label": "DISPATCH", "items": items})

    if has_any(user, "products", "report.stock", "dashboard"):
        products = Product.objects.filter(Q(name__icontains=q) | Q(code__icontains=q), is_active=True)[:8]
        items = [{"id": p.pk, "title": p.name, "subtitle": p.code, "route": f"/products/{p.pk}"} for p in products]
        if items:
            groups.append({"key": "product", "label": "PRODUCT", "items": items})

    if has_any(user, "customers", "suppliers", "report.customer_ledger", "report.supplier_ledger"):
        pq = Party.objects.filter(Q(name__icontains=q) | Q(code__icontains=q), is_active=True)
        if not has_any(user, "suppliers", "report.supplier_ledger"):
            pq = pq.filter(party_type__in=["customer", "both"])
        elif not has_any(user, "customers", "report.customer_ledger"):
            pq = pq.filter(party_type__in=["supplier", "both"])
        items = [{
            "id": p.pk, "title": p.name, "subtitle": p.code,
            "route": f"/customers/{p.pk}" if p.is_customer else f"/suppliers/{p.pk}",
        } for p in pq[:8]]
        if items:
            groups.append({"key": "party", "label": "CUSTOMER / SUPPLIER", "items": items})

    if has_any(user, "bills", "report.sales"):
        bills = Bill.objects.filter(Q(bill_no__icontains=q) | Q(party__name__icontains=q)).select_related("party")[:6]
        items = [{
            "id": b.pk, "title": b.bill_no, "subtitle": f"{b.party.name} · {_inr(b.grand_total)}",
            "route": f"/sales/{b.pk}",
        } for b in bills]
        if items:
            groups.append({"key": "bill", "label": "INVOICE", "items": items})

    if has_any(user, "purchases", "report.purchase"):
        purs = Purchase.objects.filter(
            Q(purchase_no__icontains=q) | Q(party__name__icontains=q)
        ).select_related("party")[:6]
        items = [{
            "id": p.pk, "title": p.purchase_no, "subtitle": f"{p.party.name} · {_inr(p.grand_total)}",
            "route": f"/purchases/{p.pk}",
        } for p in purs]
        if items:
            groups.append({"key": "purchase", "label": "PURCHASE", "items": items})

    return Response({"ok": True, "q": q, "groups": groups})


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def mobile_notifications(request):
    user = request.user
    allowed = notification_kinds(user)
    muted = _muted_kinds(user)
    tab = (request.query_params.get("tab") or "all").strip()
    qs = AppNotification.objects.filter(kind__in=allowed).exclude(kind__in=muted)
    if tab == "unread":
        qs = qs.filter(is_read=False)
    elif tab == "critical":
        qs = qs.filter(priority=AppNotification.Priority.MAX)
    elif tab == "action":
        qs = qs.filter(priority__in=[AppNotification.Priority.HIGH, AppNotification.Priority.MAX])
    rows = []
    for note in qs[:80]:
        entity_type, entity_id, action = _link_entity(note)
        bucket = _priority_bucket(note)
        rows.append({
            "id": note.pk,
            "kind": note.kind,
            "category": KIND_LABEL.get(note.kind, note.kind),
            "priority": bucket,
            "title": note.title,
            "message": note.message,
            "at": timezone.localtime(note.created_at).strftime("%d %b %H:%M"),
            "unread": not note.is_read,
            "action": action,
            "entity_type": entity_type,
            "entity_id": entity_id,
            "route": _note_route(entity_type, entity_id, action, note.kind),
        })
    return Response({"ok": True, "tab": tab, "notifications": rows})


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def mobile_notification_read(request, pk: int):
    allowed = notification_kinds(request.user)
    note = AppNotification.objects.filter(pk=pk, kind__in=allowed).first()
    if note is None:
        return Response({"ok": False, "error": "Not found."}, status=404)
    if not note.is_read:
        note.is_read = True
        note.save(update_fields=["is_read"])
    return Response({"ok": True})


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def mobile_notification_read_all(request):
    allowed = notification_kinds(request.user)
    AppNotification.objects.filter(is_read=False, kind__in=allowed).update(is_read=True)
    return Response({"ok": True})


@api_view(["GET", "POST"])
@permission_classes([IsAuthenticated])
def mobile_notification_prefs(request):
    user = request.user
    if request.method == "POST":
        body = request.data if hasattr(request, "data") else {}
        channels = body.get("channels") if isinstance(body, dict) else None
        if not isinstance(channels, dict):
            return Response({"ok": False, "error": "channels object required."}, status=400)
        allowed = notification_kinds(user)
        clean = {}
        for kind, row in channels.items():
            if kind not in allowed:
                continue
            if not isinstance(row, dict):
                continue
            clean[kind] = {
                "in_app": bool(row.get("in_app", True)),
                "sound": bool(row.get("sound", True)),
                "push": bool(row.get("push", True)),
            }
        obj, _ = NotificationPreference.objects.get_or_create(user=user)
        obj.channels = clean
        obj.save()
    return Response({
        "ok": True,
        "channels": _prefs_for(user),
        "labels": {k: KIND_LABEL.get(k, k) for k in notification_kinds(user)},
        "push_note": "Push uses the company ntfy topic. In-app and sound are per user.",
    })
