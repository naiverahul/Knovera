"""Expense, salary, electricity, commission and employee screens."""

from __future__ import annotations

import json
from calendar import monthrange
from datetime import date, timedelta
from decimal import Decimal

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Sum
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from . import expense as exp
from . import sales_reports
from .expense_excel import (
    expense_excel_response,
    group_salary_entries,
    salary_excel_response,
)
from .expense_forms import (
    CommissionEntryForm,
    ElectricityBillForm,
    EmployeeForm,
    OtherExpenseForm,
    PayForm,
    SalaryEntryForm,
    SalaryGenerateForm,
    SalesPersonForm,
)
from .expense_models import (
    CommissionEntry,
    ElectricityBill,
    Employee,
    ExpenseCategory,
    ExpenseSource,
    OtherExpense,
    PaymentStatus,
    SalaryEntry,
    SalesPerson,
)
from .models import Bill, CompanyProfile, Party
from .tutorial import write_blocked

office = login_required
PAGE = 50


def _dates(request, default_days=30):
    today = timezone.localdate()
    try:
        date_from = timezone.datetime.strptime(request.GET.get("from", ""), "%Y-%m-%d").date()
    except ValueError:
        date_from = today.replace(day=1) if default_days == 0 else today - timedelta(days=default_days)
    try:
        date_to = timezone.datetime.strptime(request.GET.get("to", ""), "%Y-%m-%d").date()
    except ValueError:
        date_to = today
    return date_from, date_to


def _month_bounds(day=None):
    day = day or timezone.localdate()
    start = day.replace(day=1)
    end = date(day.year, day.month, monthrange(day.year, day.month)[1])
    return start, end


def _page(request, qs, per=PAGE):
    paginator = Paginator(qs, per)
    return paginator.get_page(request.GET.get("page") or 1)


def _status_choices():
    return PaymentStatus.choices + (("due", "Due"), ("upcoming", "Upcoming"))


# ---------------------------------------------------------------- dashboard / reports


@office
def expense_dashboard(request):
    kpis = exp.dashboard_kpis()
    month_qs = exp.active_ledger().filter(
        expense_date__gte=kpis["month_start"], expense_date__lte=kpis["today"],
    )
    trend = exp.monthly_totals(exp.active_ledger())
    by_cat = exp.category_totals(month_qs)
    cat_chart = {
        "labels": [ExpenseCategory.label(c) for c in by_cat],
        "values": [float(v) for v in by_cat.values()],
    }
    purchase_vs = {
        "labels": ["Purchase costs", "Operating expenses"],
        "values": [float(kpis["purchase_costs"]), float(kpis["operating_costs"])],
    }
    salary_vs = {
        "labels": ["Salary + Dihadi", "Other operating"],
        "values": [
            float(kpis["salary"] + kpis["dihadi"]),
            float(kpis["electricity"] + kpis["commission"] + kpis["other_operating"]),
        ],
    }
    freight_trend = exp.monthly_totals(
        exp.active_ledger().filter(category=ExpenseCategory.FREIGHT),
    )
    elec_trend = exp.monthly_totals(
        exp.active_ledger().filter(category=ExpenseCategory.ELECTRICITY),
    )
    start, end = kpis["month_start"], kpis["today"]
    drill = f"from={start:%Y-%m-%d}&to={end:%Y-%m-%d}"
    return render(request, "core/expense_dashboard.html", {
        "k": kpis,
        "drill": drill,
        "trend": json.dumps(trend),
        "by_cat": json.dumps(cat_chart),
        "purchase_vs": json.dumps(purchase_vs),
        "salary_vs": json.dumps(salary_vs),
        "freight_trend": json.dumps(freight_trend),
        "elec_trend": json.dumps(elec_trend),
        "cat_rows": [
            (code, ExpenseCategory.label(code), by_cat.get(code, Decimal("0")))
            for code in ExpenseCategory.LABELS
            if by_cat.get(code)
        ],
    })


def _ledger_filtered(request):
    date_from, date_to = _dates(request, default_days=0)
    basis = request.GET.get("basis") or "expense"
    group = request.GET.get("group") or ""
    qs = exp.apply_date_basis(exp.active_ledger(), date_from, date_to, basis=basis)
    qs = exp.filter_ledger(
        qs,
        category=request.GET.get("category") or "",
        source=request.GET.get("source") or "",
        status=request.GET.get("status") or "",
        paid_to=request.GET.get("paid_to") or "",
        employee_id=request.GET.get("employee") or "",
        salesperson_id=request.GET.get("salesperson") or "",
        party_id=request.GET.get("party") or "",
        group=group,
        q=request.GET.get("q") or "",
    )
    sort = request.GET.get("sort") or "-expense_date"
    allowed = {
        "expense_date", "-expense_date", "amount", "-amount",
        "category", "-category", "paid_to", "-paid_to",
    }
    if sort in allowed:
        qs = qs.order_by(sort, "-id")
    return qs, date_from, date_to, basis, group


@office
def expense_ledger(request):
    qs, date_from, date_to, basis, group = _ledger_filtered(request)
    total = exp.sum_amount(qs)
    export = request.GET.get("export")
    if export == "xlsx":
        rows = list(qs[:5000])
        return expense_excel_response(
            rows, f"expense-ledger-{date_from}-{date_to}.xlsx",
            title=f"Expense ledger {date_from:%d/%m/%Y} – {date_to:%d/%m/%Y}",
        )
    if export == "csv" or request.GET.get("csv") == "1":
        from .views import _ar_csv
        rows = [
            [
                r.expense_date.isoformat(), ExpenseCategory.label(r.category), r.description,
                r.paid_to, r.amount, r.get_source_type_display(), r.reference,
                r.get_payment_status_display(), r.expense_no,
            ]
            for r in qs[:5000]
        ]
        return _ar_csv(
            f"expense-ledger-{date_from}-{date_to}.csv",
            ["Date", "Category", "Description", "Paid To", "Amount", "Source", "Reference", "Status", "No."],
            rows,
        )
    page = _page(request, qs)
    for row in page.object_list:
        row.ui_status = row.display_status()
        row.ui_url = row.source_url()
    return render(request, "core/expense_ledger.html", {
        "page": page, "total": total,
        "date_from": date_from, "date_to": date_to, "basis": basis, "group": group,
        "category": request.GET.get("category") or "",
        "source": request.GET.get("source") or "",
        "status": request.GET.get("status") or "",
        "q": request.GET.get("q") or "",
        "paid_to": request.GET.get("paid_to") or "",
        "categories": ExpenseCategory.CHOICES,
        "sources": ExpenseSource.choices,
        "statuses": PaymentStatus.choices,
        "employees": Employee.objects.order_by("name"),
        "salespersons": SalesPerson.objects.order_by("name"),
        "parties": Party.objects.filter(is_active=True).order_by("name")[:400],
        "employee_id": request.GET.get("employee") or "",
        "salesperson_id": request.GET.get("salesperson") or "",
        "party_id": request.GET.get("party") or "",
        "print_mode": request.GET.get("print") == "1",
        "company": CompanyProfile.get(),
    })


@office
def expense_report(request):
    return expense_ledger(request)


@office
def expense_category_summary(request):
    date_from, date_to = _dates(request, default_days=0)
    basis = request.GET.get("basis") or "expense"
    group = request.GET.get("group") or ""
    qs = exp.apply_date_basis(exp.active_ledger(), date_from, date_to, basis=basis)
    if group in ("purchase", "operating"):
        qs = qs.filter(cost_group=group)
    totals = exp.category_totals(qs)
    rows = []
    for code, label in ExpenseCategory.CHOICES:
        amt = totals.get(code, Decimal("0"))
        if amt or not request.GET.get("hide_empty"):
            rows.append({"code": code, "label": label, "amount": amt, "group": ExpenseCategory.group(code)})
    grand = exp.sum_amount(qs)
    return render(request, "core/expense_category_summary.html", {
        "rows": rows, "grand": grand,
        "date_from": date_from, "date_to": date_to, "basis": basis, "group": group,
        "company": CompanyProfile.get(),
        "print_mode": request.GET.get("print") == "1",
    })


# ---------------------------------------------------------------- electricity


@office
def electricity_list(request):
    qs = ElectricityBill.objects.all()
    status = request.GET.get("status") or ""
    today = timezone.localdate()
    if status == PaymentStatus.OVERDUE:
        qs = qs.exclude(
            payment_status__in=[PaymentStatus.PAID, PaymentStatus.CANCELLED],
        ).filter(due_date__lt=today)
    elif status:
        qs = qs.filter(payment_status=status)
    q = request.GET.get("q") or ""
    if q:
        from django.db.models import Q
        qs = qs.filter(
            Q(bill_number__icontains=q) | Q(provider__icontains=q) | Q(bill_no__icontains=q)
        )
    for b in qs[:500]:
        b.ui_status = b.display_status()
    return render(request, "core/electricity_list.html", {
        "bills": qs[:400], "status": status, "q": q, "today": today,
    })


@office
def electricity_form(request, pk=None):
    obj = get_object_or_404(ElectricityBill, pk=pk) if pk else None
    form = ElectricityBillForm(request.POST or None, instance=obj)
    if request.method == "POST" and form.is_valid():
        bill = form.save(commit=False)
        if obj is None:
            bill.created_by = request.user
        bill.save()
        messages.success(request, f"Electricity bill {bill.bill_no} saved.")
        return redirect("electricity-list")
    return render(request, "core/electricity_form.html", {"form": form, "obj": obj})


@office
@require_POST
def electricity_pay(request, pk):
    blocked = write_blocked(request)
    if blocked:
        return blocked
    bill = get_object_or_404(ElectricityBill, pk=pk)
    form = PayForm(request.POST)
    if form.is_valid():
        bill.mark_paid(form.cleaned_data["payment_date"], form.cleaned_data.get("amount"))
        messages.success(request, f"{bill.bill_no} marked paid.")
    return redirect("electricity-list")


@office
@require_POST
def electricity_cancel(request, pk):
    blocked = write_blocked(request)
    if blocked:
        return blocked
    bill = get_object_or_404(ElectricityBill, pk=pk)
    bill.cancel(user=request.user)
    messages.success(request, f"{bill.bill_no} cancelled. Historical row kept.")
    return redirect("electricity-list")


# ---------------------------------------------------------------- employees / salary


@office
def employee_list(request):
    status = request.GET.get("status") or ""
    qs = Employee.objects.all()
    if status:
        qs = qs.filter(status=status)
    q = request.GET.get("q") or ""
    if q:
        from django.db.models import Q
        qs = qs.filter(
            Q(name__icontains=q) | Q(employee_no__icontains=q) | Q(mobile__icontains=q)
        )
    qs = qs[:300]
    return render(request, "core/employee_list.html", {
        "employees": qs, "status": status, "q": q,
    })


@office
def employee_form(request, pk=None):
    obj = get_object_or_404(Employee, pk=pk) if pk else None
    form = EmployeeForm(request.POST or None, instance=obj)
    if request.method == "POST" and form.is_valid():
        emp = form.save()
        messages.success(request, f"Employee {emp.employee_no} saved.")
        return redirect("employee-list")
    return render(request, "core/employee_form.html", {"form": form, "obj": obj})


@office
@require_POST
def employee_leave(request, pk):
    emp = get_object_or_404(Employee, pk=pk)
    leaving = request.POST.get("leaving_date") or str(timezone.localdate())
    try:
        day = timezone.datetime.strptime(leaving, "%Y-%m-%d").date()
    except ValueError:
        day = timezone.localdate()
    emp.mark_left(day, request.POST.get("leaving_reason") or "")
    messages.success(request, f"{emp.name} marked Left on {day:%d/%m/%Y}. History kept.")
    return redirect("employee-edit", pk=emp.pk)


@office
def salary_dashboard(request):
    data = exp.salary_dashboard()
    gen = SalaryGenerateForm(request.POST or None)
    if request.method == "POST" and gen.is_valid():
        created = exp.generate_period_salaries(
            gen.cleaned_data["year"], gen.cleaned_data["month"],
            int(gen.cleaned_data["period"]), user=request.user,
        )
        messages.success(request, f"Generated {len(created)} salary entr{'y' if len(created) == 1 else 'ies'}.")
        return redirect("salary-dashboard")
    return render(request, "core/salary_dashboard.html", {
        **{k: v for k, v in data.items()},
        "gen": gen,
        "due_today_n": data["due_today"].count(),
        "due_week_n": data["due_week"].count(),
        "pending_n": data["pending"].count(),
        "overdue_n": data["overdue"].count(),
        "upcoming_n": data["upcoming"].count(),
        "due_today_amt": data["due_today"].aggregate(t=Sum("net_salary"))["t"] or 0,
        "pending_list": data["pending"].select_related("employee")[:20],
        "overdue_list": data["overdue"].select_related("employee")[:20],
    })


@office
def salary_list(request):
    kind = request.GET.get("kind") or ""
    if getattr(request.resolver_match, "url_name", "") == "dihadi-list":
        kind = "dihadi"
    qs = SalaryEntry.objects.select_related("employee")
    if kind == "dihadi":
        qs = qs.filter(kind=SalaryEntry.Kind.DIHADI)
    else:
        qs = qs.filter(kind=SalaryEntry.Kind.MONTHLY)
        kind = "monthly"
    status = request.GET.get("status") or ""
    today = timezone.localdate()
    if status == PaymentStatus.OVERDUE:
        qs = qs.filter(
            payment_status__in=[PaymentStatus.PENDING, PaymentStatus.PARTIALLY_PAID],
            due_date__lt=today,
        )
    elif status == "due":
        qs = qs.filter(payment_status=PaymentStatus.PENDING, due_date=today)
    elif status == "upcoming":
        qs = qs.filter(payment_status=PaymentStatus.PENDING, due_date__gt=today)
    elif status:
        qs = qs.filter(payment_status=status)
    emp = request.GET.get("employee")
    if emp:
        qs = qs.filter(employee_id=emp)
    date_from, date_to = _dates(request, default_days=0)
    qs = qs.filter(period_start__lte=date_to, period_end__gte=date_from)
    page = _page(request, qs)
    for e in page.object_list:
        e.ui_status = e.display_status()
        e.ui_label = e.display_status_label()
    return render(request, "core/salary_list.html", {
        "page": page, "kind": kind, "status": status,
        "date_from": date_from, "date_to": date_to,
        "employees": Employee.objects.order_by("name"),
        "employee_id": emp or "",
        "title": "Dihadi / daily wage" if kind == "dihadi" else "Salary entries",
    })


@office
def salary_form(request, pk=None):
    obj = get_object_or_404(SalaryEntry, pk=pk) if pk else None
    kind = (
        request.POST.get("kind")
        or request.GET.get("kind")
        or (obj.kind if obj else "")
    )
    if getattr(request.resolver_match, "url_name", "") in ("dihadi-new", "dihadi-edit"):
        kind = "dihadi"
    kind = kind or "monthly"
    form = SalaryEntryForm(request.POST or None, instance=obj, kind=kind)
    if request.method == "POST" and form.is_valid():
        entry = form.save(commit=False)
        entry.kind = kind
        if obj is None:
            entry.created_by = request.user
        try:
            entry.save()
        except Exception as exc:
            from django.db import IntegrityError
            if isinstance(exc, IntegrityError):
                form.add_error(None, "A salary entry for this employee and period already exists.")
            else:
                form.add_error(None, str(exc))
        else:
            messages.success(request, f"{entry.entry_no} saved.")
            return redirect("dihadi-list" if kind == "dihadi" else "salary-list")
    return render(request, "core/salary_form.html", {
        "form": form, "obj": obj, "kind": kind,
        "title": "Dihadi entry" if kind == "dihadi" else "Salary entry",
    })


@office
def salary_preview(request):
    emp = get_object_or_404(Employee, pk=request.GET.get("employee") or 0)
    today = timezone.localdate()
    try:
        year = int(request.GET.get("year") or today.year)
        month = int(request.GET.get("month") or today.month)
        period = int(request.GET.get("period") or (1 if today.day <= 15 else 2))
        unpaid = Decimal(request.GET.get("unpaid") or 0)
    except (TypeError, ValueError):
        return JsonResponse({"error": "bad params"}, status=400)
    calc = exp.calculate_monthly_salary(emp, year, month, period, unpaid_days=unpaid)
    return JsonResponse({
        "period_start": calc.period_start.isoformat(),
        "period_end": calc.period_end.isoformat(),
        "due_date": calc.due_date.isoformat(),
        "eligible_days": calc.eligible_days,
        "period_days": calc.period_days,
        "period_share": str(calc.period_share),
        "gross": str(calc.gross),
        "reason": calc.reason,
        "daily_rate": str(emp.daily_wage),
    })


@office
@require_POST
def salary_pay(request, pk):
    blocked = write_blocked(request)
    if blocked:
        return blocked
    entry = get_object_or_404(SalaryEntry, pk=pk)
    form = PayForm(request.POST)
    if form.is_valid():
        entry.mark_paid(
            form.cleaned_data["payment_date"],
            form.cleaned_data.get("amount"),
            form.cleaned_data.get("payment_method"),
        )
        messages.success(request, f"{entry.entry_no} marked paid.")
    next_url = request.POST.get("next") or reverse("salary-list")
    if next_url.startswith("/"):
        return redirect(next_url)
    return redirect("salary-list")


@office
@require_POST
def salary_cancel(request, pk):
    blocked = write_blocked(request)
    if blocked:
        return blocked
    entry = get_object_or_404(SalaryEntry, pk=pk)
    entry.cancel(user=request.user)
    messages.success(request, f"{entry.entry_no} cancelled.")
    return redirect("salary-list")


@office
def salary_excel(request):
    qs = SalaryEntry.objects.exclude(payment_status=PaymentStatus.CANCELLED).select_related("employee")
    emp_ids = request.GET.getlist("employee") or request.POST.getlist("employee")
    if emp_ids:
        qs = qs.filter(employee_id__in=emp_ids)
    if request.GET.get("from") or request.GET.get("to"):
        date_from, date_to = _dates(request, default_days=0)
        qs = qs.filter(period_start__lte=date_to, period_end__gte=date_from)
        title = f"Salary {date_from:%d/%m/%Y} – {date_to:%d/%m/%Y}"
        fname = f"salary-{date_from}-{date_to}.xlsx"
    elif request.GET.get("year") and request.GET.get("month"):
        year, month = int(request.GET["year"]), int(request.GET["month"])
        start, end = date(year, month, 1), date(year, month, monthrange(year, month)[1])
        qs = qs.filter(period_start__lte=end, period_end__gte=start)
        title = f"Salary {start:%B %Y}"
        fname = f"salary-{year}-{month:02d}.xlsx"
    else:
        start, end = _month_bounds()
        qs = qs.filter(period_start__lte=end, period_end__gte=start)
        title = f"Salary {start:%B %Y}"
        fname = f"salary-{start:%Y-%m}.xlsx"
    grouped = group_salary_entries(qs)
    if not grouped:
        messages.error(request, "No salary entries for that selection.")
        return redirect("salary-dashboard")
    return salary_excel_response(grouped, fname, title=title)


# ---------------------------------------------------------------- sales persons / commission


@office
def salesperson_list(request):
    status = request.GET.get("status") or ""
    qs = SalesPerson.objects.all()
    if status:
        qs = qs.filter(status=status)
    q = request.GET.get("q") or ""
    if q:
        qs = qs.filter(name__icontains=q)
    return render(request, "core/salesperson_list.html", {
        "people": qs, "status": status, "q": q,
    })


@office
def salesperson_form(request, pk=None):
    obj = get_object_or_404(SalesPerson, pk=pk) if pk else None
    form = SalesPersonForm(request.POST or None, instance=obj)
    if request.method == "POST" and form.is_valid():
        sp = form.save()
        messages.success(request, f"Sales person {sp.salesperson_no} saved.")
        return redirect("salesperson-list")
    return render(request, "core/salesperson_form.html", {"form": form, "obj": obj})


@office
def commission_list(request):
    qs = CommissionEntry.objects.select_related("salesperson", "customer", "bill")
    status = request.GET.get("status") or ""
    today = timezone.localdate()
    if status == PaymentStatus.OVERDUE:
        qs = qs.exclude(
            payment_status__in=[PaymentStatus.PAID, PaymentStatus.CANCELLED],
        ).filter(due_date__lt=today)
    elif status:
        qs = qs.filter(payment_status=status)
    sp = request.GET.get("salesperson")
    if sp:
        qs = qs.filter(salesperson_id=sp)
    date_from, date_to = _dates(request, default_days=0)
    qs = qs.filter(sale_date__gte=date_from, sale_date__lte=date_to)
    for c in qs[:400]:
        c.ui_status = c.display_status()
    people = list(SalesPerson.objects.order_by("name"))
    return render(request, "core/commission_list.html", {
        "entries": qs[:400], "status": status,
        "date_from": date_from, "date_to": date_to,
        "salespersons": people,
        "salesperson_id": sp or "",
        "salespersons_json": json.dumps(sales_reports.salesperson_lookup_payload(people), default=str),
    })


@office
def commission_form(request, pk=None):
    obj = get_object_or_404(CommissionEntry, pk=pk) if pk else None
    form = CommissionEntryForm(request.POST or None, instance=obj)
    if request.method == "POST" and form.is_valid():
        entry = form.save(commit=False)
        if obj is None:
            entry.created_by = request.user
        try:
            entry.save()
        except Exception as exc:
            from django.db import IntegrityError
            if isinstance(exc, IntegrityError):
                form.add_error(None, "Commission for this sale is already recorded.")
            else:
                form.add_error(None, str(exc))
        else:
            messages.success(request, f"Commission {entry.entry_no} saved.")
            return redirect("commission-list")
    people = list(sales_reports.salespersons())
    bills = list(
        Bill.objects.select_related("party").order_by("-bill_date", "-id")[:400]
    )
    customers = list(sales_reports.customers())
    return render(request, "core/commission_form.html", {
        "form": form, "obj": obj,
        "salespersons_json": json.dumps(sales_reports.salesperson_lookup_payload(people), default=str),
        "bills_json": json.dumps(sales_reports.bill_lookup_payload(bills), default=str),
        "parties_json": json.dumps([
            {"id": p.pk, "name": p.name, "code": p.code or "", "city": p.city or "", "gstin": p.gstin or ""}
            for p in customers
        ], default=str),
    })


@office
@require_POST
def commission_pay(request, pk):
    blocked = write_blocked(request)
    if blocked:
        return blocked
    entry = get_object_or_404(CommissionEntry, pk=pk)
    form = PayForm(request.POST)
    if form.is_valid():
        entry.mark_paid(form.cleaned_data["payment_date"], form.cleaned_data.get("amount"))
        messages.success(request, f"{entry.entry_no} marked paid.")
    return redirect("commission-list")


@office
@require_POST
def commission_cancel(request, pk):
    blocked = write_blocked(request)
    if blocked:
        return blocked
    entry = get_object_or_404(CommissionEntry, pk=pk)
    entry.cancel(user=request.user)
    messages.success(request, f"{entry.entry_no} cancelled.")
    return redirect("commission-list")


# ---------------------------------------------------------------- other expenses


@office
def other_expense_list(request):
    qs = OtherExpense.objects.select_related("party")
    date_from, date_to = _dates(request, default_days=0)
    qs = qs.filter(expense_date__gte=date_from, expense_date__lte=date_to)
    q = request.GET.get("q") or ""
    if q:
        qs = qs.filter(detail__icontains=q)
    for e in qs[:400]:
        e.ui_status = e.display_status()
    return render(request, "core/other_expense_list.html", {
        "entries": qs[:400], "date_from": date_from, "date_to": date_to, "q": q,
    })


@office
def other_expense_form(request, pk=None):
    if request.method == "POST":
        blocked = write_blocked(request)
        if blocked:
            return blocked
    obj = get_object_or_404(OtherExpense, pk=pk) if pk else None
    form = OtherExpenseForm(request.POST or None, request.FILES or None, instance=obj)
    if request.method == "POST" and form.is_valid():
        entry = form.save(commit=False)
        if obj is None:
            entry.created_by = request.user
        entry.save()
        messages.success(request, f"{entry.expense_no} saved.")
        return redirect("other-expense-list")
    return render(request, "core/other_expense_form.html", {"form": form, "obj": obj})


@office
@require_POST
def other_expense_cancel(request, pk):
    blocked = write_blocked(request)
    if blocked:
        return blocked
    entry = get_object_or_404(OtherExpense, pk=pk)
    entry.cancel(user=request.user)
    messages.success(request, f"{entry.expense_no} cancelled.")
    return redirect("other-expense-list")
