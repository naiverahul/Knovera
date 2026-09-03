"""Forms for the expense / employee / salary module."""

from decimal import Decimal

from django import forms
from django.utils import timezone

from .expense_models import (
    CommissionEntry,
    ElectricityBill,
    Employee,
    ExpenseCategory,
    OtherExpense,
    PaymentMethod,
    PaymentStatus,
    SalaryEntry,
    SalesPerson,
)
from .models import Bill, Party


DATE = forms.DateInput(attrs={"type": "date"})
MONEY = forms.NumberInput(attrs={"step": "0.01"})


class EmployeeForm(forms.ModelForm):
    class Meta:
        model = Employee
        fields = [
            "name", "designation", "mobile", "joining_date",
            "employment_type", "salary_type", "monthly_salary", "daily_wage",
            "status", "leaving_date", "leaving_reason",
            "bank_name", "bank_account", "ifsc", "notes",
        ]
        widgets = {
            "joining_date": DATE,
            "leaving_date": DATE,
            "monthly_salary": MONEY,
            "daily_wage": MONEY,
            "notes": forms.Textarea(attrs={"rows": 2}),
        }

    def clean(self):
        data = super().clean()
        status = data.get("status")
        if status == Employee.Status.LEFT and not data.get("leaving_date"):
            self.add_error("leaving_date", "Leaving date is required.")
        emp_type = data.get("employment_type")
        if emp_type == Employee.EmploymentType.DIHADI:
            data["salary_type"] = Employee.SalaryType.DAILY
            if (data.get("daily_wage") or Decimal("0")) <= 0:
                self.add_error("daily_wage", "Enter a daily wage.")
        elif data.get("salary_type") == Employee.SalaryType.MONTHLY:
            if status == Employee.Status.ACTIVE and (data.get("monthly_salary") or Decimal("0")) <= 0:
                self.add_error("monthly_salary", "Enter monthly salary.")
        return data


class SalaryEntryForm(forms.ModelForm):
    class Meta:
        model = SalaryEntry
        fields = [
            "employee", "period", "period_start", "period_end", "due_date",
            "payment_date", "days_worked", "unpaid_days", "daily_rate",
            "overtime_amount", "gross_salary", "deductions", "advance",
            "other_adjustments", "amount_paid", "payment_method", "remarks",
            "is_final_settlement",
        ]
        widgets = {
            "period_start": DATE,
            "period_end": DATE,
            "due_date": DATE,
            "payment_date": DATE,
            "days_worked": MONEY,
            "unpaid_days": MONEY,
            "daily_rate": MONEY,
            "overtime_amount": MONEY,
            "gross_salary": MONEY,
            "deductions": MONEY,
            "advance": MONEY,
            "other_adjustments": MONEY,
            "amount_paid": MONEY,
            "remarks": forms.Textarea(attrs={"rows": 2}),
        }

    def __init__(self, *args, kind=None, **kwargs):
        super().__init__(*args, **kwargs)
        kind = kind or (self.instance.kind if self.instance.pk else SalaryEntry.Kind.MONTHLY)
        self.kind = kind
        if kind == SalaryEntry.Kind.DIHADI:
            self.fields["employee"].queryset = Employee.objects.filter(
                salary_type=Employee.SalaryType.DAILY,
            ) | Employee.objects.filter(employment_type=Employee.EmploymentType.DIHADI)
            self.fields["employee"].queryset = self.fields["employee"].queryset.distinct().order_by("name")
        else:
            self.fields["employee"].queryset = Employee.objects.exclude(
                employment_type=Employee.EmploymentType.DIHADI,
            ).order_by("name")
        if self.instance.pk:
            self.fields["employee"].queryset = (
                self.fields["employee"].queryset | Employee.objects.filter(pk=self.instance.employee_id)
            ).distinct()

    def clean(self):
        data = super().clean()
        emp = data.get("employee")
        start, end = data.get("period_start"), data.get("period_end")
        if emp and start and end:
            if not emp.employed_on(start) and not emp.employed_on(end) and not (
                emp.joining_date <= end and (emp.leaving_date is None or emp.leaving_date >= start)
            ):
                self.add_error("employee", "Employee was not employed in this period.")
            if start > end:
                self.add_error("period_end", "Period end must be on or after start.")
        kind = data.get("kind") or self.kind
        data["kind"] = kind
        if kind == SalaryEntry.Kind.DIHADI:
            days = data.get("days_worked") or Decimal("0")
            rate = data.get("daily_rate") or (emp.daily_wage if emp else Decimal("0"))
            if days <= 0:
                self.add_error("days_worked", "Enter days worked.")
            data["daily_rate"] = rate
            data["gross_salary"] = (
                days * rate + (data.get("overtime_amount") or Decimal("0"))
            ).quantize(Decimal("0.01"))
        return data


class ElectricityBillForm(forms.ModelForm):
    class Meta:
        model = ElectricityBill
        fields = [
            "bill_date", "bill_number", "bill_amount", "due_date", "payment_date",
            "amount_paid", "payment_method", "provider", "description",
        ]
        widgets = {
            "bill_date": DATE,
            "due_date": DATE,
            "payment_date": DATE,
            "bill_amount": MONEY,
            "amount_paid": MONEY,
            "description": forms.Textarea(attrs={"rows": 2}),
        }


class SalesPersonForm(forms.ModelForm):
    class Meta:
        model = SalesPerson
        fields = [
            "name", "area", "mobile", "email", "joining_date", "status",
            "commission_type", "commission_rate", "notes",
        ]
        widgets = {
            "joining_date": DATE,
            "commission_rate": forms.NumberInput(attrs={"step": "0.0001"}),
            "notes": forms.Textarea(attrs={"rows": 2}),
        }


class CommissionEntryForm(forms.ModelForm):
    class Meta:
        model = CommissionEntry
        fields = [
            "salesperson", "bill", "customer", "sale_date", "sale_amount", "sale_units",
            "commission_type", "commission_rate", "commission_amount",
            "due_date", "payment_date", "amount_paid", "payment_method", "remarks",
        ]
        widgets = {
            "sale_date": DATE,
            "due_date": DATE,
            "payment_date": DATE,
            "sale_amount": MONEY,
            "sale_units": forms.NumberInput(attrs={"step": "0.001"}),
            "commission_rate": forms.NumberInput(attrs={"step": "0.0001"}),
            "commission_amount": MONEY,
            "amount_paid": MONEY,
            "remarks": forms.Textarea(attrs={"rows": 2}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["salesperson"].queryset = SalesPerson.objects.order_by("name")
        self.fields["salesperson"].empty_label = "— Select —"
        self.fields["customer"].queryset = Party.objects.filter(
            party_type__in=[Party.Type.CUSTOMER, Party.Type.BOTH],
        ).order_by("name")
        self.fields["customer"].required = False
        self.fields["customer"].empty_label = "— Select —"
        self.fields["bill"].queryset = Bill.objects.select_related("party").order_by("-bill_date")[:400]
        self.fields["bill"].required = False
        self.fields["bill"].empty_label = "— Select bill —"
        self.fields["bill"].label_from_instance = (
            lambda b: f"{b.bill_no} · {b.party.name} · ₹{b.grand_total} · {b.bill_date}"
        )

    def clean(self):
        from .expense import commission_amount_for

        data = super().clean()
        sp = data.get("salesperson")
        bill = data.get("bill")
        if bill:
            if not data.get("customer"):
                data["customer"] = bill.party
            if not data.get("sale_date"):
                data["sale_date"] = bill.bill_date
            if not data.get("sale_amount"):
                data["sale_amount"] = bill.grand_total
        ctype = data.get("commission_type") or (sp.commission_type if sp else SalesPerson.CommissionType.PERCENT)
        data["commission_type"] = ctype
        rate = data.get("commission_rate")
        if rate in (None, ""):
            rate = sp.commission_rate if sp else Decimal("0")
        data["commission_rate"] = rate or Decimal("0")
        sale = data.get("sale_amount") or Decimal("0")
        if ctype == SalesPerson.CommissionType.PERCENT:
            data["commission_amount"] = commission_amount_for(ctype, data["commission_rate"], sale)
        elif ctype == SalesPerson.CommissionType.FIXED:
            amount = data.get("commission_amount")
            if not amount:
                if sp and sp.commission_type == SalesPerson.CommissionType.FIXED:
                    amount = sp.commission_rate
                else:
                    amount = Decimal("0")
            if not amount:
                self.add_error("commission_amount", "Enter a commission amount.")
            data["commission_amount"] = Decimal(amount or 0).quantize(Decimal("0.01"))
        else:
            data["commission_amount"] = commission_amount_for(
                ctype, data["commission_rate"], sale, data.get("sale_units"),
            )
        return data


class OtherExpenseForm(forms.ModelForm):
    class Meta:
        model = OtherExpense
        fields = [
            "detail", "category", "subcategory", "amount", "expense_date", "payment_date",
            "due_date", "paid_to_name", "party", "amount_paid", "payment_method",
            "reference_no", "description", "attachment",
        ]
        widgets = {
            "expense_date": DATE,
            "payment_date": DATE,
            "due_date": DATE,
            "amount": MONEY,
            "amount_paid": MONEY,
            "description": forms.Textarea(attrs={"rows": 2}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["category"].widget = forms.Select(
            choices=[(c, ExpenseCategory.label(c)) for c in ExpenseCategory.MANUAL],
        )
        self.fields["party"].queryset = Party.objects.filter(is_active=True).order_by("name")
        self.fields["party"].required = False
        self.fields["party"].empty_label = "— or pick existing party —"

    def clean_category(self):
        cat = self.cleaned_data.get("category")
        if cat not in ExpenseCategory.MANUAL:
            raise forms.ValidationError(
                "Purchase, salary, electricity and commission are entered in their own screens."
            )
        return cat

    def clean(self):
        data = super().clean()
        if not data.get("paid_to_name") and not data.get("party"):
            self.add_error("paid_to_name", "Enter who was paid, or pick a party.")
        return data


class PayForm(forms.Form):
    payment_date = forms.DateField(widget=DATE, initial=timezone.localdate)
    amount = forms.DecimalField(max_digits=14, decimal_places=2, required=False, widget=MONEY)
    payment_method = forms.ChoiceField(choices=PaymentMethod.choices, required=False)


class SalaryGenerateForm(forms.Form):
    year = forms.IntegerField(min_value=2000, max_value=2100)
    month = forms.IntegerField(min_value=1, max_value=12)
    period = forms.ChoiceField(choices=SalaryEntry.Period.choices)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        today = timezone.localdate()
        self.fields["year"].initial = today.year
        self.fields["month"].initial = today.month
        self.fields["period"].initial = 1 if today.day <= 15 else 2
