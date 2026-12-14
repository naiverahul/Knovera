"""Stage-wise production screens. Access keys (core.access): production_runs,
production_masters, production_costing. Print = any page with ``?format=pdf``."""

import json
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import models, transaction
from django.db.models import Q, Sum
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone

from core.models import Product
from core.stock import StockQty
from core.tutorial import write_blocked
from core.views import _safe_delete

from . import costing, planning
from .forms import (
    CostSettingsForm, DowntimeForm, InputFormSet, MachineForm, RunForm, ScrapReasonForm, WorkerForm,
)
from .models import (
    STAGES, CostSetting, CostSheet, Downtime, Machine, PlanLine, ProductionPlan, ProductionRun,
    ScrapReason, Worker,
)

office = login_required
ZERO = Decimal("0")
MAKE_STAGES = ("compound", "bare", "finished")


def _date(request, name):
    try:
        return date.fromisoformat(request.GET.get(name, ""))
    except ValueError:
        return None


def _mode(request, obj):
    mode = request.GET.get("mode") or ("edit" if obj is None else "view")
    if obj is not None and "mode" not in request.GET and request.method == "GET":
        mode = "view"
    return mode


def _qty(n):
    """Plain decimal text without trailing zeros (100, never 1E+2)."""
    return format(Decimal(n).normalize(), "f") if n is not None else ""


def _product_meta(product):
    return {
        "id": product.pk, "code": product.code, "name": product.name,
        "unit": StockQty.unit_code(product), "stock": _qty(product.cached_stock),
    }


# ------------------------------------------------------------------ runs

@office
def run_list(request):
    qs = ProductionRun.objects.select_related("product", "product__unit", "machine", "operator")
    date_from, date_to = _date(request, "from"), _date(request, "to")
    if date_from and date_to and date_from > date_to:
        date_from, date_to = date_to, date_from
    stage = request.GET.get("stage", "")
    machine = request.GET.get("machine", "")
    q = request.GET.get("q", "").strip()
    if date_from:
        qs = qs.filter(work_date__gte=date_from)
    if date_to:
        qs = qs.filter(work_date__lte=date_to)
    if stage in STAGES:
        qs = qs.filter(stage=stage)
    if machine.isdigit():
        qs = qs.filter(machine_id=int(machine))
    if q:
        qs = qs.filter(
            Q(lot_no__icontains=q) | Q(product__name__icontains=q) | Q(product__code__icontains=q)
            | Q(operator__name__icontains=q)
        )
    totals = qs.aggregate(out=Sum("qty_out"), scrap=Sum("scrap_qty"))
    out, scrap = totals["out"] or ZERO, totals["scrap"] or ZERO
    printing = request.GET.get("format") == "pdf"
    return render(request, "production/run_list.html", {
        "runs": qs if printing else qs[:300],
        "date_from": date_from.isoformat() if date_from else "",
        "date_to": date_to.isoformat() if date_to else "",
        "stage": stage, "machine": machine, "q": q,
        "stages": [(k, v[0]) for k, v in STAGES.items()],
        "machines": Machine.objects.all(),
        "total_out": out, "total_scrap": scrap,
        "yield_pct": round(100 * out / (out + scrap), 1) if out + scrap else None,
        "printing": printing,
    })


def _lines_for(run):
    return [
        {"product": i.product_id, "qty": _qty(i.qty)}
        for i in run.inputs.select_related("product")
    ]


def _posted_lines(post):
    try:
        n = min(int(post.get("inputs-TOTAL_FORMS") or 0), 200)
    except ValueError:
        n = 0
    return [
        {"product": post.get(f"inputs-{i}-product", ""), "qty": post.get(f"inputs-{i}-qty", "")}
        for i in range(n) if not post.get(f"inputs-{i}-DELETE")
    ]


def _run_context(form, run, mode, lines, formset_errors=None):
    stage = form.stage
    products = Product.objects.filter(is_active=True).select_related("unit").order_by("name")
    machines = defaultdict(list)
    for m in Machine.objects.filter(is_active=True):
        machines[m.stage].append({"id": m.pk, "label": f"{m.code} {m.name}"})
    return {
        "form": form, "run": run, "mode": mode, "readonly": mode == "view",
        "stage": stage, "stage_label": STAGES[stage][0],
        "inputs_json": json.dumps(lines),
        "products_json": json.dumps([_product_meta(p) for p in products]),
        "machines_json": json.dumps(machines),
        "stage_product_json": json.dumps({k: v[1] for k, v in STAGES.items()}),
        "formset_errors": formset_errors or [],
    }


@office
def run_form(request, pk=None):
    if request.method == "POST":
        blocked = write_blocked(request)
        if blocked:
            return blocked
    run = get_object_or_404(
        ProductionRun.objects.select_related("product", "machine", "operator"), pk=pk,
    ) if pk else None
    mode = _mode(request, run)
    readonly = mode == "view"
    stage = request.GET.get("stage") or "compound"
    form = RunForm(request.POST or None, instance=run, stage=stage)
    lines = _lines_for(run) if run else []
    formset_errors = []
    if request.method == "POST" and not readonly:
        formset = InputFormSet(request.POST, prefix="inputs")
        if form.is_valid() and formset.is_valid():
            picked = []
            for f in formset.forms:
                cd = getattr(f, "cleaned_data", None)
                if cd and not cd.get("DELETE"):
                    picked.append((cd["product"], cd["qty"]))
            c = form.cleaned_data
            fields = dict(
                product=c["product"], machine=c["machine"], work_date=c["work_date"], shift=c["shift"],
                operator=c["operator"], helper=c["helper"], qty_out=c["qty_out"], scrap_qty=c["scrap_qty"],
                scrap_reason=c["scrap_reason"], remarks=c["remarks"],
            )
            with transaction.atomic():
                if run is None:
                    run = ProductionRun.record(
                        stage=c["stage"], user=request.user, inputs=picked or None, **fields,
                    )
                else:
                    run.revise(inputs=picked, **fields)
            messages.success(request, f"{run.stage_label} lot {run.lot_no} saved; stock updated.")
            return redirect(f"{reverse('prod-run-edit', args=[run.pk])}?mode=view")
        if not formset.is_valid():
            formset_errors = [e for errs in formset.errors for e in errs.values()] + formset.non_form_errors()
        lines = _posted_lines(request.POST)
    return render(request, "production/run_form.html", _run_context(form, run, mode, lines, formset_errors))


@office
def run_delete(request, pk):
    blocked = write_blocked(request)
    if blocked:
        return blocked
    run = get_object_or_404(ProductionRun, pk=pk)
    return _safe_delete(
        request, run, blockers=[], fail_url=reverse("prod-run-edit", args=[pk]),
        ok_url="prod-run-list", ok_message=f"Deleted lot {run.lot_no}; stock reversed.",
        label=f"lot {run.lot_no}",
    )


@office
def run_print(request, pk):
    from core.models import CompanyProfile

    run = get_object_or_404(
        ProductionRun.objects.select_related(
            "product", "product__unit", "machine", "operator", "helper", "scrap_reason",
        ), pk=pk,
    )
    return render(request, "production/run_print.html", {
        "run": run, "company": CompanyProfile.get(),
        "inputs": run.inputs.select_related("product", "product__unit"),
    })


@office
def bom_api(request):
    """BOM suggestion for the entry screen: components x (good + scrap)."""
    product = get_object_or_404(Product.objects.select_related("unit"), pk=request.GET.get("product") or 0)
    try:
        made = Decimal(request.GET.get("qty") or "0") + Decimal(request.GET.get("scrap") or "0")
    except ArithmeticError:
        made = ZERO
    lines = []
    for comp, qty in ProductionRun.suggest_inputs(product, made):
        lines.append({"product": comp.pk, "qty": _qty(qty), **{k: v for k, v in _product_meta(comp).items() if k != "id"}})
    return JsonResponse({"ok": True, "product": _product_meta(product), "lines": lines, "has_bom": product.bom_lines.exists()})


# ------------------------------------------------------------------ plan

@office
def plan(request):
    try:
        day = date.fromisoformat(request.GET.get("day") or request.POST.get("day", ""))
    except ValueError:
        day = timezone.localdate() + timedelta(days=1)
    p = ProductionPlan.objects.filter(day=day).first()
    if request.method == "POST":
        blocked = write_blocked(request)
        if blocked:
            return blocked
        if p is None:
            p = ProductionPlan.objects.create(day=day, created_by=request.user)
        act = request.POST.get("do")
        if act == "suggest":
            n = planning.suggest(p)
            messages.success(request, f"{n} line{'s' if n != 1 else ''} suggested from shortages. Change what you need, then publish.")
        elif act == "add":
            prod = Product.objects.filter(pk=request.POST.get("product") or 0).first()
            mc = Machine.objects.filter(pk=request.POST.get("machine") or 0).first()
            try:
                qty = Decimal(request.POST.get("qty", ""))
            except ArithmeticError:
                qty = None
            if prod and mc and qty and qty > 0:
                shift = request.POST.get("shift", "day")
                PlanLine.objects.create(plan=p, machine=mc, product=prod, qty=qty, shift=shift if shift in ("day", "night") else "day", reason="Added by hand")
            else:
                messages.error(request, "Pick the machine, the item and a quantity above zero.")
        elif act == "remove":
            p.lines.filter(pk=request.POST.get("line") or 0).delete()
        elif act == "qty":
            for line in p.lines.all():
                v = request.POST.get(f"q{line.pk}", "").strip()
                try:
                    if v and Decimal(v) > 0 and Decimal(v) != line.qty:
                        line.qty = Decimal(v)
                        line.save(update_fields=["qty"])
                except ArithmeticError:
                    pass
        elif act == "publish":
            p.status, p.published_at = ProductionPlan.Status.PUBLISHED, timezone.now()
            p.save(update_fields=["status", "published_at"])
            messages.success(request, "Plan published.")
        return redirect(f"{reverse('prod-plan')}?day={day:%Y-%m-%d}")
    return render(request, "production/plan.html", {
        "day": day, "p": p,
        "lines": list(p.lines.select_related("machine", "product", "product__unit")) if p else [],
        "short": planning.shortages(day)[:30],
        "machines": Machine.objects.filter(is_active=True),
        "products": Product.objects.for_picker(stage="finished,bare,compound").filter(is_active=True).select_related("unit"),
    })


# ------------------------------------------------------------------ masters + downtime (shared list/form/delete)

def _master_views(*, slug, title, model, form_class, columns, search=(), on_create=None, select=()):
    """List + form + delete for a simple master. Toolbar and layout match the other master screens."""
    names = {k: f"prod-{slug}-{k}" for k in ("list", "new", "edit", "delete")}

    @office
    def list_view(request):
        qs = model.objects.select_related(*select) if select else model.objects.all()
        q = request.GET.get("q", "").strip()
        if q and search:
            cond = Q()
            for f in search:
                cond |= Q(**{f"{f}__icontains": q})
            qs = qs.filter(cond)
        rows = [(o, [fn(o) for _label, fn in columns]) for o in qs[:500]]
        return render(request, "production/master_list.html", {
            "title": title, "names": names, "headers": [h for h, _ in columns], "rows": rows, "q": q,
        })

    @office
    def form_view(request, pk=None):
        if request.method == "POST":
            blocked = write_blocked(request)
            if blocked:
                return blocked
        obj = get_object_or_404(model, pk=pk) if pk else None
        mode = _mode(request, obj)
        readonly = mode == "view"
        form = form_class(request.POST or None, instance=obj)
        if request.method == "POST" and not readonly and form.is_valid():
            saved = form.save(commit=False)
            if obj is None and on_create:
                on_create(saved, request)
            saved.save()
            messages.success(request, f"{title[:-1] if title.endswith('s') else title} saved.")
            return redirect(f"{reverse(names['edit'], args=[saved.pk])}?mode=view")
        return render(request, "production/master_form.html", {
            "title": title, "names": names, "form": form, "obj": obj, "mode": mode, "readonly": readonly,
        })

    @office
    def delete_view(request, pk):
        blocked = write_blocked(request)
        if blocked:
            return blocked
        obj = get_object_or_404(model, pk=pk)
        return _safe_delete(
            request, obj, blockers=[], fail_url=reverse(names["edit"], args=[pk]),
            ok_url=names["list"], ok_message=f"Deleted {obj}.", label=str(obj),
        )

    return list_view, form_view, delete_view


def _yn(flag):
    return "Active" if flag else "Off"


def _set_by(obj, request):
    obj.by = request.user


machine_list, machine_form, machine_delete = _master_views(
    slug="machine", title="Machines", model=Machine, form_class=MachineForm,
    columns=[
        ("Code", lambda o: o.code), ("Name", lambda o: o.name),
        ("Stage", lambda o: o.get_stage_display()), ("Status", lambda o: _yn(o.is_active)),
    ],
    search=("code", "name"),
)
worker_list, worker_form, worker_delete = _master_views(
    slug="worker", title="Workers", model=Worker, form_class=WorkerForm,
    columns=[("Name", lambda o: o.name), ("Phone", lambda o: o.phone), ("Status", lambda o: _yn(o.is_active))],
    search=("name", "phone"),
)
scrap_list, scrap_form, scrap_delete = _master_views(
    slug="scrap", title="Scrap reasons", model=ScrapReason, form_class=ScrapReasonForm,
    columns=[("Reason", lambda o: o.name), ("Status", lambda o: _yn(o.is_active))],
    search=("name",),
)
downtime_list, downtime_form, downtime_delete = _master_views(
    slug="downtime", title="Downtime", model=Downtime, form_class=DowntimeForm, on_create=_set_by,
    select=("machine",),
    columns=[
        ("Machine", lambda o: o.machine.code), ("Reason", lambda o: o.get_reason_display()),
        ("Started", lambda o: timezone.localtime(o.started_at).strftime("%d/%m/%Y %H:%M")),
        ("Ended", lambda o: timezone.localtime(o.ended_at).strftime("%d/%m/%Y %H:%M") if o.ended_at else "Still stopped"),
        ("Minutes", lambda o: o.minutes), ("Note", lambda o: o.note),
    ],
    search=("machine__code", "note"),
)


# ------------------------------------------------------------------ costing

@office
def cost_settings(request):
    if request.method == "POST":
        blocked = write_blocked(request)
        if blocked:
            return blocked
    form = CostSettingsForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Conversion costs saved.")
        return redirect("prod-cost-settings")
    return render(request, "production/cost_settings.html", {"form": form})


@office
def cost_sheet(request):
    today = timezone.localdate()
    month = request.GET.get("month") or request.POST.get("month") or f"{today.year}-{today.month:02d}"
    try:
        costing.month_range(month)
    except (ValueError, TypeError):
        month = f"{today.year}-{today.month:02d}"
    products = (
        Product.objects.for_picker(stage="finished,bare,compound").filter(is_active=True)
        .select_related("unit").order_by("stage", "name")
    )
    rate_map = costing.rates()
    rows = []
    for p in products:
        if not p.bom_lines.exists():
            continue
        s = costing.sheet(p, month, rate_map)
        rows.append((p, s))
    if request.method == "POST":
        blocked = write_blocked(request)
        if blocked:
            return blocked
        for p, s in rows:
            CostSheet.objects.update_or_create(product=p, month=month, defaults={
                k: s[k] for k in (
                    "qty_made", "material", "conversion", "total", "unit_cost",
                    "standard_unit_cost", "source", "detail",
                )
            })
        messages.success(request, f"Cost sheet for {month} saved ({len(rows)} products).")
        return redirect(f"{reverse('prod-cost-sheet')}?month={month}")
    return render(request, "production/cost_sheet.html", {
        "rows": rows, "month": month, "saved": CostSheet.objects.filter(month=month).count(),
        "rates": settings_rows(),
    })


def settings_rows():
    CostSetting.ensure_defaults()
    return list(CostSetting.objects.all())


# ------------------------------------------------------------------ WIP / stage stock

@office
def wip(request):
    today = timezone.localdate()
    date_from = _date(request, "from") or today - timedelta(days=30)
    date_to = _date(request, "to") or today
    show_all = request.GET.get("all") == "1"
    made = {
        r["product_id"]: r
        for r in ProductionRun.objects.filter(work_date__gte=date_from, work_date__lte=date_to)
        .values("product_id").annotate(out=Sum("qty_out"), scrap=Sum("scrap_qty"), n=models.Count("id"))
    }
    sections = []
    for key, label in (("compound", "PVC compound"), ("bare", "Bare wire"), ("finished", "Finished wire")):
        rows, total, units = [], ZERO, set()
        for p in Product.objects.for_picker(stage=key).filter(is_active=True).select_related("unit").order_by("name"):
            stock = p.cached_stock if p.cached_stock is not None else ZERO
            m = made.get(p.pk)
            if not show_all and not stock and not m:
                continue
            unit = StockQty.unit_code(p)
            units.add(unit)
            if unit.upper() in {"KG", "KGS"}:
                total += stock
            rows.append({
                "p": p, "unit": unit, "stock": stock,
                "out": m["out"] if m else ZERO, "scrap": m["scrap"] if m else ZERO, "n": m["n"] if m else 0,
            })
        sections.append({"key": key, "label": label, "rows": rows, "total_kg": total})
    return render(request, "production/wip.html", {
        "sections": sections, "date_from": date_from.isoformat(), "date_to": date_to.isoformat(), "show_all": show_all,
    })
