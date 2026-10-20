"""Unified Ledger as Excel: one table per source ledger, plus the full grid."""

from decimal import Decimal, InvalidOperation

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from .expense_excel import (
    LABEL_FONT, THIN, TITLE_FONT, TOTAL_FILL,
    _company_name, _style_header, _xlsx_response,
)

LEDGERS = ("Account ledger", "Detail ledger", "Booking ledger", "Packing ledger")
# Still on the unified grid. Noise inside one source table.
_LEDGER_HIDE = {
    "Detail ledger": {"type"},
    "Booking ledger": {"type", "item"},
    "Packing ledger": {"type"},
}
_QTY = {
    "nos", "gw", "nw", "pack_nos", "pack_kg", "pack_in_nos", "pack_in_kg",
    "held_nos", "held_kg", "booked", "drawn", "left",
}
_SUM = _QTY - {"left"} | {
    "line_amt", "draw_amt", "bunch_amt", "freight", "debit", "credit", "alloc",
}
_TEXT_ONLY = {"balance"}
_ALWAYS = {"date", "type", "doc"}
_FILLS = {
    "k-bill": "F3F3F4", "k-booking": "E8F1FC", "k-packing": "FBF6E8",
    "k-return": "EEF8F0", "k-receipt": "E7F6EC", "k-adjust": "FDECEC", "k-open": "FAFAFA",
}
BAND_FILL = PatternFill("solid", fgColor="E8E8ED")
BODY_FONT = Font(name="Calibri", size=10)


def _num(text):
    try:
        return Decimal(text)
    except (InvalidOperation, TypeError):
        return None


def _put(ws, row, col, key, text, *, num, fill=None, bold=False):
    cell = ws.cell(row=row, column=col)
    value = _num(text) if num and key not in _TEXT_ONLY and text else None
    if value is not None:
        cell.value = float(value)
        cell.number_format = "#,##0.000" if key in _QTY else "#,##0.00"
        cell.alignment = Alignment(horizontal="right")
    else:
        cell.value = text or None
        if num:
            cell.alignment = Alignment(horizontal="right")
    cell.border = THIN
    cell.font = LABEL_FONT if bold else BODY_FONT
    if fill:
        cell.fill = fill


def _header_block(ws, party, date_from, date_to, report, title):
    ws["A1"] = _company_name()
    ws["A1"].font = TITLE_FONT
    ws["A2"] = f"{title} {date_from:%d/%m/%Y} To {date_to:%d/%m/%Y}"
    ws["A2"].font = LABEL_FONT
    bits = [party.name]
    if party.code:
        bits.append(party.code)
    if party.city:
        bits.append(party.city)
    ws["A3"] = " · ".join(bits)
    s = report["summary"]
    ws["A4"] = (
        f"Debit {s['debit']}   Credit {s['credit']}   Balance {s['closing']}   "
        f"NW {s['nw']} kg   Line amount {s['line_amt']}"
    )
    return 6


def _widths(ws, columns, start_col=1):
    for i, c in enumerate(columns):
        width = 12 if c["num"] else 16
        if c["key"] in ("type", "item", "doc"):
            width = 20
        ws.column_dimensions[get_column_letter(start_col + i)].width = width


def _unified_sheet(ws, party, date_from, date_to, report):
    columns = report["columns"]
    keys = [c["key"] for c in columns]
    row = _header_block(ws, party, date_from, date_to, report, "Unified Ledger")
    col = 1
    for band in report["bands"]:
        ws.cell(row=row, column=col, value=band["label"])
        if band["span"] > 1:
            ws.merge_cells(start_row=row, start_column=col, end_row=row, end_column=col + band["span"] - 1)
        for c in range(col, col + band["span"]):
            cell = ws.cell(row=row, column=c)
            cell.fill = BAND_FILL
            cell.font = LABEL_FONT
            cell.border = THIN
            cell.alignment = Alignment(horizontal="center")
        col += band["span"]
    row += 1
    for i, c in enumerate(columns, 1):
        ws.cell(row=row, column=i, value=c["label"])
    _style_header(ws, row, len(columns))
    head = row
    for r in report["rows"]:
        row += 1
        hexfill = _FILLS.get(r["css"])
        fill = PatternFill("solid", fgColor=hexfill) if hexfill else None
        for i, (key, cell) in enumerate(zip(keys, r["cells"]), 1):
            _put(ws, row, i, key, cell["v"], num=cell["n"], fill=fill)
    row += 1
    for i, (key, cell) in enumerate(zip(keys, report["total_cells"]), 1):
        _put(ws, row, i, key, cell["v"], num=cell["n"], fill=TOTAL_FILL, bold=True)
    _widths(ws, columns)
    ws.freeze_panes = ws.cell(row=head + 1, column=5)
    ws.print_title_rows = f"{head - 1}:{head}"


def _ledger_tables(ws, party, date_from, date_to, report):
    columns = report["columns"]
    keys = [c["key"] for c in columns]
    src = keys.index("source")
    groups = {name: [] for name in LEDGERS}
    for r in report["rows"]:
        name = r["cells"][src]["v"]
        groups.setdefault(name, []).append(r)

    row = _header_block(ws, party, date_from, date_to, report, "Ledgers")
    widest = []
    for name, rows in groups.items():
        if not rows:
            continue
        hide = _LEDGER_HIDE.get(name, ())
        used = [
            i for i, c in enumerate(columns)
            if c["key"] != "source"
            and c["key"] not in hide
            and (c["key"] in _ALWAYS or any(r["cells"][i]["v"] not in ("", "—") for r in rows))
        ]
        if len(used) > len(widest):
            widest = [columns[i] for i in used]
        title = ws.cell(row=row, column=1, value=f"{name} ({len(rows)})")
        title.font = Font(name="Calibri", bold=True, size=13, color="2C2A28")
        row += 1
        for j, i in enumerate(used, 1):
            ws.cell(row=row, column=j, value=columns[i]["label"])
        _style_header(ws, row, len(used))
        sums = {}
        type_i = keys.index("type")
        for r in rows:
            row += 1
            hexfill = _FILLS.get(r["css"])
            fill = PatternFill("solid", fgColor=hexfill) if hexfill else None
            opening = r["cells"][type_i]["v"] == "Opening balance"
            for j, i in enumerate(used, 1):
                cell = r["cells"][i]
                _put(ws, row, j, keys[i], cell["v"], num=cell["n"], fill=fill)
                if opening or keys[i] not in _SUM:
                    continue
                v = _num(cell["v"]) if cell["v"] else None
                if v is not None:
                    sums[keys[i]] = sums.get(keys[i], Decimal("0")) + v
        row += 1
        for j, i in enumerate(used, 1):
            key = keys[i]
            text = "Total" if j == 1 else ""
            if key in sums:
                text = str(sums[key])
            elif key == "balance" and name == "Account ledger":
                text = report["summary"]["closing"]
            _put(ws, row, j, key, text, num=columns[i]["num"], fill=TOTAL_FILL, bold=True)
        row += 3
    if not any(groups.values()):
        ws.cell(row=row, column=1, value="No transactions in this period.")
    _widths(ws, widest)


def workbook(party, date_from, date_to, report):
    wb = Workbook()
    tables = wb.active
    tables.title = "Ledgers"
    _ledger_tables(tables, party, date_from, date_to, report)
    _unified_sheet(wb.create_sheet("Unified Ledger"), party, date_from, date_to, report)
    for ws in wb.worksheets:
        ws.page_setup.orientation = "landscape"
        ws.page_setup.fitToPage = True
        ws.page_setup.fitToWidth = 1
        ws.page_setup.fitToHeight = 0
    return wb


def response(party, date_from, date_to, report):
    name = "".join(ch if ch.isalnum() else "-" for ch in (party.code or party.name or "party"))
    filename = f"unified-ledger-{name}-{date_from}-{date_to}.xlsx"
    return _xlsx_response(workbook(party, date_from, date_to, report), filename)
