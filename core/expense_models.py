"""Expense, employee, salary, electricity, sales-person and commission records.

Financial rows are cancelled, never deleted. Purchase freight/material flow
into ExpenseLedger via core.expense.sync_purchase_expenses — do not re-enter.
"""

from calendar import monthrange
from datetime import date
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Q
from django.utils import timezone


def next_series_no(model, field: str, prefix: str, *, dated: bool = True, width: int = 4) -> str:
    """PUR-style serial: PREFIX + optional yymm + zero-padded sequence."""
    if dated:
        series = f"{prefix}{timezone.localdate():%y%m}"
    else:
        series = prefix
    last = (
        model.objects.filter(**{f"{field}__startswith": series})
        .order_by(f"-{field}")
        .values_list(field, flat=True)
        .first()
    )
    seq = int(str(last)[len(series):] or 0) + 1 if last else 1
    return f"{series}{seq:0{width}d}"


class PaymentStatus(models.TextChoices):
    PENDING = "pending", "Pending"
    PARTIALLY_PAID = "partially_paid", "Partially Paid"
    PAID = "paid", "Paid"
    OVERDUE = "overdue", "Overdue"
    CANCELLED = "cancelled", "Cancelled"


class PaymentMethod(models.TextChoices):
    CASH = "cash", "Cash"
    BANK = "bank", "Bank"
    UPI = "upi", "UPI"
    CHEQUE = "cheque", "Cheque"
    NEFT = "neft", "NEFT/RTGS"
    OTHER = "other", "Other"


class ExpenseCategory:
    """Canonical category codes. Extra codes may be stored; labels fall back to the code."""

    RAW_MATERIAL = "raw_material"
    ELECTRICITY = "electricity"
    EMPLOYEE_SALARY = "employee_salary"
    DIHADI = "dihadi"
    SALES_COMMISSION = "sales_commission"
    FREIGHT = "freight"
    OTHER_PURCHASE = "other_purchase"
    OTHER_OPERATING = "other_operating"
    OTHER = "other"

    PURCHASE = frozenset({RAW_MATERIAL, FREIGHT, OTHER_PURCHASE})
    OPERATING = frozenset({
        ELECTRICITY, EMPLOYEE_SALARY, DIHADI, SALES_COMMISSION, OTHER_OPERATING, OTHER,
    })
    MANUAL = frozenset({OTHER_OPERATING, OTHER})

    LABELS = {
        RAW_MATERIAL: "Raw Material / Purchase Cost",
        ELECTRICITY: "Electricity",
        EMPLOYEE_SALARY: "Employee Salary",
        DIHADI: "Dihadi / Daily Wage",
        SALES_COMMISSION: "Sales Person Commission",
        FREIGHT: "Freight",
        OTHER_PURCHASE: "Other Purchase Expenses",
        OTHER_OPERATING: "Other Operating Expenses",
        OTHER: "Other Expenses",
    }
    CHOICES = tuple(LABELS.items())

    @classmethod
    def label(cls, code: str) -> str:
        return cls.LABELS.get(code, code.replace("_", " ").title())

    @classmethod
    def group(cls, code: str) -> str:
        return "purchase" if code in cls.PURCHASE else "operating"


class ExpenseSource(models.TextChoices):
    PURCHASE = "purchase", "Purchase Bill"
    ELECTRICITY = "electricity", "Electricity Bill"
    SALARY = "salary", "Salary Entry"
    DIHADI = "dihadi", "Salary / Wage Entry"
    COMMISSION = "commission", "Commission Entry"
    OTHER = "other", "Other Expense"


# ------------------------------------------------------------------ employees


class Employee(models.Model):
    """Staff master. Leaving marks status Left — rows are never deleted."""

    class EmploymentType(models.TextChoices):
        PERMANENT = "permanent", "Permanent"
        TEMPORARY = "temporary", "Temporary"
        DIHADI = "dihadi", "Dihadi / Daily Wage"

    class SalaryType(models.TextChoices):
        MONTHLY = "monthly", "Monthly"
        DAILY = "daily", "Daily"

    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        INACTIVE = "inactive", "Inactive"
        LEFT = "left", "Left"

    employee_no = models.CharField(max_length=20, unique=True, blank=True)
    name = models.CharField(max_length=120)
    designation = models.CharField(max_length=80, blank=True)
    mobile = models.CharField(max_length=30, blank=True)
    joining_date = models.DateField(default=timezone.localdate)
    employment_type = models.CharField(
        max_length=12, choices=EmploymentType.choices, default=EmploymentType.PERMANENT,
    )
    salary_type = models.CharField(
        max_length=10, choices=SalaryType.choices, default=SalaryType.MONTHLY,
    )
    monthly_salary = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0"))
    daily_wage = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0"))
    status = models.CharField(
        max_length=10, choices=Status.choices, default=Status.ACTIVE, db_index=True,
    )
    leaving_date = models.DateField(null=True, blank=True)
    leaving_reason = models.CharField(max_length=200, blank=True)
    bank_name = models.CharField(max_length=120, blank=True)
    bank_account = models.CharField(max_length=40, blank=True)
    ifsc = models.CharField(max_length=20, blank=True)
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return f"{self.name} ({self.employee_no})"

    def save(self, *args, **kwargs):
        if not self.employee_no:
            self.employee_no = next_series_no(Employee, "employee_no", "EMP", dated=False, width=4)
        if self.employment_type == self.EmploymentType.DIHADI:
            self.salary_type = self.SalaryType.DAILY
        super().save(*args, **kwargs)

    def clean(self):
        if self.employment_type == self.EmploymentType.DIHADI:
            if (self.daily_wage or Decimal("0")) <= 0:
                raise ValidationError({"daily_wage": "Dihadi employees need a daily wage."})
        elif self.salary_type == self.SalaryType.MONTHLY:
            if (self.monthly_salary or Decimal("0")) <= 0 and self.status == self.Status.ACTIVE:
                raise ValidationError({"monthly_salary": "Monthly employees need a salary."})
        if self.status == self.Status.LEFT and not self.leaving_date:
            raise ValidationError({"leaving_date": "Leaving date is required when status is Left."})
        if self.leaving_date and self.leaving_date < self.joining_date:
            raise ValidationError({"leaving_date": "Leaving date cannot be before joining date."})

    def delete(self, *args, **kwargs):
        raise ValidationError("Employees are never deleted. Mark them Left to stop future salary.")

    @property
    def is_dihadi(self) -> bool:
        return (
            self.employment_type == self.EmploymentType.DIHADI
            or self.salary_type == self.SalaryType.DAILY
        )

    def employed_on(self, day: date) -> bool:
        if day < self.joining_date:
            return False
        if self.leaving_date and day > self.leaving_date:
            return False
        return True

    def mark_left(self, leaving_date, reason=""):
        self.status = self.Status.LEFT
        self.leaving_date = leaving_date
        self.leaving_reason = reason or self.leaving_reason
        self.save(update_fields=["status", "leaving_date", "leaving_reason", "updated_at"])


class SalaryEntry(models.Model):
    """One salary or dihadi wage payment for one employee and one period."""

    class Kind(models.TextChoices):
        MONTHLY = "monthly", "Monthly salary"
        DIHADI = "dihadi", "Dihadi / daily wage"

    class Period(models.IntegerChoices):
        FIRST = 1, "Period 1 (1st–15th)"
        SECOND = 2, "Period 2 (16th–end)"

    entry_no = models.CharField(max_length=20, unique=True, blank=True)
    employee = models.ForeignKey(
        Employee, on_delete=models.PROTECT, related_name="salary_entries",
    )
    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.MONTHLY, db_index=True)
    period = models.PositiveSmallIntegerField(choices=Period.choices, default=Period.FIRST)
    period_start = models.DateField()
    period_end = models.DateField()
    due_date = models.DateField()
    payment_date = models.DateField(null=True, blank=True)
    days_worked = models.DecimalField(
        max_digits=6, decimal_places=2, default=Decimal("0"),
        help_text="Dihadi: days worked in the period. Monthly: eligible days (informational).",
    )
    unpaid_days = models.DecimalField(max_digits=6, decimal_places=2, default=Decimal("0"))
    daily_rate = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0"))
    overtime_amount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0"))
    gross_salary = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0"))
    deductions = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0"))
    advance = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0"))
    other_adjustments = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0"))
    net_salary = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0"))
    amount_paid = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0"))
    payment_status = models.CharField(
        max_length=16, choices=PaymentStatus.choices, default=PaymentStatus.PENDING, db_index=True,
    )
    payment_method = models.CharField(
        max_length=10, choices=PaymentMethod.choices, default=PaymentMethod.CASH, blank=True,
    )
    remarks = models.TextField(blank=True)
    is_final_settlement = models.BooleanField(default=False)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="salary_entries_created",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-period_start", "-id"]
        indexes = [
            models.Index(fields=["employee", "period_start"]),
            models.Index(fields=["payment_status", "due_date"]),
            models.Index(fields=["kind", "period_start"]),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["employee", "period_start", "period_end", "kind"],
                condition=~Q(payment_status=PaymentStatus.CANCELLED),
                name="salary_one_open_period",
            ),
        ]

    def __str__(self):
        return f"{self.entry_no} {self.employee.name} {self.period_start}–{self.period_end}"

    def save(self, *args, **kwargs):
        self.net_salary = self.compute_net()
        if not self.entry_no:
            prefix = "WAG" if self.kind == self.Kind.DIHADI else "SAL"
            self.entry_no = next_series_no(SalaryEntry, "entry_no", prefix)
        if self.payment_status != PaymentStatus.CANCELLED:
            self.payment_status = self._status_from_amounts()
        super().save(*args, **kwargs)
        from .expense import sync_salary_expense
        sync_salary_expense(self)

    def compute_net(self) -> Decimal:
        net = (
            (self.gross_salary or Decimal("0"))
            - (self.deductions or Decimal("0"))
            - (self.advance or Decimal("0"))
            + (self.other_adjustments or Decimal("0"))
        )
        return net.quantize(Decimal("0.01"))

    def _status_from_amounts(self) -> str:
        net = self.compute_net()
        paid = self.amount_paid or Decimal("0")
        if net <= 0 and paid <= 0:
            return PaymentStatus.PENDING
        if paid <= 0:
            return PaymentStatus.PENDING
        if paid + Decimal("0.009") >= net:
            return PaymentStatus.PAID
        return PaymentStatus.PARTIALLY_PAID

    def display_status(self, today=None) -> str:
        today = today or timezone.localdate()
        if self.payment_status in (PaymentStatus.PAID, PaymentStatus.CANCELLED, PaymentStatus.PARTIALLY_PAID):
            if (
                self.payment_status == PaymentStatus.PARTIALLY_PAID
                and self.due_date
                and self.due_date < today
            ):
                return PaymentStatus.OVERDUE
            return self.payment_status
        if self.due_date and self.due_date < today:
            return PaymentStatus.OVERDUE
        if self.due_date == today:
            return "due"
        return "upcoming"

    def display_status_label(self, today=None) -> str:
        code = self.display_status(today)
        labels = {
            "upcoming": "Upcoming",
            "due": "Due",
            PaymentStatus.OVERDUE: "Overdue",
            PaymentStatus.PENDING: "Pending",
            PaymentStatus.PARTIALLY_PAID: "Partially Paid",
            PaymentStatus.PAID: "Paid",
            PaymentStatus.CANCELLED: "Cancelled",
        }
        return labels.get(code, code)

    def cancel(self, user=None):
        self.payment_status = PaymentStatus.CANCELLED
        self.save(update_fields=[
            "payment_status", "net_salary", "updated_at",
        ])
        from .expense import sync_salary_expense
        sync_salary_expense(self, user=user)

    def mark_paid(self, payment_date=None, amount=None, method=None):
        self.payment_date = payment_date or timezone.localdate()
        self.amount_paid = self.net_salary if amount is None else Decimal(amount)
        if method:
            self.payment_method = method
        self.save()


# ------------------------------------------------------------------ electricity


class ElectricityBill(models.Model):
    bill_no = models.CharField(max_length=20, unique=True, blank=True)
    bill_date = models.DateField(default=timezone.localdate)
    bill_number = models.CharField(max_length=40, blank=True, verbose_name="Provider bill no.")
    bill_amount = models.DecimalField(max_digits=14, decimal_places=2)
    due_date = models.DateField()
    payment_date = models.DateField(null=True, blank=True)
    amount_paid = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0"))
    payment_status = models.CharField(
        max_length=16, choices=PaymentStatus.choices, default=PaymentStatus.PENDING, db_index=True,
    )
    payment_method = models.CharField(
        max_length=10, choices=PaymentMethod.choices, default=PaymentMethod.BANK, blank=True,
    )
    provider = models.CharField(max_length=120, blank=True, verbose_name="Electricity provider")
    description = models.TextField(blank=True)
    reminder_upcoming_on = models.DateField(null=True, blank=True)
    reminder_due_on = models.DateField(null=True, blank=True)
    reminder_overdue_on = models.DateField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="electricity_bills_created",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-bill_date", "-id"]
        indexes = [
            models.Index(fields=["payment_status", "due_date"]),
            models.Index(fields=["bill_date"]),
        ]

    def __str__(self):
        return f"{self.bill_no} ₹{self.bill_amount}"

    def save(self, *args, **kwargs):
        if not self.bill_no:
            self.bill_no = next_series_no(ElectricityBill, "bill_no", "ELB")
        if self.payment_status != PaymentStatus.CANCELLED:
            self.payment_status = self._status_from_amounts()
        super().save(*args, **kwargs)
        from .expense import sync_electricity_expense
        sync_electricity_expense(self)

    def _status_from_amounts(self) -> str:
        paid = self.amount_paid or Decimal("0")
        amt = self.bill_amount or Decimal("0")
        if paid <= 0:
            return PaymentStatus.PENDING
        if paid + Decimal("0.009") >= amt:
            return PaymentStatus.PAID
        return PaymentStatus.PARTIALLY_PAID

    def display_status(self, today=None) -> str:
        today = today or timezone.localdate()
        if self.payment_status in (PaymentStatus.PAID, PaymentStatus.CANCELLED):
            return self.payment_status
        if self.due_date and self.due_date < today:
            return PaymentStatus.OVERDUE
        return self.payment_status

    def cancel(self, user=None):
        self.payment_status = PaymentStatus.CANCELLED
        self.save(update_fields=["payment_status", "updated_at"])
        from .expense import sync_electricity_expense
        sync_electricity_expense(self, user=user)

    def mark_paid(self, payment_date=None, amount=None):
        self.payment_date = payment_date or timezone.localdate()
        self.amount_paid = self.bill_amount if amount is None else Decimal(amount)
        self.save()


# ------------------------------------------------------------------ sales persons


class SalesPerson(models.Model):
    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        INACTIVE = "inactive", "Inactive"
        LEFT = "left", "Left"

    class CommissionType(models.TextChoices):
        PERCENT = "percent", "Percentage of sale"
        FIXED = "fixed", "Fixed amount"
        PER_UNIT = "per_unit", "Per unit"

    salesperson_no = models.CharField(max_length=20, unique=True, blank=True)
    name = models.CharField(max_length=120)
    area = models.CharField(max_length=80, blank=True)
    mobile = models.CharField(max_length=30, blank=True)
    email = models.EmailField(blank=True)
    joining_date = models.DateField(default=timezone.localdate)
    status = models.CharField(
        max_length=10, choices=Status.choices, default=Status.ACTIVE, db_index=True,
    )
    commission_type = models.CharField(
        max_length=10, choices=CommissionType.choices, default=CommissionType.PERCENT,
    )
    commission_rate = models.DecimalField(
        max_digits=10, decimal_places=4, default=Decimal("0"),
        help_text="Percent, rupees, or rupees per unit depending on type.",
    )
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]
        verbose_name = "sales person"

    def __str__(self):
        return f"{self.name} ({self.salesperson_no})"

    def save(self, *args, **kwargs):
        if not self.salesperson_no:
            self.salesperson_no = next_series_no(
                SalesPerson, "salesperson_no", "SP", dated=False, width=4,
            )
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("Sales persons are never deleted. Mark them Left.")

    def compute_commission(self, sale_amount, units=None) -> Decimal:
        amt = Decimal(sale_amount or 0)
        rate = self.commission_rate or Decimal("0")
        if self.commission_type == self.CommissionType.PERCENT:
            return (amt * rate / Decimal("100")).quantize(Decimal("0.01"))
        if self.commission_type == self.CommissionType.PER_UNIT:
            qty = Decimal(units or 0)
            return (qty * rate).quantize(Decimal("0.01"))
        return rate.quantize(Decimal("0.01"))


class CommissionEntry(models.Model):
    entry_no = models.CharField(max_length=20, unique=True, blank=True)
    salesperson = models.ForeignKey(
        SalesPerson, on_delete=models.PROTECT, related_name="commissions",
    )
    bill = models.ForeignKey(
        "core.Bill", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="commission_entries",
    )
    customer = models.ForeignKey(
        "core.Party", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="commission_entries",
    )
    sale_date = models.DateField(default=timezone.localdate)
    sale_amount = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0"))
    sale_units = models.DecimalField(max_digits=12, decimal_places=3, default=Decimal("0"))
    commission_type = models.CharField(
        max_length=10, choices=SalesPerson.CommissionType.choices,
        default=SalesPerson.CommissionType.PERCENT,
    )
    commission_rate = models.DecimalField(max_digits=10, decimal_places=4, default=Decimal("0"))
    commission_amount = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0"))
    due_date = models.DateField(null=True, blank=True)
    payment_date = models.DateField(null=True, blank=True)
    amount_paid = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0"))
    payment_status = models.CharField(
        max_length=16, choices=PaymentStatus.choices, default=PaymentStatus.PENDING, db_index=True,
    )
    payment_method = models.CharField(
        max_length=10, choices=PaymentMethod.choices, default=PaymentMethod.CASH, blank=True,
    )
    remarks = models.TextField(blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="commission_entries_created",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-sale_date", "-id"]
        indexes = [
            models.Index(fields=["salesperson", "sale_date"]),
            models.Index(fields=["payment_status"]),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["salesperson", "bill"],
                condition=Q(bill__isnull=False) & ~Q(payment_status=PaymentStatus.CANCELLED),
                name="commission_one_per_sale",
            ),
        ]

    def __str__(self):
        return f"{self.entry_no} {self.salesperson.name} ₹{self.commission_amount}"

    def save(self, *args, **kwargs):
        if not self.entry_no:
            self.entry_no = next_series_no(CommissionEntry, "entry_no", "COM")
        if self.payment_status != PaymentStatus.CANCELLED:
            self.payment_status = self._status_from_amounts()
        super().save(*args, **kwargs)
        from .expense import sync_commission_expense
        sync_commission_expense(self)
        if (
            self.bill_id and self.salesperson_id
            and self.payment_status != PaymentStatus.CANCELLED
        ):
            from .models import Bill
            Bill.objects.filter(pk=self.bill_id).update(salesman=self.salesperson.name)

    def _status_from_amounts(self) -> str:
        paid = self.amount_paid or Decimal("0")
        amt = self.commission_amount or Decimal("0")
        if paid <= 0:
            return PaymentStatus.PENDING
        if paid + Decimal("0.009") >= amt:
            return PaymentStatus.PAID
        return PaymentStatus.PARTIALLY_PAID

    def display_status(self, today=None) -> str:
        today = today or timezone.localdate()
        if self.payment_status in (PaymentStatus.PAID, PaymentStatus.CANCELLED):
            return self.payment_status
        if self.due_date and self.due_date < today:
            return PaymentStatus.OVERDUE
        return self.payment_status

    def cancel(self, user=None):
        self.payment_status = PaymentStatus.CANCELLED
        self.save(update_fields=["payment_status", "updated_at"])
        from .expense import sync_commission_expense
        sync_commission_expense(self, user=user)

    def mark_paid(self, payment_date=None, amount=None):
        self.payment_date = payment_date or timezone.localdate()
        self.amount_paid = self.commission_amount if amount is None else Decimal(amount)
        self.save()


# ------------------------------------------------------------------ other expenses


class OtherExpense(models.Model):
    expense_no = models.CharField(max_length=20, unique=True, blank=True)
    category = models.CharField(max_length=32, default=ExpenseCategory.OTHER_OPERATING)
    subcategory = models.CharField(max_length=80, blank=True)
    detail = models.CharField(max_length=200, verbose_name="Expense detail")
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    expense_date = models.DateField(default=timezone.localdate)
    payment_date = models.DateField(null=True, blank=True)
    due_date = models.DateField(null=True, blank=True)
    paid_to_name = models.CharField(max_length=160, blank=True, verbose_name="Paid to")
    party = models.ForeignKey(
        "core.Party", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="other_expenses",
        help_text="Supplier / customer / contact when the payee already exists.",
    )
    amount_paid = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0"))
    payment_method = models.CharField(
        max_length=10, choices=PaymentMethod.choices, default=PaymentMethod.CASH, blank=True,
    )
    reference_no = models.CharField(max_length=60, blank=True)
    description = models.TextField(blank=True)
    attachment = models.FileField(upload_to="expense_bills/%Y/%m/", blank=True)
    payment_status = models.CharField(
        max_length=16, choices=PaymentStatus.choices, default=PaymentStatus.PENDING, db_index=True,
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="other_expenses_created",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-expense_date", "-id"]
        indexes = [
            models.Index(fields=["category", "expense_date"]),
            models.Index(fields=["payment_status"]),
        ]

    def __str__(self):
        return f"{self.expense_no} {self.detail} ₹{self.amount}"

    def save(self, *args, **kwargs):
        if not self.expense_no:
            self.expense_no = next_series_no(OtherExpense, "expense_no", "OEX")
        if self.party_id and not self.paid_to_name:
            self.paid_to_name = self.party.name
        if self.payment_status != PaymentStatus.CANCELLED:
            self.payment_status = self._status_from_amounts()
        super().save(*args, **kwargs)
        from .expense import sync_other_expense
        sync_other_expense(self)

    def _status_from_amounts(self) -> str:
        paid = self.amount_paid or Decimal("0")
        amt = self.amount or Decimal("0")
        if paid <= 0:
            return PaymentStatus.PENDING
        if paid + Decimal("0.009") >= amt:
            return PaymentStatus.PAID
        return PaymentStatus.PARTIALLY_PAID

    def display_status(self, today=None) -> str:
        today = today or timezone.localdate()
        if self.payment_status in (PaymentStatus.PAID, PaymentStatus.CANCELLED):
            return self.payment_status
        if self.due_date and self.due_date < today:
            return PaymentStatus.OVERDUE
        return self.payment_status

    @property
    def paid_to_display(self) -> str:
        if self.party_id:
            return self.party.name
        return self.paid_to_name

    def cancel(self, user=None):
        self.payment_status = PaymentStatus.CANCELLED
        self.save(update_fields=["payment_status", "updated_at"])
        from .expense import sync_other_expense
        sync_other_expense(self, user=user)


# ------------------------------------------------------------------ unified ledger


class ExpenseLedger(models.Model):
    """One reporting row per source+category. Unique source_key blocks duplicates."""

    expense_no = models.CharField(max_length=20, unique=True, blank=True)
    expense_date = models.DateField(db_index=True)
    payment_date = models.DateField(null=True, blank=True, db_index=True)
    due_date = models.DateField(null=True, blank=True)
    category = models.CharField(max_length=32, db_index=True)
    subcategory = models.CharField(max_length=80, blank=True)
    cost_group = models.CharField(max_length=12, db_index=True, default="operating")
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    paid_to = models.CharField(max_length=160, blank=True)
    party = models.ForeignKey(
        "core.Party", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="expense_ledger",
    )
    employee = models.ForeignKey(
        Employee, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="expense_ledger",
    )
    salesperson = models.ForeignKey(
        SalesPerson, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="expense_ledger",
    )
    description = models.CharField(max_length=240, blank=True)
    reference = models.CharField(max_length=80, blank=True)
    source_type = models.CharField(max_length=16, choices=ExpenseSource.choices, db_index=True)
    source_id = models.PositiveIntegerField()
    source_key = models.CharField(max_length=80, unique=True)
    payment_status = models.CharField(
        max_length=16, choices=PaymentStatus.choices, default=PaymentStatus.PENDING, db_index=True,
    )
    is_cancelled = models.BooleanField(default=False, db_index=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="expense_ledger_created",
    )
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="expense_ledger_updated",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-expense_date", "-id"]
        indexes = [
            models.Index(fields=["source_type", "source_id"]),
            models.Index(fields=["category", "expense_date"]),
            models.Index(fields=["cost_group", "expense_date"]),
            models.Index(fields=["payment_status", "expense_date"]),
            models.Index(fields=["employee", "expense_date"]),
            models.Index(fields=["salesperson", "expense_date"]),
        ]

    def __str__(self):
        return f"{self.expense_no} {self.category} ₹{self.amount}"

    def save(self, *args, **kwargs):
        if not self.expense_no:
            self.expense_no = next_series_no(ExpenseLedger, "expense_no", "EXP")
        if not self.cost_group:
            self.cost_group = ExpenseCategory.group(self.category)
        super().save(*args, **kwargs)

    @property
    def category_label(self) -> str:
        return ExpenseCategory.label(self.category)

    def display_status(self, today=None) -> str:
        today = today or timezone.localdate()
        if self.is_cancelled:
            return PaymentStatus.CANCELLED
        if self.payment_status in (PaymentStatus.PAID, PaymentStatus.CANCELLED):
            return self.payment_status
        if self.due_date and self.due_date < today and self.payment_status != PaymentStatus.PAID:
            return PaymentStatus.OVERDUE
        return self.payment_status

    def source_url(self) -> str:
        from django.urls import reverse
        try:
            if self.source_type == ExpenseSource.PURCHASE:
                return reverse("purchase-edit", args=[self.source_id])
            if self.source_type == ExpenseSource.ELECTRICITY:
                return reverse("electricity-edit", args=[self.source_id])
            if self.source_type in (ExpenseSource.SALARY, ExpenseSource.DIHADI):
                return reverse("salary-edit", args=[self.source_id])
            if self.source_type == ExpenseSource.COMMISSION:
                return reverse("commission-edit", args=[self.source_id])
            if self.source_type == ExpenseSource.OTHER:
                return reverse("other-expense-edit", args=[self.source_id])
        except Exception:
            return ""
        return ""


class ExpenseAudit(models.Model):
    ledger = models.ForeignKey(ExpenseLedger, on_delete=models.CASCADE, related_name="audits")
    action = models.CharField(max_length=24)
    field = models.CharField(max_length=40, blank=True)
    old_value = models.CharField(max_length=120, blank=True)
    new_value = models.CharField(max_length=120, blank=True)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.action} {self.ledger.expense_no} {self.field}"


def last_day(year: int, month: int) -> int:
    return monthrange(year, month)[1]


def _clamp_day(year: int, month: int, day: int) -> date:
    last = last_day(year, month)
    if day <= 0:
        day = last
    return date(year, month, min(day, last))


def salary_period_dates(year: int, month: int, period: int, company=None) -> tuple[date, date, date]:
    """Return (start, end, due) for a configured twice-monthly salary period."""
    from .models import CompanyProfile

    company = company or CompanyProfile.get()
    if int(period) == 1:
        start = _clamp_day(year, month, company.salary_p1_start_day or 1)
        end = _clamp_day(year, month, company.salary_p1_end_day if company.salary_p1_end_day else 15)
        due = _clamp_day(year, month, company.salary_p1_due_day if company.salary_p1_due_day else 15)
    else:
        start = _clamp_day(year, month, company.salary_p2_start_day or 16)
        end = _clamp_day(year, month, company.salary_p2_end_day or 0)
        due = _clamp_day(year, month, company.salary_p2_due_day or 0)
    if end < start:
        end = start
    return start, end, due


def month_periods(year: int, month: int, company=None) -> list[tuple[int, date, date, date]]:
    return [
        (1, *salary_period_dates(year, month, 1, company)),
        (2, *salary_period_dates(year, month, 2, company)),
    ]
