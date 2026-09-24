"""Expense, salary, electricity and commission — financial calculations."""

from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.utils import timezone

from .expense import (
    calculate_dihadi,
    calculate_monthly_salary,
    cancel_purchase_expenses,
    category_totals,
    dashboard_kpis,
    generate_period_salaries,
    purchase_expense_breakdown,
    run_expense_reminders,
    sum_amount,
    sync_purchase_expenses,
)
from .expense_models import (
    CommissionEntry,
    ElectricityBill,
    Employee,
    ExpenseCategory,
    ExpenseLedger,
    ExpenseSource,
    OtherExpense,
    PaymentStatus,
    SalaryEntry,
    SalesPerson,
    salary_period_dates,
)
from .models import (
    CompanyProfile,
    Party,
    Product,
    Purchase,
    PurchaseChargeAccount,
    PurchaseChargeLine,
    PurchaseLine,
    Unit,
)


class ExpenseBase(TestCase):
    def setUp(self):
        Unit.ensure_standards()
        self.kg = Unit.objects.get(code="KG")
        self.company = CompanyProfile.objects.create(name="ORFLAX TEST", state_code="27")
        self.supplier = Party.objects.create(
            name="Resin Co", party_type=Party.Type.SUPPLIER, city="Surat",
        )
        self.customer = Party.objects.create(
            name="Buyer", party_type=Party.Type.CUSTOMER, city="Pune",
        )
        self.product = Product.objects.create(name="Resin", unit=self.kg)
        self.user = User.objects.create_user("boss", password="x", is_superuser=True)
        PurchaseChargeAccount.ensure_defaults()
        self.freight = PurchaseChargeAccount.objects.get(name="Freight Inward")
        self.loading = PurchaseChargeAccount.objects.get(name="Loading / Unloading")

    def purchase(self, material="100000", freight="0", other="0", **kwargs):
        p = Purchase.objects.create(party=self.supplier, **kwargs)
        if Decimal(material) > 0:
            PurchaseLine.objects.create(
                purchase=p, product=self.product, qty=Decimal("1"), rate=Decimal(material),
            )
        if Decimal(freight) > 0:
            PurchaseChargeLine.objects.create(
                purchase=p, charge_account=self.freight, amount=Decimal(freight),
            )
        if Decimal(other) > 0:
            PurchaseChargeLine.objects.create(
                purchase=p, charge_account=self.loading, amount=Decimal(other),
            )
        p.recompute_totals()
        p.refresh_from_db()
        return p

    def ledger(self, **filters):
        return ExpenseLedger.objects.filter(is_cancelled=False, **filters)


class PurchaseExpenseTests(ExpenseBase):
    def test_purchase_with_freight_and_other_charges(self):
        p = self.purchase("100000", freight="5000", other="2000")
        rows = {r.category: r for r in self.ledger(source_type=ExpenseSource.PURCHASE, source_id=p.pk)}
        self.assertEqual(rows[ExpenseCategory.RAW_MATERIAL].amount, Decimal("100000.00"))
        self.assertEqual(rows[ExpenseCategory.FREIGHT].amount, Decimal("5000.00"))
        self.assertEqual(rows[ExpenseCategory.OTHER_PURCHASE].amount, Decimal("2000.00"))
        self.assertEqual(rows[ExpenseCategory.FREIGHT].reference, p.purchase_no)
        self.assertEqual(rows[ExpenseCategory.FREIGHT].paid_to, self.supplier.name)

    def test_purchase_without_freight(self):
        p = self.purchase("50000")
        cats = set(self.ledger(source_id=p.pk).values_list("category", flat=True))
        self.assertEqual(cats, {ExpenseCategory.RAW_MATERIAL})

    def test_tax_charges_are_not_expenses(self):
        p = self.purchase("1000")
        tax = PurchaseChargeAccount.objects.filter(is_tax=True).first()
        PurchaseChargeLine.objects.create(purchase=p, charge_account=tax, amount=Decimal("180"))
        p.recompute_totals()
        cats = set(self.ledger(source_id=p.pk).values_list("category", flat=True))
        self.assertEqual(cats, {ExpenseCategory.RAW_MATERIAL})

    def test_edit_updates_ledger_no_duplicate(self):
        p = self.purchase("100000", freight="5000")
        line = p.charges.get(charge_account=self.freight)
        line.amount = Decimal("7000")
        line.save()
        p.recompute_totals()
        freight_rows = self.ledger(source_id=p.pk, category=ExpenseCategory.FREIGHT)
        self.assertEqual(freight_rows.count(), 1)
        self.assertEqual(freight_rows.get().amount, Decimal("7000.00"))

    def test_cancelled_purchase_drops_out_of_totals(self):
        p = self.purchase("100000", freight="5000")
        pk = p.pk
        p.delete()
        self.assertEqual(self.ledger(source_id=pk).count(), 0)
        cancelled = ExpenseLedger.objects.filter(source_id=pk, is_cancelled=True)
        self.assertTrue(cancelled.exists())
        self.assertEqual(sum_amount(self.ledger()), Decimal("0"))

    def test_debit_note_is_negative_expense(self):
        p = self.purchase("10000", doc_type=Purchase.DocType.DEBIT_NOTE)
        row = self.ledger(source_id=p.pk, category=ExpenseCategory.RAW_MATERIAL).get()
        self.assertEqual(row.amount, Decimal("-10000.00"))

    def test_challan_is_not_an_expense(self):
        p = Purchase.objects.create(party=self.supplier, doc_type=Purchase.DocType.CHALLAN)
        PurchaseLine.objects.create(
            purchase=p, product=self.product, qty=Decimal("1"), rate=Decimal("10"),
        )
        p.recompute_totals()
        self.assertFalse(self.ledger(source_id=p.pk).exists())

    def test_service_purchase_is_other_purchase_not_raw_material(self):
        p = Purchase.objects.create(
            party=self.supplier, doc_type=Purchase.DocType.SERVICE,
            declared_amount=Decimal("2500"),
        )
        p.recompute_totals()
        row = self.ledger(source_id=p.pk).get()
        self.assertEqual(row.category, ExpenseCategory.OTHER_PURCHASE)
        self.assertEqual(row.amount, Decimal("2500.00"))

    def test_sync_is_idempotent(self):
        p = self.purchase("1000", freight="100")
        sync_purchase_expenses(p)
        sync_purchase_expenses(p)
        self.assertEqual(self.ledger(source_id=p.pk).count(), 2)


class ElectricityTests(ExpenseBase):
    def test_bill_posts_to_ledger(self):
        b = ElectricityBill.objects.create(
            bill_date=timezone.localdate(), bill_number="MSEB-1",
            bill_amount=Decimal("32000"), due_date=timezone.localdate() + timedelta(days=10),
            provider="MSEDCL",
        )
        row = self.ledger(category=ExpenseCategory.ELECTRICITY).get()
        self.assertEqual(row.amount, Decimal("32000.00"))
        self.assertEqual(row.reference, "MSEB-1")
        self.assertEqual(row.source_type, ExpenseSource.ELECTRICITY)
        self.assertEqual(b.display_status(), PaymentStatus.PENDING)

    def test_paid_bill(self):
        b = ElectricityBill.objects.create(
            bill_amount=Decimal("1000"), due_date=timezone.localdate() + timedelta(days=5),
        )
        b.mark_paid()
        b.refresh_from_db()
        self.assertEqual(b.payment_status, PaymentStatus.PAID)
        self.assertEqual(self.ledger(source_id=b.pk).get().payment_status, PaymentStatus.PAID)

    def test_overdue_bill(self):
        b = ElectricityBill.objects.create(
            bill_amount=Decimal("1000"), due_date=timezone.localdate() - timedelta(days=2),
        )
        self.assertEqual(b.display_status(), PaymentStatus.OVERDUE)

    def test_reminders_do_not_spam(self):
        ElectricityBill.objects.create(
            bill_amount=Decimal("100"), due_date=timezone.localdate() - timedelta(days=1),
            provider="MSEDCL",
        )
        run_expense_reminders()
        run_expense_reminders()
        from .models import AppNotification
        notes = AppNotification.objects.filter(kind="electricity")
        self.assertEqual(notes.count(), 1)


class SalaryCalcTests(ExpenseBase):
    def test_period_dates_default(self):
        s, e, d = salary_period_dates(2026, 9, 1)
        self.assertEqual((s, e, d), (date(2026, 9, 1), date(2026, 9, 15), date(2026, 9, 15)))
        s2, e2, d2 = salary_period_dates(2026, 9, 2)
        self.assertEqual((s2, e2, d2), (date(2026, 9, 16), date(2026, 9, 30), date(2026, 9, 30)))

    def test_full_period_half_salary(self):
        emp = Employee.objects.create(
            name="Asha", joining_date=date(2025, 1, 1), monthly_salary=Decimal("30000"),
        )
        calc = calculate_monthly_salary(emp, 2026, 9, 1)
        self.assertEqual(calc.gross, Decimal("15000.00"))
        calc2 = calculate_monthly_salary(emp, 2026, 9, 2)
        self.assertEqual(calc2.gross, Decimal("15000.00"))

    def test_join_mid_period(self):
        emp = Employee.objects.create(
            name="New", joining_date=date(2026, 9, 10), monthly_salary=Decimal("30000"),
        )
        calc = calculate_monthly_salary(emp, 2026, 9, 1)
        # 10–15 = 6 of 15 days × 15000
        self.assertEqual(calc.eligible_days, 6)
        self.assertEqual(calc.gross, Decimal("6000.00"))

    def test_leave_mid_period(self):
        emp = Employee.objects.create(
            name="Leaver", joining_date=date(2025, 1, 1), monthly_salary=Decimal("30000"),
            status=Employee.Status.LEFT, leaving_date=date(2026, 9, 22),
        )
        calc = calculate_monthly_salary(emp, 2026, 9, 2)
        self.assertEqual(calc.eligible_days, 7)  # 16–22
        self.assertEqual(calc.gross, Decimal("7000.00"))

    def test_leave_before_next_period(self):
        emp = Employee.objects.create(
            name="Gone", joining_date=date(2025, 1, 1), monthly_salary=Decimal("30000"),
            status=Employee.Status.LEFT, leaving_date=date(2026, 9, 10),
        )
        calc = calculate_monthly_salary(emp, 2026, 9, 2)
        self.assertEqual(calc.eligible_days, 0)
        self.assertEqual(calc.gross, Decimal("0"))

    def test_generate_skips_unemployed_and_duplicates(self):
        Employee.objects.create(
            name="Asha", joining_date=date(2025, 1, 1), monthly_salary=Decimal("30000"),
        )
        Employee.objects.create(
            name="Late", joining_date=date(2026, 10, 1), monthly_salary=Decimal("20000"),
        )
        created = generate_period_salaries(2026, 9, 1)
        self.assertEqual(len(created), 1)
        again = generate_period_salaries(2026, 9, 1)
        self.assertEqual(len(again), 0)
        self.assertEqual(created[0].net_salary, Decimal("15000.00"))

    def test_two_entries_same_month(self):
        emp = Employee.objects.create(
            name="Asha", joining_date=date(2025, 1, 1), monthly_salary=Decimal("30000"),
        )
        generate_period_salaries(2026, 9, 1)
        generate_period_salaries(2026, 9, 2)
        self.assertEqual(SalaryEntry.objects.filter(employee=emp).count(), 2)

    def test_salary_advance_and_deduction(self):
        emp = Employee.objects.create(
            name="Asha", joining_date=date(2025, 1, 1), monthly_salary=Decimal("30000"),
        )
        e = SalaryEntry.objects.create(
            employee=emp, period_start=date(2026, 9, 1), period_end=date(2026, 9, 15),
            due_date=date(2026, 9, 15), gross_salary=Decimal("15000"),
            deductions=Decimal("500"), advance=Decimal("2000"),
        )
        self.assertEqual(e.net_salary, Decimal("12500.00"))
        row = self.ledger(category=ExpenseCategory.EMPLOYEE_SALARY).get()
        self.assertEqual(row.amount, Decimal("12500.00"))

    def test_partial_then_paid(self):
        emp = Employee.objects.create(
            name="Asha", joining_date=date(2025, 1, 1), monthly_salary=Decimal("30000"),
        )
        e = SalaryEntry.objects.create(
            employee=emp, period_start=date(2026, 9, 1), period_end=date(2026, 9, 15),
            due_date=date(2026, 9, 15), gross_salary=Decimal("15000"),
        )
        e.mark_paid(amount=Decimal("5000"))
        e.refresh_from_db()
        self.assertEqual(e.payment_status, PaymentStatus.PARTIALLY_PAID)
        e.mark_paid(amount=Decimal("15000"))
        e.refresh_from_db()
        self.assertEqual(e.payment_status, PaymentStatus.PAID)

    def test_employee_never_deleted(self):
        emp = Employee.objects.create(
            name="Asha", joining_date=date(2025, 1, 1), monthly_salary=Decimal("30000"),
        )
        with self.assertRaises(Exception):
            emp.delete()
        emp.mark_left(date(2026, 9, 22), "resigned")
        emp.refresh_from_db()
        self.assertEqual(emp.status, Employee.Status.LEFT)
        self.assertTrue(Employee.objects.filter(pk=emp.pk).exists())

    def test_historical_salary_after_leaving(self):
        emp = Employee.objects.create(
            name="Asha", joining_date=date(2025, 1, 1), monthly_salary=Decimal("30000"),
        )
        SalaryEntry.objects.create(
            employee=emp, period_start=date(2026, 8, 1), period_end=date(2026, 8, 15),
            due_date=date(2026, 8, 15), gross_salary=Decimal("15000"),
        )
        emp.mark_left(date(2026, 9, 1))
        self.assertEqual(SalaryEntry.objects.filter(employee=emp).count(), 1)
        self.assertTrue(self.ledger(employee=emp).exists())


class DihadiTests(ExpenseBase):
    def test_one_day(self):
        emp = Employee.objects.create(
            name="Ravi", employment_type=Employee.EmploymentType.DIHADI,
            salary_type=Employee.SalaryType.DAILY, daily_wage=Decimal("800"),
            joining_date=date(2026, 9, 1),
        )
        self.assertEqual(calculate_dihadi(emp, 1), Decimal("800.00"))
        e = SalaryEntry.objects.create(
            employee=emp, kind=SalaryEntry.Kind.DIHADI,
            period_start=date(2026, 9, 1), period_end=date(2026, 9, 15),
            due_date=date(2026, 9, 15), days_worked=1, daily_rate=Decimal("800"),
            gross_salary=Decimal("800"),
        )
        self.assertEqual(e.net_salary, Decimal("800.00"))
        row = self.ledger(category=ExpenseCategory.DIHADI).get()
        self.assertEqual(row.amount, Decimal("800.00"))
        self.assertEqual(row.source_type, ExpenseSource.DIHADI)

    def test_multiple_days_plus_overtime(self):
        emp = Employee.objects.create(
            name="Ravi", employment_type=Employee.EmploymentType.DIHADI,
            daily_wage=Decimal("800"), joining_date=date(2026, 9, 1),
        )
        self.assertEqual(calculate_dihadi(emp, 10, overtime=Decimal("400")), Decimal("8400.00"))


class CommissionAndOtherTests(ExpenseBase):
    def test_commission_from_percent(self):
        sp = SalesPerson.objects.create(
            name="Vijay", commission_type=SalesPerson.CommissionType.PERCENT,
            commission_rate=Decimal("2"),
        )
        self.assertEqual(sp.compute_commission(Decimal("100000")), Decimal("2000.00"))
        c = CommissionEntry.objects.create(
            salesperson=sp, customer=self.customer, sale_date=date(2026, 9, 3),
            sale_amount=Decimal("100000"), commission_type="percent",
            commission_rate=Decimal("2"), commission_amount=Decimal("2000"),
        )
        row = self.ledger(category=ExpenseCategory.SALES_COMMISSION).get()
        self.assertEqual(row.amount, Decimal("2000.00"))
        self.assertEqual(row.paid_to, "Vijay")
        c.mark_paid()
        self.assertEqual(self.ledger(source_id=c.pk).get().payment_status, PaymentStatus.PAID)

    def test_duplicate_commission_same_bill_blocked(self):
        from .models import Bill
        sp = SalesPerson.objects.create(name="Vijay", commission_rate=Decimal("1"))
        bill = Bill.objects.create(party=self.customer, grand_total=Decimal("5000"))
        CommissionEntry.objects.create(
            salesperson=sp, bill=bill, sale_amount=Decimal("5000"),
            commission_amount=Decimal("50"),
        )
        with self.assertRaises(Exception):
            CommissionEntry.objects.create(
                salesperson=sp, bill=bill, sale_amount=Decimal("5000"),
                commission_amount=Decimal("50"),
            )

    def test_assign_bill_percent_posts_expense_and_stamps_salesman(self):
        from .expense import assign_bill_commission
        from .models import Bill
        sp = SalesPerson.objects.create(
            name="Vijay", commission_type=SalesPerson.CommissionType.PERCENT,
            commission_rate=Decimal("2"),
        )
        bill = Bill.objects.create(party=self.customer, grand_total=Decimal("10000"))
        entry = assign_bill_commission(sp, bill, commission_type="percent", commission_rate=Decimal("2"))
        self.assertEqual(entry.commission_amount, Decimal("200.00"))
        self.assertEqual(entry.sale_amount, Decimal("10000"))
        bill.refresh_from_db()
        self.assertEqual(bill.salesman, "Vijay")
        row = self.ledger(category=ExpenseCategory.SALES_COMMISSION).get()
        self.assertEqual(row.amount, Decimal("200.00"))
        self.assertEqual(row.salesperson_id, sp.pk)
        self.assertEqual(row.source_type, ExpenseSource.COMMISSION)

    def test_assign_bill_manual_amount(self):
        from .expense import assign_bill_commission
        from .models import Bill
        sp = SalesPerson.objects.create(name="Vijay")
        bill = Bill.objects.create(party=self.customer, grand_total=Decimal("8000"))
        entry = assign_bill_commission(
            sp, bill, commission_type="fixed", commission_amount=Decimal("350"),
        )
        self.assertEqual(entry.commission_amount, Decimal("350.00"))
        self.assertEqual(self.ledger(category=ExpenseCategory.SALES_COMMISSION).get().amount, Decimal("350.00"))

    @override_settings(REQUIRE_OWNER_2FA=False)
    def test_sales_analysis_pages_and_commission_post(self):
        from .models import Bill
        sp = SalesPerson.objects.create(name="Vijay", commission_rate=Decimal("1"))
        bill = Bill.objects.create(party=self.customer, grand_total=Decimal("5000"))
        self.client.force_login(self.user)
        for path in (
            "/reports/sales/",
            "/reports/sales/invoice-register/",
            "/reports/sales/product/",
            "/reports/sales/party/",
            "/reports/sales/party-product/",
            "/reports/sales/forms-due/",
            "/reports/sales/credit-book/",
            "/reports/sales/commission/",
            "/reports/sales/journal-debit/",
        ):
            r = self.client.get(path)
            self.assertEqual(r.status_code, 200, path)
        r = self.client.get("/reports/sales/")
        self.assertContains(r, "Sales Book")
        self.assertContains(r, "Sales Man Commission")
        r = self.client.post("/reports/sales/commission/", {
            "salesperson": str(sp.pk),
            "bill": str(bill.pk),
            "commission_type": "percent",
            "commission_rate": "2",
        })
        self.assertEqual(r.status_code, 302)
        entry = CommissionEntry.objects.get(bill=bill, salesperson=sp)
        self.assertEqual(entry.commission_amount, Decimal("100.00"))
        self.assertTrue(self.ledger(source_id=entry.pk, category=ExpenseCategory.SALES_COMMISSION).exists())
        bill.refresh_from_db()
        self.assertEqual(bill.salesman, "Vijay")

    @override_settings(REQUIRE_OWNER_2FA=False)
    def test_purchase_analysis_pages(self):
        from datetime import date as d
        p = self.purchase("5000", purchase_date=d(2026, 4, 3), supplier_bill_no="96")
        self.purchase(
            "100", purchase_date=d(2026, 4, 4), supplier_bill_no="DN1",
            doc_type=Purchase.DocType.DEBIT_NOTE,
        )
        self.client.force_login(self.user)
        for path in (
            "/reports/purchase/",
            "/reports/purchase/register/",
            "/reports/purchase/product/",
            "/reports/purchase/party/",
            "/reports/purchase/party-product/",
            "/reports/purchase/st2/",
            "/reports/purchase/st2/?rtype=summary",
            "/reports/purchase/debit-book/",
            "/reports/purchase/journal-credit/",
        ):
            r = self.client.get(path)
            self.assertEqual(r.status_code, 200, path)
        book = self.client.get("/reports/purchase/")
        self.assertContains(book, "Purchase Book")
        self.assertContains(book, "Purchase Analysis")
        self.assertContains(book, "Ctrl+F2")
        self.assertContains(book, "Purchase Register")
        self.assertContains(book, "Vendor Wise")
        self.assertContains(book, "ST-2 Register")
        self.assertContains(book, "Resin Co")
        self.assertContains(book, "lookup.js")
        self.assertNotContains(book, "DN1")
        debit = self.client.get("/reports/purchase/debit-book/")
        self.assertContains(debit, "DN1")
        self.assertEqual(self.client.get("/reports/purchase/", {"group": "monthly"}).status_code, 200)
        reg = self.client.get("/reports/purchase/register/")
        self.assertContains(reg, "Resin")
        self.assertContains(reg, "96")
        prod = self.client.get("/reports/purchase/product/")
        self.assertContains(prod, "Resin")
        vendor = self.client.get("/reports/purchase/party/")
        self.assertContains(vendor, "Resin Co")
        csv_r = self.client.get("/reports/purchase/", {"csv": "1"})
        self.assertEqual(csv_r.status_code, 200)
        self.assertIn("text/csv", csv_r["Content-Type"])
        self.assertIn(b"Resin Co", csv_r.content)
        from django.contrib.auth.models import User
        from .models import UserAccess
        denied = User.objects.create_user("no-pur", password="x")
        UserAccess.objects.create(user=denied, keys=["report.sales"])
        self.client.force_login(denied)
        self.assertEqual(self.client.get("/reports/purchase/").status_code, 302)
        clerk = User.objects.create_user("pur-clerk", password="x")
        UserAccess.objects.create(user=clerk, keys=["report.purchase"])
        self.client.force_login(clerk)
        self.assertEqual(self.client.get("/reports/purchase/party/").status_code, 200)

    def test_other_expense_and_party_payee(self):
        o = OtherExpense.objects.create(
            detail="Stationery", amount=Decimal("1200"),
            expense_date=date(2026, 9, 5), party=self.supplier,
            category=ExpenseCategory.OTHER_OPERATING,
        )
        row = self.ledger(source_type=ExpenseSource.OTHER).get()
        self.assertEqual(row.amount, Decimal("1200.00"))
        self.assertEqual(row.paid_to, self.supplier.name)
        o.cancel()
        self.assertTrue(ExpenseLedger.objects.get(source_id=o.pk, source_type=ExpenseSource.OTHER).is_cancelled)

    def test_salesperson_never_deleted(self):
        sp = SalesPerson.objects.create(name="Vijay")
        with self.assertRaises(Exception):
            sp.delete()

    def test_cancelled_other_excluded_from_report(self):
        OtherExpense.objects.create(
            detail="Tea", amount=Decimal("100"), paid_to_name="Canteen",
            category=ExpenseCategory.OTHER,
        )
        o2 = OtherExpense.objects.create(
            detail="Scrap", amount=Decimal("50"), paid_to_name="X",
            category=ExpenseCategory.OTHER,
        )
        o2.cancel()
        totals = category_totals(self.ledger())
        self.assertEqual(totals.get(ExpenseCategory.OTHER), Decimal("100.00"))


@override_settings(REQUIRE_OWNER_2FA=False)
class ReportAndExcelTests(ExpenseBase):
    def test_category_summary_and_date_basis(self):
        self.purchase("100000", freight="5000", other="2000")
        ElectricityBill.objects.create(
            bill_amount=Decimal("32000"), due_date=date(2026, 9, 20),
            bill_date=timezone.localdate(),
        )
        k = dashboard_kpis()
        self.assertGreaterEqual(k["raw_material"], Decimal("100000"))
        self.assertGreaterEqual(k["freight"], Decimal("5000"))
        self.assertGreaterEqual(k["electricity"], Decimal("32000"))
        self.assertGreaterEqual(k["purchase_costs"], Decimal("107000"))

    def test_expense_report_pages(self):
        self.client.force_login(self.user)
        self.purchase("1000", freight="50")
        for path in (
            "/expenses/",
            "/expenses/ledger/",
            "/expenses/summary/",
            "/expenses/electricity/",
            "/expenses/electricity/new/",
            "/expenses/employees/",
            "/expenses/employees/new/",
            "/expenses/salary/",
            "/expenses/salary/entries/",
            "/expenses/salary/new/",
            "/expenses/dihadi/",
            "/expenses/dihadi/new/",
            "/expenses/sales-persons/",
            "/expenses/sales-persons/new/",
            "/expenses/commission/",
            "/expenses/commission/new/",
            "/expenses/other/",
            "/expenses/other/new/",
            "/expenses/report/",
        ):
            r = self.client.get(path)
            self.assertEqual(r.status_code, 200, path)
        r = self.client.get("/expenses/ledger/?export=xlsx")
        self.assertEqual(r.status_code, 200)
        self.assertIn("spreadsheet", r["Content-Type"])

    def test_salary_excel(self):
        emp = Employee.objects.create(
            name="Asha", joining_date=date(2025, 1, 1), monthly_salary=Decimal("30000"),
        )
        SalaryEntry.objects.create(
            employee=emp, period_start=date(2026, 9, 1), period_end=date(2026, 9, 15),
            due_date=date(2026, 9, 15), gross_salary=Decimal("15000"),
            payment_status=PaymentStatus.PAID, payment_date=date(2026, 9, 15),
            amount_paid=Decimal("15000"),
        )
        self.client.force_login(self.user)
        r = self.client.get(f"/expenses/salary/excel/?employee={emp.pk}&year=2026&month=9")
        self.assertEqual(r.status_code, 200)
        self.assertIn("spreadsheet", r["Content-Type"])

    def test_audit_on_amount_change(self):
        p = self.purchase("1000", freight="100")
        line = p.charges.get(charge_account=self.freight)
        line.amount = Decimal("150")
        line.save()
        p.recompute_totals()
        from .expense_models import ExpenseAudit
        self.assertTrue(ExpenseAudit.objects.filter(action="amount_change").exists())
