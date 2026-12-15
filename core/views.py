"""Web UI views. Access is per feature / report / notification grant.
Superusers see everything. See core.access."""

import base64
import csv
import io
import json
import re
import zipfile
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import IntegrityError, models, transaction
from django.db.models.deletion import ProtectedError
from django.db.models import Case, Count, DateField, DecimalField, F, Q, Sum, Value, When
from django.db.models.functions import Coalesce, TruncDate, TruncMonth
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone

from .branding import CREDIT_PREFIX, credit_line
from .tutorial import write_blocked
from .einvoice import build_payload, preflight

from .forms import (
    BillChargeFormSet,
    BillForm,
    BillFormatForm,
    BillLineFormSet,
    BomFormSet,
    BankAccountForm,
    CompanyProfileForm,
    DispatchForm,
    DispatchLineFormSet,
    EmptyReturnForm,
    EmptyReturnLineFormSet,
    PackingMaterialForm,
    PartyForm,
    PartyVoucherBillAdjustFormSet,
    PartyVoucherLineFormSet,
    ProductForm,
    ProductionEntryForm,
    ProductionEntryLineFormSet,
    PurchaseAccountForm,
    PurchaseChargeAccountForm,
    PurchaseChargeFormSet,
    PurchaseForm,
    PurchaseLineFormSet,
    UnitForm,
    UserManageForm,
    VoucherForm,
)
from .models import (
    OPENING_ADJUST_NO,
    AppNotification,
    BackupRun,
    BankAccount,
    Bill,
    BillFormat,
    BillFormatAsset,
    BillLine,
    BomLine,
    Booking,
    CompanyProfile,
    Dispatch,
    EmptyReturn,
    EntryMode,
    Party,
    PartyVoucher,
    PartyVoucherBillAdjust,
    PartyVoucherLine,
    Product,
    ProductCategory,
    ProductionEntry,
    ProductRateValue,
    PackingMaterial,
    PackingTransaction,
    Purchase,
    PurchaseAccount,
    PurchaseChargeAccount,
    PurchaseLine,
    RateCardEntry,
    RateFormula,
    RateVariable,
    RawMaterialPrice,
    StockLedger,
    TwoFactorDevice,
    Unit,
)
from . import (
    ar_reports, auto_adjust, booking_options, booking_position, booking_reports, booking_types, costing,
    detail_reports, factory_stock, hot_cache, ledger_desk, purchase_reports, rate_engine, rate_eval_cache, returnable, sales_reports,
    stock_reports, supplier_reports, unified_ledger,
)
from .party_balance import ar_ap_totals, balances_as_of

DEC0 = Value(Decimal("0"), output_field=DecimalField())


# Login gate only — feature keys are enforced in AccessControlMiddleware.
office = login_required
owner = login_required
# Emergency HTML/chat row ceiling. See docs/report_catalog_audit.md Tier 0.
REPORT_ROW_CAP = 300
PACKING_LEDGER_PAGE = 100
EMPTY_RETURN_PAGE = 50


def _date_range(request, default_days=30):
    today = timezone.localdate()
    try:
        date_from = timezone.datetime.strptime(request.GET.get("from", ""), "%Y-%m-%d").date()
    except ValueError:
        date_from = today - timedelta(days=default_days)
    try:
        date_to = timezone.datetime.strptime(request.GET.get("to", ""), "%Y-%m-%d").date()
    except ValueError:
        date_to = today
    return date_from, date_to


def _safe_delete(request, obj, *, blockers, fail_url, ok_url, ok_message, label=""):
    """POST-only delete. GET redirects to the edit screen. Never 500 on ProtectedError."""
    if request.method != "POST":
        return redirect(fail_url)
    if blockers:
        messages.error(request, "Cannot delete: " + " ".join(blockers))
        return redirect(fail_url)
    shown = label or str(obj)
    try:
        obj.delete()
    except ProtectedError:
        messages.error(
            request,
            f"Cannot delete {shown}: other records still point at it.",
        )
        return redirect(fail_url)
    messages.success(request, ok_message)
    return redirect(ok_url)


def _drop_booking_links(formset):
    """Debit/credit notes must not store a booking line, even if the form posted one."""
    for f in formset.forms:
        cd = getattr(f, "cleaned_data", None)
        if not cd:
            continue
        cd["booking_line"] = None
        if getattr(f, "instance", None) is not None:
            f.instance.booking_line_id = None


def _agreed_extensions(request):
    """``booking_extend`` = JSON {booking line id: qty} the user confirmed adding."""
    try:
        raw = json.loads(request.POST.get("booking_extend") or "{}")
    except (TypeError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    out = {}
    for key, val in raw.items():
        try:
            pk = int(key)
            qty = Decimal(str(val))
        except (TypeError, ValueError, InvalidOperation):
            continue
        if pk > 0 and qty > 0:
            out[pk] = qty
    return out


def _posted_json_list(request, name):
    """A JSON list posted by a voucher form; anything malformed reads as empty."""
    try:
        raw = json.loads(request.POST.get(name) or "[]")
    except (TypeError, ValueError):
        return []
    return [x for x in raw if isinstance(x, dict)] if isinstance(raw, list) else []


def _booking_draw_items(formset, qty_field):
    items = []
    for f in formset.forms:
        cd = getattr(f, "cleaned_data", None) or {}
        if not cd or cd.get("DELETE"):
            continue
        bl = cd.get("booking_line")
        if not bl:
            continue
        items.append((bl, cd.get("product"), cd.get(qty_field)))
    return items


# ---------------------------------------------------------------- dashboard

def _monthly_chart(qs, date_field, amount_expr):
    today = timezone.localdate()
    start = (today.replace(day=1) - timedelta(days=365)).replace(day=1)
    rows = (
        qs.filter(**{f"{date_field}__gte": start})
        .annotate(m=TruncMonth(date_field))
        .values("m")
        .annotate(total=Sum(amount_expr))
        .order_by("m")
    )
    return {
        "labels": [r["m"].strftime("%b %y") for r in rows if r["m"]],
        "values": [float(r["total"] or 0) for r in rows if r["m"]],
    }


def _receivables_payables():
    """Split party ledger nets: customer Dr → AR, supplier Cr → AP."""
    return ar_ap_totals()


def _dashboard_snapshot() -> dict:
    """Build a pickle-safe dashboard payload. Miss path only — hits skip Postgres."""
    today = timezone.localdate()
    prod_today = stock_reports.filter_stock_dates(
        StockLedger.objects.filter(reason=StockLedger.Reason.PRODUCTION),
        date_from=today, date_to=today,
    ).aggregate(kg=Coalesce(Sum("delta_kg"), DEC0), units=Coalesce(Sum("delta_units"), DEC0))
    dispatches_today = Dispatch.objects.filter(gated_at__date=today).count()

    # Read-time stock KPIs use cached_stock (write-time projection). Avoid per-SKU
    # ledger SUM via Product.on_hand — that path is O(products) aggregates.
    stock_value = (
        Product.objects.filter(is_active=True).aggregate(
            v=Coalesce(Sum(F("cached_stock") * F("sale_rate")), DEC0),
        )["v"]
    )

    receivables, payables = _receivables_payables()

    sales_chart = _monthly_chart(Bill.objects.all(), "bill_date", Bill.signed_total_expr())
    purchase_chart = _monthly_chart(
        Purchase.objects.all(), "purchase_date", Purchase.signed_expr("grand_total"),
    )

    top_customers = list(
        Bill.objects.filter(bill_date__gte=today - timedelta(days=365))
        .values("party__name")
        .annotate(total=Sum(Bill.signed_total_expr()))
        .order_by("-total")[:5]
    )
    for row in top_customers:
        row["total"] = float(row["total"] or 0)

    recent_rows = (
        StockLedger.objects.select_related("product", "product__unit")
        .exclude(stock_reports.cancelled_dispatch_q())[:6]
    )
    last_backup = BackupRun.objects.filter(result=BackupRun.Result.SUCCESS).first()
    backup_age_h = None
    if last_backup:
        backup_age_h = int((timezone.now() - last_backup.started_at).total_seconds() // 3600)

    pending_slips = Dispatch.pending_gate().count()
    unbilled_slips = Dispatch.pending_bill().count()
    pending_bookings = Booking.objects.filter(
        status__in=Booking.COMMITTED_STATUSES,
    ).count()

    cost_products = list(
        Product.objects.filter(
            used_in_boms__isnull=False, is_active=True, price_history__isnull=False,
        )
        .distinct()
        .select_related("unit")[:8]
    )
    cost_ids = [p.pk for p in cost_products]
    avg_map = costing.average_raw_cost_map(cost_ids)
    last_map = costing.latest_purchase_map(cost_ids)
    cost_rows = []
    for p in cost_products:
        last, last_date = last_map.get(p.pk, (None, None))
        cost_rows.append(hot_cache.snapshot_cost_row(
            p, avg_map.get(p.pk, Decimal("0")), last, last_date, p.cached_stock,
        ))
    low_threshold = CompanyProfile.get().low_stock_threshold or Decimal("0")
    low_stock = []
    if low_threshold > 0:
        low_stock = [
            hot_cache.snapshot_low_row(p, p.cached_stock)
            for p in (
                Product.objects.filter(is_active=True, cached_stock__lt=low_threshold)
                .select_related("unit")
                .order_by("cached_stock")[:8]
            )
        ]

    return {
        "prod_today": {
            "kg": str(prod_today["kg"] or 0),
            "units": str(prod_today["units"] or 0),
        },
        "dispatches_today": dispatches_today,
        "stock_value": str(stock_value or 0),
        "receivables": str(receivables or 0),
        "payables": str(payables or 0),
        "sales_chart": json.dumps(sales_chart),
        "purchase_chart": json.dumps(purchase_chart),
        "top_customers": top_customers,
        "recent": [hot_cache.snapshot_recent(r) for r in recent_rows],
        "backup_age_h": backup_age_h,
        "pending_slips": pending_slips,
        "unbilled_slips": unbilled_slips,
        "cost_rows": cost_rows,
        "low_stock": low_stock,
        "low_threshold": str(low_threshold),
        "pending_bookings": pending_bookings,
        "ai_context": {
            "prod_kg": float(prod_today["kg"] or 0),
            "prod_units": float(prod_today["units"] or 0),
            "dispatches_today": dispatches_today,
            "stock_value": float(stock_value or 0),
            "receivables": float(receivables or 0),
            "payables": float(payables or 0),
            "pending_slips": pending_slips,
            "unbilled_slips": unbilled_slips,
            "pending_bookings": pending_bookings,
            "backup_age_h": backup_age_h,
            "low_threshold": float(low_threshold),
            "low_stock": [
                {"code": r["code"], "on_hand": float(r["on_hand"] or 0)}
                for r in low_stock
            ],
            "top_customers": [
                {"name": c["party__name"], "total": float(c["total"] or 0)}
                for c in top_customers
            ],
        },
    }


@office
def dashboard(request):
    return render(
        request, "core/dashboard.html",
        hot_cache.hydrate_dashboard(hot_cache.get_dashboard(_dashboard_snapshot)),
    )


# ---------------------------------------------------------------- masters

@office
def party_list(request):
    kind = request.GET.get("type", "customer")
    qs = Party.objects.all()
    if kind == "customer":
        qs = qs.filter(party_type__in=["customer", "both"])
    elif kind == "supplier":
        qs = qs.filter(party_type__in=["supplier", "both"])

    name_q = (request.GET.get("name") or "").strip()
    city_q = (request.GET.get("city") or "").strip()
    code_q = (request.GET.get("code") or "").strip()
    search_q = (request.GET.get("q") or "").strip()
    if name_q:
        qs = qs.filter(name__icontains=name_q)
    if city_q:
        qs = qs.filter(city__icontains=city_q)
    if code_q:
        qs = qs.filter(code__icontains=code_q)
    if search_q:
        qs = qs.filter(
            models.Q(name__icontains=search_q)
            | models.Q(code__icontains=search_q)
            | models.Q(address__icontains=search_q)
            | models.Q(mobile__icontains=search_q)
            | models.Q(phone__icontains=search_q)
            | models.Q(city__icontains=search_q)
        )

    cities = (
        Party.objects.exclude(city="")
        .values_list("city", flat=True).distinct().order_by("city")
    )
    parties = [(p, p.cached_balance) for p in qs[:REPORT_ROW_CAP]]
    return render(request, "core/party_list.html", {
        "parties": parties, "kind": kind, "cities": cities,
        "name_q": name_q, "city_q": city_q, "code_q": code_q, "search_q": search_q,
    })


@office
def party_form(request, pk=None):
    """INTAC-style Customers/Suppliers window: New / Edit / Delete / Save / Print / View / Exit."""
    party = get_object_or_404(Party, pk=pk) if pk else None
    kind = request.GET.get("type") or request.POST.get("party_type") or "customer"
    if party:
        kind = "supplier" if party.party_type == Party.Type.SUPPLIER else "customer"
    elif kind not in ("customer", "supplier"):
        kind = "customer"

    mode = request.GET.get("mode") or ("edit" if party else "new")
    if party and "mode" not in request.GET and request.method == "GET":
        mode = "view"
    readonly = mode == "view"

    form = PartyForm(request.POST or None, instance=party)
    if party is None and not request.POST:
        form.fields["party_type"].initial = kind

    if request.method == "POST":
        blocked = write_blocked(request)
        if blocked:
            return blocked
    if request.method == "POST" and form.is_valid() and not readonly:
        obj = form.save(commit=False)
        if party is None:
            obj.party_type = kind
            obj.pk = None
            obj.code = ""  # force next incremental code
        obj.save()
        messages.success(request, f"Saved {obj.name} ({obj.code}).")
        return redirect(f"{reverse('party-edit', args=[obj.pk])}?type={kind}&mode=view")

    display_code = party.code if party else Party.next_code(kind)
    title = "Suppliers" if kind == "supplier" else "Customers"
    return render(request, "core/party_form.html", {
        "form": form, "party": party, "kind": kind, "mode": mode,
        "readonly": readonly, "window_title": title,
        "blockers": party.delete_blockers() if party else [],
        "display_code": display_code,
        "code_locked": True,
    })


@office
def party_delete(request, pk):
    """POST-only. GET /parties/<id>/delete/ is not a page — goes back to edit."""
    blocked = write_blocked(request)
    if blocked:
        return blocked
    party = get_object_or_404(Party, pk=pk)
    kind = party.party_type if party.party_type != "both" else "customer"
    name = party.name
    return _safe_delete(
        request, party,
        blockers=party.delete_blockers(),
        fail_url=f"{reverse('party-edit', args=[pk])}?type={kind}&mode=view",
        ok_url=f"{reverse('party-list')}?type={kind}",
        ok_message=f"Deleted {name}.",
        label=name,
    )


@office
def party_print(request, pk):
    party = get_object_or_404(Party, pk=pk)
    company = CompanyProfile.get()
    return render(request, "core/party_print.html", {
        "party": party, "company": company, "balance": party.cached_balance,
    })


@office
def party_check_code(request):
    """AJAX: is this party code free? Used for live uniqueness popup."""
    code = (request.GET.get("code") or "").strip().upper()
    exclude = request.GET.get("exclude") or ""
    if not code:
        return JsonResponse({"ok": True, "empty": True, "suggested": Party.next_code(request.GET.get("type") or "customer")})
    qs = Party.objects.filter(code__iexact=code)
    if exclude.isdigit():
        qs = qs.exclude(pk=int(exclude))
    taken = qs.exists()
    suggested = Party.next_code(request.GET.get("type") or "customer")
    return JsonResponse({
        "ok": not taken,
        "code": code,
        "suggested": suggested,
        "message": (
            f"Code “{code}” is already used. Codes must be unique.\n"
            f"Next free code: {suggested}"
            if taken else ""
        ),
    })


@office
def party_ledger(request, pk):
    party = get_object_or_404(Party, pk=pk)
    date_from, date_to = _date_range(request, default_days=365)
    rows = party.ledger_rows(date_from=date_from, date_to=date_to)
    total_dr = sum(r["debit"] for r in rows)
    total_cr = sum(r["credit"] for r in rows)
    opening = party.balance_as_of(date_from - timedelta(days=1))
    closing = rows[-1]["balance"] if rows else opening
    return render(request, "core/party_ledger.html", {
        "party": party, "rows": rows, "date_from": date_from, "date_to": date_to,
        "total_dr": total_dr, "total_cr": total_cr, "closing": closing,
        "opening": opening,
    })


@office
def product_list(request):
    products = Product.objects.select_related("party", "unit").all()
    type_filter = request.GET.get("type", "")
    if type_filter in ("standard", "customised"):
        products = products.filter(product_type=type_filter)
    stage_filter = request.GET.get("stage", "")
    if stage_filter in Product.Stage.values:
        products = products.filter(stage=stage_filter)
    else:
        stage_filter = ""
    products = products[:REPORT_ROW_CAP]
    return render(request, "core/product_list.html", {
        "products": products, "type_filter": type_filter,
        "stage_filter": stage_filter, "stage_choices": Product.Stage.choices,
    })


@office
def product_form(request, pk=None):
    product = get_object_or_404(Product, pk=pk) if pk else None
    mode = request.GET.get("mode", "edit" if not product else "view")
    if not product:
        mode = "edit"
    readonly = mode == "view" and product is not None

    form = ProductForm(request.POST or None, instance=product)
    formset = BomFormSet(request.POST or None, instance=product)
    raw_qs = Product.objects.filter(is_active=True)
    if product:
        raw_qs = raw_qs.exclude(pk=product.pk)
    for f in formset.forms:
        f.fields["raw_material"].queryset = raw_qs
        f.fields["raw_material"].required = False
        f.fields["qty_per_unit"].required = False
        if readonly:
            for fld in f.fields.values():
                fld.disabled = True
    if readonly:
        for fld in form.fields.values():
            fld.disabled = True

    if request.method == "POST":
        blocked = write_blocked(request)
        if blocked:
            return blocked
    if request.method == "POST" and not readonly and form.is_valid():
        # Validate composition before insert. A raw material with no qty used
        # to pass the form (qty is not required on the widget) and INSERT NULL.
        draft = form.save(commit=False)
        bom_qs = Product.objects.filter(is_active=True)
        if draft.pk:
            bom_qs = bom_qs.exclude(pk=draft.pk)
        formset = BomFormSet(request.POST, instance=draft)
        for f in formset.forms:
            f.fields["raw_material"].queryset = bom_qs
            f.fields["raw_material"].required = False
            f.fields["qty_per_unit"].required = False
        if formset.is_valid():
            try:
                with transaction.atomic():
                    draft.save()
                    formset.instance = draft
                    formset.save()
                    _save_product_rate_values(draft, request.POST.get("rate_values"))
            except IntegrityError as exc:
                if "qty_per_unit" not in str(exc):
                    raise
                messages.error(request, "Add qty.")
            else:
                messages.success(request, f"Saved {draft.name} ({draft.code}).")
                return redirect(f"{reverse('product-edit', args=[draft.pk])}?mode=view")
        elif any(f.errors.get("qty_per_unit") for f in formset.forms):
            messages.error(request, "Add qty.")

    next_codes = {st: Product.next_code(st) for st in Product.Stage.values}
    if product:
        display_code = product.code
    else:
        display_code = ""

    # Map product id → unit code for composition UI; JSON feeds the search pane.
    raw_products = list(
        Product.objects.filter(is_active=True).select_related("unit").values(
            "id", "name", "code", "hsn_code", "product_type", "unit__code",
        )
    )
    unit_map = {
        str(p["id"]): (p["unit__code"] or "NOS")
        for p in raw_products
    }

    return render(request, "core/product_form.html", {
        "form": form, "formset": formset, "product": product,
        "display_code": display_code,
        "next_codes_json": json.dumps(next_codes),
        "stage_flags_json": json.dumps({
            st: Product.stage_defaults(st) for st in Product.Stage.values
        }),
        "wire_stages_json": json.dumps(list(Product.WIRE_STAGES)),
        "makes_from": (
            list(Product.objects.filter(pk__in=product.makes_from()).order_by("code"))
            if product else []
        ),
        "mode": mode, "readonly": readonly,
        "blockers": product.delete_blockers() if product else [],
        "window_title": "Products",
        "unit_map_json": json.dumps(unit_map),
        "products_json": json.dumps(raw_products, default=str),
        "parties_json": json.dumps(list(
            Party.objects.filter(is_active=True).order_by("name").values(
                "id", "name", "code", "city", "gstin", "party_type",
            )
        ), default=str),
        "unit_form": UnitForm(),
        "uqc_choices": Unit.UQC_CHOICES,
        "avg_cost": costing.average_raw_cost(product) if product else None,
        "unit_cost": costing.unit_cost(product) if product else None,
    })


@office
def product_price_history(request, pk):
    """Purchase-price book for one product (weighted-average cost source)."""
    product = get_object_or_404(Product.objects.select_related("unit"), pk=pk)
    date_from, date_to = _date_range(request, default_days=365)
    rows = list(product.price_history.filter(
        effective_from__gte=date_from, effective_from__lte=date_to,
    ).select_related("purchase_line__purchase"))
    for r in rows:
        r.amount = (r.qty * r.rate).quantize(Decimal("0.01"))
    avg = costing.average_raw_cost(product, as_of=date_to, date_from=date_from)
    avg_all = costing.average_raw_cost(product)
    return render(request, "core/product_price_history.html", {
        "product": product,
        "rows": rows,
        "date_from": date_from,
        "date_to": date_to,
        "avg": avg,
        "avg_all": avg_all,
        "unit_cost": costing.unit_cost(product),
        "bom_cost": costing.bom_unit_cost(product),
    })


@office
def product_price_add(request, pk):
    """Manual market / opening rate row (append-only)."""
    blocked = write_blocked(request)
    if blocked:
        return blocked
    product = get_object_or_404(Product, pk=pk)
    if request.method != "POST":
        return redirect("product-price-history", pk=pk)
    try:
        rate = Decimal(str(request.POST.get("rate") or "0"))
        qty = Decimal(str(request.POST.get("qty") or "0"))
    except Exception:
        messages.error(request, "Bad rate or qty.")
        return redirect("product-price-history", pk=pk)
    if rate < 0 or qty <= 0:
        messages.error(request, "Qty must be > 0 and rate ≥ 0.")
        return redirect("product-price-history", pk=pk)
    try:
        effective = timezone.datetime.strptime(
            request.POST.get("effective_from") or "", "%Y-%m-%d",
        ).date()
    except ValueError:
        effective = timezone.localdate()
    source = request.POST.get("source") or RawMaterialPrice.Source.MARKET
    if source not in RawMaterialPrice.Source.values:
        source = RawMaterialPrice.Source.MARKET
    note = (request.POST.get("note") or "").strip()[:200]
    RawMaterialPrice.objects.create(
        product=product, effective_from=effective, qty=qty, rate=rate,
        source=source, note=note,
    )
    messages.success(request, f"Price row added for {product.code}.")
    return redirect("product-price-history", pk=pk)

def _save_product_rate_values(product: Product, raw: str | None) -> None:
    """Upsert the product-scope variable values posted by the Rates tab."""
    if not product.category_id:
        return
    try:
        payload = json.loads(raw or "{}")
    except ValueError:
        return
    if not isinstance(payload, dict):
        return
    for var in product.category.variables.filter(scope=RateVariable.Scope.PRODUCT):
        if var.code not in payload:
            continue
        try:
            value = Decimal(str(payload[var.code]))
        except (InvalidOperation, ValueError, TypeError):
            value = None
        if value is None:
            continue
        ProductRateValue.objects.update_or_create(
            product=product, variable=var, defaults={"value": value},
        )


def _packaging_type_pk(raw):
    if raw in (None, "", False, 0, "0"):
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


@office
def product_delete(request, pk):
    blocked = write_blocked(request)
    if blocked:
        return blocked
    product = get_object_or_404(Product, pk=pk)
    name, code = product.name, product.code
    return _safe_delete(
        request, product,
        blockers=product.delete_blockers(),
        fail_url=f"{reverse('product-edit', args=[pk])}?mode=view",
        ok_url="product-list",
        ok_message=f"Deleted {name} ({code}).",
        label=f"{name} ({code})",
    )


@office
def unit_create(request):
    """AJAX or form POST: add a custom unit. Returns JSON when Accept/XHR."""
    Unit.ensure_standards()
    form = UnitForm(request.POST or None)
    wants_json = (
        request.headers.get("X-Requested-With") == "XMLHttpRequest"
        or "application/json" in (request.headers.get("Accept") or "")
    )
    if request.method == "POST" and form.is_valid():
        u = form.save()
        if wants_json:
            return JsonResponse({"ok": True, "id": u.pk, "code": u.code, "name": u.name, "label": str(u)})
        messages.success(request, f"Unit {u.code} added.")
        return redirect(request.GET.get("next") or "product-new")
    if wants_json and request.method == "POST":
        return JsonResponse({"ok": False, "errors": form.errors}, status=400)
    return render(request, "core/unit_form.html", {"form": form})


@office
def product_print_list(request):
    products = Product.objects.select_related("party", "unit").all()
    type_filter = request.GET.get("type", "")
    if type_filter in ("standard", "customised"):
        products = products.filter(product_type=type_filter)
    stage_filter = request.GET.get("stage", "")
    if stage_filter in Product.Stage.values:
        products = products.filter(stage=stage_filter)
    products = products[:REPORT_ROW_CAP]
    return render(request, "core/product_print_list.html", {
        "products": products, "type_filter": type_filter,
        "company": CompanyProfile.get(),
    })


# ---------------------------------------------------------------- vouchers

@office
def voucher_list(request, vtype):
    if vtype not in (PartyVoucher.Type.RECEIPT, PartyVoucher.Type.PAYMENT):
        messages.error(request, "Unknown voucher type.")
        return redirect("dashboard")
    qs = PartyVoucher.objects.filter(voucher_type=vtype).select_related("party", "bank")
    date_from = request.GET.get("from") or ""
    date_to = request.GET.get("to") or ""
    if date_from:
        qs = qs.filter(voucher_date__gte=date_from)
    if date_to:
        qs = qs.filter(voucher_date__lte=date_to)
    if not date_from and not date_to:
        qs = qs[:REPORT_ROW_CAP]
    return render(request, "core/voucher_list.html", {
        "vouchers": qs,
        "vtype": vtype,
        "date_from": date_from,
        "date_to": date_to,
    })


@office
def voucher_form(request, vtype, pk=None):
    if vtype not in (PartyVoucher.Type.RECEIPT, PartyVoucher.Type.PAYMENT):
        messages.error(request, "Unknown voucher type.")
        return redirect("dashboard")

    BankAccount.ensure_defaults()
    PurchaseAccount.ensure_defaults()

    voucher = get_object_or_404(
        PartyVoucher.objects.select_related("party", "bank").prefetch_related("lines", "bill_adjusts"),
        pk=pk, voucher_type=vtype,
    ) if pk else None

    mode = request.GET.get("mode") or ("edit" if voucher is None else "view")
    if voucher and "mode" not in request.GET and request.method == "GET":
        mode = "view"
    readonly = mode == "view"

    form = VoucherForm(request.POST or None, instance=voucher, voucher_type=vtype)
    line_formset = PartyVoucherLineFormSet(
        request.POST or None, instance=voucher, prefix="lines",
    )
    adjust_formset = PartyVoucherBillAdjustFormSet(
        request.POST or None, instance=voucher, prefix="adjusts",
    )

    if request.method == "POST":
        blocked = write_blocked(request)
        if blocked:
            return blocked

    if request.method == "POST" and not readonly:
        if form.is_valid() and line_formset.is_valid() and adjust_formset.is_valid():
            lines_data = [
                f for f in line_formset.forms
                if f.cleaned_data and not f.cleaned_data.get("DELETE")
                and f.cleaned_data.get("amount") and f.cleaned_data.get("account_key")
            ]
            if not lines_data:
                messages.error(request, "Add at least one Account / Amount line.")
            else:
                total = sum((f.cleaned_data["amount"] for f in lines_data), Decimal("0"))
                first_party = next(
                    (f.cleaned_data.get("_party") for f in lines_data if f.cleaned_data.get("_party")),
                    None,
                )
                v = form.save(commit=False)
                v.voucher_type = vtype
                v.amount = total
                v.party = first_party
                if voucher is None:
                    v.created_by = request.user
                manual_adjusts = [
                    af.cleaned_data for af in adjust_formset.forms
                    if af.cleaned_data and not af.cleaned_data.get("DELETE")
                    and (af.cleaned_data.get("adjust_amt") or 0) > 0
                    and not af.cleaned_data.get("is_auto")
                ]
                prev_parties = auto_adjust.voucher_party_ids(voucher) if voucher else []
                v.save()
                v.lines.all().delete()
                v.bill_adjusts.all().delete()
                for i, f in enumerate(lines_data):
                    PartyVoucherLine.objects.create(
                        voucher=v,
                        party=f.cleaned_data.get("_party"),
                        ledger_account=f.cleaned_data.get("_ledger"),
                        amount=f.cleaned_data["amount"],
                        narration=f.cleaned_data.get("narration") or "",
                        sort_order=i,
                    )
                for cd in manual_adjusts:
                    PartyVoucherBillAdjust.objects.create(
                        voucher=v,
                        bill=cd.get("bill"),
                        purchase=cd.get("purchase"),
                        bill_no=cd.get("bill_no") or "",
                        bill_date=cd.get("bill_date"),
                        bill_amt=cd.get("bill_amt") or Decimal("0"),
                        due_amt=cd.get("due_amt") or Decimal("0"),
                        adjust_amt=cd.get("adjust_amt") or Decimal("0"),
                        through=cd.get("through") or "",
                    )
                auto_adjust.rebuild_parties(*prev_parties, *auto_adjust.voucher_party_ids(v))
                v.refresh_from_db(fields=["against"])
                label = v.get_voucher_type_display()
                messages.success(
                    request,
                    f"{label} {v.voucher_no} saved: ₹{v.amount}"
                    + (f" — {v.party.name}" if v.party_id else "") + ".",
                )
                return redirect("voucher-edit", vtype=vtype, pk=v.pk)

    # Account catalogue for HELP lookup (default ledgers + parties)
    parties = Party.objects.filter(is_active=True).order_by("name")
    ledgers = PurchaseAccount.objects.filter(is_active=True)
    account_catalog = []
    for la in ledgers:
        account_catalog.append({
            "key": f"ledger:{la.pk}",
            "name": la.name,
            "code": "",
            "type": "default",
            "address": f"PUR A/c · {la.get_region_display()} · GST {la.gst_percent}%",
        })
    for p in parties:
        addr = " ".join(x for x in (p.address_line1, p.address_line2, p.city) if x)
        account_catalog.append({
            "key": f"party:{p.pk}",
            "name": p.name,
            "code": p.code or "",
            "type": p.party_type,
            "address": addr,
            "mobile": p.mobile or "",
            "city": p.city or "",
        })

    banks = BankAccount.objects.filter(is_active=True)
    cash_bal = PartyVoucher.cash_balance()

    existing_lines = []
    existing_adjusts = []
    if voucher:
        for line in voucher.lines.select_related("party", "ledger_account"):
            existing_lines.append({
                "key": f"party:{line.party_id}" if line.party_id else f"ledger:{line.ledger_account_id}",
                "name": line.account_label,
                "amount": str(line.amount),
                "narration": line.narration or "",
            })
        for adj in voucher.bill_adjusts.all():
            existing_adjusts.append({
                "bill_id": adj.bill_id or "",
                "purchase_id": adj.purchase_id or "",
                "bill_no": adj.bill_no,
                "bill_date": adj.bill_date.isoformat() if adj.bill_date else "",
                "bill_amt": str(adj.bill_amt),
                "due_amt": str(adj.due_amt),
                "adjust_amt": str(adj.adjust_amt),
                "through": adj.through or "",
                "is_auto": adj.is_auto,
            })

    window_title = "Payment Entry" if vtype == PartyVoucher.Type.PAYMENT else "Receipt Entry"
    print_slip_label = "Print Payment (F7)" if vtype == PartyVoucher.Type.PAYMENT else "Print Receipt (F7)"
    return render(request, "core/receipt_form.html", {
        "form": form,
        "line_formset": line_formset,
        "adjust_formset": adjust_formset,
        "vtype": vtype,
        "voucher": voucher,
        "mode": mode,
        "readonly": readonly,
        "window_title": window_title,
        "print_slip_label": print_slip_label,
        "account_catalog_json": json.dumps(account_catalog),
        "existing_lines_json": json.dumps(existing_lines),
        "existing_adjusts_json": json.dumps(existing_adjusts),
        "banks": banks,
        "cash_balance": cash_bal,
        "bills_url_template": reverse("receipt-party-bills", args=[0]).replace("/0/", "/{id}/"),
        "bank_new_url": reverse("bank-new"),
    })


@office
def voucher_delete(request, vtype, pk):
    blocked = write_blocked(request)
    if blocked:
        return blocked
    voucher = get_object_or_404(PartyVoucher, pk=pk, voucher_type=vtype)
    no = voucher.voucher_no
    party_ids = auto_adjust.voucher_party_ids(voucher)
    response = _safe_delete(
        request, voucher,
        blockers=[],
        fail_url=reverse("voucher-edit", args=[vtype, pk]),
        ok_url=reverse("voucher-list", args=[vtype]),
        ok_message=f"{vtype.title()} {no} deleted.",
        label=f"{vtype} {no}",
    )
    auto_adjust.rebuild_parties(*party_ids)
    return response


@office
def voucher_print(request, vtype, pk):
    voucher = get_object_or_404(
        PartyVoucher.objects.select_related("party", "bank").prefetch_related(
            "lines__party", "lines__ledger_account", "bill_adjusts",
        ),
        pk=pk, voucher_type=vtype,
    )
    kind = request.GET.get("doc") or "voucher"
    company = CompanyProfile.get()
    return render(request, "core/voucher_print.html", {
        "voucher": voucher,
        "vtype": vtype,
        "doc": kind,
        "company": company,
    })


@office
def bank_list(request):
    BankAccount.ensure_defaults()
    banks = BankAccount.objects.all()
    return render(request, "core/bank_list.html", {"banks": banks})


@office
def bank_form(request, pk=None):
    """Bank master — Account label + immutable code + bank/branch/A/c/IFSC."""
    if request.method == "POST":
        blocked = write_blocked(request)
        if blocked:
            return blocked
    BankAccount.ensure_defaults()
    bank = get_object_or_404(BankAccount, pk=pk) if pk else None
    mode = request.GET.get("mode") or ("edit" if bank is None else "view")
    if bank and "mode" not in request.GET and request.method == "GET":
        mode = "view"
    readonly = mode == "view"
    form = BankAccountForm(request.POST or None, instance=bank)
    if request.method == "POST" and not readonly and form.is_valid():
        obj = form.save(commit=False)
        if bank is None:
            obj.ensure_code()
        obj.save()
        if request.headers.get("x-requested-with") == "XMLHttpRequest" or request.GET.get("json"):
            return JsonResponse({
                "ok": True, "id": obj.pk, "name": obj.name,
                "label": obj.display_label, "code": obj.code,
            })
        messages.success(request, f"Bank {obj.code} — {obj.name} saved.")
        return redirect("bank-edit", pk=obj.pk)
    return render(request, "core/bank_form.html", {
        "form": form, "bank": bank, "mode": mode, "readonly": readonly,
        "display_code": bank.code if bank else BankAccount.next_code(),
        "blockers": bank.delete_blockers() if bank else [],
    })


@office
def bank_delete(request, pk):
    blocked = write_blocked(request)
    if blocked:
        return blocked
    bank = get_object_or_404(BankAccount, pk=pk)
    code = bank.code
    return _safe_delete(
        request, bank,
        blockers=bank.delete_blockers(),
        fail_url=reverse("bank-edit", args=[pk]),
        ok_url="bank-list",
        ok_message=f"Bank {code} deleted.",
        label=f"bank {code}",
    )


@office
def receipt_party_bills(request, party_id):
    """Outstanding bills/purchases JSON for bill-adjust grid (optional allocation)."""
    party = get_object_or_404(Party, pk=party_id)
    exclude_voucher = request.GET.get("voucher")
    outstanding = party.outstanding_bills()

    def key_of(kind, bill_id, purchase_id, bill_no):
        if bill_id:
            return ("bill", bill_id)
        if purchase_id:
            return ("purchase", purchase_id)
        if kind == "opening" or bill_no == OPENING_ADJUST_NO:
            return ("opening",)
        return ("no", bill_no)

    # Editing: this voucher's own adjusts go back into Due, and docs it fully
    # settled (no longer outstanding) still need a row so they survive re-save.
    own = {}
    own_rows = {}
    if exclude_voucher:
        voucher = PartyVoucher.objects.filter(pk=exclude_voucher).first()
        for adj in PartyVoucherBillAdjust.objects.filter(
            voucher_id=exclude_voucher,
        ).select_related("bill", "purchase"):
            if adj.bill_id and adj.bill.party_id != party.pk:
                continue
            if adj.purchase_id and adj.purchase.party_id != party.pk:
                continue
            key = key_of("", adj.bill_id, adj.purchase_id, adj.bill_no)
            own[key] = own.get(key, Decimal("0")) + adj.adjust_amt
            own_rows.setdefault(key, adj)

    rows = []
    for row in outstanding:
        key = key_of(
            row["kind"], row["bill"] and row["bill"].pk, row["purchase"] and row["purchase"].pk,
            row["bill_no"],
        )
        due = (row["due_amt"] + own.pop(key, Decimal("0"))).quantize(Decimal("0.01"))
        rows.append({
            "kind": row["kind"],
            "side": row["side"],
            "bill_id": row["bill"].pk if row["bill"] is not None else "",
            "purchase_id": row["purchase"].pk if row["purchase"] is not None else "",
            "bill_no": row["bill_no"],
            "bill_date": row["bill_date"].isoformat() if row["bill_date"] else "",
            "bill_amt": str(row["bill_amt"]),
            "due_amt": str(due),
        })
    for key, amt in own.items():
        adj = own_rows[key]
        if key[0] in ("bill", "purchase"):
            side = key[0]
        elif key[0] == "opening":
            side = "bill" if (party.opening_balance or 0) > 0 else "purchase"
        else:
            side = "bill" if voucher and voucher.voucher_type == PartyVoucher.Type.RECEIPT else "purchase"
        rows.append({
            "kind": "opening" if key[0] == "opening" else (key[0] if key[0] != "no" else side),
            "side": side,
            "bill_id": adj.bill_id or "",
            "purchase_id": adj.purchase_id or "",
            "bill_no": adj.bill_no,
            "bill_date": adj.bill_date.isoformat() if adj.bill_date else "",
            "bill_amt": str(adj.bill_amt),
            "due_amt": str(amt.quantize(Decimal("0.01"))),
        })
    rows.sort(key=lambda r: (r["kind"] != "opening", r["bill_date"] or "9999", r["bill_no"]))
    return JsonResponse({"bills": rows, "optional": True})


# ---------------------------------------------------------------- purchase

PURCHASE_KINDS = {
    "invoice", "service", "debit", "debit_no_inv", "challan", "journal_credit",
}
PURCHASE_TITLES = {
    "invoice": "Purchase Invoice",
    "service": "Service Charges Purchase",
    "debit": "Debit Note",
    "debit_no_inv": "Debit Note Without Inventory",
    "challan": "Purchase Challan",
    "journal_credit": "Journal Credit Note",
}


def _purchase_kind(request, purchase=None) -> str:
    if purchase is not None:
        return purchase.voucher_kind
    raw = (request.POST.get("kind") or request.GET.get("kind") or "invoice").strip()
    return raw if raw in PURCHASE_KINDS else "invoice"


@office
def purchase_list(request):
    kind = (request.GET.get("kind") or "").strip()
    purchases = Purchase.objects.select_related("party", "purchase_account")
    if kind in PURCHASE_KINDS:
        purchases = purchases.filter(doc_type=Purchase.kind_to_doc_type(kind))
    if kind == "debit":
        purchases = purchases.prefetch_related(
            "lines__product", "lines__product__unit", "lines__packing_material",
        )
    purchases = list(purchases[:REPORT_ROW_CAP])
    qty_by_purchase = {}
    for row in (PurchaseLine.objects.filter(purchase__in=purchases)
                .values("purchase_id", "product__unit__code")
                .annotate(qty=Sum("qty"))
                .order_by("purchase_id", "product__unit__code")):
        qty_by_purchase.setdefault(row["purchase_id"], []).append(
            (row["product__unit__code"] or "", row["qty"] or Decimal("0")))
    debit = set(Purchase.DEBIT_TYPES)
    for p in purchases:
        p.qty_parts = qty_by_purchase.get(p.pk, [])
        p.sign = -1 if p.doc_type in debit else 1
    return render(request, "core/purchase_list.html", {
        "purchases": purchases,
        "kind": kind,
        "title": PURCHASE_TITLES.get(kind, "Purchase Voucher"),
        "new_href": reverse("purchase-new") + (f"?kind={kind}" if kind in PURCHASE_KINDS else ""),
    })


@office
def purchase_form(request, pk=None):
    """INTAC Purchase Voucher family: invoice / service / debit notes / challan / journal credit."""
    PurchaseChargeAccount.ensure_defaults()
    PurchaseAccount.ensure_defaults()
    purchase = get_object_or_404(
        Purchase.objects.select_related("party", "purchase_account"), pk=pk,
    ) if pk else None
    kind = _purchase_kind(request, purchase)
    doc_type = Purchase.kind_to_doc_type(kind)
    amount_only = (
        purchase.is_amount_only if purchase else doc_type in Purchase.AMOUNT_ONLY_TYPES
    )
    is_challan = purchase.is_challan if purchase else doc_type == Purchase.DocType.CHALLAN

    mode = request.GET.get("mode") or ("edit" if purchase is None else "view")
    if purchase and "mode" not in request.GET and request.method == "GET":
        mode = "view"
    readonly = mode == "view"

    form = PurchaseForm(request.POST or None, instance=purchase, kind=kind)
    formset = PurchaseLineFormSet(request.POST or None, instance=purchase, prefix="lines")
    charge_formset = PurchaseChargeFormSet(request.POST or None, instance=purchase, prefix="charges")

    if request.method == "POST":
        blocked = write_blocked(request)
        if blocked:
            return blocked
    if request.method == "POST" and not readonly:
        if form.is_valid() and formset.is_valid() and charge_formset.is_valid():
            ignores_booking = doc_type in Purchase.BOOKING_FREE_TYPES
            prev_ids = []
            returns_booking = doc_type == Purchase.DocType.DEBIT_NOTE
            if purchase is not None and (not ignores_booking or returns_booking):
                prev_ids = list(
                    purchase.lines.filter(booking_line_id__isnull=False)
                    .values_list("booking_line__booking_id", flat=True)
                )
            stock_lines = [
                f for f in formset.forms
                if f.cleaned_data and not f.cleaned_data.get("DELETE")
                and (f.cleaned_data.get("product") or f.cleaned_data.get("packing_material"))
            ]
            declared = form.cleaned_data.get("declared_amount") or Decimal("0")
            if amount_only:
                if declared <= 0 and not stock_lines:
                    form.add_error("declared_amount", "Enter an amount.")
            elif not stock_lines:
                form.add_error(None, "Add at least one product or packing line.")
            if not form.errors:
                extend = {}
                try:
                    if ignores_booking:
                        touched = []
                        _drop_booking_links(formset)
                    else:
                        draw_items = _booking_draw_items(formset, "qty")
                        extend = Booking.resolve_extensions(
                            party=form.cleaned_data["party"], kind=Booking.Kind.PURCHASE,
                            items=draw_items, agreed=_agreed_extensions(request),
                            exclude_purchase_id=purchase.pk if purchase else None,
                        )
                        touched = Booking.validate_draws(
                            party=form.cleaned_data["party"], kind=Booking.Kind.PURCHASE,
                            items=draw_items,
                            exclude_purchase_id=purchase.pk if purchase else None,
                            extend=extend,
                        )
                        if doc_type == Purchase.DocType.INVOICE:
                            Booking.validate_supplier_booking_cap(
                                form.cleaned_data["party"],
                                [
                                    (f.cleaned_data.get("product"), f.cleaned_data.get("qty"))
                                    for f in stock_lines
                                ],
                                exclude_purchase_id=purchase.pk if purchase else None,
                                extend=extend,
                            )
                except ValidationError as exc:
                    form.add_error(
                        None,
                        "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc),
                    )
                else:
                    try:
                        with transaction.atomic():
                            obj = form.save(commit=False)
                            if purchase is None:
                                obj.created_by = request.user
                                obj.doc_type = doc_type
                            if obj.purchase_account_id and not request.POST.get("gst_percent"):
                                obj.gst_percent = obj.purchase_account.gst_percent
                            obj.save()
                            Booking.apply_extensions(extend)
                            formset.instance = obj
                            charge_formset.instance = obj
                            formset.save()
                            allocated = obj.allocate_open_bookings(skip_line_ids={
                                f.instance.pk for f in formset.forms
                                if f.instance.pk and f.cleaned_data
                                and f.cleaned_data.get("no_booking")
                                and not f.cleaned_data.get("DELETE")
                            })
                            if returns_booking:
                                allocated += obj.link_return_bookings()
                            if not is_challan:
                                charge_formset.save()
                            tax_posted = form.cleaned_data.get("tax_amount")
                            tax_manual = request.POST.get("tax_manual") == "1"
                            obj.recompute_totals(
                                tax_override=tax_posted if tax_manual else None,
                            )
                            if obj.hits_ledger and obj.grand_total <= 0:
                                raise ValidationError("Voucher amount must be greater than zero.")
                            Booking.refresh_status_ids(set(prev_ids) | set(touched) | set(allocated))
                    except ValidationError as exc:
                        form.add_error(
                            None,
                            "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc),
                        )
                    else:
                        stock_msg = ""
                        if obj.posts_stock_in:
                            stock_msg = "; stock increased."
                        elif obj.posts_stock_out:
                            stock_msg = "; stock returned."
                        elif obj.is_challan:
                            stock_msg = "; goods document only (no stock, no payable)."
                        if not ignores_booking:
                            booking_options.log_rate_overrides(obj, Booking.Kind.PURCHASE)
                        messages.success(
                            request,
                            f"{obj.voucher_title} {obj.purchase_no} saved{stock_msg}",
                        )
                        if request.POST.get("after_save") == "print":
                            return redirect("purchase-print", pk=obj.pk)
                        return redirect(f"{reverse('purchase-edit', args=[obj.pk])}?mode=view")

    products = list(
        Product.objects.filter(is_active=True)
        .select_related("unit", "category")
        .values(
            "id", "name", "code", "hsn_code", "gst_percent",
            "unit_weight_kg", "unit__code", "unit__is_weight",
            "category_id", "category__name",
            "stage", "metal", "can_buy", "can_sell",
        )
    )
    # Picker shows can_buy products; keep anything already on this document pickable.
    in_doc = (
        set(purchase.lines.exclude(product_id=None).values_list("product_id", flat=True))
        if purchase else set()
    )
    for row in products:
        row["in_doc"] = row["id"] in in_doc
    packing_materials = list(
        PackingMaterial.choosable().values("id", "name", "code")
    )
    categories = list(
        ProductCategory.objects.filter(is_active=True).values("id", "name", "code", "goods_type")
    )
    charge_accounts = list(
        PurchaseChargeAccount.objects.filter(is_active=True).values(
            "id", "name", "percent", "before_after", "add_less", "is_tax",
        )
    )
    pur_accounts = list(
        PurchaseAccount.objects.filter(is_active=True).values(
            "id", "name", "tax_type", "region", "gst_percent",
        )
    )
    suppliers = list(
        Party.objects.filter(
            party_type__in=[Party.Type.SUPPLIER, Party.Type.BOTH], is_active=True,
        ).values("id", "name", "code", "city", "address_line1", "gstin", "state_code")
    )
    show_against = kind in ("debit", "debit_no_inv")
    originals = []
    if show_against:
        originals = list(
            form.fields["against_purchase"].queryset.values(
                "id", "purchase_no", "purchase_date", "supplier_bill_no", "party_id",
                "grand_total",
            )
        )
    title = purchase.voucher_title if purchase else PURCHASE_TITLES[kind]
    new_href = reverse("purchase-new") + f"?kind={kind}"
    return render(request, "core/purchase_form.html", {
        "form": form,
        "formset": formset,
        "charge_formset": charge_formset,
        "purchase": purchase,
        "mode": mode,
        "readonly": readonly,
        "products_json": json.dumps(products, default=str),
        "packing_json": json.dumps(packing_materials, default=str),
        "categories_json": json.dumps(categories, default=str),
        "charges_json": json.dumps(charge_accounts, default=str),
        "pur_accounts_json": json.dumps(pur_accounts, default=str),
        "suppliers_json": json.dumps(suppliers, default=str),
        "originals_json": json.dumps(originals, default=str),
        "standing_url": reverse("booking-standing"),
        "booking_options_url": reverse("booking-options"),
        "booking_labels_json": json.dumps(
            booking_options.line_labels(purchase, Booking.Kind.PURCHASE) if purchase else {}
        ),
        "agreed_extend": json.dumps({str(k): str(v) for k, v in _agreed_extensions(request).items()}),
        "material_balances_url": reverse("booking-material-balances"),
        "kind": kind,
        "voucher_title": title,
        "amount_only": amount_only,
        "is_challan": is_challan,
        "show_lines": not amount_only,
        "links_bookings": kind not in ("debit", "debit_no_inv", "journal_credit"),
        "show_charges": not is_challan,
        "show_summary": not is_challan,
        "show_against": show_against,
        "show_cash": not is_challan,
        "show_order_flags": kind == "invoice",
        "date_label": "Invoice Date" if kind in ("invoice", "service") else "Date",
        "number_label": (
            purchase.number_label if purchase else (
                "Debit Note #" if kind in ("debit", "debit_no_inv")
                else "Purchase Challan #" if kind == "challan"
                else "Invoice #"
            )
        ),
        "new_href": new_href,
        "party_edit_url": (
            reverse("party-edit", args=[purchase.party_id]) + "?type=supplier"
            if purchase and purchase.party_id else ""
        ),
    })


@office
def purchase_delete(request, pk):
    blocked = write_blocked(request)
    if blocked:
        return blocked
    purchase = get_object_or_404(Purchase, pk=pk)
    no = purchase.purchase_no
    title = purchase.voucher_title
    return _safe_delete(
        request, purchase,
        blockers=[],
        fail_url=reverse("purchase-edit", args=[pk]),
        ok_url="purchase-list",
        ok_message=f"Deleted {title} {no}; stock reversed if posted.",
        label=f"{title} {no}",
    )


@office
def purchase_print(request, pk):
    purchase = get_object_or_404(
        Purchase.objects.select_related("party", "purchase_account")
        .prefetch_related(
            "lines__product", "lines__packing_material", "charges__charge_account",
        ),
        pk=pk,
    )
    return render(request, "core/purchase_print.html", {
        "purchase": purchase,
        "company": CompanyProfile.get(),
        "show_rate": (not purchase.is_challan) or purchase.print_with_rate,
    })


@office
def purchase_account_list(request):
    """Master for PUR A/c — GST / Local|Interstate|N/A / GST % (unique name)."""
    PurchaseAccount.ensure_defaults()
    accounts = PurchaseAccount.objects.all()
    form = PurchaseAccountForm(request.POST or None)
    edit_pk = request.GET.get("edit")
    edit_obj = get_object_or_404(PurchaseAccount, pk=edit_pk) if edit_pk else None
    if edit_obj and request.method != "POST":
        form = PurchaseAccountForm(instance=edit_obj)

    if request.method == "POST":
        blocked = write_blocked(request)
        if blocked:
            return blocked
        pk = request.POST.get("pk")
        instance = get_object_or_404(PurchaseAccount, pk=pk) if pk else None
        form = PurchaseAccountForm(request.POST, instance=instance)
        if form.is_valid():
            obj = form.save()
            messages.success(request, f"Saved PUR A/c “{obj.name}”.")
            return redirect("purchase-accounts")

    return render(request, "core/purchase_account_list.html", {
        "accounts": accounts, "form": form, "edit_obj": edit_obj,
    })


@office
def purchase_charge_list(request):
    """F9 Other Charges master — add/edit charge options used on purchase voucher."""
    PurchaseChargeAccount.ensure_defaults()
    accounts = PurchaseChargeAccount.objects.all()
    form = PurchaseChargeAccountForm(request.POST or None)
    edit_pk = request.GET.get("edit")
    edit_obj = get_object_or_404(PurchaseChargeAccount, pk=edit_pk) if edit_pk else None
    if edit_obj and request.method != "POST":
        form = PurchaseChargeAccountForm(instance=edit_obj)

    if request.method == "POST":
        blocked = write_blocked(request)
        if blocked:
            return blocked
        pk = request.POST.get("pk")
        instance = get_object_or_404(PurchaseChargeAccount, pk=pk) if pk else None
        form = PurchaseChargeAccountForm(request.POST, instance=instance)
        if form.is_valid():
            obj = form.save()
            messages.success(request, f"Saved charge account “{obj.name}”.")
            return redirect("purchase-charges")

    return render(request, "core/purchase_charge_list.html", {
        "accounts": accounts, "form": form, "edit_obj": edit_obj,
    })


# ---------------------------------------------------------------- production

def _production_product_meta():
    from .stock import StockQty

    products = []
    for p in (
        Product.objects.filter(is_active=True)
        .select_related("unit", "category")
        .prefetch_related("bom_lines__raw_material__unit")
        .annotate(
            su=Coalesce(Sum("ledger_rows__delta_units"), DEC0),
            sk=Coalesce(Sum("ledger_rows__delta_kg"), DEC0),
        )
        .order_by("name")
    ):
        unit_code = StockQty.unit_code(p)
        products.append({
            "id": p.pk,
            "name": p.name,
            "code": p.code or "",
            "hsn": p.hsn_code or "",
            "unit": unit_code,
            "on_hand": float(StockQty.from_deltas(p, p.su, p.sk)),
            "bom": [
                {
                    "raw_id": b.raw_material_id,
                    "name": b.raw_material.name,
                    "code": b.raw_material.code or "",
                    "unit": StockQty.unit_code(b.raw_material),
                    "qty_per_unit": str(b.qty_per_unit),
                }
                for b in p.bom_lines.all()
            ],
        })
    return products


def _copy_docs_payload(exclude_pk=None):
    qs = ProductionEntry.objects.prefetch_related(
        "lines__product", "lines__packing_material",
    ).order_by("-entry_date", "-doc_no")
    if exclude_pk:
        qs = qs.exclude(pk=exclude_pk)
    docs = []
    for e in qs[:80]:
        docs.append({
            "id": e.pk,
            "doc_no": e.doc_no,
            "date": e.entry_date.strftime("%d/%m/%Y"),
            "remarks": e.remarks,
            "lines": [
                {
                    "product": ln.product_id, "qty": str(ln.qty),
                    "remarks": ln.remarks or "",
                    "packing_material": ln.packing_material_id or "",
                    "reel_qty": ln.reel_qty or "",
                }
                for ln in e.lines.all()
            ],
        })
    return docs


@office
def production_list(request):
    entries = (
        ProductionEntry.objects.prefetch_related("lines__product")
        .annotate(line_count=Count("lines"), total_qty=Coalesce(Sum("lines__qty"), DEC0))
        .order_by("-entry_date", "-doc_no", "-pk")
    )
    date_from = date_to = None
    try:
        date_from = timezone.datetime.strptime(request.GET.get("from", ""), "%Y-%m-%d").date()
    except ValueError:
        pass
    try:
        date_to = timezone.datetime.strptime(request.GET.get("to", ""), "%Y-%m-%d").date()
    except ValueError:
        pass
    if date_from and date_to and date_from > date_to:
        date_from, date_to = date_to, date_from
    if date_from:
        entries = entries.filter(entry_date__gte=date_from)
    if date_to:
        entries = entries.filter(entry_date__lte=date_to)
    return render(request, "core/production_list.html", {
        "entries": entries[:300],
        "date_from": date_from.isoformat() if date_from else "",
        "date_to": date_to.isoformat() if date_to else "",
    })


@office
def production_form(request, pk=None):
    if request.method == "POST":
        blocked = write_blocked(request)
        if blocked:
            return blocked
    entry = get_object_or_404(
        ProductionEntry.objects.prefetch_related("lines__product", "lines__packing_material"),
        pk=pk,
    ) if pk else None

    mode = request.GET.get("mode") or ("edit" if entry is None else "view")
    if entry and "mode" not in request.GET and request.method == "GET":
        mode = "view"
    readonly = mode == "view"

    form = ProductionEntryForm(request.POST or None, instance=entry)
    formset = ProductionEntryLineFormSet(request.POST or None, instance=entry, prefix="lines")

    if request.method == "POST" and not readonly:
        if form.is_valid() and formset.is_valid():
            alive = [f for f in formset.forms if f.cleaned_data and not f.cleaned_data.get("DELETE")]
            if not alive:
                form.add_error(None, "Add at least one product line.")
            else:
                is_new = entry is None
                obj = form.save(commit=False)
                if is_new:
                    obj.created_by = request.user
                obj.save()
                formset.instance = obj
                saved = formset.save()
                # Unchanged lines are not saved by the formset, so a resave with
                # the same qty would skip the bill of material. Recalculate those.
                # Fresh query: obj.lines.all() is the prefetch cache and still holds
                # removed lines, which save() would re-insert.
                saved_ids = {row.pk for row in saved}
                for line in obj.lines.exclude(pk__in=saved_ids):
                    line.save()
                if is_new:
                    n = obj.lines.count()
                    qty = obj.lines.aggregate(s=Coalesce(Sum("qty"), DEC0))["s"]
                    from .notify import push
                    push(
                        "entry",
                        f"Production #{obj.doc_no}",
                        f"{n} line(s), {qty} qty",
                        link=reverse("production-edit", args=[obj.pk]),
                    )
                messages.success(request, f"Production #{obj.doc_no} saved; stock updated.")
                return redirect(f"{reverse('production-edit', args=[obj.pk])}?mode=view")

    PackingMaterial.ensure_defaults()
    reels = [
        {"id": m.pk, "label": m.name}
        for m in PackingMaterial.choosable()
    ]
    return render(request, "core/production_form.html", {
        "form": form,
        "formset": formset,
        "entry": entry,
        "mode": mode,
        "readonly": readonly,
        "products_json": json.dumps(_production_product_meta(), default=str),
        "copy_docs_json": json.dumps(_copy_docs_payload(exclude_pk=entry.pk if entry else None), default=str),
        "reels_json": json.dumps(reels),
        "next_doc_no": ProductionEntry.next_doc_no() if entry is None else entry.doc_no,
    })


def _profile_line(doc_no, date, party, product_name, qty, rate, disc):
    disc = disc or Decimal("0")
    net = (rate or Decimal("0")) * (Decimal("1") - disc / Decimal("100"))
    return {
        "doc_no": doc_no or "",
        "date": date.strftime("%d/%m/%Y") if date else "",
        "party": party or "",
        "product": product_name or "",
        "qty": str(qty or 0),
        "rate": str(rate or 0),
        "disc": str(disc),
        "rate_per": str(net.quantize(Decimal("0.01"))),
    }


def _product_profile_payload(product):
    from .stock import StockQty

    sales = [
        _profile_line(
            ln.bill.bill_no, ln.bill.bill_date, ln.bill.party.name,
            ln.description or product.name, ln.units, ln.rate, ln.discount_percent,
        )
        for ln in (
            BillLine.objects.filter(product=product)
            .select_related("bill__party")
            .order_by("-bill__bill_date", "-bill__id", "-id")[:8]
        )
    ]
    purchases = [
        _profile_line(
            ln.purchase.purchase_no, ln.purchase.purchase_date, ln.purchase.party.name,
            ln.product.name, ln.qty, ln.rate, ln.discount_percent,
        )
        for ln in (
            PurchaseLine.objects.filter(product=product)
            .select_related("purchase__party")
            .order_by("-purchase__purchase_date", "-purchase__id", "-id")[:5]
        )
    ]
    return {
        "ok": True,
        "id": product.pk,
        "name": product.name,
        "code": product.code or "",
        "unit": StockQty.unit_code(product),
        "sales_price": str(product.sale_rate or Decimal("0")),
        "cost_price": str(costing.unit_cost(product)),
        "kg": str(product.unit_weight_kg) if product.unit_weight_kg is not None else "",
        "on_hand": str(product.on_hand),
        "purchases": purchases,
        "sales": sales,
    }


@office
def production_product_profile(request, pk):
    """INTAC product profile: last buy/sell + on-hand. Used from production entry."""
    product = get_object_or_404(Product.objects.select_related("unit"), pk=pk)
    return JsonResponse(_product_profile_payload(product))


@office
def production_delete(request, pk):
    blocked = write_blocked(request)
    if blocked:
        return blocked
    entry = get_object_or_404(ProductionEntry, pk=pk)
    no = entry.doc_no
    return _safe_delete(
        request, entry,
        blockers=[],
        fail_url=reverse("production-edit", args=[pk]),
        ok_url="production-list",
        ok_message=f"Deleted production #{no}; stock reversed.",
        label=f"production #{no}",
    )


@office
def production_print(request, pk):
    from .stock import StockQty

    entry = get_object_or_404(
        ProductionEntry.objects.prefetch_related(
            "lines__product__unit",
            "lines__product__bom_lines__raw_material__unit",
            "lines__packing_material",
        ), pk=pk,
    )
    blocks = []
    for ln in entry.lines.all():
        boms = []
        for bom in ln.product.bom_lines.all():
            rm = bom.raw_material
            unit = StockQty.unit_code(rm)
            boms.append({
                "name": rm.name,
                "code": rm.code or "",
                "qty": bom.qty_per_unit,
                "required": (bom.qty_per_unit * ln.qty).quantize(Decimal("0.0001")),
                "unit": unit,
            })
        reel = ""
        if ln.reel_qty and ln.packing_material_id:
            reel = f"{ln.reel_qty} × {ln.packing_material.name}"
        blocks.append({
            "product": ln.product,
            "qty": ln.qty,
            "unit": StockQty.unit_code(ln.product),
            "remarks": ln.remarks or "",
            "reel": reel,
            "boms": boms,
        })
    return render(request, "core/production_print.html", {
        "entry": entry, "company": CompanyProfile.get(), "blocks": blocks,
    })


# ---------------------------------------------------------------- dispatch

@office
def dispatch_list(request):
    """Challan menu opens the single Dispatch report (no separate list)."""
    return redirect("report-dispatch")


@office
def dispatch_detail(request, pk):
    """Full slip detail — including cancelled. Lines shown here, not on the report grid."""
    dispatch = get_object_or_404(
        Dispatch.objects.select_related("party", "bill", "linked_bill", "gated_by", "created_by")
        .prefetch_related("lines__product__unit", "lines__packing_lines__packing_material"),
        pk=pk,
    )
    return render(request, "core/dispatch_detail.html", {"dispatch": dispatch})


@office
def dispatch_form(request, pk=None):
    """Create or edit a dispatch slip (cancelled slips are view-only via detail)."""
    if request.method == "POST":
        blocked = write_blocked(request)
        if blocked:
            return blocked
    dispatch = None
    if pk is not None:
        dispatch = get_object_or_404(
            Dispatch.objects.prefetch_related("lines__packing_lines__packing_material"),
            pk=pk,
        )
        if not dispatch.is_editable:
            messages.info(request, f"Slip {dispatch.slip_no} is cancelled — view only.")
            return redirect("dispatch-detail", pk=pk)

    form = DispatchForm(request.POST or None, instance=dispatch)
    formset = DispatchLineFormSet(request.POST or None, instance=dispatch)
    if request.method == "POST" and form.is_valid() and formset.is_valid():
        if not any(f.cleaned_data and not f.cleaned_data.get("DELETE") for f in formset.forms):
            messages.error(request, "Add at least one product line.")
        else:
            obj = form.save(commit=False)
            if dispatch is None:
                obj.created_by = request.user
            if obj.status != Dispatch.Status.CANCELLED:
                obj.status = Dispatch.Status.PUBLISHED
            obj.save()
            day = form.cleaned_data.get("slip_date")
            if day and obj.created_at and timezone.localtime(obj.created_at).date() != day:
                obj.align_to_date(day)
            formset.instance = obj
            formset.save()
            if obj.gated_at:
                returnable.sync_dispatch_issue(obj, user=request.user)
            if dispatch is None:
                messages.success(
                    request,
                    f"Dispatch slip {obj.slip_no} published.",
                )
            else:
                messages.success(
                    request,
                    f"Dispatch slip {obj.slip_no} saved.",
                )
            return redirect("dispatch-print", pk=obj.pk)

    # Unit + live stock for each active product (dispatch qty is in product's unit).
    from .stock import StockQty

    product_meta = {}
    PackingMaterial.ensure_defaults()
    for p in (
        Product.objects.filter(is_active=True)
        .select_related("unit", "category")
        .annotate(
            su=Coalesce(Sum("ledger_rows__delta_units"), DEC0),
            sk=Coalesce(Sum("ledger_rows__delta_kg"), DEC0),
        )
    ):
        unit_code = p.unit.code if p.unit_id else "NOS"
        product_meta[str(p.pk)] = {
            "name": p.name,
            "code": p.code or "",
            "hsn": p.hsn_code or "",
            "unit": unit_code,
            "print_unit": StockQty.print_unit(p),
            "unit_name": p.unit.name if p.unit_id else "Numbers",
            "is_weight": StockQty.is_weight(p),
            "is_kg": StockQty.is_kg(p),
            "on_hand": float(StockQty.from_deltas(p, p.su, p.sk)),
        }

    parties = list(
        Party.objects.filter(
            party_type__in=[Party.Type.CUSTOMER, Party.Type.BOTH], is_active=True,
        ).order_by("name").values("id", "name", "code", "city", "gstin", "address")
    )
    packing_types = [
        {
            "code": t.code,
            "name": returnable.packing_full_name(t),
        }
        for t in PackingMaterial.choosable()
    ]
    return render(request, "core/dispatch_form.html", {
        "form": form, "formset": formset, "dispatch": dispatch,
        "product_meta_json": json.dumps(product_meta),
        "packing_types_json": json.dumps(packing_types),
        "parties_json": json.dumps(parties, default=str),
    })


def _qr_png_bytes(text: str, *, box_size: int = 6, border: int = 2) -> bytes:
    import qrcode

    img = qrcode.make(text, box_size=box_size, border=border)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _qr_data_uri(text: str) -> str:
    return "data:image/png;base64," + base64.b64encode(_qr_png_bytes(text)).decode()


@office
def dispatch_print(request, pk, doc=None):
    """Print dispatch slip only."""
    dispatch = get_object_or_404(
        Dispatch.objects.select_related("party").prefetch_related(
            "lines__product__unit", "lines__packing_lines__packing_material",
        ),
        pk=pk,
    )
    company = CompanyProfile.get()
    from . import qr as gate_qr

    try:
        qr = gate_qr.svg_data_uri(dispatch.qr_token)
    except gate_qr.QrIntegrityError:
        return HttpResponse(
            "QR failed verification. Print cancelled.",
            status=500,
            content_type="text/plain; charset=utf-8",
        )
    return render(request, "core/print_docs.html", {
        "dispatch": dispatch,
        "company": company,
        "qr": qr,
        "qr_mm": gate_qr.print_size_mm(request.GET.get("qr")),
    })


def _linkable_slip(pk):
    """Real unbilled challan. Stubs and already-billed slips are not link targets."""
    if pk is None or not str(pk).strip().isdigit():
        return None
    return (
        Dispatch.objects.filter(pk=int(pk))
        .exclude(status=Dispatch.Status.CANCELLED)
        .exclude(notes__startswith=Dispatch.STUB_NOTE_PREFIX)
        .filter(Dispatch.unbilled_q())
        .select_related("party")
        .first()
    )


def _claim_existing_slip(bill, raw):
    """Point this unsaved bill at the challan. Does not copy lines or make a second slip."""
    if raw is None or not str(raw).strip().isdigit():
        return None
    slip = _linkable_slip(raw)
    if slip is None:
        raise ValidationError("That dispatch slip cannot be linked.")
    bill.dispatch = slip
    return slip


def remove_auto_slips_beside_linked_challans():
    """One bill, one slip. Drop the auto slip when a real challan is already linked."""
    from .notify import on_dispatch_billed
    from .returnable import reverse_dispatch_issue

    removed = 0
    bills = (
        Bill.objects.exclude(dispatch_id=None)
        .select_related("dispatch")
        .defer("reel_return", "sale_type")
    )
    for bill in bills:
        auto = bill.dispatch
        if auto is None:
            continue
        notes = auto.notes or ""
        if not (notes.startswith("Auto from bill") or notes.startswith(Dispatch.STUB_NOTE_PREFIX)):
            continue
        reals = list(
            Dispatch.objects.filter(linked_bill_id=bill.pk).exclude(pk=auto.pk)
        )
        if len(reals) != 1:
            continue
        real = reals[0]
        challan = real.slip_no or ""
        Bill.objects.filter(pk=bill.pk).update(dispatch_id=real.pk, challan_no=challan)
        Dispatch.objects.filter(pk=real.pk).update(linked_bill_id=None)
        if auto.gated_at:
            reverse_dispatch_issue(auto)
        StockLedger.objects.filter(
            dispatch_id=auto.pk,
            reason__in=[StockLedger.Reason.DISPATCH, StockLedger.Reason.RAW_CONSUMPTION],
        ).delete()
        auto.delete()
        on_dispatch_billed(real.pk)
        removed += 1
    return removed


def _slip_link_rows():
    slips = (
        Dispatch.objects.filter(Dispatch.unbilled_q())
        .exclude(status=Dispatch.Status.CANCELLED)
        .exclude(notes__startswith=Dispatch.STUB_NOTE_PREFIX)
        .select_related("party")
        .order_by("-created_at")[:500]
    )
    rows = []
    for slip in slips:
        when = timezone.localtime(slip.created_at) if slip.created_at else None
        rows.append({
            "id": slip.pk,
            "party_id": slip.party_id,
            "code": slip.slip_no or "",
            "name": slip.party.name,
            "date": when.strftime("%d/%m/%Y") if when else "",
            "vehicle": slip.vehicle_number or "",
        })
    return rows


@office
def dispatch_link_bill(request, pk):
    """Old slip action. Billing now starts from the sales voucher."""
    return redirect(f"{reverse('bill-new')}?source=blank&slip={pk}")


def _apply_empty_reel_return(bill):
    """Empty toggle posts reels only. The product on the line stays the one picked."""
    if not bill.lines.filter(packing_items__qty__gt=0).exists():
        raise ValidationError("Enter the empty reel type and count.")


def _link_full_return_bookings(bill):
    """Put a full return back on the booking lots the original bill drew.

    The credit line rate becomes that lot's booked rate. Qty cannot exceed
    what this bill still has open on those lots.
    """
    lines = list(bill.lines.select_related("product").order_by("sort_order", "id"))
    if not bill.against_bill_id:
        for line in lines:
            if line.booking_line_id:
                line.booking_line = None
                line.save(update_fields=["booking_line"])
        return
    originals = list(
        BillLine.objects.filter(
            bill_id=bill.against_bill_id, booking_line_id__isnull=False,
        ).select_related("booking_line").order_by("sort_order", "id")
    )
    prior = {
        row["booking_line_id"]: row["q"] or Decimal("0")
        for row in BillLine.objects.filter(
            bill__against_bill_id=bill.against_bill_id,
            bill__doc_type=Bill.DocType.CREDIT_NOTE,
            bill__reel_return="full",
            booking_line_id__isnull=False,
        ).exclude(bill_id=bill.pk).values("booking_line_id").annotate(q=Sum("units"))
    }
    avail = {}
    meta = {}
    by_product = defaultdict(list)
    for ol in originals:
        bid = ol.booking_line_id
        if bid not in avail:
            avail[bid] = Decimal("0")
            meta[bid] = ol.booking_line
            by_product[ol.product_id].append(bid)
        avail[bid] += ol.units or Decimal("0")
    for bid in avail:
        avail[bid] = max(Decimal("0"), avail[bid] - prior.get(bid, Decimal("0")))
    q3 = Decimal("0.001")
    for line in lines:
        lots = by_product.get(line.product_id) or []
        need = line.units or Decimal("0")
        if not lots or need <= 0:
            if line.booking_line_id:
                line.booking_line = None
                line.save(update_fields=["booking_line"])
            continue
        total = sum((avail[bid] for bid in lots), Decimal("0"))
        if need > total:
            name = line.product.name if line.product_id else "This line"
            raise ValidationError(
                f"{name}: return qty {need.quantize(q3)} exceeds "
                f"{total.quantize(q3)} left on the booking linked to this bill."
            )
        chosen = next((bid for bid in lots if avail[bid] >= need), None)
        if chosen is not None:
            avail[chosen] -= need
            bl = meta[chosen]
            line.booking_line = bl
            line.rate = bl.booked_rate
            line.save(update_fields=["booking_line", "rate"])
            continue
        first = True
        for bid in lots:
            if need <= 0:
                break
            take = avail[bid] if avail[bid] < need else need
            if take <= 0:
                continue
            avail[bid] -= take
            need -= take
            bl = meta[bid]
            if first:
                line.units = take
                line.booking_line = bl
                line.rate = bl.booked_rate
                line.save(update_fields=["units", "booking_line", "rate"])
                first = False
            else:
                BillLine.objects.create(
                    bill=bill, product_id=line.product_id, description=line.description,
                    units=take, unit_label=line.unit_label, rate=bl.booked_rate,
                    discount_percent=line.discount_percent, hsn_code=line.hsn_code,
                    gst_percent=line.gst_percent, sort_order=line.sort_order,
                    booking_line=bl,
                )


# ---------------------------------------------------------------- billing

def _sales_kind(request, bill=None) -> str:
    if bill is not None:
        return bill.voucher_kind
    raw = (request.POST.get("kind") or request.GET.get("kind") or "invoice").strip()
    if raw not in {"invoice", "service", "credit", "credit_no_inv", "export", "debit"}:
        return "invoice"
    return raw


def _sale_filter(request) -> str:
    raw = (request.GET.get("sale") or "").strip()
    return raw if raw in dict(Bill.SALE_TYPES) else ""


def _sale_type(request, bill=None) -> str:
    """Copper (rate sheet, packing) or Finished (simple qty x rate). Saved bills keep theirs."""
    if bill is not None:
        return bill.sale_type
    raw = (request.POST.get("sale") or request.GET.get("sale") or "").strip()
    return raw if raw in dict(Bill.SALE_TYPES) else Bill.SALE_COPPER


def _check_sale_bookings(sale, formset, *, new_bill):
    """Finished bills draw Customer Bookings only; new Copper bills never draw them."""
    for f in formset.forms:
        data = getattr(f, "cleaned_data", None) or {}
        line = data.get("booking_line")
        if not line or data.get("DELETE"):
            continue
        mode = line.booking.mode
        if sale == Bill.SALE_FINISHED and mode != Booking.Mode.CUST_FG:
            raise ValidationError(
                f"Finished Sale draws Customer Bookings only; {line.booking.booking_no} is a "
                f"{line.booking.get_mode_display()}. Use Copper Sale for it."
            )
        if sale == Bill.SALE_COPPER and new_bill and mode == Booking.Mode.CUST_FG:
            raise ValidationError(
                f"{line.booking.booking_no} is a Customer Booking. Bill it as a Finished Sale."
            )


def _simple_rows(formset, names):
    """Current values of a formset (bound or not) for the simple voucher's script."""
    rows = []
    for f in formset.forms:
        row = {name: f[name].value() for name in names}
        row["DELETE"] = bool(f["DELETE"].value()) if f.is_bound else False
        rows.append(row)
    return rows


@office
def bill_list(request):
    kind = (request.GET.get("kind") or "").strip()
    bills = Bill.objects.select_related("party", "dispatch")
    sale = _sale_filter(request)
    if sale:
        bills = bills.filter(sale_type=sale)
    if kind in {"invoice", "service", "credit", "credit_no_inv", "export", "debit"}:
        doc = Bill.kind_to_doc_type(kind)
        bills = bills.filter(doc_type=doc)
        if kind == "export":
            bills = bills.filter(supply_type__in=Bill.EXPORT_SUPPLY)
        elif kind == "invoice":
            bills = bills.exclude(supply_type__in=Bill.EXPORT_SUPPLY)
    bills = list(bills[:300])
    qty_by_bill = {}
    for row in (BillLine.objects.filter(bill__in=bills)
                .values("bill_id", "unit_label").annotate(qty=Sum("units"))
                .order_by("bill_id", "unit_label")):
        qty_by_bill.setdefault(row["bill_id"], []).append(
            (row["unit_label"] or "", row["qty"] or Decimal("0")))
    credit = {Bill.DocType.CREDIT_NOTE, Bill.DocType.CREDIT_NO_INV}
    for b in bills:
        b.qty_parts = qty_by_bill.get(b.pk, [])
        b.sign = -1 if b.doc_type in credit else 1
    sale_label = dict(Bill.SALE_TYPES).get(sale, "")
    return render(request, "core/bill_list.html", {
        "bills": bills,
        "kind": kind,
        "sale": sale,
        "sale_label": sale_label,
        "title": (f"{sale_label}s" if sale and not kind else "") or {
            "invoice": "Sales Invoice",
            "service": "Service Charges Invoice",
            "credit": "Credit Note",
            "credit_no_inv": "Credit Note Without Inventory",
            "export": "Export Invoice",
            "debit": "Sales Debit Note",
        }.get(kind, "Sales bills"),
    })


@office
def bill_form(request, pk=None):
    """INTAC Sales Voucher: New / Modify / Delete / Save / Print / Exit.

    Inventory invoices start with two choices: link a dispatch slip, or bill
    directly. Linking stores the bill number on the slip and does not copy lines.
    Service, credit, and debit notes skip the choice.
    """
    PurchaseChargeAccount.ensure_defaults()
    bill = get_object_or_404(
        Bill.objects.select_related("party", "dispatch").prefetch_related("lines__packing_items"),
        pk=pk,
    ) if pk else None
    kind = _sales_kind(request, bill)
    sale = _sale_type(request, bill)
    simple = sale == Bill.SALE_FINISHED

    if request.method == "POST":
        blocked = write_blocked(request)
        if blocked:
            return blocked

    if bill is None and request.method == "GET" and kind in ("invoice", "export"):
        source = (request.GET.get("source") or "").strip()
        slip_raw = (request.GET.get("slip") or "").strip()
        if source not in ("blank", "link") and not slip_raw:
            return render(request, "core/bill_new_choice.html", {
                "kind": kind, "sale": sale,
            })
        if source == "link" and not slip_raw:
            return render(request, "core/bill_link_slip.html", {
                "kind": kind,
                "sale": sale,
                "slips_json": json.dumps(_slip_link_rows()),
            })

    mode = request.GET.get("mode") or ("edit" if bill is None else "view")
    if bill and "mode" not in request.GET and request.method == "GET":
        mode = "view"
    readonly = mode == "view"

    initial = {}
    if bill is None and request.method != "POST":
        initial = {
            "doc_type": Bill.kind_to_doc_type(kind),
            "sales_account": Bill.default_sales_account(kind),
            "apply_round_off": True,
        }
        if kind == "export":
            initial["supply_type"] = Bill.SupplyType.EXPWP
        if simple and kind == "credit":
            initial["reel_return"] = "full"
    form = BillForm(request.POST or None, instance=bill, initial=initial)
    formset = BillLineFormSet(request.POST or None, instance=bill, prefix="lines")
    charge_formset = BillChargeFormSet(request.POST or None, instance=bill, prefix="charges")

    if request.method == "POST" and not readonly:
        if form.is_valid() and formset.is_valid() and charge_formset.is_valid():
            ignores_booking = kind in ("credit", "credit_no_inv", "debit")
            prev_ids = []
            if bill is not None and not ignores_booking:
                prev_ids = list(
                    bill.lines.filter(booking_line_id__isnull=False)
                    .values_list("booking_line__booking_id", flat=True)
                )
            extend = {}
            try:
                if ignores_booking:
                    touched = []
                    _drop_booking_links(formset)
                else:
                    draw_items = _booking_draw_items(formset, "units")
                    extend = Booking.resolve_extensions(
                        party=form.cleaned_data["party"], kind=Booking.Kind.SALE,
                        items=draw_items, agreed=_agreed_extensions(request),
                        exclude_bill_id=bill.pk if bill else None,
                    )
                    _check_sale_bookings(sale, formset, new_bill=bill is None)
                    touched = Booking.validate_draws(
                        party=form.cleaned_data["party"], kind=Booking.Kind.SALE,
                        items=draw_items,
                        exclude_bill_id=bill.pk if bill else None,
                        extend=extend,
                    )
                if kind in ("invoice", "export"):
                    Booking.validate_customer_material_cap(
                        form.cleaned_data["party"],
                        [
                            (f.cleaned_data.get("product"), f.cleaned_data.get("units"))
                            for f in formset.forms
                            if f.cleaned_data and not f.cleaned_data.get("DELETE")
                        ],
                        exclude_bill_id=bill.pk if bill else None,
                    )
            except ValidationError as exc:
                form.add_error(
                    None,
                    "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc),
                )
            else:
                try:
                    with transaction.atomic():
                        obj = form.save(commit=False)
                        claimed = None
                        if bill is None:
                            obj.created_by = request.user
                            obj.sale_type = sale
                            if simple and kind == "credit":
                                obj.reel_return = "full"
                            obj.doc_type = Bill.kind_to_doc_type(kind)
                            if kind == "export" and obj.supply_type == Bill.SupplyType.B2B:
                                obj.supply_type = Bill.SupplyType.EXPWP
                            if not obj.sales_account:
                                obj.sales_account = Bill.default_sales_account(kind)
                            claimed = _claim_existing_slip(obj, request.POST.get("link_slip"))
                        obj.save()
                        Booking.apply_extensions(extend)
                        formset.instance = obj
                        charge_formset.instance = obj
                        formset.save()
                        # The bill was fetched with prefetched lines; totals must
                        # read what the formset just wrote, not that stale cache.
                        obj._prefetched_objects_cache = {}
                        if obj.is_bill_first or obj.affects_stock_in:
                            # Typed-direct invoice owns packing. A credit note
                            # does too when the return row names the reels.
                            for line_form in formset.forms:
                                line = line_form.instance
                                if not line.pk or line_form.cleaned_data.get("DELETE"):
                                    continue
                                payload = line_form.cleaned_data.get("_packing_payload")
                                if obj.is_bill_first or obj.affects_stock_in or payload:
                                    returnable.save_bill_line_packing(line, payload)
                        obj.sync_customer_material_usage()
                        charge_formset.save()
                        if (
                            obj.is_amount_only
                            and not obj.lines.exists()
                            and (obj.declared_amount or Decimal("0")) > 0
                        ):
                            BillLine.objects.create(
                                bill=obj,
                                description=(obj.detail_notes or obj.voucher_title)[:200],
                                units=Decimal("1"),
                                rate=obj.declared_amount,
                                gst_percent=Decimal("0"),
                            )
                        if obj.reel_return == "empty":
                            _apply_empty_reel_return(obj)
                        elif obj.reel_return == "full":
                            _link_full_return_bookings(obj)
                        tax_manual = request.POST.get("tax_manual") == "1"
                        tax_posted = form.cleaned_data.get("tax_amount")
                        obj.recompute_totals(tax_override=tax_posted if tax_manual else None)
                        if obj.grand_total <= 0:
                            raise ValidationError("Voucher amount must be greater than zero.")
                        Booking.refresh_status_ids(
                            set(prev_ids) | set(touched)
                            | set(Booking.sale_status_ids_for_party(obj.party_id))
                        )
                        if claimed is not None:
                            from .notify import on_dispatch_billed

                            on_dispatch_billed(claimed.pk)
                            returnable.sync_dispatch_issue(claimed)
                            messages.info(
                                request,
                                f"Slip {claimed.slip_no} linked to bill {obj.bill_no}.",
                            )
                        elif obj.needs_dispatch and obj.dispatch_id:
                            if obj.lines.filter(product__isnull=False).exists():
                                was_ungated = obj.dispatch.gated_at is None
                                slip = obj.ensure_dispatch_slip(user=request.user)
                                if was_ungated:
                                    messages.info(
                                        request,
                                        f"Dispatch slip {slip.slip_no} created & marked dispatched from this bill.",
                                    )
                            elif obj.dispatch.gated_at:
                                obj.dispatch.ensure_implied_bom(user=request.user)
                                obj.sync_returnable_packing(user=request.user)
                        elif obj.affects_stock_in:
                            obj.sync_return_stock(user=request.user)
                except ValidationError as exc:
                    form.add_error(
                        None,
                        "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc),
                    )
                else:
                    if not ignores_booking:
                        booking_options.log_rate_overrides(
                            obj, Booking.Kind.SALE,
                            copper_notes=_posted_json_list(request, "booking_rate_notes"),
                        )
                    messages.success(
                        request,
                        f"{obj.voucher_title} {obj.bill_no} saved: ₹{obj.grand_total}.",
                    )
                    if request.POST.get("after_save") == "print":
                        return redirect("bill-print", pk=obj.pk)
                    return redirect(f"{reverse('bill-edit', args=[obj.pk])}?mode=view")

    products = list(
        Product.objects.filter(is_active=True)
        .select_related("unit")
        .prefetch_related("bom_lines__raw_material__price_history", "price_history")
    )
    costs = costing.unit_costs_for(products)
    # Picker shows can_sell products; keep anything already on this bill / slip pickable.
    in_doc = set()
    if bill:
        in_doc.update(bill.lines.exclude(product_id=None).values_list("product_id", flat=True))
        if bill.dispatch_id:
            in_doc.update(bill.dispatch.lines.values_list("product_id", flat=True))
    products_payload = [
        {
            "id": p.id, "name": p.name, "code": p.code, "hsn_code": p.hsn_code,
            "stage": p.stage, "metal": p.metal, "can_sell": p.can_sell, "can_buy": p.can_buy,
            "in_doc": p.pk in in_doc,
            "gst_percent": p.gst_percent, "sale_rate": p.sale_rate,
            "unit__code": p.unit.code if p.unit_id else "",
            "category_id": p.category_id, "party_id": p.party_id,
            "goods_type": p.effective_goods_type(),
            "unit_cost": costs.get(p.pk) or Decimal("0"),
            "bom": [
                {
                    "product_id": row.raw_material_id,
                    "name": row.raw_material.name,
                    "code": row.raw_material.code,
                    "unit": row.raw_material.unit.code if row.raw_material.unit_id else "",
                    "qty_per_unit": str(row.qty_per_unit),
                }
                for row in p.bom_lines.all()
            ],
        }
        for p in products
    ]
    charge_accounts = list(
        PurchaseChargeAccount.objects.filter(is_active=True).values(
            "id", "name", "percent", "before_after", "add_less", "is_tax",
        )
    )
    customers = list(
        Party.objects.filter(
            party_type__in=[Party.Type.CUSTOMER, Party.Type.BOTH], is_active=True,
        ).values("id", "name", "code", "city", "address", "gstin", "state_code", "transport", "bank")
    )
    banks = list(BankAccount.objects.filter(is_active=True).values("id", "name", "code")[:200])
    title = bill.voucher_title if bill else {
        "invoice": "Sales Invoice",
        "service": "Service Charges Invoice",
        "credit": "Credit Note",
        "credit_no_inv": "Credit Note Without Inventory",
        "export": "Export Invoice",
        "debit": "Sales Debit Note",
    }.get(kind, "Sales Invoice")
    amount_only = (bill.is_amount_only if bill else kind in ("credit_no_inv", "debit"))
    show_lines = not amount_only
    new_href = reverse("bill-new")
    if kind == "invoice":
        new_qs = ""
    elif kind == "export":
        new_qs = "?kind=export"
    else:
        new_qs = f"?kind={kind}&source=blank"
    PackingMaterial.ensure_defaults()
    packing_by_line = {}
    if bill:
        for ln in bill.lines.all():
            packing_by_line[str(ln.pk)] = [
                {
                    "type_id": row.packaging_type_id,
                    "qty": format(row.qty.normalize(), "f"),
                    "weight": format((row.actual_weight_kg or Decimal("0")).normalize(), "f"),
                }
                for row in ln.packing_items.all()
            ]
    packing_types = [
        {
            "id": t.pk, "code": t.code, "name": t.name,
            "label": t.short_label or t.name,
        }
        for t in PackingMaterial.choosable()
    ]
    packing_types_json = packing_types
    show_against = kind in ("credit", "credit_no_inv", "debit") or (bill and bill.is_note)
    invoices_payload = []
    if show_against:
        against_qs = Bill.objects.filter(doc_type__in=(Bill.DocType.INVOICE, Bill.DocType.SERVICE))
        if kind == "credit":
            against_qs = against_qs.filter(sale_type=sale)
        invoice_rows = list(
            against_qs.order_by("-bill_date", "-id").values(
                "id", "bill_no", "bill_date", "party_id", "party__name", "grand_total",
            )
        )
        bookings_by_bill = defaultdict(list)
        lines_by_bill = defaultdict(list)
        if invoice_rows:
            for ln in BillLine.objects.filter(
                bill_id__in=[row["id"] for row in invoice_rows],
            ).values(
                "bill_id", "product_id", "units", "rate",
                "booking_line_id", "booking_line__booked_rate",
            ):
                lines_by_bill[ln["bill_id"]].append({
                    "product_id": ln["product_id"],
                    "units": str(ln["units"]),
                    "rate": str(ln["rate"]),
                })
                if ln["booking_line_id"]:
                    bookings_by_bill[ln["bill_id"]].append({
                        "product_id": ln["product_id"],
                        "units": str(ln["units"]),
                        "rate": str(ln["booking_line__booked_rate"]),
                    })
        invoices_payload = [
            {
                "id": row["id"],
                "bill_no": row["bill_no"],
                "date": row["bill_date"].isoformat() if row["bill_date"] else "",
                "party_id": row["party_id"],
                "party": row["party__name"],
                "amount": str(row["grand_total"]),
                "lines": lines_by_bill.get(row["id"], []),
                "bookings": bookings_by_bill.get(row["id"], []),
            }
            for row in invoice_rows
        ]
    if kind in ("invoice", "credit"):
        title = f"{dict(Bill.SALE_TYPES)[sale].split()[0]} {title}"
    if kind == "invoice":
        new_qs = f"?sale={sale}"
    elif kind == "credit":
        new_qs = f"{new_qs}&sale={sale}"
    extra = {}
    if simple:
        extra = {
            "lines_json": json.dumps(_simple_rows(formset, (
                "id", "product", "description", "units", "unit_label", "rate",
                "discount_percent", "hsn_code", "gst_percent", "sort_order", "booking_line",
            )), default=str),
            "charge_rows_json": json.dumps(_simple_rows(charge_formset, (
                "id", "charge_account", "percent", "before_after", "add_less", "amount",
            )), default=str),
            "slips_json": json.dumps(_slip_link_rows() if bill is None and kind == "invoice" else []),
        }
    return render(request, "core/bill_form_simple.html" if simple else "core/bill_form.html", {
        **extra,
        "sale": sale,
        "sale_label": dict(Bill.SALE_TYPES)[sale],
        "form": form,
        "formset": formset,
        "charge_formset": charge_formset,
        "bill": bill,
        "mode": mode,
        "readonly": readonly,
        "company": CompanyProfile.get(),
        "next_bill_no": Bill.next_bill_no(kind=kind),
        "products_json": json.dumps(products_payload, default=str),
        "material_balances_url": reverse("booking-material-balances"),
        "charges_json": json.dumps(charge_accounts, default=str),
        "customers_json": json.dumps(customers, default=str),
        "invoices_json": json.dumps(invoices_payload, default=str),
        "banks_json": json.dumps(banks, default=str),
        "packing_types_json": json.dumps(packing_types_json),
        "packing_types": packing_types,
        "packing_by_line_json": json.dumps(packing_by_line),
        "from_blank": bill is None and kind in ("invoice", "export"),
        "link_slip": (
            _linkable_slip((request.POST.get("link_slip") or request.GET.get("slip") or "").strip())
            if bill is None else None
        ),
        "bill_first": bill.is_bill_first if bill else kind in ("invoice", "export"),
        "standing_url": reverse("booking-standing"),
        "booking_options_url": reverse("booking-options"),
        "booking_labels_json": json.dumps(
            booking_options.line_labels(bill, Booking.Kind.SALE) if bill else {}
        ),
        "agreed_extend": json.dumps({str(k): str(v) for k, v in _agreed_extensions(request).items()}),
        "links_bookings": kind not in ("credit", "credit_no_inv", "debit"),
        "blockers": bill.delete_blockers() if bill else [],
        "kind": kind,
        "voucher_title": title,
        "amount_only": amount_only,
        "show_lines": show_lines,
        "show_against": show_against,
        "show_export": kind == "export" or (bill and bill.is_export),
        "new_href": new_qs and (new_href + new_qs) or new_href,
        "number_label": (bill.number_label if bill else (
            "Cr. Note #" if kind in ("credit", "credit_no_inv") else "Invoice No."
        )),
        "party_edit_url": reverse("party-edit", args=[bill.party_id]) if bill and bill.party_id else "",
    })


@office
def bill_party_rates(request, party_id):
    """Latest billed rate (+ rate-calc inputs) per product for one customer.

    Powers the voucher's defaults: pick a customer, and every product
    remembers what it was billed at last time — including the values typed
    into the rate panel (line/product scope only; global inputs must keep
    following today's Rate Card). Postgres ``DISTINCT ON`` with the
    (party, -bill_date, -id) index — one indexed scan, no full sort.
    """
    qs = (
        BillLine.objects
        .filter(bill__party_id=party_id, product_id__isnull=False)
        .order_by("product_id", "-bill__bill_date", "-bill__id", "-id")
        .distinct("product_id")
        .values("product_id", "rate", "rate_calc", "bill__bill_no", "bill__bill_date")
    )
    exclude_bill = request.GET.get("exclude_bill") or ""
    if exclude_bill.isdigit():
        qs = qs.exclude(bill_id=int(exclude_bill))

    rates = {}
    for r in qs:
        entry = {
            "rate": float(r["rate"]),
            "bill_no": r["bill__bill_no"],
            "date": r["bill__bill_date"].strftime("%d/%m/%Y"),
        }
        calc = r["rate_calc"] or {}
        if calc.get("inputs"):
            seed = {
                row["code"]: row["value"]
                for row in calc.get("results") or []
                if row.get("kind") == "input"
                and row.get("scope") in ("line", "product")
                and row.get("value") is not None
            }
            if seed:
                entry["inputs"] = seed
        if "show" in calc and calc["show"] is not None:
            entry["show"] = calc["show"]
        rates[str(r["product_id"])] = entry
    return JsonResponse({"rates": rates})


@office
def bill_delete(request, pk):
    """Cancel/delete a sales bill. Linked dispatch stays (becomes Unbilled again)."""
    blocked = write_blocked(request)
    if blocked:
        return blocked
    bill = get_object_or_404(Bill.objects.select_related("dispatch"), pk=pk)
    edit_url = reverse("bill-edit", args=[pk])
    if request.method != "POST":
        return redirect(edit_url)
    blockers = bill.delete_blockers()
    if blockers:
        messages.error(request, "Cannot delete: " + " ".join(blockers))
        return redirect(edit_url)
    no = bill.bill_no
    slip_no = bill.dispatch.slip_no if bill.dispatch_id else ""
    dispatch = bill.dispatch
    try:
        bill.delete()
    except ProtectedError:
        messages.error(
            request,
            f"Cannot delete bill {no}: other records still point at it.",
        )
        return redirect(edit_url)
    if dispatch is not None and dispatch.status != Dispatch.Status.CANCELLED:
        if dispatch.is_bill_stub and dispatch.gated_at is None:
            dispatch.status = Dispatch.Status.DRAFT
        else:
            dispatch.status = Dispatch.Status.PUBLISHED
        dispatch.save(update_fields=["status"])
    messages.success(
        request,
        f"Deleted bill {no}."
        + (f" Slip {slip_no} is now unbilled." if slip_no else ""),
    )
    next_url = request.POST.get("next") or ""
    if next_url.startswith("/"):
        return redirect(next_url)
    return redirect("bill-list")


@office
def dispatch_cancel(request, pk):
    """Cancel an unbilled slip. If billed, confirm deleting the linked bill first."""
    dispatch = get_object_or_404(
        Dispatch.objects.select_related("party", "bill", "linked_bill"), pk=pk,
    )
    if dispatch.status == Dispatch.Status.CANCELLED:
        messages.info(request, f"Slip {dispatch.slip_no} is already cancelled.")
        return redirect("report-dispatch")

    if request.method == "POST":
        blocked = write_blocked(request)
        if blocked:
            return blocked
        if request.POST.get("delete_bill") == "1" and dispatch.is_billed:
            bill = dispatch.bill
            bill_no = bill.bill_no
            blockers = bill.delete_blockers()
            if blockers:
                messages.error(request, "Cannot delete bill: " + " ".join(blockers))
                return redirect("dispatch-cancel", pk=pk)
            try:
                bill.delete()
            except ProtectedError:
                messages.error(
                    request,
                    f"Cannot delete bill {bill_no}: other records still point at it.",
                )
                return redirect("dispatch-cancel", pk=pk)
            messages.info(request, f"Deleted bill {bill_no}.")
            dispatch.refresh_from_db()

        try:
            dispatch.cancel(user=request.user, reverse_stock=True)
        except ValidationError as exc:
            messages.error(
                request,
                "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc),
            )
            return redirect("dispatch-cancel", pk=pk)

        messages.success(request, f"Cancelled dispatch slip {dispatch.slip_no}.")
        return redirect("report-dispatch")

    return render(request, "core/dispatch_cancel_confirm.html", {
        "dispatch": dispatch,
        "bill": dispatch.owned_bill,
        "linked": dispatch.linked_bill if dispatch.linked_bill_id and dispatch.owned_bill is None else None,
    })


# ---------------------------------------------------------------- returnable packaging (optional reels)

@office
def packaging_type_list(request):
    PackingMaterial.ensure_defaults()
    return render(request, "core/packaging_type_list.html", {
        "rows": [row for row in returnable.plant_balances() if not row["type"].size],
    })


@office
def packaging_type_new(request):
    if request.method == "POST":
        blocked = write_blocked(request)
        if blocked:
            return blocked
    form = PackingMaterialForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        obj = form.save()
        messages.success(request, f"Added packing item {obj.name}.")
        return redirect("packaging-type-list")
    return render(request, "core/packaging_type_form.html", {"form": form, "ptype": None})


@office
def packaging_type_edit(request, pk):
    if request.method == "POST":
        blocked = write_blocked(request)
        if blocked:
            return blocked
    ptype = get_object_or_404(PackingMaterial, pk=pk)
    form = PackingMaterialForm(request.POST or None, instance=ptype)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, f"Saved {ptype.name}.")
        return redirect("packaging-type-list")
    return render(request, "core/packaging_type_form.html", {
        "form": form, "ptype": ptype, "blockers": ptype.delete_blockers(),
    })


@office
def packaging_type_delete(request, pk):
    blocked = write_blocked(request)
    if blocked:
        return blocked
    ptype = get_object_or_404(PackingMaterial, pk=pk)
    name, code = ptype.name, ptype.code
    return _safe_delete(
        request, ptype,
        blockers=ptype.delete_blockers(),
        fail_url=reverse("packaging-type-edit", args=[pk]),
        ok_url="packaging-type-list",
        ok_message=f"Deleted packing item {name} ({code}).",
        label=f"{name} ({code})",
    )


@office
def packaging_receive(request):
    """Opening / adjustment / scrap only. Real packing buys go through Purchase."""
    if request.method == "POST":
        blocked = write_blocked(request)
        if blocked:
            return blocked
        kind_map = {
            "opening": PackingTransaction.TransactionType.OPENING,
            "adjustment": PackingTransaction.TransactionType.ADJUSTMENT,
            "scrap": PackingTransaction.TransactionType.SCRAP,
        }
        kind = (request.POST.get("kind") or "opening").strip().lower()
        ttype = kind_map.get(kind)
        ptype = PackingMaterial.objects.filter(pk=request.POST.get("type") or 0).first()
        try:
            qty = Decimal(request.POST.get("qty") or "0")
        except InvalidOperation:
            qty = Decimal("0")
        try:
            weight = Decimal(request.POST.get("weight") or "0")
        except InvalidOperation:
            weight = Decimal("-1")
        if ttype is None:
            messages.error(request, "Use a Purchase Invoice for packing purchases.")
        elif ptype is None or qty <= 0 or weight < 0:
            messages.error(request, "Pick a packing type, a positive qty and a weight.")
        else:
            if ttype == PackingTransaction.TransactionType.SCRAP:
                qty, weight = -qty, -weight
            PackingTransaction.objects.create(
                packing_material=ptype, party=None,
                quantity=qty, actual_weight_kg=weight,
                transaction_type=ttype,
                created_by=request.user,
                note=(request.POST.get("note") or "").strip()[:200],
            )
            messages.success(
                request,
                f"Posted {kind} {qty.normalize()} × {ptype.name} at plant.",
            )
    return redirect("packaging-type-list")


def _page_qs(request):
    params = request.GET.copy()
    params.pop("page", None)
    return params.urlencode()


@office
def report_reel_ledger(request):
    """Factory packing ledger: qty and weight, no Loaded/Empty split.

    With one type + one account selected it shows opening and a running balance,
    like a bank statement. Otherwise it is a plain movement list.
    """
    qs = PackingTransaction.objects.select_related(
        "packing_material", "party", "dispatch", "empty_return", "purchase", "bill",
    )
    type_id = request.GET.get("type") or ""
    if type_id.isdigit():
        qs = qs.filter(packing_material_id=int(type_id))
    party_id = request.GET.get("party") or ""
    if party_id == "plant":
        qs = qs.filter(party__isnull=True)
    elif party_id.isdigit():
        qs = qs.filter(party_id=int(party_id))
    # every row is a factory movement; party is only the reference on it

    date_from = date_to = None
    try:
        date_from = timezone.datetime.strptime(request.GET.get("from", ""), "%Y-%m-%d").date()
    except ValueError:
        pass
    try:
        date_to = timezone.datetime.strptime(request.GET.get("to", ""), "%Y-%m-%d").date()
    except ValueError:
        pass
    if date_from and date_to and date_from > date_to:
        date_from, date_to = date_to, date_from

    qs = qs.annotate(
        doc_date=Coalesce(
            F("bill__bill_date"),
            F("empty_return__return_date"),
            TruncDate("dispatch__created_at"),
            F("purchase__purchase_date"),
            TruncDate("created_at"),
            output_field=DateField(),
        )
    )
    hide_cancelled = request.GET.get("hide_cancelled", "1") == "1"
    cancel_ids = returnable.cancelled_packing_ids()
    cancel_q = returnable.cancelled_packing_q(cancel_ids)
    # Deleted bills and cancelled slips net to zero. They stay visible as
    # Cancelled but never move opening, totals, or the running balance.
    live = qs.exclude(cancel_q)

    # One physical account (the factory); balance runs per packing type.
    # A party filter only subsets rows by reference, so no opening row then.
    with_balance = bool(type_id.isdigit() and not party_id)
    running = defaultdict(lambda: [Decimal("0"), Decimal("0")])
    if date_from:
        for prior in (
            live.filter(doc_date__lt=date_from)
            .values("packing_material_id")
            .annotate(q=Sum("quantity"), w=Sum("actual_weight_kg"))
        ):
            running[prior["packing_material_id"]] = [
                prior["q"] or Decimal("0"), prior["w"] or Decimal("0"),
            ]
    opening = sum((bal[0] for bal in running.values()), Decimal("0"))
    opening_weight = sum((bal[1] for bal in running.values()), Decimal("0"))
    if date_from:
        qs = qs.filter(doc_date__gte=date_from)
        live = live.filter(doc_date__gte=date_from)
    if date_to:
        qs = qs.filter(doc_date__lte=date_to)
        live = live.filter(doc_date__lte=date_to)

    period = live.aggregate(
        net_q=Sum("quantity"),
        net_w=Sum("actual_weight_kg"),
        tin=Sum(Case(When(quantity__gte=0, then=F("quantity")), default=DEC0)),
        tout=Sum(Case(When(quantity__lt=0, then=F("quantity")), default=DEC0)),
        tin_w=Sum(Case(When(actual_weight_kg__gte=0, then=F("actual_weight_kg")), default=DEC0)),
        tout_w=Sum(Case(When(actual_weight_kg__lt=0, then=F("actual_weight_kg")), default=DEC0)),
    )
    total_in = period["tin"] or Decimal("0")
    total_out = -(period["tout"] or Decimal("0"))
    total_in_weight = period["tin_w"] or Decimal("0")
    total_out_weight = -(period["tout_w"] or Decimal("0"))
    closing = opening + (period["net_q"] or Decimal("0"))
    closing_weight = opening_weight + (period["net_w"] or Decimal("0"))

    ordered = (live if hide_cancelled else qs).order_by("doc_date", "id")
    # Screen stays paged. Print (?format=pdf) lists every row for this filter.
    printing = request.GET.get("format") == "pdf"
    if printing:
        page = None
        rows = list(ordered)
    else:
        page = Paginator(ordered, PACKING_LEDGER_PAGE).get_page(request.GET.get("page") or 1)
        prior_count = max(page.start_index() - 1, 0)
        if prior_count:
            if hide_cancelled:
                prior_qs = ordered[:prior_count]
            else:
                prior_ids = list(ordered.values_list("pk", flat=True)[:prior_count])
                prior_qs = ordered.filter(pk__in=prior_ids).exclude(cancel_q)
            for prior in (
                prior_qs
                .values("packing_material_id")
                .annotate(q=Sum("quantity"), w=Sum("actual_weight_kg"))
            ):
                running[prior["packing_material_id"]][0] += prior["q"] or Decimal("0")
                running[prior["packing_material_id"]][1] += prior["w"] or Decimal("0")
        rows = list(page.object_list)
    for row in rows:
        row.shown_at = returnable.ledger_when(row)
        row.cancelled = row.pk in cancel_ids
        row.reason = returnable.ledger_reason(row, row.cancelled)
        bal = running[row.packing_material_id]
        if not row.cancelled:
            bal[0] += row.quantity
            bal[1] += row.actual_weight_kg
        row.balance_qty, row.balance_weight = bal[0], bal[1]
        row.running = bal[0]
        if row.quantity >= 0:
            row.in_qty, row.out_qty = row.quantity, None
        else:
            row.in_qty, row.out_qty = None, -row.quantity
        if row.actual_weight_kg >= 0:
            row.in_weight, row.out_weight = row.actual_weight_kg, None
        else:
            row.in_weight, row.out_weight = None, -row.actual_weight_kg

    return render(request, "core/report_reel_ledger.html", {
        "rows": rows,
        "page": page,
        "page_qs": _page_qs(request),
        "types": PackingMaterial.objects.filter(is_active=True),
        "parties": Party.objects.filter(
            party_type__in=[Party.Type.CUSTOMER, Party.Type.BOTH], is_active=True,
        ).order_by("name"),
        "sel_type": type_id,
        "sel_party": party_id,
        "date_from": date_from.isoformat() if date_from else "",
        "date_to": date_to.isoformat() if date_to else "",
        "hide_cancelled": hide_cancelled,
        "with_balance": with_balance,
        "opening": opening,
        "opening_weight": opening_weight,
        "closing": closing,
        "closing_weight": closing_weight,
        "total_in": total_in,
        "total_out": total_out,
        "total_in_weight": total_in_weight,
        "total_out_weight": total_out_weight,
    })


@office
def empty_return_list(request):
    qs = EmptyReturn.objects.select_related("party").prefetch_related("lines__packaging_type")
    page = Paginator(qs, EMPTY_RETURN_PAGE).get_page(request.GET.get("page") or 1)
    return render(request, "core/empty_return_list.html", {
        "rows": page.object_list, "page": page, "page_qs": _page_qs(request),
    })


@office
def empty_return_form(request, pk=None):
    if pk is None:
        if request.method == "POST":
            blocked = write_blocked(request)
            if blocked:
                return blocked
        return redirect(f"{reverse('bill-new')}?kind=credit&source=blank")
    if request.method == "POST":
        blocked = write_blocked(request)
        if blocked:
            return blocked
    obj = get_object_or_404(EmptyReturn, pk=pk) if pk else None
    mode = request.GET.get("mode") or ("edit" if obj is None else "view")
    if obj and "mode" not in request.GET and request.method == "GET":
        mode = "view"
    readonly = mode == "view"
    form = EmptyReturnForm(request.POST or None, instance=obj)
    formset = EmptyReturnLineFormSet(request.POST or None, instance=obj)
    PackingMaterial.ensure_defaults()
    packing_types = [
        {
            "id": t.pk, "code": t.code, "name": t.name,
            "label": t.short_label or t.name,
        }
        for t in PackingMaterial.choosable()
    ]
    outstanding = {}
    for row in returnable.customer_balances():
        outstanding.setdefault(str(row["party_id"]), {})[str(row["type"].pk)] = {
            "qty": format(row["qty"].normalize(), "f"),
            "weight": format(row["weight"].normalize(), "f"),
        }
    parties = list(
        Party.objects.filter(
            party_type__in=[Party.Type.CUSTOMER, Party.Type.BOTH], is_active=True,
        ).order_by("name").values("id", "name", "code", "city", "gstin")
    )
    ctx = {
        "form": form, "formset": formset, "obj": obj, "readonly": readonly,
        "parties_json": json.dumps(parties, default=str),
        "packing_types_json": json.dumps(packing_types, default=str),
        "packing_outstanding_json": json.dumps(outstanding, default=str),
    }
    if request.method == "POST" and not readonly and form.is_valid() and formset.is_valid():
        if not any(f.cleaned_data and not f.cleaned_data.get("DELETE") for f in formset.forms):
            messages.error(request, "Add at least one packing line.")
        else:
            try:
                with transaction.atomic():
                    header = form.save(commit=False)
                    if obj is None:
                        header.created_by = request.user
                    header.save()
                    formset.instance = header
                    formset.save()
                    header.post(user=request.user)
            except ValidationError as exc:
                for msg in getattr(exc, "messages", [str(exc)]):
                    messages.error(request, msg)
            else:
                messages.success(request, f"Empty return {header.slip_no} saved.")
                return redirect(f"{reverse('empty-return-edit', args=[header.pk])}?mode=view")
    return render(request, "core/empty_return_form.html", ctx)


@office
def empty_return_delete(request, pk):
    blocked = write_blocked(request)
    if blocked:
        return blocked
    obj = get_object_or_404(EmptyReturn, pk=pk)
    no = obj.slip_no
    return _safe_delete(
        request, obj,
        blockers=[],
        fail_url=reverse("empty-return-edit", args=[pk]),
        ok_url="empty-return-list",
        ok_message=f"Deleted empty return {no}. Packing counts reversed.",
        label=f"empty return {no}",
    )


@office
def empty_return_print(request, pk):
    obj = get_object_or_404(
        EmptyReturn.objects.select_related("party").prefetch_related("lines__packaging_type"),
        pk=pk,
    )
    return render(request, "core/empty_return_print.html", {
        "obj": obj, "company": CompanyProfile.get(),
    })


@office
def report_reels(request):
    party_id = request.GET.get("party") or ""
    party = None
    if party_id.isdigit():
        party = Party.objects.filter(pk=int(party_id)).first()
    returnable.ensure_factory_reels()
    factory_reels = returnable.factory_reel_rows()
    sized = {row["material"].pk for row in factory_reels if row["material"] is not None}
    other_plant = [
        row for row in returnable.plant_balances()
        if row["type"].pk not in sized and (row["qty"] or row["weight"])
    ]
    customers = returnable.customer_balances(party=party)
    parties = Party.objects.filter(
        party_type__in=[Party.Type.CUSTOMER, Party.Type.BOTH], is_active=True,
    ).order_by("name")
    return render(request, "core/report_reels.html", {
        "plant": factory_reels,
        "other_plant": other_plant,
        "customers": customers,
        "party": party,
        "parties": parties,
    })


@office
def report_reel_statement(request, pk):
    party = get_object_or_404(Party, pk=pk)
    rows = returnable.customer_balances(party=party)
    plant = returnable.plant_balances()
    return render(request, "core/report_reel_statement.html", {
        "party": party,
        "rows": rows,
        "moves": returnable.party_statement(
            party, hide_cancelled=request.GET.get("hide_cancelled", "1") == "1",
        ),
        "hide_cancelled": request.GET.get("hide_cancelled", "1") == "1",
        "company": CompanyProfile.get(),
        "as_of": timezone.localdate(),
        "plant": plant,
    })


# ---------------------------------------------------------------- booking

def _booking_line_rows(bookings):
    """Attach FIFO position + RM shortage to each booking line."""
    bookings = list(bookings)
    pids = {ln.product_id for b in bookings for ln in b.lines.all()}
    products = {
        p.pk: p
        for p in Product.objects.filter(pk__in=pids)
        .select_related("unit", "category")
        .prefetch_related("bom_lines__raw_material__unit")
    }
    # One shared cache for the whole render: the expensive full-book
    # manufacturing_demand scan runs once instead of once per product, and
    # prime_batch pre-runs the per-SKU FIFO / RM lookups as set-based queries
    # so positioning stays flat regardless of how many products are on the page.
    ctx = {}
    booking_position.prime_batch(products.values(), ctx=ctx)
    states = {pid: booking_position.product_state(p, ctx=ctx) for pid, p in products.items()}
    rows = []
    for b in bookings:
        lines = list(b.lines.all())
        if not lines:
            rows.append({"booking": b, "line": None, "state": None, "alloc": None, "materials": [], "shortage": Decimal("0")})
            continue
        for ln in lines:
            st = states.get(ln.product_id)
            alloc = (st or {}).get("by_line", {}).get(ln.pk)
            mfg = alloc["to_manufacture"] if alloc else Decimal("0")
            mats = []
            if st and mfg > 0 and ln.product_id in products:
                mats = booking_position.materials_for(products[ln.product_id], mfg, ctx=ctx)
            rm_short = sum((m["shortage"] for m in mats), Decimal("0"))
            fg_short = (st or {}).get("shortage_fg") or Decimal("0")
            rows.append({
                "booking": b,
                "line": ln,
                "state": st,
                "alloc": alloc,
                "materials": mats,
                "shortage": rm_short if rm_short > 0 else fg_short,
                "needs_material": mfg > 0 or rm_short > 0,
            })
    return rows


@office
def booking_list(request):
    date_from, date_to = _date_range(request, default_days=365)
    status_filter = (request.GET.get("status") or "").strip()
    kind_filter = (request.GET.get("kind") or "").strip()
    mode_filter = (request.GET.get("mode") or "").strip()
    party_id = (request.GET.get("party") or "").strip()
    category_id = (request.GET.get("category") or "").strip()
    goods_type = (request.GET.get("goods_type") or "").strip()
    shortage_only = request.GET.get("shortage") == "1"
    due_from = (request.GET.get("due_from") or "").strip()
    due_to = (request.GET.get("due_to") or "").strip()
    qs = (
        Booking.objects.filter(booking_date__range=(date_from, date_to))
        .select_related("party", "dispatch")
        .prefetch_related(
            "lines__product__unit", "lines__bill_draws", "lines__purchase_draws",
            "materials__product", "processings",
        )
    )
    if status_filter in Booking.Status.values:
        qs = qs.filter(status=status_filter)
    if kind_filter in Booking.Kind.values:
        qs = qs.filter(kind=kind_filter)
    if mode_filter in Booking.Mode.values:
        qs = qs.filter(mode=mode_filter)
    if party_id.isdigit():
        qs = qs.filter(party_id=int(party_id))
    if category_id.isdigit():
        qs = qs.filter(
            models.Q(lines__category_id=int(category_id))
            | models.Q(lines__product__category_id=int(category_id))
        ).distinct()
    if goods_type in ProductCategory.GoodsType.values:
        qs = qs.filter(
            models.Q(lines__goods_type=goods_type)
            | models.Q(lines__product__goods_type=goods_type)
            | models.Q(lines__product__goods_type="", lines__product__category__goods_type=goods_type)
        ).distinct()
    if due_from:
        qs = qs.filter(required_date__gte=due_from)
    if due_to:
        qs = qs.filter(required_date__lte=due_to)
    bookings = list(qs[:500])
    if shortage_only:
        line_rows = _booking_line_rows(bookings)
        short_ids = {
            r["booking"].pk for r in line_rows
            if r.get("needs_material") or (r.get("shortage") or 0) > 0
        }
        bookings = [b for b in bookings if b.pk in short_ids]
    parties = Party.objects.filter(is_active=True).order_by("name")[:400]
    categories = ProductCategory.objects.filter(is_active=True).order_by("name")
    return render(request, "core/booking_list.html", {
        "bookings": bookings,
        "date_from": date_from,
        "date_to": date_to,
        "status_filter": status_filter,
        "kind_filter": kind_filter,
        "mode_filter": mode_filter,
        "modes": [(mode, label) for _slug, mode, label in booking_types.TYPES],
        "party_id": party_id,
        "category_id": category_id,
        "goods_type": goods_type,
        "shortage_only": shortage_only,
        "due_from": due_from,
        "due_to": due_to,
        "statuses": Booking.Status.choices,
        "kinds": Booking.Kind.choices,
        "parties": parties,
        "parties_json": json.dumps(_party_lookup_payload(parties), default=str),
        "categories": categories,
        "goods_type_choices": ProductCategory.GoodsType.choices,
    })


def _booking_form_seed(booking):
    proc = booking.processing
    return {
        "id": booking.pk,
        "booking_no": booking.booking_no,
        "kind": booking.kind,
        "mode": booking.mode,
        "status": booking.status,
        "party_id": booking.party_id,
        "booking_date": booking.booking_date.isoformat() if booking.booking_date else "",
        "required_date": booking.required_date.isoformat() if booking.required_date else "",
        "notes": booking.notes,
        "lines": [
            {
                "product_id": ln.product_id,
                "qty": str(ln.qty),
                "rate": str(ln.booked_rate),
            }
            for ln in booking.lines.all()
        ],
        "materials": [
            {
                "product_id": row.product_id,
                "qty": str(row.qty),
                "rate": str(row.rate),
            }
            for row in booking.materials.all()
        ],
        "processing": None if proc is None else {
            "description": proc.description,
            "qty": str(proc.qty),
            "rate": str(proc.rate),
            "cost": str(proc.cost),
        },
    }


@office
def booking_form(request, pk=None):
    """New or edit booking. Same INTAC bar as billing. Exit opens the history list."""
    booking = None
    if pk:
        booking = get_object_or_404(
            Booking.objects.select_related("party", "dispatch")
            .prefetch_related(
                "lines__product", "lines__bill_draws", "lines__purchase_draws",
                "materials__product", "processings",
            ),
            pk=pk,
        )
        kind = booking.kind
        mode = booking.mode
    else:
        raw_kind = (request.GET.get("kind") or "").strip().lower()
        raw_mode = (request.GET.get("mode") or "").strip().lower()
        if raw_mode not in Booking.Mode.values:
            raw_mode = ""
        pre = (request.GET.get("product") or "").strip()
        if not raw_mode and raw_kind == Booking.Kind.PURCHASE:
            raw_mode = Booking.Mode.SUPPLIER
        if not raw_mode and pre.isdigit():
            hit = Product.objects.filter(pk=int(pre)).first()
            if hit is not None:
                raw_mode = booking_types.mode_for_product(hit)
        mode = raw_mode or Booking.Mode.CUST_FULL
        kind = Booking.kind_for_mode(mode)
    preselect = request.GET.get("product") or ""
    parties = list(
        Party.objects.filter(is_active=True).values(
            "id", "name", "code", "city", "gstin", "party_type",
        )
    )
    products = []
    for p in Product.objects.filter(is_active=True).select_related("unit", "category"):
        products.append({
            "id": p.pk, "name": p.name, "code": p.code,
            "unit__code": p.unit.code if p.unit_id else "",
            "hsn_code": p.hsn_code,
            "category_id": p.category_id,
            "category__name": p.category.name if p.category_id else "",
            "category__goods_type": p.category.goods_type if p.category_id else "",
            "goods_type": p.goods_type,
            "book_group": booking_types.category_label(p),
            "fits_line": booking_types.line_fits(mode, p),
            "fits_material": booking_types.material_fits(mode, p),
        })
    readonly = bool(booking) and not booking.can_edit()
    blockers = booking.delete_blockers() if booking else ["Save the booking first."]
    return render(request, "core/booking_form.html", {
        "booking": booking,
        "seed_json": json.dumps(_booking_form_seed(booking) if booking else None, default=str),
        "parties_json": json.dumps(parties, default=str),
        "products_json": json.dumps(products, default=str),
        "preselect": preselect,
        "mode": mode,
        "kind": kind,
        "type_label": booking_types.LABEL_FOR_MODE[mode],
        "booking_types": booking_types.TYPES,
        "is_supplier": kind == Booking.Kind.PURCHASE,
        "is_full": mode == Booking.Mode.CUST_FULL,
        "readonly": readonly,
        "blockers": blockers,
        "today": timezone.localdate().isoformat(),
        "default_rate_url": reverse("booking-default-rate"),
        "material_balances_url": reverse("booking-material-balances"),
        "create_url": reverse("booking-create"),
        "update_url": reverse("booking-api-detail", args=[booking.pk]) if booking else "",
        "next_sale_no": Booking.next_booking_no(Booking.Kind.SALE),
        "next_purchase_no": Booking.next_booking_no(Booking.Kind.PURCHASE),
    })


@office
def booking_delete(request, pk):
    blocked = write_blocked(request)
    if blocked:
        return blocked
    booking = get_object_or_404(
        Booking.objects.select_related("dispatch")
        .prefetch_related("lines__bill_draws", "lines__purchase_draws"),
        pk=pk,
    )
    return _safe_delete(
        request, booking,
        blockers=booking.delete_blockers(),
        fail_url=reverse("booking-edit", args=[pk]),
        ok_url=reverse("booking-list"),
        ok_message=f"Deleted booking {booking.booking_no}.",
        label=booking.booking_no,
    )


@office
def booking_detail(request, pk):
    booking = get_object_or_404(
        Booking.objects.select_related("party", "dispatch", "created_by")
        .prefetch_related(
            "lines__product__unit", "lines__product__category",
            "lines__bill_draws", "lines__purchase_draws",
        ),
        pk=pk,
    )
    rows = _booking_line_rows([booking])
    insights = []
    for r in rows:
        st = r.get("state") or {}
        for line in st.get("insights") or []:
            if line not in insights:
                insights.append(line)
    return render(request, "core/booking_detail.html", {
        "booking": booking,
        "rows": rows,
        "insights": insights,
        "committed": booking.status in Booking.COMMITTED_STATUSES,
    })


@office
def booking_confirm(request, pk):
    blocked = write_blocked(request)
    if blocked:
        return blocked
    booking = get_object_or_404(Booking, pk=pk)
    if request.method != "POST":
        return redirect("booking-detail", pk=pk)
    try:
        booking.confirm()
        messages.success(request, f"Confirmed booking {booking.booking_no}.")
    except ValidationError as exc:
        messages.error(
            request,
            "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc),
        )
    return redirect("booking-detail", pk=pk)


@office
def booking_cancel(request, pk):
    blocked = write_blocked(request)
    if blocked:
        return blocked
    booking = get_object_or_404(Booking, pk=pk)
    if request.method == "POST":
        try:
            booking.cancel_booking()
            messages.success(request, f"Cancelled booking {booking.booking_no}; stock hold released.")
        except ValidationError as exc:
            messages.error(
                request,
                "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc),
            )
        return redirect("booking-detail", pk=pk)
    return render(request, "core/booking_cancel_confirm.html", {"booking": booking})


@office
def booking_to_dispatch(request, pk):
    blocked = write_blocked(request)
    if blocked:
        return blocked
    booking = get_object_or_404(Booking.objects.select_related("party", "dispatch"), pk=pk)
    if request.method != "POST":
        return redirect("booking-detail", pk=pk)
    try:
        slip = booking.to_dispatch(user=request.user)
        messages.success(
            request,
            f"Dispatch slip {slip.slip_no} published from {booking.booking_no}. "
            "Stock stays reserved until the gate scan.",
        )
        return redirect("dispatch-detail", pk=slip.pk)
    except ValidationError as exc:
        messages.error(
            request,
            "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc),
        )
        return redirect("booking-detail", pk=pk)


def _booking_print_context(pk):
    booking = get_object_or_404(
        Booking.objects.select_related("party", "created_by").prefetch_related(
            "lines__product__unit", "lines__bill_draws", "lines__purchase_draws",
            "materials__product__unit", "processings",
        ),
        pk=pk,
    )
    lines = list(booking.lines.all())
    materials = list(booking.materials.all())
    goods = booking.slip_goods()
    balances = Booking.customer_material_balances(
        booking.party_id, {row.product_id for row in materials},
    )
    total_qty = booking.print_qty
    goods_amount = sum((row["amount"] for row in goods), Decimal("0"))
    return booking, {
        "booking": booking,
        "company": CompanyProfile.get(),
        "lines": lines,
        "goods": goods,
        "show_rm_extra": bool(lines) and bool(materials),
        "material_rows": [
            {"line": row, "balance": balances.get(row.product_id, {})}
            for row in materials
        ],
        "total_qty": total_qty,
        "total_amount": goods_amount.quantize(Decimal("0.01")) if goods else booking.grand_total,
        "print_total": booking.print_total,
    }


@office
def booking_print(request, pk):
    """Customer-facing / supplier-facing slip. Customer-safe fields only."""
    _booking, ctx = _booking_print_context(pk)
    return render(request, "core/booking_print.html", ctx)


@office
def booking_sheet(request, pk):
    """Internal booking sheet — adds RM cost, unit cost, margin and availability."""
    booking, ctx = _booking_print_context(pk)
    rows = _booking_line_rows([booking])
    ctx["rows"] = rows
    return render(request, "core/booking_sheet.html", ctx)


def _booking_report_period(request):
    date_from, date_to = stock_reports.parse_period(request, fy=True)
    if _flag(request, "all"):
        date_from = date(2000, 1, 1)
    return date_from, date_to


def _booking_product(request):
    raw = (request.GET.get("product") or "").strip()
    if not raw.isdigit():
        return None
    return Product.objects.filter(pk=int(raw)).first()


def _booking_csv_rows(groups, *, include_party=True):
    buf = io.StringIO()
    writer = csv.writer(buf)
    headers = ["booking", "qty_at_rate", "drawn", "left", "product"]
    if include_party:
        headers.insert(0, "party")
    writer.writerow(headers)
    for g in groups:
        unit = g["product"].unit.code if g["product"].unit_id else ""
        for s in g.get("statements") or []:
            row = [
                s["doc"],
                f"{s['qty']} {unit} @ {s['rate']}".strip(),
                s.get("drawn", s["qty"] - s["remaining"]),
                s["remaining"],
                g["product"].name,
            ]
            if include_party:
                row.insert(0, g["party"].name)
            writer.writerow(row)
            for d in s["draws"]:
                row = [
                    f"Debit Note {d['doc']}" if d.get("kind") == "debit" else d["doc"],
                    "",
                    d["qty"],
                    d["remaining"],
                    g["product"].name,
                ]
                if include_party:
                    row.insert(0, g["party"].name)
                writer.writerow(row)
    return buf.getvalue()


@office
def report_booking_ledger(request):
    date_from, date_to = _booking_report_period(request)
    product = _booking_product(request)
    side = "supplier" if request.GET.get("side") == "supplier" else "customer"
    if side == "supplier":
        party = _get_supplier(request)
        accounts, prev_url, next_url = _ap_nav(request, party)
        groups = booking_reports.supplier_party_groups(
            date_from, date_to,
            party_id=party.pk if party else None,
            product_id=product.pk if product else None,
        )
        products = booking_reports.supplier_booked_products()
    else:
        party = _get_customer(request)
        accounts, prev_url, next_url = _ar_nav(request, party)
        groups = booking_reports.party_groups(
            date_from, date_to,
            party_id=party.pk if party else None,
            product_id=product.pk if product else None,
        )
        products = booking_reports.booked_products()
    if request.GET.get("csv") == "1":
        resp = HttpResponse(
            _booking_csv_rows(groups), content_type="text/csv",
        )
        who = "supplier" if side == "supplier" else "party"
        resp["Content-Disposition"] = (
            f'attachment; filename="booking-{who}-{date_from}-to-{date_to}.csv"'
        )
        return resp
    return render(request, "core/report_booking_ledger.html", {
        "party": party, "groups": groups, "side": side,
        "side_q": "side=supplier&" if side == "supplier" else "",
        "accounts": accounts, "products": products,
        "product_id": str(product.pk) if product else "",
        "date_from": date_from, "date_to": date_to,
        "prev_url": prev_url, "next_url": next_url,
    })


@office
def booking_account_ledger(request, slug):
    """Dr/Cr ledger for supplier PO and customer bookings. Copper keeps its FIFO lot ledger."""
    if slug == "copper":
        return redirect(f"{reverse('report-booking-ledger')}?{request.GET.urlencode()}")
    mode = booking_types.MODE_FOR_SLUG.get(slug)
    if mode is None:
        raise Http404("Unknown booking type.")
    date_from, date_to = _booking_report_period(request)
    accounts = booking_reports.account_parties(mode)
    raw = (request.GET.get("party") or "").strip()
    party = next((p for p in accounts if raw.isdigit() and p.pk == int(raw)), None)
    prev_url = next_url = ""
    if party is not None:
        i = accounts.index(party)
        base = f"from={date_from:%Y-%m-%d}&to={date_to:%Y-%m-%d}&party="
        if i > 0:
            prev_url = f"?{base}{accounts[i - 1].pk}"
        if i < len(accounts) - 1:
            next_url = f"?{base}{accounts[i + 1].pk}"
    ctx = {
        "slug": slug, "mode": mode, "type_label": booking_types.LABEL_FOR_MODE[mode],
        "is_supplier": mode == Booking.Mode.SUPPLIER,
        "party": party, "accounts": accounts,
        "date_from": date_from, "date_to": date_to,
        "prev_url": prev_url, "next_url": next_url,
    }
    if party is not None:
        ctx["ledger"] = booking_reports.account_ledger(mode, party.pk, date_from, date_to)
    else:
        ctx["summary"] = booking_reports.account_summary(mode, date_to)
    if request.GET.get("csv") == "1":
        buf = io.StringIO()
        w = csv.writer(buf)
        if party is not None:
            led = ctx["ledger"]
            w.writerow(["Date", "Particulars", "Product", "Rate", "Qty Cr", "Qty Dr", "Credit", "Debit", "Balance"])
            w.writerow(["", "Opening balance", "", "", "", "", "", "", led["opening"]])
            for r in led["rows"]:
                w.writerow([r["date"], r["doc"], r["product"].name, r["rate"], r["qty_cr"], r["qty_dr"],
                            r["amt_cr"], r["amt_dr"], r["balance"]])
        else:
            w.writerow(["Party", "Booked (Cr)", "Drawn (Dr)", "Balance"])
            for r in ctx["summary"]:
                w.writerow([r["party"].name, r["amt_cr"], r["amt_dr"], r["balance"]])
        resp = HttpResponse(buf.getvalue(), content_type="text/csv")
        resp["Content-Disposition"] = f'attachment; filename="booking-{slug}-{date_from}-to-{date_to}.csv"'
        return resp
    return render(request, "core/report_booking_account.html", ctx)


@office
def report_booking_product(request):
    date_from, date_to = _booking_report_period(request)
    party = _get_customer(request)
    product = _booking_product(request)
    customers, _prev, _next = _ar_nav(request, party)
    if request.GET.get("csv") == "1":
        groups = booking_reports.party_groups(
            date_from, date_to,
            party_id=party.pk if party else None,
            product_id=product.pk if product else None,
        )
        resp = HttpResponse(
            _booking_csv_rows(groups), content_type="text/csv",
        )
        resp["Content-Disposition"] = (
            f'attachment; filename="booking-product-{date_from}-to-{date_to}.csv"'
        )
        return resp
    return render(request, "core/report_booking_product.html", {
        "party": party, "product": product,
        "product_blocks": booking_reports.product_groups(
            date_from, date_to,
            party_id=party.pk if party else None,
            product_id=product.pk if product else None,
        ),
        "customers": customers, "products": booking_reports.booked_products(),
        "date_from": date_from, "date_to": date_to,
    })


@office
def report_booking_age(request):
    as_of = stock_reports.parse_as_of(request)
    party = _get_customer(request)
    product = _booking_product(request)
    customers, prev_url, next_url = _ar_nav(request, party)
    buckets = stock_reports.parse_buckets(request, defaults=(7, 14, 21, 28))
    print_summary = _flag(request, "print_summary")
    labels, rows, tot_cells, tot_all = booking_reports.age_rows(
        as_of, buckets,
        party_id=party.pk if party else None,
        product_id=product.pk if product else None,
        summary=print_summary,
    )
    return render(request, "core/report_booking_age.html", {
        "party": party, "as_of": as_of,
        "customers": customers, "products": booking_reports.booked_products(),
        "product_id": str(product.pk) if product else "",
        "prev_url": prev_url, "next_url": next_url,
        "print_summary": print_summary, "buckets": buckets,
        "labels": labels, "rows": rows, "tot_cells": tot_cells, "tot_all": tot_all,
    })


def _flag(request, name):
    return request.GET.get(name) in ("1", "on", "true", "yes")


def _get_customer(request):
    raw = (request.GET.get("party") or "").strip()
    if not raw.isdigit():
        return None
    return ar_reports.customers_qs().filter(pk=int(raw)).first()


_ACCOUNT_ONLY = ("id", "name", "code", "city", "gstin")


def _account_lookup_ctx(parties, placeholder="— All —", *, title="Account", autosubmit=False):
    """Search-pane payload for the shared customer / supplier Account picker."""
    return {
        "parties_json": json.dumps(_party_lookup_payload(parties), default=str),
        "lookup_placeholder": placeholder,
        "lookup_title": title,
        "lookup_autosubmit": autosubmit,
    }


def _ar_nav(request, party):
    customers = list(ar_reports.customers_qs().only(*_ACCOUNT_ONLY))
    prev_url = next_url = None
    if party is not None:
        ids = [p.pk for p in customers]
        if party.pk in ids:
            i = ids.index(party.pk)
            q = request.GET.copy()
            if i:
                q["party"] = str(ids[i - 1])
                prev_url = "?" + q.urlencode()
            if i + 1 < len(ids):
                q["party"] = str(ids[i + 1])
                next_url = "?" + q.urlencode()
    return customers, prev_url, next_url


def _ledger_index_rows(parties, date_to):
    """Outstanding index: each party's ledger balance left as of date_to."""
    bals = balances_as_of([p.pk for p in parties], date_to)
    return [
        {"party": p, "balance": bals.get(p.pk, ar_reports.ZERO)}
        for p in parties
    ][:REPORT_ROW_CAP]


def _ar_csv(filename, headers, rows):
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(headers)
    writer.writerows(rows)
    body = buf.getvalue()
    line = credit_line()
    if CREDIT_PREFIX not in body:
        if body and not body.endswith("\n"):
            body += "\r\n"
        body += f"\r\n{line}\r\n"
    resp = HttpResponse(body, content_type="text/csv")
    resp["Content-Disposition"] = f'attachment; filename="{filename}"'
    return resp


@office
def report_customer_ledger(request):
    date_from, date_to = stock_reports.parse_period(request, fy=True)
    if _flag(request, "all"):
        date_from = date(2000, 1, 1)
    party = _get_customer(request)
    customers, prev_url, next_url = _ar_nav(request, party)
    ledger = None
    if party is not None:
        ledger = ar_reports.ledger_period(party, date_from, date_to)
        ledger["summaries"] = ledger_desk.decorate(ledger["rows"], party)
    else:
        index_rows = _ledger_index_rows(customers, date_to)
        return render(request, "core/report_customer_ledger.html", {
            "party": None, "ledger": None, "index_rows": index_rows,
            "customers": customers, "date_from": date_from, "date_to": date_to,
            "prev_url": None, "next_url": None,
            "tutorial_customer_ledger": True,
            **_account_lookup_ctx(customers, autosubmit=True),
        })
    return render(request, "core/report_customer_ledger.html", {
        "party": party, "ledger": ledger, "index_rows": None,
        "customers": customers, "date_from": date_from, "date_to": date_to,
        "prev_url": prev_url, "next_url": next_url,
        "tutorial_customer_ledger": True,
        **_account_lookup_ctx(customers, autosubmit=True),
    })


@office
def report_unified_ledger(request):
    date_from, date_to = stock_reports.parse_period(request, fy=True)
    if _flag(request, "all"):
        date_from = date(2000, 1, 1)
    party = _get_customer(request)
    customers, prev_url, next_url = _ar_nav(request, party)
    view = (request.GET.get("view") or "master").strip()
    if view != "item":
        view = "master"
    raw_item = (request.GET.get("item") or "").strip()
    item_id = int(raw_item) if view == "item" and raw_item.isdigit() else None
    report = None
    if party is not None:
        report = unified_ledger.build(party, date_from, date_to, item_id=item_id)
        if request.GET.get("export") == "xlsx":
            from . import unified_ledger_excel
            return unified_ledger_excel.response(party, date_from, date_to, report)
    return render(request, "core/report_unified_ledger.html", {
        "party": party, "customers": customers,
        "date_from": date_from, "date_to": date_to,
        "prev_url": prev_url, "next_url": next_url,
        "view": view, "item_id": str(item_id) if item_id else "",
        "report": report,
        **_account_lookup_ctx(customers, autosubmit=True),
    })


@office
def report_receivable_statement(request):
    as_of = stock_reports.parse_as_of(request)
    party = _get_customer(request)
    customers, prev_url, next_url = _ar_nav(request, party)
    only_due = _flag(request, "only_due")
    auto_adjust = _flag(request, "auto_adjust")
    rows = []
    totals = {"amount": ar_reports.ZERO, "received": ar_reports.ZERO, "balance": ar_reports.ZERO}
    unadjusted = ar_reports.ZERO
    current_balance = ar_reports.ZERO
    if party is not None:
        rows = ar_reports.load_invoice_rows(
            as_of=as_of, party=party, only_due=only_due, auto_adjust=auto_adjust,
        )
        totals = ar_reports.totals_of(rows, "amount", "received", "balance")
        leftover = ar_reports.unadjusted_map()
        unadjusted = leftover.get(party.pk, ar_reports.ZERO)
        if auto_adjust:
            unadjusted = ar_reports.ZERO
        current_balance = party.current_balance
    return render(request, "core/report_receivable_statement.html", {
        "party": party, "rows": rows, "totals": totals, "as_of": as_of,
        "customers": customers, "prev_url": prev_url, "next_url": next_url,
        "only_due": only_due, "auto_adjust": auto_adjust,
        "unadjusted": unadjusted, "current_balance": current_balance,
        **_account_lookup_ctx(customers, "— Select —", autosubmit=True),
    })


@office
def report_receivable_summary(request):
    as_of = stock_reports.parse_as_of(request)
    only_due = _flag(request, "only_due")
    rtype = (request.GET.get("rtype") or "receivable").strip()
    salesman = (request.GET.get("salesman") or "").strip()
    state = (request.GET.get("state") or "").strip()
    city = (request.GET.get("city") or "").strip()
    party = _get_customer(request)
    min_balance = stock_reports.parse_decimal(request.GET.get("min_balance"), ar_reports.ZERO)
    buckets = stock_reports.parse_buckets(request)
    inv = ar_reports.load_invoice_rows(
        as_of=as_of, party=party, only_due=only_due,
        salesman=salesman, state=state, city=city,
    )
    states, cities = ar_reports.party_places()
    customers = list(ar_reports.customers_qs().only(*_ACCOUNT_ONLY))
    ctx = {
        "as_of": as_of, "only_due": only_due, "rtype": rtype,
        "salesman": salesman, "state": state, "city": city,
        "party": party, "party_id": str(party.pk) if party else "",
        "min_balance": min_balance, "buckets": buckets,
        "customers": customers, "states": states, "cities": cities,
        "salesmen": ar_reports.salesman_choices(),
    }
    ctx.update(_account_lookup_ctx(customers, "All"))
    if rtype == "aging":
        labels, rows = ar_reports.aging_summary(inv, buckets)
        if min_balance:
            rows = [r for r in rows if r["total"] >= min_balance]
        rows = rows[:REPORT_ROW_CAP]
        tot_cells = [sum((r["cells"][i] for r in rows), ar_reports.ZERO) for i in range(len(buckets) + 1)]
        tot_all = sum((r["total"] for r in rows), ar_reports.ZERO)
        if request.GET.get("csv") == "1":
            data = []
            for r in rows:
                data.append(
                    [r["party"].name, r["station"], *[c for c in r["cells"]], r["total"]]
                )
            return _ar_csv(
                f"receivable-aging-{as_of}.csv",
                ["party", "station", *labels, "total"],
                data,
            )
        ctx.update({"labels": labels, "rows": rows, "tot_cells": tot_cells, "tot_all": tot_all})
        return render(request, "core/report_receivable_summary.html", ctx)
    rows = ar_reports.party_summary(inv)
    if min_balance:
        rows = [r for r in rows if r["balance"] >= min_balance]
    rows = rows[:REPORT_ROW_CAP]
    totals = ar_reports.totals_of(rows, "amount", "received", "balance")
    if request.GET.get("csv") == "1":
        return _ar_csv(
            f"receivable-summary-{as_of}.csv",
            ["party", "station", "amount", "received", "balance"],
            [[r["party"].name, r["station"], r["amount"], r["received"], r["balance"]] for r in rows],
        )
    ctx.update({"rows": rows, "totals": totals, "labels": None})
    return render(request, "core/report_receivable_summary.html", ctx)


@office
def report_age_analysis(request):
    as_of = stock_reports.parse_as_of(request)
    party = _get_customer(request)
    customers, prev_url, next_url = _ar_nav(request, party)
    only_due = _flag(request, "only_due")
    auto_adjust = _flag(request, "auto_adjust")
    print_summary = _flag(request, "print_summary")
    weekly = _flag(request, "weekly")
    buckets = stock_reports.parse_buckets(
        request, defaults=(7, 14, 21, 28) if weekly else (30, 60, 90, 120),
    )
    labels, rows, tot_cells, tot_all = [], [], [], ar_reports.ZERO
    if party is not None:
        inv = ar_reports.load_invoice_rows(
            as_of=as_of, party=party, only_due=only_due, auto_adjust=auto_adjust,
        )
        if print_summary:
            labels, grouped = ar_reports.aging_summary(inv, buckets)
            rows = grouped
            tot_cells = [sum((r["cells"][i] for r in rows), ar_reports.ZERO) for i in range(len(buckets) + 1)]
            tot_all = sum((r["total"] for r in rows), ar_reports.ZERO)
        else:
            labels, rows = ar_reports.aging_invoice_rows(inv, buckets)
            tot_cells = [sum((r["cells"][i] for r in rows), ar_reports.ZERO) for i in range(len(buckets) + 1)]
            tot_all = sum((r["balance"] for r in rows), ar_reports.ZERO)
    return render(request, "core/report_age_analysis.html", {
        "party": party, "as_of": as_of, "customers": customers,
        "prev_url": prev_url, "next_url": next_url,
        "only_due": only_due, "auto_adjust": auto_adjust,
        "print_summary": print_summary, "weekly": weekly, "buckets": buckets,
        "labels": labels, "rows": rows, "tot_cells": tot_cells, "tot_all": tot_all,
        **_account_lookup_ctx(customers, "— Select —", autosubmit=True),
    })


@office
def report_invoice_outstanding(request):
    as_of = stock_reports.parse_as_of(request)
    party = _get_customer(request)
    only_due = _flag(request, "only_due")
    salesman = (request.GET.get("salesman") or "").strip()
    rows = ar_reports.load_invoice_rows(
        as_of=as_of, party=party, only_due=only_due, salesman=salesman,
    )
    totals = ar_reports.totals_of(rows, "amount", "received", "balance")
    customers = list(ar_reports.customers_qs().only(*_ACCOUNT_ONLY))
    if request.GET.get("csv") == "1":
        return _ar_csv(
            f"invoice-outstanding-{as_of}.csv",
            ["account", "invoice", "date", "amount", "receipt", "balance", "trndate"],
            [[
                r["party"].name, r["bill_no"], r["bill_date"], r["amount"],
                r["received"], r["balance"], r["trndate"],
            ] for r in rows],
        )
    return render(request, "core/report_invoice_outstanding.html", {
        "rows": rows, "totals": totals, "as_of": as_of,
        "party": party, "party_id": str(party.pk) if party else "",
        "only_due": only_due, "salesman": salesman,
        "customers": customers, "salesmen": ar_reports.salesman_choices(),
        **_account_lookup_ctx(customers, "All"),
    })


@office
def report_customer_grading(request):
    as_of = stock_reports.parse_as_of(request)
    party = _get_customer(request)
    customers = list(ar_reports.customers_qs().only(*_ACCOUNT_ONLY))
    rows = ar_reports.customer_grading(as_of)
    if party is not None:
        rows = [r for r in rows if r["party"].pk == party.pk]
    totals = ar_reports.totals_of(rows, "sales", "outstanding", "credit_limit")
    if request.GET.get("csv") == "1":
        return _ar_csv(
            f"customer-grading-{as_of}.csv",
            ["party", "sales", "outstanding", "credit_limit", "avg_days", "last_bill", "days_passed"],
            [[
                r["party"].name, r["sales"], r["outstanding"], r["credit_limit"],
                r["avg_days"], r["last_bill"] or "", r["days_passed"],
            ] for r in rows],
        )
    return render(request, "core/report_customer_grading.html", {
        "rows": rows, "totals": totals, "as_of": as_of,
        "party": party, "customers": customers,
        **_account_lookup_ctx(customers, autosubmit=True),
    })


@office
def report_customer_outstanding_days(request):
    as_of = stock_reports.parse_as_of(request)
    party = _get_customer(request)
    customers = list(ar_reports.customers_qs().only(*_ACCOUNT_ONLY))
    try:
        min_days = int((request.GET.get("days") or "30").strip())
    except ValueError:
        min_days = 30
    min_days = max(1, min(min_days, 36500))
    print_summary = True if not request.GET.get("go") else _flag(request, "print_summary")
    inv = ar_reports.load_invoice_rows(
        as_of=as_of, min_days=min_days, auto_adjust=True, party=party,
    )
    if print_summary:
        rows = ar_reports.party_summary(inv)
        for r in rows:
            party_inv = [x for x in inv if x["party"].pk == r["party"].pk]
            r["oldest"] = max((x["days"] for x in party_inv), default=0)
            r["bills"] = len(party_inv)
        totals = ar_reports.totals_of(rows, "amount", "received", "balance")
    else:
        rows = inv
        totals = ar_reports.totals_of(rows, "amount", "received", "balance")
    if request.GET.get("csv") == "1":
        if print_summary:
            return _ar_csv(
                f"customer-outstanding-days-{as_of}.csv",
                ["party", "bills", "amount", "received", "balance", "oldest_days"],
                [[r["party"].name, r["bills"], r["amount"], r["received"], r["balance"], r["oldest"]] for r in rows],
            )
        return _ar_csv(
            f"customer-outstanding-days-{as_of}.csv",
            ["party", "invoice", "date", "amount", "received", "balance", "days"],
            [[r["party"].name, r["bill_no"], r["bill_date"], r["amount"], r["received"], r["balance"], r["days"]] for r in rows],
        )
    return render(request, "core/report_customer_outstanding_days.html", {
        "rows": rows, "totals": totals, "as_of": as_of, "min_days": min_days,
        "print_summary": print_summary,
        "party": party, "customers": customers,
        **_account_lookup_ctx(customers, autosubmit=True),
    })


def _detailed_csv(filename, rows):
    return _ar_csv(
        filename,
        [
            "no", "bill_and_product", "packing_material", "nos", "gw_kg",
            "nw_kg", "rod_rate", "drawing", "bunching", "total_rate",
            "drawing_amt", "bunching_amt", "other_charges", "other_charges_detail",
            "to_value",
            "doc_no", "date", "party",
        ],
        _detailed_csv_rows(rows),
    )


def _detailed_csv_rows(rows):
    seen = set()
    out = []
    for r in rows:
        key = (r["party"].pk, r["doc_no"], r["date"])
        first = key not in seen
        seen.add(key)
        out.append([
            r["no"], r["size"], r["packing_material"],
            detail_reports.fmt_num(r["pcs"]) if r["pcs"] is not None else "",
            detail_reports.fmt_num(r["gw"]) if r["gw"] is not None else "",
            detail_reports.fmt_num(r["nw"]) if r["nw"] is not None else "",
            " | ".join(x for x in r["rb_lines"] if x),
            detail_reports.fmt_rod(r["drawing_rate"]),
            detail_reports.fmt_rod(r["bunching_rate"]),
            detail_reports.fmt_rod(r["total_rate"]),
            r["drawing_value"], r["bunching_value"],
            r.get("other_charges") or "" if first else "",
            r.get("charges_label") or "" if first else "",
            r["value"], r["doc_no"], r["date"], r["party"].name,
        ])
    return out


@office
def report_customer_detailed(request):
    date_from, date_to = stock_reports.parse_period(request, fy=True)
    if _flag(request, "all"):
        date_from = date(2000, 1, 1)
    party = _get_customer(request)
    customers, prev_url, next_url = _ar_nav(request, party)
    rows = detail_reports.customer_rows(date_from, date_to, party=party)
    if request.GET.get("csv") == "1":
        return _detailed_csv("customer-detailed.csv", rows)
    groups = detail_reports.group_rows(rows)
    return render(request, "core/report_detailed.html", {
        "title": "Customer Detailed Report",
        "party": party, "parties": customers, "customers": customers,
        "date_from": date_from, "date_to": date_to,
        "prev_url": prev_url, "next_url": next_url,
        "rows": rows, "groups": groups,
        "totals": detail_reports.totals_of(rows, groups),
        "alter_type": "customer",
        **_account_lookup_ctx(customers, autosubmit=True),
    })


def _get_supplier(request):
    raw = (request.GET.get("party") or "").strip()
    if not raw.isdigit():
        return None
    return supplier_reports.suppliers_qs().filter(pk=int(raw)).first()


def _ap_nav(request, party):
    suppliers = list(supplier_reports.suppliers_qs().only(*_ACCOUNT_ONLY))
    prev_url = next_url = None
    if party is not None:
        ids = [p.pk for p in suppliers]
        if party.pk in ids:
            i = ids.index(party.pk)
            q = request.GET.copy()
            if i:
                q["party"] = str(ids[i - 1])
                prev_url = "?" + q.urlencode()
            if i + 1 < len(ids):
                q["party"] = str(ids[i + 1])
                next_url = "?" + q.urlencode()
    return suppliers, prev_url, next_url


def _ap_meta():
    return {
        "kind": "supplier",
        "title": "Supplier Ledger",
        "statement_title": "Payable Statement",
        "summary_title": "Payable Summary",
        "days_title": "All Supplier Outstanding (Days)",
        "paid_label": "Paid",
        "rtype_main": "payable",
        "unadjusted_label": "Unadjusted Payment",
        "auto_adjust_note": "All payments will be Auto Adjusted",
        "alter_type": "supplier",
    }


@office
def report_supplier_ledger(request):
    date_from, date_to = stock_reports.parse_period(request, fy=True)
    if _flag(request, "all"):
        date_from = date(2000, 1, 1)
    party = _get_supplier(request)
    suppliers, prev_url, next_url = _ap_nav(request, party)
    if party is None:
        index_rows = _ledger_index_rows(suppliers, date_to)
        return render(request, "core/report_customer_ledger.html", {
            **_ap_meta(),
            "party": None, "ledger": None, "index_rows": index_rows,
            "customers": suppliers, "parties": suppliers,
            "date_from": date_from, "date_to": date_to,
            "prev_url": None, "next_url": None,
            **_account_lookup_ctx(suppliers, autosubmit=True),
        })
    ledger = ar_reports.ledger_period(party, date_from, date_to)
    ledger["summaries"] = ledger_desk.decorate(ledger["rows"], party)
    return render(request, "core/report_customer_ledger.html", {
        **_ap_meta(),
        "party": party, "ledger": ledger, "index_rows": None,
        "customers": suppliers, "parties": suppliers,
        "date_from": date_from, "date_to": date_to,
        "prev_url": prev_url, "next_url": next_url,
        **_account_lookup_ctx(suppliers, autosubmit=True),
    })


@office
def report_payable_statement(request):
    as_of = stock_reports.parse_as_of(request)
    party = _get_supplier(request)
    suppliers, prev_url, next_url = _ap_nav(request, party)
    only_due = _flag(request, "only_due")
    auto_adjust = _flag(request, "auto_adjust")
    rows = []
    totals = {"amount": ar_reports.ZERO, "received": ar_reports.ZERO, "balance": ar_reports.ZERO}
    unadjusted = ar_reports.ZERO
    current_balance = ar_reports.ZERO
    if party is not None:
        rows = supplier_reports.load_invoice_rows(
            as_of=as_of, party=party, only_due=only_due, auto_adjust=auto_adjust,
        )
        totals = ar_reports.totals_of(rows, "amount", "received", "balance")
        leftover = supplier_reports.unadjusted_map()
        unadjusted = leftover.get(party.pk, ar_reports.ZERO)
        if auto_adjust:
            unadjusted = ar_reports.ZERO
        current_balance = party.current_balance
    return render(request, "core/report_receivable_statement.html", {
        **_ap_meta(),
        "party": party, "rows": rows, "totals": totals, "as_of": as_of,
        "customers": suppliers, "parties": suppliers,
        "prev_url": prev_url, "next_url": next_url,
        "only_due": only_due, "auto_adjust": auto_adjust,
        "unadjusted": unadjusted, "current_balance": current_balance,
        **_account_lookup_ctx(suppliers, "— Select —", autosubmit=True),
    })


@office
def report_payable_summary(request):
    as_of = stock_reports.parse_as_of(request)
    only_due = _flag(request, "only_due")
    rtype = (request.GET.get("rtype") or "payable").strip()
    salesman = (request.GET.get("salesman") or "").strip()
    state = (request.GET.get("state") or "").strip()
    city = (request.GET.get("city") or "").strip()
    party = _get_supplier(request)
    min_balance = stock_reports.parse_decimal(request.GET.get("min_balance"), ar_reports.ZERO)
    buckets = stock_reports.parse_buckets(request)
    inv = supplier_reports.load_invoice_rows(
        as_of=as_of, party=party, only_due=only_due,
        salesman=salesman, state=state, city=city,
    )
    states, cities = supplier_reports.party_places()
    suppliers = list(supplier_reports.suppliers_qs().only(*_ACCOUNT_ONLY))
    ctx = {
        **_ap_meta(),
        "as_of": as_of, "only_due": only_due, "rtype": rtype,
        "salesman": salesman, "state": state, "city": city,
        "party": party, "party_id": str(party.pk) if party else "",
        "min_balance": min_balance, "buckets": buckets,
        "customers": suppliers, "parties": suppliers,
        "states": states, "cities": cities,
        "salesmen": supplier_reports.salesman_choices(),
        "print_last_age": _flag(request, "print_last_age"),
    }
    ctx.update(_account_lookup_ctx(suppliers, "All"))
    if rtype == "aging":
        labels, rows = ar_reports.aging_summary(inv, buckets)
        if min_balance:
            rows = [r for r in rows if r["total"] >= min_balance]
        rows = rows[:REPORT_ROW_CAP]
        tot_cells = [sum((r["cells"][i] for r in rows), ar_reports.ZERO) for i in range(len(buckets) + 1)]
        tot_all = sum((r["total"] for r in rows), ar_reports.ZERO)
        if request.GET.get("csv") == "1":
            data = []
            for r in rows:
                data.append(
                    [r["party"].name, r["station"], *[c for c in r["cells"]], r["total"]]
                )
            return _ar_csv(
                f"payable-aging-{as_of}.csv",
                ["party", "station", *labels, "total"],
                data,
            )
        ctx.update({"labels": labels, "rows": rows, "tot_cells": tot_cells, "tot_all": tot_all})
        return render(request, "core/report_receivable_summary.html", ctx)
    rows = ar_reports.party_summary(inv)
    if min_balance:
        rows = [r for r in rows if r["balance"] >= min_balance]
    rows = rows[:REPORT_ROW_CAP]
    totals = ar_reports.totals_of(rows, "amount", "received", "balance")
    if request.GET.get("csv") == "1":
        return _ar_csv(
            f"payable-summary-{as_of}.csv",
            ["party", "station", "amount", "paid", "balance"],
            [[r["party"].name, r["station"], r["amount"], r["received"], r["balance"]] for r in rows],
        )
    ctx.update({"rows": rows, "totals": totals, "labels": None})
    return render(request, "core/report_receivable_summary.html", ctx)


@office
def report_supplier_age_analysis(request):
    as_of = stock_reports.parse_as_of(request)
    party = _get_supplier(request)
    suppliers, prev_url, next_url = _ap_nav(request, party)
    only_due = _flag(request, "only_due")
    auto_adjust = _flag(request, "auto_adjust")
    print_summary = _flag(request, "print_summary")
    weekly = _flag(request, "weekly")
    buckets = stock_reports.parse_buckets(
        request, defaults=(7, 14, 21, 28) if weekly else (30, 60, 90, 120),
    )
    labels, rows, tot_cells, tot_all = [], [], [], ar_reports.ZERO
    if party is not None:
        inv = supplier_reports.load_invoice_rows(
            as_of=as_of, party=party, only_due=only_due, auto_adjust=auto_adjust,
        )
        if print_summary:
            labels, grouped = ar_reports.aging_summary(inv, buckets)
            rows = grouped
            tot_cells = [sum((r["cells"][i] for r in rows), ar_reports.ZERO) for i in range(len(buckets) + 1)]
            tot_all = sum((r["total"] for r in rows), ar_reports.ZERO)
        else:
            labels, rows = ar_reports.aging_invoice_rows(inv, buckets)
            tot_cells = [sum((r["cells"][i] for r in rows), ar_reports.ZERO) for i in range(len(buckets) + 1)]
            tot_all = sum((r["balance"] for r in rows), ar_reports.ZERO)
    return render(request, "core/report_age_analysis.html", {
        **_ap_meta(),
        "party": party, "as_of": as_of, "customers": suppliers, "parties": suppliers,
        "prev_url": prev_url, "next_url": next_url,
        "only_due": only_due, "auto_adjust": auto_adjust,
        "print_summary": print_summary, "weekly": weekly, "buckets": buckets,
        "labels": labels, "rows": rows, "tot_cells": tot_cells, "tot_all": tot_all,
        **_account_lookup_ctx(suppliers, "— Select —", autosubmit=True),
    })


@office
def report_supplier_invoice_outstanding(request):
    as_of = stock_reports.parse_as_of(request)
    party = _get_supplier(request)
    only_due = _flag(request, "only_due")
    salesman = (request.GET.get("salesman") or "").strip()
    rows = supplier_reports.load_invoice_rows(
        as_of=as_of, party=party, only_due=only_due, salesman=salesman,
    )
    totals = ar_reports.totals_of(rows, "amount", "received", "balance")
    suppliers = list(supplier_reports.suppliers_qs().only(*_ACCOUNT_ONLY))
    if request.GET.get("csv") == "1":
        return _ar_csv(
            f"supplier-invoice-outstanding-{as_of}.csv",
            ["account", "invoice", "date", "amount", "paid", "balance", "trndate"],
            [[
                r["party"].name, r["bill_no"], r["bill_date"], r["amount"],
                r["received"], r["balance"], r["trndate"],
            ] for r in rows],
        )
    return render(request, "core/report_invoice_outstanding.html", {
        **_ap_meta(),
        "rows": rows, "totals": totals, "as_of": as_of,
        "party": party, "party_id": str(party.pk) if party else "",
        "only_due": only_due, "salesman": salesman,
        "customers": suppliers, "parties": suppliers,
        "salesmen": supplier_reports.salesman_choices(),
        **_account_lookup_ctx(suppliers, "All"),
    })


@office
def report_supplier_outstanding_days(request):
    as_of = stock_reports.parse_as_of(request)
    party = _get_supplier(request)
    suppliers = list(supplier_reports.suppliers_qs().only(*_ACCOUNT_ONLY))
    try:
        min_days = int((request.GET.get("days") or "30").strip())
    except ValueError:
        min_days = 30
    min_days = max(1, min(min_days, 36500))
    print_summary = True if not request.GET.get("go") else _flag(request, "print_summary")
    inv = supplier_reports.load_invoice_rows(
        as_of=as_of, min_days=min_days, auto_adjust=True, party=party,
    )
    if print_summary:
        rows = ar_reports.party_summary(inv)
        for r in rows:
            party_inv = [x for x in inv if x["party"].pk == r["party"].pk]
            r["oldest"] = max((x["days"] for x in party_inv), default=0)
            r["bills"] = len(party_inv)
        totals = ar_reports.totals_of(rows, "amount", "received", "balance")
    else:
        rows = inv
        totals = ar_reports.totals_of(rows, "amount", "received", "balance")
    if request.GET.get("csv") == "1":
        if print_summary:
            return _ar_csv(
                f"supplier-outstanding-days-{as_of}.csv",
                ["party", "bills", "amount", "paid", "balance", "oldest_days"],
                [[r["party"].name, r["bills"], r["amount"], r["received"], r["balance"], r["oldest"]] for r in rows],
            )
        return _ar_csv(
            f"supplier-outstanding-days-{as_of}.csv",
            ["party", "invoice", "date", "amount", "paid", "balance", "days"],
            [[r["party"].name, r["bill_no"], r["bill_date"], r["amount"], r["received"], r["balance"], r["days"]] for r in rows],
        )
    return render(request, "core/report_customer_outstanding_days.html", {
        **_ap_meta(),
        "rows": rows, "totals": totals, "as_of": as_of, "min_days": min_days,
        "print_summary": print_summary,
        "party": party, "customers": suppliers,
        **_account_lookup_ctx(suppliers, autosubmit=True),
    })


@office
def report_supplier_detailed(request):
    date_from, date_to = stock_reports.parse_period(request, fy=True)
    if _flag(request, "all"):
        date_from = date(2000, 1, 1)
    party = _get_supplier(request)
    suppliers, prev_url, next_url = _ap_nav(request, party)
    rows = detail_reports.supplier_rows(date_from, date_to, party=party)
    if request.GET.get("csv") == "1":
        return _detailed_csv("supplier-detailed.csv", rows)
    groups = detail_reports.group_rows(rows)
    return render(request, "core/report_detailed.html", {
        **_ap_meta(),
        "title": "Supplier Detailed Report",
        "party": party, "parties": suppliers, "customers": suppliers,
        "date_from": date_from, "date_to": date_to,
        "prev_url": prev_url, "next_url": next_url,
        "rows": rows, "groups": groups,
        "totals": detail_reports.totals_of(rows, groups),
        "alter_type": "supplier",
        **_account_lookup_ctx(suppliers, autosubmit=True),
    })


@office
def material_dashboard(request):
    """Pick a product (typically raw) and show stock, demand, purchases, at-risk bookings."""
    pid = (request.GET.get("product") or request.GET.get("product_id") or "").strip()
    product = None
    board = None
    prices = []
    if pid.isdigit():
        product = (
            Product.objects.filter(pk=int(pid))
            .select_related("unit", "category")
            .prefetch_related("bom_lines__raw_material__unit", "price_history")
            .first()
        )
    if product is not None:
        board = booking_position.material_dashboard(product)
        prices = list(product.price_history.select_related("purchase_line__purchase")[:40])
    products = list(
        Product.objects.filter(is_active=True).select_related("unit", "category").values(
            "id", "name", "code", "unit__code", "category__name", "category__goods_type", "goods_type",
        )
    )
    return render(request, "core/material_dashboard.html", {
        "product": product,
        "board": board,
        "prices": prices,
        "products_json": json.dumps(products, default=str),
    })


@office
def report_booking_pnl(request):
    date_from, date_to = _date_range(request, default_days=30)
    rows = costing.booking_pnl_rows(date_from, date_to)
    total = sum((r["margin_total"] or Decimal("0") for r in rows), Decimal("0"))
    if request.GET.get("csv") == "1":
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow([
            "booking_no", "date", "party", "status", "product", "qty",
            "booked_rate", "sold_rate", "bill_no", "margin_unit", "margin_total",
        ])
        for r in rows:
            writer.writerow([
                r["booking"].booking_no, r["booking"].booking_date, r["booking"].party.name,
                r["status"], r["product"].name, r["qty"], r["booked_rate"],
                r["sold_rate"] if r["sold_rate"] is not None else "",
                r["bill_no"], r["margin_unit"] if r["margin_unit"] is not None else "",
                r["margin_total"] if r["margin_total"] is not None else "",
            ])
        resp = HttpResponse(buf.getvalue(), content_type="text/csv")
        resp["Content-Disposition"] = f'attachment; filename="booking-pnl-{date_from}-to-{date_to}.csv"'
        return resp
    return render(request, "core/report_booking_pnl.html", {
        "rows": rows, "date_from": date_from, "date_to": date_to, "total": total,
    })


def _format_payload(fmt: BillFormat, bill=None) -> dict:
    """Geometry + boxes in the shape billsheet.js expects."""
    return {
        "header": float(fmt.header_height_mm),
        "footer": float(fmt.footer_height_mm),
        "margin": float(fmt.page_margin_mm),
        "non_gst": fmt.non_gst,
        "elements": fmt.elements_for(bill),
    }


@office
def bill_print(request, pk):
    bill = get_object_or_404(
        Bill.objects.select_related("party", "dispatch", "bill_format")
        .prefetch_related("lines", "charges"), pk=pk,
    )
    fmt = bill.print_format
    return render(request, "core/bill_print.html", {
        "bill": bill,
        "company": CompanyProfile.get(),
        "fmt": fmt,
        "format_json": _format_payload(fmt, bill),
    })


# --------------------------------------------------------- bill PDF formats

@owner
def bill_format_list(request):
    """Master of printable formats — create, copy, pick the default."""
    if not BillFormat.objects.exists():
        BillFormat.objects.create(name="Standard A4", is_default=True)
    formats = BillFormat.objects.all()
    form = BillFormatForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        fmt = form.save()
        messages.success(request, f"Format “{fmt.name}” created — arrange it on the preview.")
        return redirect("bill-format-design", pk=fmt.pk)
    return render(request, "core/bill_format_list.html", {"formats": formats, "form": form})


@owner
def bill_format_action(request, pk, action):
    fmt = get_object_or_404(BillFormat, pk=pk)
    if request.method != "POST":
        return redirect("bill-format-list")
    if action == "default":
        fmt.is_default = True
        fmt.save()
        messages.success(request, f"“{fmt.name}” is now the default print format.")
    elif action == "duplicate":
        base = f"{fmt.name} copy"
        name, n = base, 2
        while BillFormat.objects.filter(name=name).exists():
            name, n = f"{base} {n}", n + 1
        clone = fmt.duplicate(name)
        messages.success(request, f"Copied to “{clone.name}”.")
        return redirect("bill-format-design", pk=clone.pk)
    elif action == "delete":
        if BillFormat.objects.count() <= 1:
            messages.error(request, "Keep at least one format.")
        else:
            name = fmt.name
            fmt.delete()  # bills fall back to the default format
            messages.success(request, f"Deleted “{name}”. Bills using it print with the default.")
    return redirect("bill-format-list")


_COLOR_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")


def _clamp(value, default, low, high) -> float:
    try:
        num = float(value)
    except (TypeError, ValueError):
        num = float(default)
    return round(max(low, min(high, num)), 2)


def _safe_src(src: str) -> str:
    """Only same-site upload paths — never a remote or javascript: URL."""
    src = (src or "").strip()
    if not src.startswith("/") or src.startswith("//") or ":" in src:
        return ""
    return src[:300]


def _clean_elements(raw) -> list:
    if not isinstance(raw, list):
        return []
    fonts = set(BillFormat.FONTS)
    out = []
    for index, item in enumerate(raw[:120]):
        if not isinstance(item, dict) or item.get("type") not in ("text", "image"):
            continue
        el = {
            "id": str(item.get("id") or f"e{index}")[:24],
            "band": "footer" if item.get("band") == "footer" else "header",
            "type": item["type"],
            "x": _clamp(item.get("x"), 0, -20, 210),
            "y": _clamp(item.get("y"), 0, -20, 200),
            "w": _clamp(item.get("w"), 40, 3, 210),
            "h": _clamp(item.get("h"), 8, 3, 200),
        }
        if el["type"] == "text":
            align = item.get("align")
            el.update({
                "text": str(item.get("text") or "")[:4000],
                "font": item.get("font") if item.get("font") in fonts else "Arial",
                "size": _clamp(item.get("size"), 10, 4, 72),
                "lh": _clamp(item.get("lh"), 1.25, 0.8, 3),
                "bold": bool(item.get("bold")),
                "italic": bool(item.get("italic")),
                "underline": bool(item.get("underline")),
                "align": align if align in ("left", "center", "right") else "left",
                "color": item.get("color") if _COLOR_RE.match(str(item.get("color") or "")) else "#000000",
            })
        else:
            el.update({
                "src": _safe_src(item.get("src")),
                "zoom": _clamp(item.get("zoom"), 1, 0.1, 10),
                "ox": _clamp(item.get("ox"), 0, -400, 400),
                "oy": _clamp(item.get("oy"), 0, -400, 400),
            })
        out.append(el)
    return out


@owner
def bill_format_designer(request, pk):
    """The preview *is* the editor: drag boxes, drag band heights, save."""
    fmt = get_object_or_404(BillFormat, pk=pk)
    bills = Bill.objects.select_related("party").order_by("-bill_date", "-id")[:30]
    sample_pk = request.GET.get("bill")
    sample = None
    if sample_pk and sample_pk.isdigit():
        sample = Bill.objects.filter(pk=int(sample_pk)).select_related("party").first()
    sample = sample or bills.first()
    return render(request, "core/bill_format_designer.html", {
        "fmt": fmt,
        "bill": sample,
        "bills": bills,
        "assets": BillFormatAsset.objects.all()[:60],
        "fonts": BillFormat.FONTS,
        "tokens": BillFormat.TOKENS,
        "format_json": _format_payload(fmt, sample),
    })


@owner
def bill_format_save(request, pk):
    if request.method != "POST":
        return JsonResponse({"ok": False, "error": "POST only"}, status=405)
    fmt = get_object_or_404(BillFormat, pk=pk)
    try:
        payload = json.loads(request.body or "{}")
    except json.JSONDecodeError:
        return JsonResponse({"ok": False, "error": "Bad JSON"}, status=400)

    fmt.header_height_mm = Decimal(str(_clamp(payload.get("header"), 30, 0, 120)))
    fmt.footer_height_mm = Decimal(str(_clamp(payload.get("footer"), 26, 0, 120)))
    fmt.page_margin_mm = Decimal(str(_clamp(payload.get("margin"), 8, 0, 25)))
    fmt.non_gst = bool(payload.get("non_gst"))
    fmt.elements = _clean_elements(payload.get("elements"))
    fmt.updated_by = request.user
    fmt.save()
    return JsonResponse({"ok": True, "saved_at": timezone.localtime(fmt.updated_at).strftime("%H:%M:%S")})


@owner
def bill_format_upload(request, pk):
    if request.method != "POST" or "file" not in request.FILES:
        return JsonResponse({"ok": False, "error": "No file"}, status=400)
    get_object_or_404(BillFormat, pk=pk)
    upload = request.FILES["file"]
    if upload.size > 5 * 1024 * 1024:
        return JsonResponse({"ok": False, "error": "Image must be under 5 MB"}, status=400)
    asset = BillFormatAsset.objects.create(file=upload, name=upload.name[:120])
    return JsonResponse({"ok": True, "src": asset.file.url, "name": asset.name})


# ---------------------------------------------------------------- gate

@login_required
def gate_scan_page(request):
    """Gate scanning lives in the ERP now. Old bookmarks and alerts land there."""
    return redirect("/dispatch/gate/")


# ---------------------------------------------------------------- reports

def _sales_filter_ctx(request):
    date_from, date_to = sales_reports.parse_period(request)
    people = list(sales_reports.salespersons())
    parties = list(sales_reports.customers())
    sp = sales_reports.salesperson_from_request(request)
    party = sales_reports.party_from_request(request)
    return {
        "date_from": date_from, "date_to": date_to,
        "salespersons": people, "customers": parties,
        "sp": sp, "party": party,
        "sel_salesperson": str(sp.pk) if sp else "",
        "party_id": str(party.pk) if party else "",
        "salespersons_json": json.dumps(sales_reports.salesperson_lookup_payload(people), default=str),
        "parties_json": json.dumps(_party_lookup_payload(parties), default=str),
        "q": (request.GET.get("q") or "").strip(),
        "group": "monthly" if request.GET.get("group") == "monthly" else "daily",
        "note": (request.GET.get("note") or "sales").strip(),
    }


def _sales_book_response(request, *, title, note, doc_types=None, filename):
    ctx = _sales_filter_ctx(request)
    if ctx["note"] not in ("sales", "credit", "all") and note != "debit":
        ctx["note"] = note
    if note in ("credit", "debit"):
        ctx["note"] = note
    data = sales_reports.book(
        ctx["date_from"], ctx["date_to"],
        doc_types=doc_types, party=ctx["party"], sp=ctx["sp"],
        q=ctx["q"], note=ctx["note"], group=ctx["group"],
        sale_type=_sale_filter(request),
    )
    if sale_label := dict(Bill.SALE_TYPES).get(_sale_filter(request)):
        title = f"{title}: {sale_label}"
    if request.GET.get("csv"):
        resp = HttpResponse(content_type="text/csv")
        resp["Content-Disposition"] = f"attachment; filename={filename}"
        w = csv.writer(resp)
        if data["group"] == "monthly":
            w.writerow(["Month", "Bills", "Qty", "Unit", "Amount", "Tax", "Others", "Bill Amount"])
            for r in data["rows"]:
                w.writerow([
                    r["period"].strftime("%b %Y") if r["period"] else "",
                    r["n"], r.get("qty") or 0, r.get("unit") or "", r["amount"], r["tax"], r["others"], r["bill_amount"],
                ])
        else:
            w.writerow(["Date", "Bill No", "Party", "Qty", "Unit", "Amount", "Tax", "Others", "Bill Amount", "Sales Man", "Kind"])
            for r in data["rows"]:
                w.writerow([
                    r["date"], r["bill_no"], r["party"], r.get("qty") or 0, r.get("unit") or "", r["amount"],
                    r["tax"], r["others"], r["bill_amount"], r["salesman"], r.get("note_label") or "",
                ])
        return resp
    return render(request, "core/report_sales_book.html", {
        **ctx, **data, "title": title, "book_note": note,
    })


@office
def report_sales(request):
    return _sales_book_response(
        request, title="Sales Book", note="sales",
        doc_types=sales_reports.SALES_DOC_TYPES, filename="sales-book.csv",
    )


@office
def report_sales_invoice_register(request):
    return _sales_book_response(
        request, title="Sales Invoice Register", note="sales",
        doc_types=sales_reports.SALES_DOC_TYPES, filename="invoice-register.csv",
    )


@office
def report_sales_credit_book(request):
    return _sales_book_response(
        request, title="Credit Book", note="credit", filename="credit-book.csv",
    )


@office
def report_sales_journal_debit(request):
    return _sales_book_response(
        request, title="Journal Debit Book", note="debit", filename="journal-debit-book.csv",
    )


@office
def report_sales_product(request):
    ctx = _sales_filter_ctx(request)
    product = sales_reports.product_from_request(request)
    products = Product.objects.filter(is_active=True).select_related("unit").order_by("name")
    category_id = (request.GET.get("category") or "").strip()
    cat = int(category_id) if category_id.isdigit() else None
    goods_type = (request.GET.get("goods_type") or "").strip()
    summary = request.GET.get("summary", "1") != "0"
    bucket = (request.GET.get("bucket") or "").strip()
    if bucket not in ("monthly", "quarterly"):
        bucket = ""
    data = sales_reports.product_wise(
        ctx["date_from"], ctx["date_to"], party=ctx["party"], sp=ctx["sp"],
        product=product, category_id=cat, goods_type=goods_type,
        summary=summary, bucket=bucket,
    )
    return render(request, "core/report_sales_product.html", {
        **ctx, **data,
        "product": product, "products": products,
        "sel_product": str(product.pk) if product else "",
        "categories": ProductCategory.objects.filter(is_active=True).order_by("name"),
        "sel_category": category_id, "goods_type": goods_type,
        "summary": summary, "bucket": bucket,
        "products_json": json.dumps(_product_lookup_payload(products), default=str),
        "goods_type_choices": ProductCategory.GoodsType.choices,
    })


@office
def report_sales_party(request):
    ctx = _sales_filter_ctx(request)
    state = (request.GET.get("state") or "").strip()
    city = (request.GET.get("city") or "").strip()
    min_amount = stock_reports.parse_decimal(request.GET.get("min_amount") or "0")
    summary = request.GET.get("summary") == "1"
    bucket = (request.GET.get("bucket") or "").strip()
    if bucket not in ("monthly", "quarterly"):
        bucket = ""
    data = sales_reports.party_wise(
        ctx["date_from"], ctx["date_to"], party=ctx["party"], sp=ctx["sp"],
        state=state, city=city, min_amount=min_amount, summary=summary, bucket=bucket,
    )
    states, cities = sales_reports.states_cities()
    return render(request, "core/report_sales_party.html", {
        **ctx, **data, "state": state, "city": city,
        "min_amount": min_amount or "", "summary": summary, "bucket": bucket,
        "states": states, "cities": cities,
    })


@office
def report_sales_party_product(request):
    ctx = _sales_filter_ctx(request)
    product = sales_reports.product_from_request(request)
    products = Product.objects.filter(is_active=True).select_related("unit").order_by("name")
    layout = "party_item" if request.GET.get("layout") == "party_item" else "item_party"
    summary = request.GET.get("summary", "1") != "0"
    goods_type = (request.GET.get("goods_type") or "").strip()
    data = sales_reports.party_product_wise(
        ctx["date_from"], ctx["date_to"], party=ctx["party"], sp=ctx["sp"],
        product=product, layout=layout, summary=summary,
    )
    return render(request, "core/report_sales_party_product.html", {
        **ctx, **data, "product": product, "products": products,
        "sel_product": str(product.pk) if product else "",
        "layout": layout, "summary": summary, "goods_type": goods_type,
        "products_json": json.dumps(_product_lookup_payload(products), default=str),
        "goods_type_choices": ProductCategory.GoodsType.choices,
    })


@office
def report_sales_forms_due(request):
    as_of = stock_reports.parse_as_of(request)
    party = sales_reports.party_from_request(request)
    rows = ar_reports.load_invoice_rows(as_of=as_of, party=party, only_due=True)[:REPORT_ROW_CAP]
    totals = ar_reports.totals_of(rows, "amount", "received", "balance")
    customers = list(sales_reports.customers().only("id", "name", "code", "city", "gstin"))
    return render(request, "core/report_sales_forms_due.html", {
        "as_of": as_of, "party": party, "rows": rows, "totals": totals,
        "customers": customers, "party_id": str(party.pk) if party else "",
        "parties_json": json.dumps(_party_lookup_payload(customers), default=str),
    })


@office
def report_salesman_commission(request):
    from django.core.exceptions import ValidationError
    from django.db import IntegrityError
    from .expense import assign_bill_commission

    ctx = _sales_filter_ctx(request)
    rtype = "summary" if request.GET.get("rtype") == "summary" else "detail"
    if request.method == "POST":
        sp = sales_reports.salesperson_from_request(request)
        bill_id = (request.POST.get("bill") or "").strip()
        bill = Bill.objects.filter(pk=bill_id).select_related("party").first() if bill_id.isdigit() else None
        if sp is None:
            messages.error(request, "Pick a sales person.")
        elif bill is None:
            messages.error(request, "Pick a sales bill.")
        else:
            try:
                assign_bill_commission(
                    sp, bill,
                    commission_type=(request.POST.get("commission_type") or "").strip(),
                    commission_rate=request.POST.get("commission_rate") or None,
                    commission_amount=request.POST.get("commission_amount") or None,
                    user=request.user,
                )
            except IntegrityError:
                messages.error(request, "Commission for this sale is already recorded.")
            except ValidationError as exc:
                messages.error(request, "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc))
            else:
                messages.success(request, "Commission saved and posted to Expense Ledger.")
        params = request.GET.urlencode()
        url = reverse("report-salesman-commission")
        return redirect(f"{url}?{params}" if params else url)

    entries = list(sales_reports.commission_entries(
        ctx["date_from"], ctx["date_to"], sp=ctx["sp"], party=ctx["party"],
    ))[:REPORT_ROW_CAP]
    for e in entries:
        e.ui_status = e.display_status()
    summary = sales_reports.commission_summary(entries)
    open_bills = (
        sales_reports.unassigned_bills(ctx["date_from"], ctx["date_to"], ctx["sp"], party=ctx["party"])
        if ctx["sp"] else sales_reports.assignable_bills(ctx["date_from"], ctx["date_to"], party=ctx["party"])
    )
    return render(request, "core/report_salesman_commission.html", {
        **ctx, "rtype": rtype, "entries": entries, "summary": summary,
        "open_bills": open_bills,
        "bills_json": json.dumps(sales_reports.bill_lookup_payload(open_bills), default=str),
    })


def _purchase_filter_ctx(request):
    date_from, date_to = purchase_reports.parse_period(request)
    parties = list(purchase_reports.suppliers())
    party = purchase_reports.party_from_request(request)
    salesman = (request.GET.get("salesman") or "").strip()
    return {
        "date_from": date_from, "date_to": date_to,
        "suppliers": parties, "party": party,
        "party_id": str(party.pk) if party else "",
        "parties_json": json.dumps(_party_lookup_payload(parties), default=str),
        "salesmen": purchase_reports.salesman_choices(),
        "salesman": salesman,
        "q": (request.GET.get("q") or "").strip(),
        "group": "monthly" if request.GET.get("group") == "monthly" else "daily",
        "note": (request.GET.get("note") or "purchase").strip(),
    }


def _purchase_book_response(request, *, title, note, doc_types=None, filename):
    ctx = _purchase_filter_ctx(request)
    if ctx["note"] not in ("purchase", "debit", "all") and note != "journal":
        ctx["note"] = note
    if note in ("debit", "journal"):
        ctx["note"] = note
    data = purchase_reports.book(
        ctx["date_from"], ctx["date_to"],
        doc_types=doc_types, party=ctx["party"], salesman=ctx["salesman"],
        q=ctx["q"], note=ctx["note"], group=ctx["group"],
    )
    if request.GET.get("csv"):
        resp = HttpResponse(content_type="text/csv")
        resp["Content-Disposition"] = f"attachment; filename={filename}"
        w = csv.writer(resp)
        if data["group"] == "monthly":
            w.writerow(["Month", "Bills", "Qty", "Amount", "Tax", "Others", "Bill Amount"])
            for r in data["rows"]:
                w.writerow([
                    r["period"].strftime("%b %Y") if r["period"] else "",
                    r["n"], r.get("qty") or 0, r["amount"], r["tax"], r["others"], r["bill_amount"],
                ])
        else:
            w.writerow(["Date", "Bill No", "Party", "Qty", "Amount", "Tax", "Others", "Bill Amount", "S. Man", "Kind"])
            for r in data["rows"]:
                w.writerow([
                    r["date"], r["bill_no"], r["party"], r.get("qty") or 0, r["amount"],
                    r["tax"], r["others"], r["bill_amount"], r["salesman"], r.get("note_label") or "",
                ])
        return resp
    return render(request, "core/report_purchase_book.html", {
        **ctx, **data, "title": title, "book_note": note,
    })


@office
def report_purchase(request):
    return _purchase_book_response(
        request, title="Purchase Book", note="purchase",
        doc_types=purchase_reports.PURCHASE_DOC_TYPES, filename="purchase-book.csv",
    )


@office
def report_purchase_register(request):
    ctx = _purchase_filter_ctx(request)
    product = purchase_reports.product_from_request(request)
    products = Product.objects.filter(is_active=True).select_related("unit").order_by("name")
    data = purchase_reports.register(
        ctx["date_from"], ctx["date_to"],
        party=ctx["party"], salesman=ctx["salesman"], q=ctx["q"], product=product,
    )
    if request.GET.get("csv"):
        return _ar_csv(
            "purchase-register.csv",
            ["Date", "Bill No", "Bill Amount", "Tax", "Party", "Product", "Qty", "Net Rate"],
            [
                [r["date"], r["bill_no"], r["bill_amount"], r["tax"],
                 r["party"], r["product"], r["qty"], r["rate"]]
                for r in data["rows"]
            ],
        )
    return render(request, "core/report_purchase_register.html", {
        **ctx, **data, "product": product, "products": products,
        "sel_product": str(product.pk) if product else "",
        "products_json": json.dumps(_product_lookup_payload(products), default=str),
    })


@office
def report_purchase_product(request):
    ctx = _purchase_filter_ctx(request)
    product = purchase_reports.product_from_request(request)
    products = Product.objects.filter(is_active=True).select_related("unit").order_by("name")
    category_id = (request.GET.get("category") or "").strip()
    cat = int(category_id) if category_id.isdigit() else None
    goods_type = (request.GET.get("goods_type") or "").strip()
    summary = request.GET.get("summary", "1") != "0"
    bucket = (request.GET.get("bucket") or "").strip()
    if bucket not in ("monthly", "quarterly"):
        bucket = ""
    data = purchase_reports.product_wise(
        ctx["date_from"], ctx["date_to"], party=ctx["party"], salesman=ctx["salesman"],
        product=product, category_id=cat, goods_type=goods_type,
        summary=summary, bucket=bucket,
    )
    return render(request, "core/report_purchase_product.html", {
        **ctx, **data,
        "product": product, "products": products,
        "sel_product": str(product.pk) if product else "",
        "categories": ProductCategory.objects.filter(is_active=True).order_by("name"),
        "sel_category": category_id, "goods_type": goods_type,
        "summary": summary, "bucket": bucket,
        "products_json": json.dumps(_product_lookup_payload(products), default=str),
        "goods_type_choices": ProductCategory.GoodsType.choices,
    })


@office
def report_purchase_party(request):
    ctx = _purchase_filter_ctx(request)
    state = (request.GET.get("state") or "").strip()
    city = (request.GET.get("city") or "").strip()
    min_amount = stock_reports.parse_decimal(request.GET.get("min_amount") or "0")
    bucket = (request.GET.get("bucket") or "").strip()
    if bucket not in ("monthly", "quarterly"):
        bucket = ""
    data = purchase_reports.party_wise(
        ctx["date_from"], ctx["date_to"], party=ctx["party"], salesman=ctx["salesman"],
        state=state, city=city, min_amount=min_amount, bucket=bucket,
    )
    states, cities = purchase_reports.states_cities()
    return render(request, "core/report_purchase_party.html", {
        **ctx, **data, "state": state, "city": city,
        "min_amount": min_amount or "", "bucket": bucket,
        "states": states, "cities": cities,
    })


@office
def report_purchase_party_product(request):
    ctx = _purchase_filter_ctx(request)
    product = purchase_reports.product_from_request(request)
    products = Product.objects.filter(is_active=True).select_related("unit").order_by("name")
    layout = "party_item" if request.GET.get("layout") == "party_item" else "item_party"
    summary = request.GET.get("summary", "1") != "0"
    goods_type = (request.GET.get("goods_type") or "").strip()
    data = purchase_reports.party_product_wise(
        ctx["date_from"], ctx["date_to"], party=ctx["party"], salesman=ctx["salesman"],
        product=product, layout=layout, summary=summary, goods_type=goods_type,
    )
    return render(request, "core/report_purchase_party_product.html", {
        **ctx, **data, "product": product, "products": products,
        "sel_product": str(product.pk) if product else "",
        "layout": layout, "summary": summary, "goods_type": goods_type,
        "products_json": json.dumps(_product_lookup_payload(products), default=str),
        "goods_type_choices": ProductCategory.GoodsType.choices,
    })


@office
def report_purchase_st2(request):
    as_of = stock_reports.parse_as_of(request)
    party = purchase_reports.party_from_request(request)
    rtype = "summary" if request.GET.get("rtype") == "summary" else "detail"
    limit_raw = (request.GET.get("limit") or "").strip()
    min_amount = stock_reports.parse_decimal(limit_raw or "0")
    rows = supplier_reports.load_invoice_rows(as_of=as_of, party=party, only_due=True)
    if min_amount:
        rows = [r for r in rows if r["balance"] > min_amount]
    if rtype == "summary":
        rows = ar_reports.party_summary(rows)
    rows = rows[:REPORT_ROW_CAP]
    totals = ar_reports.totals_of(rows, "amount", "received", "balance")
    suppliers = list(purchase_reports.suppliers().only("id", "name", "code", "city", "gstin"))
    return render(request, "core/report_purchase_st2.html", {
        "as_of": as_of, "party": party, "rows": rows, "totals": totals,
        "suppliers": suppliers, "party_id": str(party.pk) if party else "",
        "parties_json": json.dumps(_party_lookup_payload(suppliers), default=str),
        "rtype": rtype, "limit": limit_raw,
    })


@office
def report_purchase_debit_book(request):
    return _purchase_book_response(
        request, title="Debit Book", note="debit", filename="debit-book.csv",
    )


@office
def report_purchase_journal_credit(request):
    return _purchase_book_response(
        request, title="Journal Credit Book", note="journal", filename="journal-credit-book.csv",
    )


@office
def report_stock(request):
    from .stock import StockQty

    goods = (request.GET.get("goods") or "").strip()
    if goods not in (Product.GoodsType.RAW_MATERIAL, Product.GoodsType.FINISHED_GOODS):
        goods = ""
    sign = (request.GET.get("sign") or "").strip()
    if sign not in ("positive", "negative"):
        sign = ""
    qs = Product.objects.filter(is_active=True).select_related("unit", "category")
    if goods:
        qs = qs.filter(Product.goods_type_q(goods))
    products = list(qs[:REPORT_ROW_CAP])
    ids = [p.pk for p in products]
    qty_map = StockQty.qty_map(ids)
    reel_map = returnable.product_reel_lines(ids)
    rows = []
    for p in products:
        ledger_qty = qty_map.get(p.pk, Decimal("0"))
        unit = p.unit.code if p.unit_id else "NOS"
        lines = reel_map.get(p.pk) or []
        if not lines:
            rows.append({
                "p": p, "qty": ledger_qty, "unit": unit,
                "nos": "", "pm_type": "", "negative": ledger_qty < 0,
            })
            continue
        for i, line in enumerate(lines):
            nos = returnable.reel_count_text(line["qty"])
            rows.append({
                "p": p,
                "qty": ledger_qty if i == 0 else None,
                "unit": unit,
                "nos": nos, "pm_type": line["type"],
                "negative": ledger_qty < 0 or line["qty"] < 0,
            })
    if sign == "negative":
        rows = [r for r in rows if r["negative"]]
    elif sign == "positive":
        rows = [r for r in rows if _positive_stock_row(r)]
    tot_nos = sum(
        (Decimal(r["nos"]) for r in rows if r["nos"] not in ("", None)),
        Decimal("0"),
    )
    zero = Decimal("0")
    return render(request, "core/report_stock.html", {
        "rows": rows,
        "goods": goods,
        "sign": sign,
        "tot_qty": sum((r["qty"] for r in rows if r["qty"] is not None), zero),
        "tot_nos": returnable.reel_count_text(tot_nos) if rows else "",
    })


def _positive_stock_row(row) -> bool:
    """On hand above zero. A negative reel count stays on the negative filter."""
    if row["negative"]:
        return False
    qty = row["qty"]
    if qty is not None and qty > 0:
        return True
    nos = (row.get("nos") or "").strip()
    if not nos:
        return False
    try:
        return Decimal(nos) > 0
    except InvalidOperation:
        return False


@office
def report_negative_stock(request):
    """Products whose ledger balance is below zero (dispatch may overdraw — allowed)."""
    from .stock import StockQty

    products = list(Product.objects.filter(is_active=True).select_related("unit")[:REPORT_ROW_CAP])
    qty_map = StockQty.qty_map([p.pk for p in products])
    rows = []
    for p in products:
        qty = qty_map.get(p.pk, Decimal("0"))
        if qty >= 0:
            continue
        rows.append({
            "p": p,
            "qty": qty,
            "unit": p.unit.code if p.unit_id else "NOS",
            "unit_name": p.unit.name if p.unit_id else "Numbers",
        })
    rows.sort(key=lambda r: r["qty"])
    rows = rows[:REPORT_ROW_CAP]
    return render(request, "core/report_negative_stock.html", {"rows": rows})


def _product_lookup_payload(products):
    return [
        {
            "id": p.pk, "name": p.name, "code": p.code or "",
            "hsn": p.hsn_code or "", "unit": p.unit.code if p.unit_id else "",
        }
        for p in products
    ]


def _party_lookup_payload(parties):
    return [
        {
            "id": p.pk, "name": p.name, "code": p.code or "",
            "city": p.city or "", "gstin": p.gstin or "",
        }
        for p in parties
    ]


@office
def report_stock_ledger(request):
    date_from, date_to = stock_reports.parse_period(request)
    product_id = (request.GET.get("product") or "").strip()
    product = (
        Product.objects.filter(pk=product_id).select_related("unit").first()
        if product_id.isdigit() else None
    )
    products = Product.objects.filter(is_active=True).select_related("unit").order_by("name")
    ledger = None
    prev_id = next_id = None
    if product:
        ledger = stock_reports.ledger_for_product(product, date_from, date_to)
        ledgers = [ledger]
        prev_id, next_id = stock_reports.product_nav(product)
    else:
        ledgers = stock_reports.ledgers_for_period(date_from, date_to)
    return render(request, "core/report_stock_ledger.html", {
        "product": product,
        "ledger": ledger,
        "ledgers": ledgers,
        "products": products,
        "date_from": date_from, "date_to": date_to,
        "sel_product": str(product.pk) if product else "",
        "prev_id": prev_id, "next_id": next_id,
        "products_json": json.dumps(_product_lookup_payload(products), default=str),
    })


@office
def report_stock_summary(request):
    date_from, date_to = stock_reports.parse_period(request)
    category_id = (request.GET.get("category") or "").strip()
    cat = int(category_id) if category_id.isdigit() else None
    data = stock_reports.stock_summary(date_from, date_to, cat)
    return render(request, "core/report_stock_summary.html", {
        **data,
        "date_from": date_from, "date_to": date_to,
        "categories": stock_reports.categories(),
        "sel_category": category_id,
    })


@office
def report_stock_day_book(request):
    date_from, date_to = stock_reports.parse_period(request)
    category_id = (request.GET.get("category") or "").strip()
    party_id = (request.GET.get("party") or "").strip()
    cat = int(category_id) if category_id.isdigit() else None
    pid = int(party_id) if party_id.isdigit() else None
    data = stock_reports.day_book(date_from, date_to, cat, pid)
    parties = Party.objects.order_by("name")
    return render(request, "core/report_stock_day_book.html", {
        **data,
        "date_from": date_from, "date_to": date_to,
        "categories": stock_reports.categories(),
        "sel_category": category_id,
        "parties": parties,
        "sel_party": party_id,
        "parties_json": json.dumps(_party_lookup_payload(parties), default=str),
    })


@office
def report_stock_value(request):
    as_of = stock_reports.parse_as_of(request)
    category_id = (request.GET.get("category") or "").strip()
    cat = int(category_id) if category_id.isdigit() else None
    data = stock_reports.value_analysis(as_of, cat)
    return render(request, "core/report_stock_value.html", {
        **data,
        "as_of": as_of,
        "categories": stock_reports.categories(),
        "sel_category": category_id,
    })


@office
def report_stock_under(request):
    profile = CompanyProfile.get()
    default = profile.low_stock_threshold or Decimal("0")
    below = stock_reports.parse_decimal(request.GET.get("below"), default)
    if "below" not in request.GET:
        below = default
    category_id = (request.GET.get("category") or "").strip()
    cat = int(category_id) if category_id.isdigit() else None
    rows = stock_reports.under_stock(below, cat) if below > 0 else []
    return render(request, "core/report_stock_under.html", {
        "rows": rows, "below": below,
        "categories": stock_reports.categories(),
        "sel_category": category_id,
        "threshold_unset": below <= 0,
    })


@office
def report_stock_over(request):
    above = stock_reports.parse_decimal(request.GET.get("above"), Decimal("0"))
    category_id = (request.GET.get("category") or "").strip()
    cat = int(category_id) if category_id.isdigit() else None
    rows = stock_reports.over_stock(above, cat)
    return render(request, "core/report_stock_over.html", {
        "rows": rows, "above": above,
        "categories": stock_reports.categories(),
        "sel_category": category_id,
    })


@office
def report_stock_aging(request):
    as_of = stock_reports.parse_as_of(request)
    buckets = stock_reports.parse_buckets(request)
    category_id = (request.GET.get("category") or "").strip()
    cat = int(category_id) if category_id.isdigit() else None
    value_wise = request.GET.get("mode") == "value"
    data = stock_reports.aging_report(as_of, buckets, cat, value_wise)
    return render(request, "core/report_stock_aging.html", {
        **data,
        "as_of": as_of,
        "buckets": buckets,
        "value_wise": value_wise,
        "categories": stock_reports.categories(),
        "sel_category": category_id,
    })


@office
def factory_stock_dashboard(request):
    """Factory material & stock control — live ledger KPIs, not a static mock."""
    profile = CompanyProfile.get()
    raw_from = (request.GET.get("from") or "").strip()
    raw_to = (request.GET.get("to") or "").strip()
    if raw_from or raw_to:
        date_from, date_to = stock_reports.parse_period(request, fy=False)
        range_key = "custom"
    else:
        range_key = (request.GET.get("range") or "month").strip()
        date_from, date_to, range_key = factory_stock.parse_range(
            range_key, fy_month=profile.fy_start_month or 4,
        )
    category_id = (request.GET.get("category") or "").strip()
    product_id = (request.GET.get("product") or "").strip()
    cat = int(category_id) if category_id.isdigit() else None
    pid = int(product_id) if product_id.isdigit() else None
    dash = factory_stock.build(date_from, date_to, category_id=cat, product_id=pid)

    if request.GET.get("export") == "variance":
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow([
            "material", "expected_closing", "system_closing",
            "variance_qty", "variance_value", "variance_pct", "flag",
        ])
        for row in dash["variance"]:
            writer.writerow([
                row["material"], row["expected"], row["system"],
                row["qty"], row["value"], row["pct"], row["flag"],
            ])
        resp = HttpResponse(buf.getvalue(), content_type="text/csv")
        resp["Content-Disposition"] = 'attachment; filename="factory-stock-variance.csv"'
        return resp

    period = urlencode({"from": date_from.isoformat(), "to": date_to.isoformat()})
    pct = dash["stock_value"]["pct"]
    p1 = pct["rm"]
    p2 = p1 + pct["fg"]
    p3 = p2 + pct["cons"]
    if dash["stock_value"]["total"] in {"₹0", "₹0.00"} and p1 == p2 == p3 == 0:
        donut_style = "conic-gradient(var(--border-soft) 0 100%)"
    else:
        donut_style = (
            f"conic-gradient(var(--chart-1) 0 {p1}%,var(--chart-2) {p1}% {p2}%,"
            f"var(--chart-3) {p2}% {p3}%,var(--chart-4) {p3}% 100%)"
        )
    products = list(
        Product.objects.filter(is_active=True).select_related("unit", "category").values(
            "id", "name", "code", "unit__code", "category__name", "category__goods_type", "goods_type",
        )
    )
    return render(request, "core/factory_stock.html", {
        "dash": dash,
        "range_key": range_key,
        "range_choices": [
            (k, factory_stock.RANGE_LABELS[k], factory_stock.CHIP_LABELS[k])
            for k in factory_stock.RANGE_KEYS
        ],
        "date_from": date_from,
        "date_to": date_to,
        "categories": stock_reports.categories(),
        "sel_category": category_id,
        "sel_product": product_id,
        "products_json": json.dumps(products, default=str),
        "donut_style": donut_style,
        "links": {
            "rm_receipts": f"{reverse('report-stock-day-book')}?{period}",
            "available_rm": f"{reverse('report-stock-summary')}?{period}",
            "rm_consumption": f"{reverse('report-loss')}?{period}",
            "fg_production": reverse("production-list"),
            "fg_dispatch": reverse("report-dispatch"),
            "fg_stock": reverse("report-stock"),
            "rm_report": f"{reverse('report-stock-summary')}?{period}",
            "fg_report": reverse("report-stock"),
            "variance": f"{reverse('report-stock-ledger')}?{period}",
            "export": f"?range={range_key}&category={category_id}&product={product_id}&export=variance",
        },
    })


@office
def report_loss(request):
    """BOM-expected raw consumption vs weight actually produced, per finished product."""
    date_from, date_to = _date_range(request, default_days=90)
    prod = (
        stock_reports.filter_stock_dates(
            StockLedger.objects.filter(
                product__is_active=True,
                reason=StockLedger.Reason.PRODUCTION,
            ),
            date_from=date_from, date_to=date_to,
        )
        .values("product_id")
        .annotate(u=Coalesce(Sum("delta_units"), DEC0), kg=Coalesce(Sum("delta_kg"), DEC0))
    )
    prod_map = {r["product_id"]: r for r in prod}
    bom_qty_map = {
        r["finished_product_id"]: r["s"]
        for r in BomLine.objects.filter(finished_product__is_active=True)
        .values("finished_product_id")
        .annotate(s=Coalesce(Sum("qty_per_unit"), DEC0))
    }
    rows = []
    for p in Product.objects.filter(is_active=True, pk__in=prod_map.keys()):
        produced = prod_map[p.pk]
        bom_qty = bom_qty_map.get(p.pk, Decimal("0"))
        expected_raw = bom_qty * produced["u"]
        actual_kg = produced["kg"]
        loss = expected_raw - actual_kg if expected_raw else Decimal("0")
        yield_pct = (actual_kg / expected_raw * 100) if expected_raw else None
        if produced["u"] or produced["kg"]:
            rows.append({
                "p": p, "units": produced["u"], "kg": actual_kg,
                "raw_used": expected_raw, "loss": loss, "yield_pct": yield_pct,
            })
    return render(request, "core/report_loss.html", {"rows": rows, "date_from": date_from, "date_to": date_to})


@office
def report_cost_margin(request):
    """Sale rate vs average / BOM unit cost — margin guard report."""
    from .stock import StockQty

    products = list(
        Product.objects.filter(is_active=True).select_related("unit").order_by("code")[:REPORT_ROW_CAP]
    )
    ids = [p.pk for p in products]
    avg_map = costing.average_raw_cost_map(ids)
    bom_map = costing.bom_unit_cost_map(ids)
    qty_map = StockQty.qty_map(ids)
    has_price = set(
        RawMaterialPrice.objects.filter(product_id__in=ids)
        .values_list("product_id", flat=True).distinct()
    )
    has_bom = set(
        BomLine.objects.filter(finished_product_id__in=ids)
        .values_list("finished_product_id", flat=True).distinct()
    )
    rows = []
    for p in products:
        avg = avg_map.get(p.pk, Decimal("0"))
        bom = bom_map.get(p.pk, Decimal("0"))
        uc = bom or avg
        sale = p.sale_rate or Decimal("0")
        margin = (sale - uc).quantize(Decimal("0.01")) if uc or sale else Decimal("0")
        if not (uc or avg or bom or sale or p.pk in has_price or p.pk in has_bom):
            continue
        rows.append({
            "p": p, "unit_cost": uc, "avg": avg, "bom": bom,
            "sale": sale, "margin": margin, "on_hand": qty_map.get(p.pk, Decimal("0")),
        })
    return render(request, "core/report_cost_margin.html", {"rows": rows})


@office
def report_gst(request):
    date_from, date_to = _date_range(request, default_days=30)
    bills = Bill.objects.filter(bill_date__range=(date_from, date_to))
    by_rate = (
        bills.values("lines__gst_percent")
        .annotate(taxable=Sum(F("lines__units") * F("lines__rate")))
        .order_by("lines__gst_percent")
    )
    rows = []
    for r in by_rate:
        rate = r["lines__gst_percent"] or Decimal("0")
        taxable = r["taxable"] or Decimal("0")
        rows.append({"rate": rate, "taxable": taxable, "tax": (taxable * rate / 100).quantize(Decimal("0.01"))})
    totals = bills.aggregate(
        sub=Coalesce(Sum(Bill.signed_expr("sub_total")), DEC0),
        cgst=Coalesce(Sum(Bill.signed_expr("cgst")), DEC0),
        sgst=Coalesce(Sum(Bill.signed_expr("sgst")), DEC0),
        igst=Coalesce(Sum(Bill.signed_expr("igst")), DEC0),
        grand=Coalesce(Sum(Bill.signed_total_expr()), DEC0),
    )
    purchases = Purchase.objects.filter(purchase_date__range=(date_from, date_to))
    inward = purchases.aggregate(
        taxable=Coalesce(Sum(Purchase.signed_expr("taxable")), DEC0),
        tax=Coalesce(Sum(Purchase.signed_expr("tax_amount")), DEC0),
        grand=Coalesce(Sum(Purchase.signed_expr("grand_total")), DEC0),
    )
    return render(request, "core/report_gst.html", {
        "rows": rows, "totals": totals, "inward": inward,
        "date_from": date_from, "date_to": date_to,
    })


@office
def report_pending_slips(request):
    slips = Dispatch.pending_gate().select_related("party")
    return render(request, "core/report_pending_slips.html", {"slips": slips})


@office
def report_dispatch(request):
    """Dispatch report: lines + Draft/Published + Billed/Unbilled + gate confirm."""
    today = timezone.localdate()
    date_from = request.GET.get("from") or (today - timedelta(days=30)).isoformat()
    date_to = request.GET.get("to") or today.isoformat()
    status_filter = request.GET.get("status") or ""
    billing_filter = request.GET.get("billing") or ""

    qs = (
        Dispatch.objects.select_related("party", "gated_by", "created_by", "bill", "linked_bill")
        .prefetch_related("lines__product")
        .filter(created_at__date__gte=date_from, created_at__date__lte=date_to)
    )
    if status_filter in {c.value for c in Dispatch.Status}:
        qs = qs.filter(status=status_filter)
    if billing_filter == "billed":
        qs = qs.filter(Q(bill__isnull=False) | Q(linked_bill__isnull=False))
    elif billing_filter == "unbilled":
        qs = qs.filter(Dispatch.unbilled_q())

    return render(request, "core/report_dispatch.html", {
        "dispatches": qs[:500],
        "date_from": date_from,
        "date_to": date_to,
        "status_filter": status_filter,
        "billing_filter": billing_filter,
        "statuses": Dispatch.Status.choices,
    })


@office
def report_backups(request):
    runs = BackupRun.objects.all()[:60]
    last_ok = BackupRun.objects.filter(result=BackupRun.Result.SUCCESS).first()
    age_h = int((timezone.now() - last_ok.started_at).total_seconds() // 3600) if last_ok else None
    return render(request, "core/report_backups.html", {"runs": runs, "age_h": age_h})


# ---------------------------------------------------------------- notifications

@office
def notification_list(request):
    """In-app feed: production entry, dispatch / gate / bill reminders, backup events."""
    from .access import notification_kinds

    allowed = notification_kinds(request.user)
    kind = (request.GET.get("kind") or "").strip()
    unread_only = request.GET.get("unread") == "1"
    qs = AppNotification.objects.filter(kind__in=allowed)
    if kind in allowed:
        qs = qs.filter(kind=kind)
    if unread_only:
        qs = qs.filter(is_read=False)
    unread = AppNotification.objects.filter(is_read=False, kind__in=allowed).count()
    kinds = [(val, label) for val, label in AppNotification.Kind.choices if val in allowed]
    return render(request, "core/notification_list.html", {
        "notifications": qs[:200],
        "unread": unread,
        "kind_filter": kind if kind in allowed else "",
        "unread_only": unread_only,
        "kinds": kinds,
    })


@office
def notification_mark_read(request, pk):
    from .access import notification_kinds

    if request.method != "POST":
        return redirect("notifications")
    note = get_object_or_404(AppNotification, pk=pk, kind__in=notification_kinds(request.user))
    if not note.is_read:
        note.is_read = True
        note.save(update_fields=["is_read"])
    next_url = request.POST.get("next") or request.GET.get("next") or ""
    if note.link and next_url == "follow":
        return redirect(note.link)
    if next_url and next_url.startswith("/"):
        return redirect(next_url)
    return redirect("notifications")


@office
def notification_mark_all_read(request):
    from .access import notification_kinds

    if request.method == "POST":
        AppNotification.objects.filter(
            is_read=False, kind__in=notification_kinds(request.user),
        ).update(is_read=True)
        messages.success(request, "All notifications marked read.")
    return redirect("notifications")


def _safe_einvoice_filename(bill_no: str) -> str:
    """Invoice numbers like 26-27/000001 become filesystem-safe JSON names."""
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", (bill_no or "bill").strip()) or "bill"
    return f"{cleaned}.json"


@office
def einvoice_bulk_json(request):
    """Utility: download NIC INV-01 JSON for bills without IRN (bulk portal upload).

    Live GSTZen IRN generation comes later — this is the interim filing path.
    """
    date_from, date_to = _date_range(request, default_days=31)
    ready_only = request.GET.get("ready") == "1" or request.POST.get("ready") == "1"

    qs = (
        Bill.objects.filter(bill_date__gte=date_from, bill_date__lte=date_to)
        .exclude(einv_status=Bill.EinvStatus.GENERATED)
        .exclude(irn__gt="")
        .select_related("party")
        .prefetch_related("lines__product__unit", "charges__charge_account")
        .order_by("bill_date", "bill_no")
    )

    rows = []
    for bill in qs:
        problems = preflight(bill)
        ready = not problems
        if ready_only and not ready:
            continue
        rows.append({"bill": bill, "problems": problems, "ready": ready})

    if request.method == "POST" and request.POST.get("action") == "download":
        ids = [int(x) for x in request.POST.getlist("bill_id") if str(x).isdigit()]
        if not ids:
            messages.error(request, "Select at least one ready bill.")
            return redirect(
                f"{reverse('einvoice-bulk-json')}?from={date_from}&to={date_to}"
                + ("&ready=1" if ready_only else "")
            )
        selected = {
            b.pk: b for b in Bill.objects.filter(pk__in=ids)
            .select_related("party")
            .prefetch_related("lines__product__unit", "charges__charge_account")
        }
        buf = io.BytesIO()
        written = 0
        skipped = []
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for pk in ids:
                bill = selected.get(pk)
                if not bill:
                    continue
                problems = preflight(bill)
                if problems:
                    skipped.append(f"{bill.bill_no}: {problems[0]}")
                    continue
                payload = build_payload(bill)
                zf.writestr(
                    _safe_einvoice_filename(bill.bill_no),
                    json.dumps(payload, indent=2, ensure_ascii=False),
                )
                written += 1
        if not written:
            messages.error(
                request,
                "No ready invoices to export. " + (" ".join(skipped[:3]) if skipped else ""),
            )
            return redirect(
                f"{reverse('einvoice-bulk-json')}?from={date_from}&to={date_to}"
                + ("&ready=1" if ready_only else "")
            )
        resp = HttpResponse(buf.getvalue(), content_type="application/zip")
        resp["Content-Disposition"] = (
            f'attachment; filename="einvoice-json-{date_from}-to-{date_to}.zip"'
        )
        if skipped:
            messages.warning(request, f"Skipped {len(skipped)} blocked bill(s).")
        return resp

    ready_count = sum(1 for r in rows if r["ready"])
    return render(request, "core/einvoice_bulk_json.html", {
        "rows": rows,
        "date_from": date_from,
        "date_to": date_to,
        "ready_only": ready_only,
        "ready_count": ready_count,
        "blocked_count": len(rows) - ready_count,
    })


# ---------------------------------------------------------------- settings

@owner
def company_settings(request):
    company = CompanyProfile.get()
    form = CompanyProfileForm(request.POST or None, instance=company)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Company profile saved.")
        return redirect("company-settings")
    return render(request, "core/company_settings.html", {
        "form": form, "next_bill_no": Bill.next_bill_no(),
    })


@owner
def user_list(request):
    from django.contrib.auth.models import User

    from .access import granted_keys

    users = User.objects.prefetch_related("groups", "access_profile").order_by("username")
    two_fa = set(
        TwoFactorDevice.objects.filter(confirmed_at__isnull=False).values_list("user_id", flat=True)
    )
    rows = []
    for u in users:
        if u.is_superuser:
            summary = "Full access"
        else:
            n = len(granted_keys(u))
            summary = f"{n} grant{'s' if n != 1 else ''}"
        rows.append({"user": u, "access": summary, "two_factor": u.pk in two_fa})
    return render(request, "core/user_list.html", {"rows": rows})


@owner
def user_form(request, pk=None):
    from django.contrib.auth.models import User

    from .access import grouped_catalog

    target = get_object_or_404(User, pk=pk) if pk else None
    form = UserManageForm(request.POST or None, user=target)
    if request.method == "POST" and form.is_valid():
        saved = form.save()
        n = len(form.cleaned_data.get("access") or [])
        extra = "full access" if saved.is_superuser else f"{n} grants"
        messages.success(request, f"User {saved.username} saved ({extra}).")
        return redirect("user-list")
    return render(request, "core/user_form.html", {
        "form": form, "target": target, "access_groups": grouped_catalog(),
        "selected": set(form["access"].value() or []),
    })


@owner
def user_delete(request, pk):
    from django.contrib.auth.models import User

    from . import security

    target = get_object_or_404(User, pk=pk)
    if request.method != "POST":
        return redirect("user-list")
    if target.pk == request.user.pk:
        messages.error(request, "You cannot delete your own account.")
        return redirect("user-list")
    if target.is_superuser and User.objects.filter(is_superuser=True).count() <= 1:
        messages.error(request, "Cannot delete the last owner account.")
        return redirect("user-list")
    name = target.username
    security.end_all_sessions(target)
    try:
        target.delete()
    except ProtectedError:
        messages.error(
            request,
            f"Cannot delete user {name}: other records still point at this account.",
        )
        return redirect("user-list")
    messages.success(request, f"Deleted user {name}.")
    return redirect("user-list")


# ---------------------------------------------------------------- rate engine


def _goods_type_from_post(request, *, default=""):
    raw = (request.POST.get("goods_type") or "").strip()
    if raw in ProductCategory.GoodsType.values:
        return raw
    return default


def _rate_sheet_retired(request):
    messages.info(request, "Rate sheets and product categories have been removed.")
    return redirect("product-list")


@office
def category_list(request):
    return _rate_sheet_retired(request)


@owner
def category_new(request):
    return _rate_sheet_retired(request)


@owner
def category_set_goods_type(request, pk):
    return _rate_sheet_retired(request)


@owner
def category_delete(request, pk):
    return _rate_sheet_retired(request)


@office
def rate_sheet_designer(request, pk):
    return _rate_sheet_retired(request)


@owner
def rate_sheet_save(request, pk):
    return _rate_sheet_retired(request)


@office
def rate_card(request):
    return _rate_sheet_retired(request)


@office
def rate_eval(request):
    """Voucher/product/designer preview: resolve inputs + run all formulas.

    POST JSON: {"category": id?, "product": id?, "overrides": {code: value}}.
    Category falls back to the product's category.
    Results cached (Redis when configured) keyed by sheet/card/product version + inputs.
    Cache HIT skips product/category ORM entirely.
    """
    if request.method != "POST":
        return JsonResponse({"error": "POST required."}, status=405)
    try:
        payload = json.loads(request.body.decode("utf-8"))
    except ValueError:
        return JsonResponse({"error": "Bad JSON."}, status=400)

    product_id = rate_eval_cache.parse_id(payload.get("product"))
    category_id = rate_eval_cache.parse_id(payload.get("category"))
    definition = payload.get("definition")
    draft_definition = definition if isinstance(definition, dict) else None
    overrides = payload.get("overrides") or {}
    if not isinstance(overrides, dict):
        overrides = {}

    if draft_definition is None and category_id is None and product_id:
        category_id = rate_eval_cache.cached_category_for_product(product_id)

    cache_key = rate_eval_cache.make_key(
        category_id=category_id,
        product_id=product_id,
        overrides=overrides,
        definition=draft_definition,
    )
    cached = rate_eval_cache.get_result(cache_key)
    if cached is not None:
        return JsonResponse(cached)

    product = None
    if product_id:
        product = (
            Product.objects.prefetch_related("rate_values")
            .filter(pk=product_id).first()
        )
    category = None
    if draft_definition is not None:
        variables = list(draft_definition.get("variables") or [])
        formulas = list(draft_definition.get("formulas") or [])
        def_errors = rate_engine.validate_definition(variables, formulas)
        if def_errors:
            return JsonResponse({"error": "Definition invalid.", "errors": def_errors}, status=400)
        category = rate_engine.draft_category(variables, formulas)
    elif category_id:
        category = (
            ProductCategory.objects.prefetch_related("variables__packaging_type", "formulas")
            .filter(pk=category_id).first()
        )
    if category is None and product is not None and product.category_id:
        category = (
            ProductCategory.objects.prefetch_related("variables__packaging_type", "formulas")
            .get(pk=product.category_id)
        )
        category_id = product.category_id
    if product is not None:
        rate_eval_cache.remember_product_category(product.pk, product.category_id)
    if category is None:
        return JsonResponse({"error": "No category."}, status=400)

    if draft_definition is None and rate_eval_cache.parse_id(payload.get("category")) is None:
        cache_key = rate_eval_cache.make_key(
            category_id=category_id,
            product_id=product_id,
            overrides=overrides,
        )

    try:
        result = rate_engine.full_eval(category, product=product, overrides=overrides)
    except rate_engine.RateEngineError as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    rate_eval_cache.set_result(cache_key, result)
    return JsonResponse(result)
