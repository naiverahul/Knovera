"""Expense ledger sync, salary calculation, dashboard aggregation, reminders.

Purchase material / freight / other charges become ledger rows here.
Do not create a second freight expense by hand for the same purchase.
"""

from __future__ import annotations

from calendar import monthrange
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import DecimalField, Q, Sum, Value
from django.db.models.functions import Coalesce, TruncMonth
from django.urls import reverse
from django.utils import timezone

from .expense_models import (
    CommissionEntry,
    ElectricityBill,
    Employee,
    ExpenseAudit,
    ExpenseCategory,
    ExpenseLedger,
    ExpenseSource,
    OtherExpense,
    PaymentStatus,
    SalaryEntry,
    SalesPerson,
    salary_period_dates,
)

DEC0 = Value(Decimal("0"), output_field=DecimalField())
CENT = Decimal("0.01")


def _money(value) -> Decimal:
    return Decimal(value or 0).quantize(CENT)


def _key(source: str, source_id: int, category: str, extra: str = "") -> str:
    base = f"{source}:{source_id}:{category}"
    return f"{base}:{extra}" if extra else base


def _audit(ledger: ExpenseLedger, user, action: str, field: str = "", old: str = "", new: str = ""):
    ExpenseAudit.objects.create(
        ledger=ledger, user=user, action=action,
        field=field, old_value=str(old)[:120], new_value=str(new)[:120],
    )


@transaction.atomic
def upsert_ledger(*, source: str, source_id: int, category: str, amount, expense_date,
                  paid_to="", party=None, employee=None, salesperson=None,
                  description="", reference="", payment_status=PaymentStatus.PENDING,
                  payment_date=None, due_date=None, subcategory="", user=None,
                  extra_key="") -> ExpenseLedger | None:
    """Create or update one ledger row. Amount 0 cancels the row. Never deletes."""
    key = _key(source, source_id, category, extra_key)
    amount = _money(amount)
    existing = ExpenseLedger.objects.filter(source_key=key).first()
    if amount == 0:
        if existing and not existing.is_cancelled:
            old = existing.amount
            existing.amount = CENT * 0
            existing.is_cancelled = True
            existing.payment_status = PaymentStatus.CANCELLED
            existing.updated_by = user
            existing.save()
            _audit(existing, user, "cancelled", "amount", old, 0)
        return existing

    cancelled = payment_status == PaymentStatus.CANCELLED
    defaults = {
        "expense_date": expense_date,
        "payment_date": payment_date,
        "due_date": due_date,
        "category": category,
        "subcategory": subcategory or "",
        "cost_group": ExpenseCategory.group(category),
        "amount": amount,
        "paid_to": (paid_to or "")[:160],
        "party": party,
        "employee": employee,
        "salesperson": salesperson,
        "description": (description or "")[:240],
        "reference": (reference or "")[:80],
        "source_type": source,
        "source_id": source_id,
        "payment_status": payment_status,
        "is_cancelled": cancelled,
        "updated_by": user,
    }
    if existing is None:
        defaults["created_by"] = user
        row = ExpenseLedger(source_key=key, **defaults)
        row.save()
        _audit(row, user, "created", "amount", "", amount)
        return row

    tracked = ("amount", "payment_status", "is_cancelled", "expense_date", "payment_date")
    changes = []
    for field in tracked:
        old, new = getattr(existing, field), defaults[field]
        if old != new:
            changes.append((field, old, new))
    for field, value in defaults.items():
        setattr(existing, field, value)
    existing.save()
    for field, old, new in changes:
        action = "cancelled" if field == "is_cancelled" and new else "updated"
        if field == "payment_status":
            action = "status_change"
        elif field == "amount":
            action = "amount_change"
        _audit(existing, user, action, field, old, new)
    return existing


def cancel_source(source: str, source_id: int, user=None):
    for row in ExpenseLedger.objects.filter(source_type=source, source_id=source_id, is_cancelled=False):
        old = row.amount
        row.is_cancelled = True
        row.payment_status = PaymentStatus.CANCELLED
        row.updated_by = user
        row.save(update_fields=["is_cancelled", "payment_status", "updated_by", "updated_at"])
        _audit(row, user, "cancelled", "amount", old, row.amount)


# ------------------------------------------------------------------ purchase


def _charge_category(charge) -> str | None:
    if charge.is_tax_line:
        return None
    acct = getattr(charge, "charge_account", None)
    if acct is not None and acct.is_tax:
        return None
    kind = (getattr(acct, "expense_kind", None) or "").strip()
    if kind == "skip":
        return None
    if kind == ExpenseCategory.FREIGHT:
        return ExpenseCategory.FREIGHT
    if kind == ExpenseCategory.OTHER_PURCHASE:
        return ExpenseCategory.OTHER_PURCHASE
    name = (acct.name if acct is not None else "").lower()
    if "freight" in name or "bilti" in name or "transport" in name:
        return ExpenseCategory.FREIGHT
    return ExpenseCategory.OTHER_PURCHASE


def purchase_expense_breakdown(purchase) -> dict[str, Decimal]:
    """Signed category totals for one purchase voucher. Challans → empty."""
    from .models import Purchase

    if purchase.doc_type == Purchase.DocType.CHALLAN:
        return {}
    sign = Decimal("-1") if purchase.doc_type in Purchase.DEBIT_TYPES else Decimal("1")
    buckets: dict[str, Decimal] = {}

    if purchase.is_amount_only:
        buckets[ExpenseCategory.OTHER_PURCHASE] = _money(purchase.sub_total) * sign
    else:
        material = _money(purchase.sub_total) * sign
        if material:
            buckets[ExpenseCategory.RAW_MATERIAL] = material

    for ch in purchase.charges.select_related("charge_account"):
        cat = _charge_category(ch)
        if not cat:
            continue
        buckets[cat] = buckets.get(cat, Decimal("0")) + _money(ch.signed_amount) * sign

    round_amt = _money(purchase.round_off_amount) * sign
    if round_amt:
        buckets[ExpenseCategory.OTHER_PURCHASE] = buckets.get(
            ExpenseCategory.OTHER_PURCHASE, Decimal("0"),
        ) + round_amt
    return {k: v for k, v in buckets.items() if v != 0}


def sync_purchase_expenses(purchase, user=None):
    from .models import Purchase

    wanted = purchase_expense_breakdown(purchase)
    paid_to = purchase.party.name if purchase.party_id else ""
    status = PaymentStatus.PAID if purchase.is_cash else PaymentStatus.PENDING
    pay_date = purchase.purchase_date if purchase.is_cash else None
    ref = purchase.purchase_no
    desc = purchase.voucher_title
    if purchase.supplier_bill_no:
        desc = f"{desc} {purchase.supplier_bill_no}"

    seen = set()
    for cat, amount in wanted.items():
        seen.add(cat)
        upsert_ledger(
            source=ExpenseSource.PURCHASE, source_id=purchase.pk, category=cat,
            amount=amount, expense_date=purchase.purchase_date,
            paid_to=paid_to, party=purchase.party,
            description=desc, reference=ref,
            payment_status=status, payment_date=pay_date,
            due_date=purchase.due_date, user=user,
        )
    stale = ExpenseLedger.objects.filter(
        source_type=ExpenseSource.PURCHASE, source_id=purchase.pk, is_cancelled=False,
    ).exclude(category__in=seen)
    for row in stale:
        upsert_ledger(
            source=ExpenseSource.PURCHASE, source_id=purchase.pk, category=row.category,
            amount=0, expense_date=purchase.purchase_date, user=user,
        )


def cancel_purchase_expenses(purchase, user=None):
    cancel_source(ExpenseSource.PURCHASE, purchase.pk, user=user)


# ------------------------------------------------------------------ other sources


def _pay_status(obj) -> str:
    if getattr(obj, "payment_status", None) == PaymentStatus.CANCELLED:
        return PaymentStatus.CANCELLED
    return obj.payment_status


def sync_electricity_expense(bill: ElectricityBill, user=None):
    upsert_ledger(
        source=ExpenseSource.ELECTRICITY, source_id=bill.pk,
        category=ExpenseCategory.ELECTRICITY,
        amount=0 if bill.payment_status == PaymentStatus.CANCELLED else bill.bill_amount,
        expense_date=bill.bill_date, payment_date=bill.payment_date, due_date=bill.due_date,
        paid_to=bill.provider, description=bill.description or bill.provider,
        reference=bill.bill_number or bill.bill_no,
        payment_status=_pay_status(bill), user=user,
    )


def sync_salary_expense(entry: SalaryEntry, user=None):
    dihadi = entry.kind == SalaryEntry.Kind.DIHADI
    cat = ExpenseCategory.DIHADI if dihadi else ExpenseCategory.EMPLOYEE_SALARY
    source = ExpenseSource.DIHADI if dihadi else ExpenseSource.SALARY
    cancelled = entry.payment_status == PaymentStatus.CANCELLED
    upsert_ledger(
        source=source, source_id=entry.pk, category=cat,
        amount=0 if cancelled else entry.net_salary,
        expense_date=entry.period_end, payment_date=entry.payment_date, due_date=entry.due_date,
        paid_to=entry.employee.name, employee=entry.employee,
        description=f"{entry.get_kind_display()} {entry.period_start}–{entry.period_end}",
        reference=entry.entry_no, payment_status=_pay_status(entry), user=user,
    )


def sync_commission_expense(entry: CommissionEntry, user=None):
    cancelled = entry.payment_status == PaymentStatus.CANCELLED
    paid_to = entry.salesperson.name
    upsert_ledger(
        source=ExpenseSource.COMMISSION, source_id=entry.pk,
        category=ExpenseCategory.SALES_COMMISSION,
        amount=0 if cancelled else entry.commission_amount,
        expense_date=entry.sale_date, payment_date=entry.payment_date, due_date=entry.due_date,
        paid_to=paid_to, party=entry.customer, salesperson=entry.salesperson,
        description=entry.remarks or f"Commission {entry.salesperson.name}",
        reference=entry.entry_no if not entry.bill_id else (
            entry.bill.bill_no if entry.bill_id else entry.entry_no
        ),
        payment_status=_pay_status(entry), user=user,
    )


def commission_amount_for(ctype, rate, sale_amount, units=None) -> Decimal:
    """Percent of sale, fixed rupees, or rate × units."""
    sale = _money(sale_amount)
    rate = Decimal(rate or 0)
    if ctype == SalesPerson.CommissionType.PERCENT:
        return (sale * rate / Decimal("100")).quantize(CENT)
    if ctype == SalesPerson.CommissionType.PER_UNIT:
        return (Decimal(units or 0) * rate).quantize(CENT)
    return rate.quantize(CENT)


def assign_bill_commission(
    salesperson, bill, *, commission_type="", commission_rate=None,
    commission_amount=None, user=None,
):
    """Link a sales bill to a salesperson and post Sales Person Commission expense."""
    from .models import Bill

    if bill is None:
        raise ValidationError("Pick a sales bill.")
    sale_amount = bill.grand_total or Decimal("0")
    ctype = commission_type or salesperson.commission_type
    if ctype == SalesPerson.CommissionType.PERCENT:
        rate = Decimal(commission_rate if commission_rate not in (None, "") else salesperson.commission_rate or 0)
        amount = commission_amount_for(ctype, rate, sale_amount)
    elif ctype == SalesPerson.CommissionType.FIXED:
        rate = Decimal(commission_rate or 0)
        if commission_amount not in (None, ""):
            amount = _money(commission_amount)
        elif salesperson.commission_type == SalesPerson.CommissionType.FIXED:
            amount = _money(salesperson.commission_rate)
        else:
            amount = Decimal("0")
        if amount <= 0:
            raise ValidationError("Enter a commission amount.")
    else:
        rate = Decimal(commission_rate if commission_rate not in (None, "") else salesperson.commission_rate or 0)
        units = sum((ln.units or 0) for ln in bill.lines.all())
        amount = commission_amount_for(ctype, rate, sale_amount, units)
    entry = CommissionEntry(
        salesperson=salesperson, bill=bill, customer=bill.party,
        sale_date=bill.bill_date, sale_amount=sale_amount,
        commission_type=ctype, commission_rate=rate,
        commission_amount=amount, created_by=user,
    )
    entry.save()
    if bill.salesman != salesperson.name:
        Bill.objects.filter(pk=bill.pk).update(salesman=salesperson.name)
    return entry


def sync_other_expense(entry: OtherExpense, user=None):
    cancelled = entry.payment_status == PaymentStatus.CANCELLED
    cat = entry.category if entry.category in ExpenseCategory.LABELS else ExpenseCategory.OTHER
    upsert_ledger(
        source=ExpenseSource.OTHER, source_id=entry.pk, category=cat,
        amount=0 if cancelled else entry.amount,
        expense_date=entry.expense_date, payment_date=entry.payment_date, due_date=entry.due_date,
        paid_to=entry.paid_to_display, party=entry.party,
        description=entry.detail, reference=entry.reference_no or entry.expense_no,
        payment_status=_pay_status(entry), subcategory=entry.subcategory, user=user,
    )


# ------------------------------------------------------------------ salary calc


@dataclass
class SalaryCalc:
    period: int
    period_start: date
    period_end: date
    due_date: date
    eligible_start: date | None
    eligible_end: date | None
    period_days: int
    eligible_days: int
    unpaid_days: Decimal
    period_share: Decimal
    gross: Decimal
    reason: str = ""


def period_share(monthly_salary, period: int, company=None) -> Decimal:
    """Half of monthly salary per configured period. Override here to change the split."""
    salary = _money(monthly_salary)
    p1 = getattr(company, "salary_p1_share_percent", None)
    if p1 in (None, Decimal("0"), 0):
        return (salary / Decimal("2")).quantize(CENT)
    pct = Decimal(p1)
    share = (salary * pct / Decimal("100")) if int(period) == 1 else (
        salary * (Decimal("100") - pct) / Decimal("100")
    )
    return share.quantize(CENT)


def employment_window(employee: Employee, start: date, end: date) -> tuple[date, date] | None:
    lo = max(start, employee.joining_date)
    hi = end
    if employee.leaving_date:
        hi = min(hi, employee.leaving_date)
    if lo > hi:
        return None
    return lo, hi


def calculate_monthly_salary(employee: Employee, year: int, month: int, period: int,
                             unpaid_days: Decimal = Decimal("0"), company=None) -> SalaryCalc:
    from .models import CompanyProfile

    company = company or CompanyProfile.get()
    start, end, due = salary_period_dates(year, month, period, company)
    period_days = (end - start).days + 1
    window = employment_window(employee, start, end)
    unpaid = Decimal(unpaid_days or 0)
    if window is None:
        return SalaryCalc(
            period=period, period_start=start, period_end=end, due_date=due,
            eligible_start=None, eligible_end=None, period_days=period_days,
            eligible_days=0, unpaid_days=unpaid, period_share=Decimal("0"),
            gross=Decimal("0"), reason="not employed in this period",
        )
    el_start, el_end = window
    eligible = Decimal((el_end - el_start).days + 1) - unpaid
    if eligible < 0:
        eligible = Decimal("0")
    share = period_share(employee.monthly_salary, period, company)
    if period_days <= 0:
        gross = Decimal("0")
    else:
        gross = (share * eligible / Decimal(period_days)).quantize(CENT)
    return SalaryCalc(
        period=period, period_start=start, period_end=end, due_date=due,
        eligible_start=el_start, eligible_end=el_end, period_days=period_days,
        eligible_days=int(eligible), unpaid_days=unpaid, period_share=share,
        gross=gross,
    )


def calculate_dihadi(employee: Employee, days_worked, overtime=Decimal("0"),
                     daily_rate=None) -> Decimal:
    rate = _money(daily_rate if daily_rate is not None else employee.daily_wage)
    days = Decimal(days_worked or 0)
    return (days * rate + _money(overtime)).quantize(CENT)


def generate_period_salaries(year: int, month: int, period: int, user=None) -> list[SalaryEntry]:
    """Create pending monthly salary rows for employees employed in the period."""
    from .models import CompanyProfile

    company = CompanyProfile.get()
    created = []
    for emp in Employee.objects.filter(
        status=Employee.Status.ACTIVE, salary_type=Employee.SalaryType.MONTHLY,
    ).exclude(employment_type=Employee.EmploymentType.DIHADI):
        calc = calculate_monthly_salary(emp, year, month, period, company=company)
        if calc.eligible_days <= 0 or calc.gross <= 0:
            continue
        exists = SalaryEntry.objects.filter(
            employee=emp, period_start=calc.period_start, period_end=calc.period_end,
            kind=SalaryEntry.Kind.MONTHLY,
        ).exclude(payment_status=PaymentStatus.CANCELLED).exists()
        if exists:
            continue
        entry = SalaryEntry(
            employee=emp, kind=SalaryEntry.Kind.MONTHLY, period=period,
            period_start=calc.period_start, period_end=calc.period_end,
            due_date=calc.due_date, days_worked=calc.eligible_days,
            gross_salary=calc.gross, created_by=user,
        )
        entry.save()
        created.append(entry)
    return created


# ------------------------------------------------------------------ queries


def active_ledger():
    return ExpenseLedger.objects.filter(is_cancelled=False)


def apply_date_basis(qs, date_from, date_to, basis="expense"):
    field = "payment_date" if basis == "payment" else "expense_date"
    if basis == "payment":
        qs = qs.filter(payment_date__isnull=False)
    if date_from:
        qs = qs.filter(**{f"{field}__gte": date_from})
    if date_to:
        qs = qs.filter(**{f"{field}__lte": date_to})
    return qs


def filter_ledger(qs, *, category="", source="", status="", paid_to="",
                  employee_id="", salesperson_id="", party_id="",
                  group="", q=""):
    if category:
        qs = qs.filter(category=category)
    if source:
        qs = qs.filter(source_type=source)
    if paid_to:
        qs = qs.filter(paid_to__icontains=paid_to)
    if employee_id:
        qs = qs.filter(employee_id=employee_id)
    if salesperson_id:
        qs = qs.filter(salesperson_id=salesperson_id)
    if party_id:
        qs = qs.filter(party_id=party_id)
    if group == "purchase":
        qs = qs.filter(cost_group="purchase")
    elif group == "operating":
        qs = qs.filter(cost_group="operating")
    if status == PaymentStatus.OVERDUE:
        today = timezone.localdate()
        qs = qs.filter(
            due_date__lt=today,
        ).exclude(payment_status__in=[PaymentStatus.PAID, PaymentStatus.CANCELLED])
    elif status:
        qs = qs.filter(payment_status=status)
    if q:
        qs = qs.filter(
            Q(description__icontains=q) | Q(reference__icontains=q)
            | Q(paid_to__icontains=q) | Q(expense_no__icontains=q)
            | Q(subcategory__icontains=q)
        )
    return qs


def sum_amount(qs) -> Decimal:
    return _money(qs.aggregate(t=Coalesce(Sum("amount"), DEC0))["t"])


def category_totals(qs) -> dict[str, Decimal]:
    rows = qs.values("category").annotate(t=Coalesce(Sum("amount"), DEC0)).order_by()
    return {r["category"]: _money(r["t"]) for r in rows}


def monthly_totals(qs, field="expense_date", months=12) -> dict:
    today = timezone.localdate()
    start = (today.replace(day=1) - timedelta(days=365)).replace(day=1)
    rows = (
        qs.filter(**{f"{field}__gte": start})
        .annotate(m=TruncMonth(field))
        .values("m")
        .annotate(total=Coalesce(Sum("amount"), DEC0))
        .order_by("m")
    )
    return {
        "labels": [r["m"].strftime("%b %y") for r in rows if r["m"]],
        "values": [float(r["total"] or 0) for r in rows if r["m"]],
    }


def dashboard_kpis(today=None) -> dict:
    today = today or timezone.localdate()
    month_start = today.replace(day=1)
    year_start = date(today.year, 1, 1)
    base = active_ledger()
    month_qs = base.filter(expense_date__gte=month_start, expense_date__lte=today)
    cats = category_totals(month_qs)
    pending = base.filter(
        payment_status__in=[PaymentStatus.PENDING, PaymentStatus.PARTIALLY_PAID],
    )
    overdue = base.filter(due_date__lt=today).exclude(
        payment_status__in=[PaymentStatus.PAID, PaymentStatus.CANCELLED],
    )

    def cat(code):
        return cats.get(code, Decimal("0"))

    return {
        "today": today,
        "month_start": month_start,
        "total_month": sum_amount(month_qs),
        "total_today": sum_amount(base.filter(expense_date=today)),
        "total_year": sum_amount(base.filter(expense_date__gte=year_start, expense_date__lte=today)),
        "pending": sum_amount(pending),
        "pending_n": pending.count(),
        "overdue": sum_amount(overdue),
        "overdue_n": overdue.count(),
        "raw_material": cat(ExpenseCategory.RAW_MATERIAL),
        "freight": cat(ExpenseCategory.FREIGHT),
        "electricity": cat(ExpenseCategory.ELECTRICITY),
        "salary": cat(ExpenseCategory.EMPLOYEE_SALARY),
        "dihadi": cat(ExpenseCategory.DIHADI),
        "commission": cat(ExpenseCategory.SALES_COMMISSION),
        "other_purchase": cat(ExpenseCategory.OTHER_PURCHASE),
        "other_operating": cat(ExpenseCategory.OTHER_OPERATING) + cat(ExpenseCategory.OTHER),
        "purchase_costs": sum_amount(month_qs.filter(cost_group="purchase")),
        "operating_costs": sum_amount(month_qs.filter(cost_group="operating")),
        "categories": cats,
    }


def salary_dashboard(today=None) -> dict:
    today = today or timezone.localdate()
    week_end = today + timedelta(days=7)
    month_start = today.replace(day=1)
    last = monthrange(today.year, today.month)[1]
    month_end = date(today.year, today.month, last)
    open_qs = SalaryEntry.objects.exclude(payment_status=PaymentStatus.CANCELLED)
    pending = open_qs.filter(
        payment_status__in=[PaymentStatus.PENDING, PaymentStatus.PARTIALLY_PAID],
    )
    paid_month = open_qs.filter(
        payment_status=PaymentStatus.PAID,
        payment_date__gte=month_start, payment_date__lte=month_end,
    )
    ledger_month = active_ledger().filter(
        expense_date__gte=month_start, expense_date__lte=month_end,
        category__in=[ExpenseCategory.EMPLOYEE_SALARY, ExpenseCategory.DIHADI],
    )
    recent_left = Employee.objects.filter(
        status=Employee.Status.LEFT, leaving_date__gte=today - timedelta(days=60),
    )
    return {
        "today": today,
        "due_today": pending.filter(due_date=today),
        "due_week": pending.filter(due_date__gt=today, due_date__lte=week_end),
        "pending": pending,
        "overdue": pending.filter(due_date__lt=today),
        "upcoming": pending.filter(due_date__gt=today),
        "paid_month_n": paid_month.count(),
        "paid_month_amt": _money(paid_month.aggregate(t=Coalesce(Sum("net_salary"), DEC0))["t"]),
        "salary_month": sum_amount(ledger_month.filter(category=ExpenseCategory.EMPLOYEE_SALARY)),
        "dihadi_month": sum_amount(ledger_month.filter(category=ExpenseCategory.DIHADI)),
        "active_n": Employee.objects.filter(status=Employee.Status.ACTIVE).count(),
        "recent_left": recent_left,
        "recent_left_n": recent_left.count(),
    }


# ------------------------------------------------------------------ reminders (no spam)


def _already(kind: str, title: str, since: date) -> bool:
    from .models import AppNotification

    return AppNotification.objects.filter(
        kind=kind, title=title, created_at__date__gte=since,
    ).exists()


def run_expense_reminders(today=None) -> dict:
    """Daily digest. One upcoming / due / overdue notice per bill; salary is aggregated."""
    from .models import AppNotification, CompanyProfile
    from .notify import push

    today = today or timezone.localdate()
    company = CompanyProfile.get()
    elec_days = company.electricity_reminder_days or 3
    sal_days = company.salary_reminder_days or 2
    stats = {"electricity": 0, "salary": 0}

    open_bills = ElectricityBill.objects.exclude(
        payment_status__in=[PaymentStatus.PAID, PaymentStatus.CANCELLED],
    )
    upcoming_on = today + timedelta(days=elec_days)
    for bill in open_bills.filter(due_date=upcoming_on, reminder_upcoming_on__isnull=True):
        push(
            "electricity",
            "Upcoming electricity bill",
            f"{bill.provider or 'Electricity'} {bill.bill_number or bill.bill_no} "
            f"₹{bill.bill_amount} due {bill.due_date:%d/%m/%Y}.",
            "default",
            link=reverse("electricity-edit", args=[bill.pk]),
        )
        bill.reminder_upcoming_on = today
        bill.save(update_fields=["reminder_upcoming_on"])
        stats["electricity"] += 1

    for bill in open_bills.filter(due_date=today, reminder_due_on__isnull=True):
        push(
            "electricity",
            "Electricity bill due today",
            f"{bill.provider or 'Electricity'} {bill.bill_number or bill.bill_no} "
            f"₹{bill.bill_amount} is due today.",
            "high",
            link=reverse("electricity-edit", args=[bill.pk]),
        )
        bill.reminder_due_on = today
        bill.save(update_fields=["reminder_due_on"])
        stats["electricity"] += 1

    for bill in open_bills.filter(due_date__lt=today, reminder_overdue_on__isnull=True):
        push(
            "electricity",
            "Electricity bill overdue",
            f"{bill.provider or 'Electricity'} {bill.bill_number or bill.bill_no} "
            f"₹{bill.bill_amount} was due {bill.due_date:%d/%m/%Y}.",
            "high",
            link=reverse("electricity-edit", args=[bill.pk]),
        )
        bill.reminder_overdue_on = today
        bill.save(update_fields=["reminder_overdue_on"])
        stats["electricity"] += 1

    pending = SalaryEntry.objects.filter(
        payment_status__in=[PaymentStatus.PENDING, PaymentStatus.PARTIALLY_PAID],
    )
    n_up = pending.filter(due_date=today + timedelta(days=sal_days)).count()
    n_due = pending.filter(due_date=today).count()
    n_over = pending.filter(due_date__lt=today).count()
    n_pend = pending.count()
    salary_url = reverse("salary-dashboard")

    if n_up and not _already("salary", f"Salary for {n_up} employees is due in {sal_days} days.", today):
        push(
            "salary",
            f"Salary for {n_up} employees is due in {sal_days} days.",
            "Open the salary screen to review and pay.",
            "default", link=salary_url,
        )
        stats["salary"] += 1
    if n_due and not _already("salary", f"Salary payment is due today for {n_due} employees.", today):
        push(
            "salary",
            f"Salary payment is due today for {n_due} employees.",
            "Open the salary screen to mark paid.",
            "high", link=salary_url,
        )
        stats["salary"] += 1
    if n_over and not _already("salary", f"{n_over} salary payments are overdue.", today):
        push(
            "salary",
            f"{n_over} salary payments are overdue.",
            "Open pending salary and settle overdue entries.",
            "high", link=salary_url,
        )
        stats["salary"] += 1
    elif n_pend and not n_due and not n_over:
        title = f"{n_pend} salary payments are still pending."
        if not _already("salary", title, today):
            # Pending digest at most once per day when nothing is due/overdue.
            existing_today = AppNotification.objects.filter(kind="salary", created_at__date=today).exists()
            if not existing_today:
                push("salary", title, "Review the salary dashboard.", "low", link=salary_url)
                stats["salary"] += 1
    return stats
