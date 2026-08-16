"""Web UI views. Role rules: Owner = everything, Office = entry/billing/reports,
Gate = scan page only. Superusers count as Owner."""

import base64
import csv
import io
import json
import re
import zipfile
from datetime import timedelta
from decimal import Decimal
from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.db.models import Count, DecimalField, F, Sum, Value
from django.db.models.functions import Coalesce, TruncMonth
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone

from .einvoice import build_payload, preflight

from .forms import (
    BatchOpenForm,
    BillChargeFormSet,
    BillForm,
    BillFormatForm,
    BillLineFormSet,
    BomFormSet,
    BankAccountForm,
    CompanyProfileForm,
    DispatchForm,
    DispatchLineFormSet,
    ManualWeighForm,
    PartyForm,
    PartyVoucherBillAdjustFormSet,
    PartyVoucherLineFormSet,
    ProductForm,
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
    BackupRun,
    BankAccount,
    Bill,
    BillFormat,
    BillFormatAsset,
    BillLine,
    CompanyProfile,
    Dispatch,
    EntryBatch,
    EntryMode,
    Party,
    PartyVoucher,
    PartyVoucherBillAdjust,
    PartyVoucherLine,
    Product,
    ProductCategory,
    ProductRateValue,
    Purchase,
    PurchaseAccount,
    PurchaseChargeAccount,
    RateCardEntry,
    RateFormula,
    RateVariable,
    StockLedger,
    Unit,
    WeighLine,
)
from . import rate_engine

DEC0 = Value(Decimal("0"), output_field=DecimalField())


def in_role(user, *groups) -> bool:
    return user.is_superuser or user.groups.filter(name__in=groups).exists()


def role_required(*groups):
    def deco(view):
        @wraps(view)
        @login_required
        def wrapped(request, *args, **kwargs):
            if not in_role(request.user, *groups):
                messages.error(request, "You do not have access to that screen.")
                return redirect("gate-scan-page" if in_role(request.user, "Gate") else "dashboard")
            return view(request, *args, **kwargs)

        return wrapped

    return deco


office = role_required("Owner", "Office")
owner = role_required("Owner")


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


# ---------------------------------------------------------------- dashboard

@office
def dashboard(request):
    today = timezone.localdate()
    prod_today = StockLedger.objects.filter(
        reason=StockLedger.Reason.PRODUCTION, created_at__date=today
    ).aggregate(kg=Coalesce(Sum("delta_kg"), DEC0), units=Coalesce(Sum("delta_units"), DEC0))
    dispatches_today = Dispatch.objects.filter(gated_at__date=today).count()

    finished = Product.objects.filter(is_active=True)
    stock_value = sum((p.stock_units * p.sale_rate for p in finished), Decimal("0"))

    customers = Party.objects.filter(party_type__in=["customer", "both"], is_active=True)
    receivables = sum((p.current_balance for p in customers), Decimal("0"))

    # 12-month sales for the chart
    start = (today.replace(day=1) - timedelta(days=365)).replace(day=1)
    sales_rows = (
        Bill.objects.filter(bill_date__gte=start)
        .annotate(m=TruncMonth("bill_date"))
        .values("m")
        .annotate(total=Sum("grand_total"))
        .order_by("m")
    )
    sales_chart = {
        "labels": [r["m"].strftime("%b %y") for r in sales_rows],
        "values": [float(r["total"]) for r in sales_rows],
    }

    top_customers = (
        Bill.objects.filter(bill_date__gte=today - timedelta(days=365))
        .values("party__name")
        .annotate(total=Sum("grand_total"))
        .order_by("-total")[:5]
    )

    recent = StockLedger.objects.select_related("product")[:12]
    last_backup = BackupRun.objects.filter(result=BackupRun.Result.SUCCESS).first()
    backup_age_h = None
    if last_backup:
        backup_age_h = int((timezone.now() - last_backup.started_at).total_seconds() // 3600)

    open_batches = EntryBatch.objects.filter(status=EntryBatch.Status.OPEN).select_related("product")
    pending_slips = Dispatch.objects.filter(status=Dispatch.Status.GATED).count()

    return render(request, "core/dashboard.html", {
        "prod_today": prod_today, "dispatches_today": dispatches_today,
        "stock_value": stock_value, "receivables": receivables,
        "sales_chart": json.dumps(sales_chart), "top_customers": top_customers,
        "recent": recent, "backup_age_h": backup_age_h,
        "open_batches": open_batches, "pending_slips": pending_slips,
    })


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
    parties = [(p, p.current_balance) for p in qs]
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
    party = get_object_or_404(Party, pk=pk)
    kind = party.party_type if party.party_type != "both" else "customer"
    blockers = party.delete_blockers()
    if request.method == "POST":
        if blockers:
            messages.error(request, "Cannot delete: " + " ".join(blockers))
            return redirect(f"{reverse('party-edit', args=[pk])}?type={kind}")
        name = party.name
        party.delete()
        messages.success(request, f"Deleted {name}.")
        return redirect(f"{reverse('party-list')}?type={kind}")
    return render(request, "core/party_delete_confirm.html", {
        "party": party, "blockers": blockers, "kind": kind,
    })


@office
def party_print(request, pk):
    party = get_object_or_404(Party, pk=pk)
    company = CompanyProfile.get()
    return render(request, "core/party_print.html", {
        "party": party, "company": company, "balance": party.current_balance,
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
    rows = party.ledger_rows(date_from=None, date_to=date_to)  # balance needs full history
    visible = [r for r in rows if r["date"] >= date_from]
    total_dr = sum(r["debit"] for r in visible)
    total_cr = sum(r["credit"] for r in visible)
    closing = rows[-1]["balance"] if rows else party.opening_balance
    return render(request, "core/party_ledger.html", {
        "party": party, "rows": visible, "date_from": date_from, "date_to": date_to,
        "total_dr": total_dr, "total_cr": total_cr, "closing": closing,
    })


@office
def product_list(request):
    products = Product.objects.select_related("party", "unit").all()
    type_filter = request.GET.get("type", "")
    if type_filter in ("standard", "customised"):
        products = products.filter(product_type=type_filter)
    return render(request, "core/product_list.html", {
        "products": products, "type_filter": type_filter,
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

    if request.method == "POST" and not readonly and form.is_valid():
        obj = form.save()
        formset = BomFormSet(request.POST, instance=obj)
        for f in formset.forms:
            f.fields["raw_material"].queryset = Product.objects.exclude(pk=obj.pk).filter(is_active=True)
            f.fields["raw_material"].required = False
            f.fields["qty_per_unit"].required = False
        if formset.is_valid():
            formset.save()
            _save_product_rate_values(obj, request.POST.get("rate_values"))
            messages.success(request, f"Saved {obj.name} ({obj.code}).")
            return redirect(f"{reverse('product-edit', args=[obj.pk])}?mode=view")

    if product:
        display_code = product.code
    else:
        display_code = Product.next_code(Product.ProductType.STANDARD)

    # Map product id → unit code for composition UI
    unit_map = {
        str(p.pk): (p.unit.code if p.unit_id else "NOS")
        for p in Product.objects.filter(is_active=True).select_related("unit")
    }

    # Rate-engine: per-category product-scope variables for the Rates tab.
    categories_json = [
        {
            "id": c.pk,
            "name": c.name,
            "vars": [
                {
                    "code": v.code, "name": v.name, "unit": v.unit,
                    "default": float(v.default_value),
                }
                for v in c.variables.all()
                if v.scope == RateVariable.Scope.PRODUCT
            ],
        }
        for c in ProductCategory.objects.filter(is_active=True).prefetch_related("variables")
    ]
    rate_values = {}
    if product:
        rate_values = {
            pv.variable.code: float(pv.value)
            for pv in product.rate_values.select_related("variable")
        }

    return render(request, "core/product_form.html", {
        "form": form, "formset": formset, "product": product,
        "display_code": display_code,
        "next_spro": Product.next_code(Product.ProductType.STANDARD),
        "next_cpro": Product.next_code(Product.ProductType.CUSTOMISED),
        "mode": mode, "readonly": readonly,
        "blockers": product.delete_blockers() if product else [],
        "window_title": "Products",
        "unit_map_json": json.dumps(unit_map),
        "categories_json": json.dumps(categories_json),
        "rate_values_json": json.dumps(rate_values),
        "unit_form": UnitForm(),
        "uqc_choices": Unit.UQC_CHOICES,
    })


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
        except Exception:
            continue
        ProductRateValue.objects.update_or_create(
            product=product, variable=var, defaults={"value": value},
        )


@office
def product_delete(request, pk):
    product = get_object_or_404(Product, pk=pk)
    blockers = product.delete_blockers()
    if request.method == "POST":
        if blockers:
            messages.error(request, "Cannot delete: " + " ".join(blockers))
            return redirect(f"{reverse('product-edit', args=[pk])}?mode=view")
        name, code = product.name, product.code
        product.delete()
        messages.success(request, f"Deleted {name} ({code}).")
        return redirect("product-list")
    return render(request, "core/product_delete_confirm.html", {
        "product": product, "blockers": blockers,
    })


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
                adj_nos = []
                for af in adjust_formset.forms:
                    cd = af.cleaned_data
                    if not cd or cd.get("DELETE"):
                        continue
                    if (cd.get("adjust_amt") or 0) > 0:
                        adj_nos.append(cd.get("bill_no") or "")
                if adj_nos:
                    v.against = ", ".join(n for n in adj_nos if n)[:120]
                elif not request.POST.get("against"):
                    v.against = v.against or ""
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
                for af in adjust_formset.forms:
                    cd = af.cleaned_data
                    if not cd or cd.get("DELETE"):
                        continue
                    if not (cd.get("adjust_amt") or 0):
                        continue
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
    voucher = get_object_or_404(PartyVoucher, pk=pk, voucher_type=vtype)
    if request.method == "POST":
        no = voucher.voucher_no
        voucher.delete()
        messages.success(request, f"{vtype.title()} {no} deleted.")
        return redirect("voucher-list", vtype=vtype)
    return render(request, "core/voucher_delete_confirm.html", {"voucher": voucher, "vtype": vtype})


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
    })


@office
def bank_delete(request, pk):
    bank = get_object_or_404(BankAccount, pk=pk)
    blockers = bank.delete_blockers()
    if request.method == "POST":
        if blockers:
            messages.error(request, "Cannot delete: " + " ".join(blockers))
            return redirect("bank-edit", pk=pk)
        code = bank.code
        bank.delete()
        messages.success(request, f"Bank {code} deleted.")
        return redirect("bank-list")
    return render(request, "core/bank_delete_confirm.html", {"bank": bank, "blockers": blockers})


@office
def receipt_party_bills(request, party_id):
    """Outstanding bills/purchases JSON for bill-adjust grid (optional allocation)."""
    party = get_object_or_404(Party, pk=party_id)
    exclude_voucher = request.GET.get("voucher")
    rows = []
    for row in party.outstanding_bills():
        due = row["due_amt"]
        if exclude_voucher:
            from django.db.models import Sum
            if row["kind"] == "bill" and row["bill"] is not None:
                own = (
                    row["bill"].voucher_adjusts.filter(voucher_id=exclude_voucher)
                    .aggregate(s=Sum("adjust_amt"))["s"] or Decimal("0")
                )
                due = (due + own).quantize(Decimal("0.01"))
            elif row["kind"] == "purchase" and row["purchase"] is not None:
                own = (
                    row["purchase"].voucher_adjusts.filter(voucher_id=exclude_voucher)
                    .aggregate(s=Sum("adjust_amt"))["s"] or Decimal("0")
                )
                due = (due + own).quantize(Decimal("0.01"))
        rows.append({
            "kind": row["kind"],
            "bill_id": row["bill"].pk if row["bill"] is not None else "",
            "purchase_id": row["purchase"].pk if row["purchase"] is not None else "",
            "bill_no": row["bill_no"],
            "bill_date": row["bill_date"].isoformat() if row["bill_date"] else "",
            "bill_amt": str(row["bill_amt"]),
            "due_amt": str(due),
        })
    return JsonResponse({"bills": rows, "optional": True})


# ---------------------------------------------------------------- purchase

@office
def purchase_list(request):
    purchases = Purchase.objects.select_related("party")
    return render(request, "core/purchase_list.html", {"purchases": purchases})


@office
def purchase_form(request, pk=None):
    """INTAC Purchase Voucher: New / Modify / Delete / Save / Exit + lines + other charges + details."""
    PurchaseChargeAccount.ensure_defaults()
    PurchaseAccount.ensure_defaults()
    purchase = get_object_or_404(
        Purchase.objects.select_related("party", "purchase_account"), pk=pk,
    ) if pk else None

    mode = request.GET.get("mode") or ("edit" if purchase is None else "view")
    if purchase and "mode" not in request.GET and request.method == "GET":
        mode = "view"
    readonly = mode == "view"

    form = PurchaseForm(request.POST or None, instance=purchase)
    formset = PurchaseLineFormSet(request.POST or None, instance=purchase, prefix="lines")
    charge_formset = PurchaseChargeFormSet(request.POST or None, instance=purchase, prefix="charges")

    if request.method == "POST" and not readonly:
        if form.is_valid() and formset.is_valid() and charge_formset.is_valid():
            obj = form.save(commit=False)
            if purchase is None:
                obj.created_by = request.user
            # If PUR A/c chosen and gst_percent left blank/0 with account having %, copy it
            if obj.purchase_account_id and not request.POST.get("gst_percent"):
                obj.gst_percent = obj.purchase_account.gst_percent
            obj.save()
            formset.instance = obj
            charge_formset.instance = obj
            formset.save()
            charge_formset.save()
            # Keep manually entered Tax if user typed one (editable field)
            tax_posted = form.cleaned_data.get("tax_amount")
            tax_manual = request.POST.get("tax_manual") == "1"
            obj.recompute_totals(tax_override=tax_posted if tax_manual else None)
            messages.success(request, f"Purchase {obj.purchase_no} saved; stock updated.")
            return redirect(f"{reverse('purchase-edit', args=[obj.pk])}?mode=view")

    products = list(
        Product.objects.filter(is_active=True)
        .select_related("unit")
        .values("id", "name", "code", "hsn_code", "gst_percent", "unit_weight_kg", "unit__code", "unit__is_weight")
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

    return render(request, "core/purchase_form.html", {
        "form": form,
        "formset": formset,
        "charge_formset": charge_formset,
        "purchase": purchase,
        "mode": mode,
        "readonly": readonly,
        "products_json": json.dumps(products, default=str),
        "charges_json": json.dumps(charge_accounts, default=str),
        "pur_accounts_json": json.dumps(pur_accounts, default=str),
        "suppliers_json": json.dumps(suppliers, default=str),
    })


@office
def purchase_delete(request, pk):
    purchase = get_object_or_404(Purchase, pk=pk)
    if request.method == "POST":
        no = purchase.purchase_no
        purchase.delete()  # reverses stock
        messages.success(request, f"Deleted purchase {no}; stock reversed.")
        return redirect("purchase-list")
    return render(request, "core/purchase_delete_confirm.html", {"purchase": purchase})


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

@office
def batch_list(request):
    batches = EntryBatch.objects.select_related("product")[:200]
    open_form = BatchOpenForm()
    return render(request, "core/batch_list.html", {"batches": batches, "open_form": open_form})


@office
def batch_open(request):
    if request.method == "POST":
        form = BatchOpenForm(request.POST)
        if form.is_valid():
            batch = form.save(commit=False)
            batch.opened_by = request.user
            try:
                batch.save()
                messages.success(request, f"Batch #{batch.pk} open for {batch.product.name}. Scale PRINT is live.")
            except Exception:
                messages.error(request, "A batch is already open on that station. Close it first.")
        else:
            messages.error(request, "Could not open batch — check the form.")
    return redirect("batch-list")


@office
def batch_detail(request, pk):
    batch = get_object_or_404(EntryBatch.objects.select_related("product"), pk=pk)
    manual_form = ManualWeighForm()
    return render(request, "core/batch_detail.html", {"batch": batch, "manual_form": manual_form})


@office
def batch_manual_line(request, pk):
    batch = get_object_or_404(EntryBatch, pk=pk)
    if request.method == "POST":
        form = ManualWeighForm(request.POST)
        if form.is_valid():
            line = form.save(commit=False)
            line.batch = batch
            line.entry_mode = EntryMode.MANUAL
            if not line.manual_reason:
                line.manual_reason = "manual"
            line.created_by = request.user
            try:
                line.save()
                messages.success(request, f"Manual entry saved: {line.units} units, {line.weight_kg} kg.")
            except ValidationError as exc:
                messages.error(request, "; ".join(exc.messages))
    return redirect("batch-detail", pk=pk)


@office
def batch_close(request, pk):
    batch = get_object_or_404(EntryBatch, pk=pk)
    if request.method == "POST" and batch.status == EntryBatch.Status.OPEN:
        batch.close()
        messages.success(
            request,
            f"Batch #{batch.pk} closed: {batch.total_units} units, {batch.total_kg} kg. "
            "Remainder units? Use manual entry on the batch page before opening the next batch.",
        )
    return redirect("batch-detail", pk=pk)


@office
def batch_lines_json(request, pk):
    """Polled by the batch page so PRINTs appear live."""
    batch = get_object_or_404(EntryBatch, pk=pk)
    lines = [
        {
            "id": l.pk, "units": l.units, "kg": str(l.weight_kg),
            "mode": l.entry_mode, "remainder": l.is_remainder,
            "at": timezone.localtime(l.created_at).strftime("%H:%M:%S"),
        }
        for l in batch.weigh_lines.all()[:100]
    ]
    return JsonResponse({
        "status": batch.status, "lines": lines,
        "total_units": batch.total_units, "total_kg": str(batch.total_kg),
    })


# ---------------------------------------------------------------- dispatch

@office
def dispatch_list(request):
    dispatches = Dispatch.objects.select_related("party")[:300]
    return render(request, "core/dispatch_list.html", {"dispatches": dispatches})


@office
def dispatch_form(request):
    form = DispatchForm(request.POST or None)
    formset = DispatchLineFormSet(request.POST or None)
    if request.method == "POST" and form.is_valid() and formset.is_valid():
        if not any(f.cleaned_data and not f.cleaned_data.get("DELETE") for f in formset.forms):
            messages.error(request, "Add at least one product line.")
        else:
            dispatch = form.save(commit=False)
            dispatch.created_by = request.user
            dispatch.save()
            formset.instance = dispatch
            formset.save()
            messages.success(request, f"Dispatch slip {dispatch.slip_no} saved. Print it and scan at the gate.")
            return redirect("dispatch-print", pk=dispatch.pk, doc="slip")
    return render(request, "core/dispatch_form.html", {"form": form, "formset": formset})


def _qr_data_uri(text: str) -> str:
    import qrcode

    img = qrcode.make(text, box_size=6, border=2)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


@office
def dispatch_print(request, pk, doc):
    """doc: slip | bill | both — the three A4 print options."""
    dispatch = get_object_or_404(Dispatch.objects.select_related("party"), pk=pk)
    company = CompanyProfile.get()
    bill = getattr(dispatch, "bill", None)
    if doc in ("bill", "both") and bill is None:
        bill = Bill.from_dispatch(dispatch, user=request.user)
    qr = _qr_data_uri(dispatch.qr_token)
    return render(request, "core/print_docs.html", {
        "dispatch": dispatch, "bill": bill, "company": company, "doc": doc, "qr": qr,
    })


@office
def dispatch_to_bill_ui(request, pk):
    dispatch = get_object_or_404(Dispatch, pk=pk)
    bill = Bill.from_dispatch(dispatch, user=request.user)
    messages.success(request, f"Bill {bill.bill_no} created from slip {dispatch.slip_no}.")
    return redirect("bill-print", pk=bill.pk)


# ---------------------------------------------------------------- billing

@office
def bill_list(request):
    bills = Bill.objects.select_related("party")[:300]
    return render(request, "core/bill_list.html", {"bills": bills})


@office
def bill_form(request, pk=None):
    """INTAC Sales Voucher: New / Modify / Delete / Save / Print / Exit.

    Same shape as the purchase voucher — JS keeps lines and charges in memory
    and writes them back into hidden formsets on submit.
    """
    PurchaseChargeAccount.ensure_defaults()
    bill = get_object_or_404(Bill.objects.select_related("party", "dispatch"), pk=pk) if pk else None

    mode = request.GET.get("mode") or ("edit" if bill is None else "view")
    if bill and "mode" not in request.GET and request.method == "GET":
        mode = "view"
    readonly = mode == "view"

    form = BillForm(request.POST or None, instance=bill)
    formset = BillLineFormSet(request.POST or None, instance=bill, prefix="lines")
    charge_formset = BillChargeFormSet(request.POST or None, instance=bill, prefix="charges")

    if request.method == "POST" and not readonly:
        if form.is_valid() and formset.is_valid() and charge_formset.is_valid():
            obj = form.save(commit=False)
            if bill is None:
                obj.created_by = request.user
            obj.save()
            formset.instance = obj
            charge_formset.instance = obj
            formset.save()
            charge_formset.save()
            tax_manual = request.POST.get("tax_manual") == "1"
            tax_posted = form.cleaned_data.get("tax_amount")
            obj.recompute_totals(tax_override=tax_posted if tax_manual else None)
            messages.success(request, f"Bill {obj.bill_no} saved: ₹{obj.grand_total}.")
            if request.POST.get("after_save") == "print":
                return redirect("bill-print", pk=obj.pk)
            return redirect(f"{reverse('bill-edit', args=[obj.pk])}?mode=view")

    products = list(
        Product.objects.filter(is_active=True)
        .values(
            "id", "name", "code", "hsn_code", "gst_percent", "sale_rate",
            "unit__code", "category_id", "party_id",
        )
    )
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
    return render(request, "core/bill_form.html", {
        "form": form,
        "formset": formset,
        "charge_formset": charge_formset,
        "bill": bill,
        "mode": mode,
        "readonly": readonly,
        "company": CompanyProfile.get(),
        "next_bill_no": Bill.next_bill_no(),
        "products_json": json.dumps(products, default=str),
        "charges_json": json.dumps(charge_accounts, default=str),
        "customers_json": json.dumps(customers, default=str),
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
                if calc.get("show"):
                    entry["show"] = calc["show"]
        rates[str(r["product_id"])] = entry
    return JsonResponse({"rates": rates})


@office
def bill_delete(request, pk):
    bill = get_object_or_404(Bill, pk=pk)
    if request.method == "POST":
        no = bill.bill_no
        if bill.dispatch_id:
            dispatch = bill.dispatch
            dispatch.status = Dispatch.Status.GATED
            dispatch.save(update_fields=["status"])
        bill.delete()
        messages.success(request, f"Deleted bill {no}.")
        return redirect("bill-list")
    return render(request, "core/bill_delete_confirm.html", {"bill": bill})


def _format_payload(fmt: BillFormat, bill=None) -> dict:
    """Geometry + boxes in the shape billsheet.js expects."""
    return {
        "header": float(fmt.header_height_mm),
        "footer": float(fmt.footer_height_mm),
        "margin": float(fmt.page_margin_mm),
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
    return render(request, "core/gate_scan.html")


# ---------------------------------------------------------------- reports

@office
def report_sales(request):
    date_from, date_to = _date_range(request, default_days=365)
    bills = Bill.objects.filter(bill_date__range=(date_from, date_to))
    by_party = bills.values("party__name").annotate(total=Sum("grand_total"), n=Count("id")).order_by("-total")
    by_product = (
        bills.values("lines__description")
        .annotate(units=Sum("lines__units"), total=Sum(F("lines__units") * F("lines__rate")))
        .order_by("-total")
    )
    by_month = bills.annotate(m=TruncMonth("bill_date")).values("m").annotate(total=Sum("grand_total")).order_by("m")
    chart = {
        "labels": [r["m"].strftime("%b %y") for r in by_month],
        "values": [float(r["total"]) for r in by_month],
    }
    total = bills.aggregate(t=Coalesce(Sum("grand_total"), DEC0))["t"]
    if request.GET.get("csv"):
        resp = HttpResponse(content_type="text/csv")
        resp["Content-Disposition"] = "attachment; filename=sales.csv"
        w = csv.writer(resp)
        w.writerow(["Party", "Bills", "Total"])
        for r in by_party:
            w.writerow([r["party__name"], r["n"], r["total"]])
        return resp
    return render(request, "core/report_sales.html", {
        "by_party": by_party, "by_product": by_product, "chart": json.dumps(chart),
        "date_from": date_from, "date_to": date_to, "total": total,
    })


@office
def report_stock(request):
    products = Product.objects.filter(is_active=True)
    rows = []
    for p in products:
        machine_kg = p.ledger_rows.filter(
            reason=StockLedger.Reason.PRODUCTION, entry_mode=EntryMode.MACHINE
        ).aggregate(w=Coalesce(Sum("delta_kg"), DEC0))["w"]
        manual_kg = p.ledger_rows.filter(
            reason=StockLedger.Reason.PRODUCTION, entry_mode=EntryMode.MANUAL
        ).aggregate(w=Coalesce(Sum("delta_kg"), DEC0))["w"]
        rows.append({
            "p": p, "units": p.stock_units, "kg": p.stock_kg,
            "machine_kg": machine_kg, "manual_kg": manual_kg,
            "value": p.stock_units * p.sale_rate,
        })
    return render(request, "core/report_stock.html", {"rows": rows})


@office
def report_stock_ledger(request):
    date_from, date_to = _date_range(request, default_days=30)
    qs = StockLedger.objects.select_related("product").filter(created_at__date__range=(date_from, date_to))
    product_id = request.GET.get("product")
    if product_id:
        qs = qs.filter(product_id=product_id)
    reason = request.GET.get("reason")
    if reason:
        qs = qs.filter(reason=reason)
    products = Product.objects.filter(is_active=True)
    return render(request, "core/report_stock_ledger.html", {
        "rows": qs[:1000], "products": products, "reasons": StockLedger.Reason.choices,
        "date_from": date_from, "date_to": date_to,
        "sel_product": product_id or "", "sel_reason": reason or "",
    })


@office
def report_loss(request):
    """BOM-expected raw consumption vs weight actually produced, per finished product."""
    date_from, date_to = _date_range(request, default_days=90)
    rows = []
    for p in Product.objects.filter(is_active=True).prefetch_related("bom_lines"):
        produced = p.ledger_rows.filter(
            reason=StockLedger.Reason.PRODUCTION, created_at__date__range=(date_from, date_to)
        ).aggregate(u=Coalesce(Sum("delta_units"), DEC0), kg=Coalesce(Sum("delta_kg"), DEC0))
        bom_qty = sum((b.qty_per_unit for b in p.bom_lines.all()), Decimal("0"))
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
        sub=Coalesce(Sum("sub_total"), DEC0), cgst=Coalesce(Sum("cgst"), DEC0),
        sgst=Coalesce(Sum("sgst"), DEC0), igst=Coalesce(Sum("igst"), DEC0),
        grand=Coalesce(Sum("grand_total"), DEC0),
    )
    return render(request, "core/report_gst.html", {
        "rows": rows, "totals": totals, "date_from": date_from, "date_to": date_to,
    })


@office
def report_pending_slips(request):
    slips = Dispatch.objects.filter(status=Dispatch.Status.GATED).select_related("party")
    return render(request, "core/report_pending_slips.html", {"slips": slips})


@office
def report_backups(request):
    runs = BackupRun.objects.all()[:60]
    last_ok = BackupRun.objects.filter(result=BackupRun.Result.SUCCESS).first()
    age_h = int((timezone.now() - last_ok.started_at).total_seconds() // 3600) if last_ok else None
    return render(request, "core/report_backups.html", {"runs": runs, "age_h": age_h})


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

    users = User.objects.prefetch_related("groups").order_by("username")
    rows = []
    for u in users:
        role = "Owner" if u.is_superuser else (u.groups.values_list("name", flat=True).first() or "—")
        rows.append({"user": u, "role": role})
    return render(request, "core/user_list.html", {"rows": rows})


@owner
def user_form(request, pk=None):
    from django.contrib.auth.models import User

    target = get_object_or_404(User, pk=pk) if pk else None
    form = UserManageForm(request.POST or None, user=target)
    if request.method == "POST" and form.is_valid():
        saved = form.save()
        messages.success(request, f"User {saved.username} saved ({form.cleaned_data['role']}).")
        return redirect("user-list")
    return render(request, "core/user_form.html", {"form": form, "target": target})


# ---------------------------------------------------------------- rate engine


@office
def category_list(request):
    cats = ProductCategory.objects.annotate(
        n_products=Count("products", distinct=True),
        n_variables=Count("variables", distinct=True),
        n_formulas=Count("formulas", distinct=True),
    )
    return render(request, "core/category_list.html", {"categories": cats})


@owner
def category_new(request):
    from django.utils.text import slugify

    if request.method != "POST":
        return redirect("product-category-list")
    name = (request.POST.get("name") or "").strip()
    if not name:
        messages.error(request, "Category name is required.")
        return redirect("product-category-list")
    code = slugify(name)[:40] or "category"
    base, n = code, 2
    while ProductCategory.objects.filter(models.Q(code=code) | models.Q(name__iexact=name)).exists():
        if ProductCategory.objects.filter(name__iexact=name).exists():
            messages.error(request, f"Category '{name}' already exists.")
            return redirect("product-category-list")
        code = f"{base}-{n}"
        n += 1
    cat = ProductCategory.objects.create(name=name, code=code)
    return redirect("rate-sheet-design", pk=cat.pk)


@owner
def category_delete(request, pk):
    cat = get_object_or_404(ProductCategory, pk=pk)
    if request.method == "POST":
        blockers = cat.delete_blockers()
        if blockers:
            messages.error(request, " ".join(blockers))
        else:
            cat.delete()
            messages.success(request, f"Category {cat.name} deleted.")
    return redirect("product-category-list")


def _category_definition(cat: ProductCategory) -> dict:
    return {
        "variables": [
            {
                "code": v.code, "name": v.name, "scope": v.scope, "unit": v.unit,
                "default_value": float(v.default_value), "show_on_bill": v.show_on_bill,
            }
            for v in cat.variables.all()
        ],
        "formulas": [
            {
                "code": f.code, "name": f.name, "expression": f.expression, "unit": f.unit,
                "is_rate": f.is_rate, "show_on_bill": f.show_on_bill,
            }
            for f in cat.formulas.all()
        ],
    }


@owner
def rate_sheet_designer(request, pk):
    cat = get_object_or_404(ProductCategory, pk=pk)
    return render(request, "core/rate_sheet_designer.html", {
        "category": cat,
        "definition_json": json.dumps(_category_definition(cat)),
    })


@owner
def rate_sheet_save(request, pk):
    cat = get_object_or_404(ProductCategory, pk=pk)
    if request.method != "POST":
        return JsonResponse({"ok": False, "errors": ["POST required."]}, status=405)
    try:
        payload = json.loads(request.body.decode("utf-8"))
        variables = list(payload.get("variables") or [])
        formulas = list(payload.get("formulas") or [])
    except (ValueError, AttributeError):
        return JsonResponse({"ok": False, "errors": ["Bad JSON."]}, status=400)

    errors = rate_engine.validate_definition(variables, formulas)
    if errors:
        return JsonResponse({"ok": False, "errors": errors}, status=400)

    with transaction.atomic():
        existing_vars = {v.code: v for v in cat.variables.all()}
        keep = []
        for i, row in enumerate(variables):
            code = row["code"].strip()
            obj = existing_vars.get(code) or RateVariable(category=cat, code=code)
            obj.name = (row.get("name") or code).strip()[:80]
            obj.scope = row.get("scope") if row.get("scope") in RateVariable.Scope.values else RateVariable.Scope.PRODUCT
            obj.unit = (row.get("unit") or "").strip()[:16]
            obj.default_value = Decimal(str(row.get("default_value") or "0"))
            obj.show_on_bill = bool(row.get("show_on_bill"))
            obj.sort_order = i
            obj.save()
            keep.append(code)
            if obj.scope == RateVariable.Scope.GLOBAL:
                entry, created = RateCardEntry.objects.get_or_create(
                    code=code,
                    defaults={"name": obj.name, "unit": obj.unit, "value": obj.default_value},
                )
                if not created and (entry.name != obj.name or entry.unit != obj.unit):
                    entry.name, entry.unit = obj.name, obj.unit
                    entry.save(update_fields=["name", "unit", "updated_at"])
        cat.variables.exclude(code__in=keep).delete()

        existing_formulas = {f.code: f for f in cat.formulas.all()}
        keep = []
        for i, row in enumerate(formulas):
            code = row["code"].strip()
            obj = existing_formulas.get(code) or RateFormula(category=cat, code=code)
            obj.name = (row.get("name") or code).strip()[:80]
            obj.expression = (row.get("expression") or "").strip()
            obj.unit = (row.get("unit") or "").strip()[:16]
            obj.is_rate = bool(row.get("is_rate"))
            obj.show_on_bill = bool(row.get("show_on_bill"))
            obj.sort_order = i
            obj.save()
            keep.append(code)
        cat.formulas.exclude(code__in=keep).delete()

    return JsonResponse({"ok": True})


@office
def rate_card(request):
    if request.method == "POST":
        changed = 0
        for entry in RateCardEntry.objects.all():
            raw = request.POST.get(f"value_{entry.pk}")
            if raw in (None, ""):
                continue
            try:
                value = Decimal(str(raw))
            except Exception:
                messages.error(request, f"{entry.name}: '{raw}' is not a number.")
                continue
            if value != entry.value:
                entry.value = value
                entry.updated_by = request.user
                entry.save(update_fields=["value", "updated_by", "updated_at"])
                changed += 1
        if changed:
            messages.success(request, f"Rate card updated — {changed} rate(s) changed.")
        return redirect("rate-card")
    entries = RateCardEntry.objects.all()
    return render(request, "core/rate_card.html", {"entries": entries})


@office
def rate_eval(request):
    """Voucher/product/designer preview: resolve inputs + run all formulas.

    POST JSON: {"category": id?, "product": id?, "overrides": {code: value}}.
    Category falls back to the product's category.
    """
    if request.method != "POST":
        return JsonResponse({"error": "POST required."}, status=405)
    try:
        payload = json.loads(request.body.decode("utf-8"))
    except ValueError:
        return JsonResponse({"error": "Bad JSON."}, status=400)

    product = None
    if payload.get("product"):
        product = Product.objects.filter(pk=payload["product"]).first()
    category = None
    definition = payload.get("definition")
    if isinstance(definition, dict):
        # Designer live test: evaluate an unsaved sheet.
        variables = list(definition.get("variables") or [])
        formulas = list(definition.get("formulas") or [])
        def_errors = rate_engine.validate_definition(variables, formulas)
        if def_errors:
            return JsonResponse({"error": "Definition invalid.", "errors": def_errors}, status=400)
        category = rate_engine.draft_category(variables, formulas)
    elif payload.get("category"):
        category = (
            ProductCategory.objects.prefetch_related("variables", "formulas")
            .filter(pk=payload["category"]).first()
        )
    if category is None and product is not None and product.category_id:
        category = (
            ProductCategory.objects.prefetch_related("variables", "formulas")
            .get(pk=product.category_id)
        )
    if category is None:
        return JsonResponse({"error": "No category."}, status=400)

    overrides = payload.get("overrides") or {}
    if not isinstance(overrides, dict):
        overrides = {}
    try:
        result = rate_engine.full_eval(category, product=product, overrides=overrides)
    except rate_engine.RateEngineError as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    return JsonResponse(result)
