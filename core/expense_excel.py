"""Excel workbooks for salary slips and the expense ledger. Reuses openpyxl."""

from io import BytesIO

from django.http import HttpResponse
from django.utils import timezone
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from .expense_models import ExpenseCategory, SalaryEntry
from .models import CompanyProfile

from .branding import credit_line

INR = '₹#,##,##0.00'
THIN = Border(
    left=Side(style="thin", color="C4B8A8"),
    right=Side(style="thin", color="C4B8A8"),
    top=Side(style="thin", color="C4B8A8"),
    bottom=Side(style="thin", color="C4B8A8"),
)
HEAD_FILL = PatternFill("solid", fgColor="2C2A28")
HEAD_FONT = Font(name="Calibri", bold=True, color="F4EFE6", size=11)
TITLE_FONT = Font(name="Calibri", bold=True, size=16, color="2C2A28")
LABEL_FONT = Font(name="Calibri", bold=True, size=11, color="2C2A28")
MONEY_FONT = Font(name="Calibri", size=11)
TOTAL_FILL = PatternFill("solid", fgColor="EEE6D8")


def _company_name() -> str:
    return CompanyProfile.get().name or "Company"


def _style_header(ws, row, ncols):
    for col in range(1, ncols + 1):
        cell = ws.cell(row=row, column=col)
        cell.fill = HEAD_FILL
        cell.font = HEAD_FONT
        cell.alignment = Alignment(horizontal="center", wrap_text=True)
        cell.border = THIN


def _money(cell, value):
    cell.value = value
    cell.number_format = INR
    cell.font = MONEY_FONT
    cell.border = THIN
    cell.alignment = Alignment(horizontal="right")


def _text(cell, value):
    cell.value = value
    cell.border = THIN
    cell.font = MONEY_FONT


def _stamp_credit(wb: Workbook):
    """Orflax ERP credit as a print footer, so data cells stay clean for imports."""
    for ws in wb.worksheets:
        ws.oddFooter.center.text = credit_line(_company_name())
        ws.oddFooter.center.size = 9
        ws.oddFooter.center.color = "8A8A8A"


def _xlsx_response(wb: Workbook, filename: str) -> HttpResponse:
    _stamp_credit(wb)
    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    resp = HttpResponse(
        buf.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    resp["Content-Disposition"] = f'attachment; filename="{filename}"'
    return resp


def _employee_sheet(wb: Workbook, employee, entries, title=None):
    name = (employee.name or "Employee")[:28]
    sheet_name = name
    n = 2
    while sheet_name in wb.sheetnames:
        sheet_name = f"{name[:24]} ({n})"
        n += 1
    ws = wb.create_sheet(sheet_name)
    ws.merge_cells("A1:I1")
    ws["A1"] = _company_name()
    ws["A1"].font = TITLE_FONT
    ws.merge_cells("A2:I2")
    ws["A2"] = title or "Salary statement"
    ws["A2"].font = LABEL_FONT

    meta = [
        ("Employee Name", employee.name),
        ("Employee ID", employee.employee_no),
        ("Designation", employee.designation or "—"),
        ("Joining Date", employee.joining_date.strftime("%d/%m/%Y") if employee.joining_date else "—"),
        ("Employment Type", employee.get_employment_type_display()),
    ]
    r = 4
    for label, val in meta:
        ws.cell(row=r, column=1, value=label).font = LABEL_FONT
        ws.cell(row=r, column=2, value=val)
        r += 1

    headers = [
        "Date", "Salary Period", "Gross", "Deductions", "Advance",
        "Adjustment", "Net Salary", "Payment Status", "Payment Date",
    ]
    head_row = r + 1
    for i, h in enumerate(headers, 1):
        ws.cell(row=head_row, column=i, value=h)
    _style_header(ws, head_row, 9)

    totals = {
        "gross": 0, "deductions": 0, "advance": 0, "adj": 0, "net": 0,
    }
    row = head_row + 1
    for e in entries:
        period_label = f"P{e.period} {e.period_start:%d/%m/%Y}–{e.period_end:%d/%m/%Y}"
        _text(ws.cell(row=row, column=1), e.period_end.strftime("%d/%m/%Y"))
        _text(ws.cell(row=row, column=2), period_label)
        _money(ws.cell(row=row, column=3), e.gross_salary)
        _money(ws.cell(row=row, column=4), e.deductions)
        _money(ws.cell(row=row, column=5), e.advance)
        _money(ws.cell(row=row, column=6), e.other_adjustments)
        _money(ws.cell(row=row, column=7), e.net_salary)
        _text(ws.cell(row=row, column=8), e.display_status_label())
        _text(
            ws.cell(row=row, column=9),
            e.payment_date.strftime("%d/%m/%Y") if e.payment_date else "—",
        )
        totals["gross"] += e.gross_salary or 0
        totals["deductions"] += e.deductions or 0
        totals["advance"] += e.advance or 0
        totals["adj"] += e.other_adjustments or 0
        totals["net"] += e.net_salary or 0
        row += 1

    ws.cell(row=row, column=1, value="Total").font = LABEL_FONT
    ws.cell(row=row, column=1).fill = TOTAL_FILL
    for col in range(1, 10):
        ws.cell(row=row, column=col).fill = TOTAL_FILL
        ws.cell(row=row, column=col).border = THIN
    _money(ws.cell(row=row, column=3), totals["gross"])
    _money(ws.cell(row=row, column=4), totals["deductions"])
    _money(ws.cell(row=row, column=5), totals["advance"])
    _money(ws.cell(row=row, column=6), totals["adj"])
    _money(ws.cell(row=row, column=7), totals["net"])
    for col in (3, 4, 5, 6, 7):
        ws.cell(row=row, column=col).fill = TOTAL_FILL
        ws.cell(row=row, column=col).font = LABEL_FONT

    widths = [14, 32, 14, 14, 14, 14, 14, 16, 14]
    for i, w in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.page_setup.orientation = "landscape"
    ws.page_setup.fitToPage = True
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.print_title_rows = f"{head_row}:{head_row}"
    ws.freeze_panes = f"A{head_row + 1}"
    return totals


def salary_workbook(employees_with_entries, title="Salary statement") -> Workbook:
    wb = Workbook()
    default = wb.active
    wb.remove(default)
    grand = {"gross": 0, "deductions": 0, "advance": 0, "adj": 0, "net": 0}
    summary = wb.create_sheet("Summary", 0)
    summary["A1"] = _company_name()
    summary["A1"].font = TITLE_FONT
    summary["A2"] = title
    summary["A2"].font = LABEL_FONT
    for i, h in enumerate(
        ["Employee ID", "Name", "Designation", "Gross", "Deductions", "Advance", "Adjustment", "Net"],
        1,
    ):
        summary.cell(row=4, column=i, value=h)
    _style_header(summary, 4, 8)
    r = 5
    for emp, entries in employees_with_entries:
        tot = _employee_sheet(wb, emp, entries, title=title)
        _text(summary.cell(row=r, column=1), emp.employee_no)
        _text(summary.cell(row=r, column=2), emp.name)
        _text(summary.cell(row=r, column=3), emp.designation or "—")
        _money(summary.cell(row=r, column=4), tot["gross"])
        _money(summary.cell(row=r, column=5), tot["deductions"])
        _money(summary.cell(row=r, column=6), tot["advance"])
        _money(summary.cell(row=r, column=7), tot["adj"])
        _money(summary.cell(row=r, column=8), tot["net"])
        for k in grand:
            grand[k] += tot[k]
        r += 1
    summary.cell(row=r, column=1, value="Total").font = LABEL_FONT
    for col in range(1, 9):
        summary.cell(row=r, column=col).fill = TOTAL_FILL
        summary.cell(row=r, column=col).border = THIN
    _money(summary.cell(row=r, column=4), grand["gross"])
    _money(summary.cell(row=r, column=5), grand["deductions"])
    _money(summary.cell(row=r, column=6), grand["advance"])
    _money(summary.cell(row=r, column=7), grand["adj"])
    _money(summary.cell(row=r, column=8), grand["net"])
    for i, w in enumerate([14, 28, 18, 14, 14, 14, 14, 14], 1):
        summary.column_dimensions[get_column_letter(i)].width = w
    if not employees_with_entries:
        ws = wb.create_sheet("Salary")
        ws["A1"] = "No salary entries in this selection."
    return wb


def salary_excel_response(employees_with_entries, filename, title="Salary statement") -> HttpResponse:
    return _xlsx_response(salary_workbook(employees_with_entries, title=title), filename)


def group_salary_entries(qs):
    """[(employee, [entries...]), ...] preserving employee order."""
    by_id = {}
    order = []
    for e in qs.select_related("employee").order_by("employee__name", "period_start", "id"):
        emp = e.employee
        if emp.pk not in by_id:
            by_id[emp.pk] = (emp, [])
            order.append(emp.pk)
        by_id[emp.pk][1].append(e)
    return [by_id[pk] for pk in order]


def expense_ledger_workbook(rows, title="Expense ledger") -> Workbook:
    wb = Workbook()
    ws = wb.active
    ws.title = "Expense Ledger"
    ws["A1"] = _company_name()
    ws["A1"].font = TITLE_FONT
    ws.merge_cells("A1:I1")
    ws["A2"] = title
    ws["A2"].font = LABEL_FONT
    headers = ["Date", "Category", "Description", "Paid To", "Amount", "Source", "Reference", "Status", "No."]
    for i, h in enumerate(headers, 1):
        ws.cell(row=4, column=i, value=h)
    _style_header(ws, 4, 9)
    total = 0
    r = 5
    for row in rows:
        _text(ws.cell(row=r, column=1), row.expense_date.strftime("%d/%m/%Y") if row.expense_date else "")
        _text(ws.cell(row=r, column=2), ExpenseCategory.label(row.category))
        _text(ws.cell(row=r, column=3), row.description)
        _text(ws.cell(row=r, column=4), row.paid_to)
        _money(ws.cell(row=r, column=5), row.amount)
        _text(ws.cell(row=r, column=6), row.get_source_type_display())
        _text(ws.cell(row=r, column=7), row.reference)
        _text(ws.cell(row=r, column=8), row.get_payment_status_display())
        _text(ws.cell(row=r, column=9), row.expense_no)
        total += row.amount or 0
        r += 1
    ws.cell(row=r, column=1, value="Total").font = LABEL_FONT
    for col in range(1, 10):
        ws.cell(row=r, column=col).fill = TOTAL_FILL
        ws.cell(row=r, column=col).border = THIN
    _money(ws.cell(row=r, column=5), total)
    ws.cell(row=r, column=5).fill = TOTAL_FILL
    widths = [12, 28, 36, 24, 14, 18, 16, 14, 14]
    for i, w in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.freeze_panes = "A5"
    ws.page_setup.orientation = "landscape"
    ws.page_setup.fitToPage = True
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    return wb


def expense_excel_response(rows, filename, title="Expense ledger") -> HttpResponse:
    return _xlsx_response(expense_ledger_workbook(rows, title=title), filename)
