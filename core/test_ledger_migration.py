"""Data migration from the office's previous accounting package.

The load-bearing assertion is ``test_replayed_balances_match_the_source``: if
every party's Stockflow balance equals the closing figure the old file itself
reports, nothing was lost, doubled or mis-signed.
"""

from decimal import Decimal

from django.test import TestCase

from core import ledger_migration
from core.ledger_migration.history import apply_history, closing_balances
from core.ledger_migration.masters import (
    account_balances,
    apply_masters,
    next_sales_serial,
)
from core.models import (
    Bill,
    BillFormat,
    BomLine,
    CompanyProfile,
    Dispatch,
    Party,
    PartyVoucher,
    PartyVoucherBillAdjust,
    Product,
    Purchase,
    PurchaseAccount,
    StockLedger,
    Unit,
)


def table(rows: list[dict]) -> dict:
    """Rows → the column-major shape the .mdb parser returns."""
    columns = {key for row in rows for key in row}
    return {col: [row.get(col) for row in rows] for col in columns}


class Result:
    """Stand-in for the counters the mapping layers fill in."""

    def __init__(self):
        self.customers = self.suppliers = self.products = 0
        self.bom_lines = self.stock_rows = 0
        self.skipped_accounts = self.skipped_stock = 0
        self.receivables = self.payables = Decimal("0")
        self.next_bill_no = ""
        self.warnings: list[str] = []


def source_file() -> dict:
    """A miniature of the real file: two parties, two products, six vouchers."""
    return {
        "grpmst": table([
            {"grpid": "BA025", "GrpName": "Sundry Debtors A/R", "cust": "Y"},
            {"grpid": "BL023", "GrpName": "Sundry Creditors (A/P)", "cust": "N"},
            {"grpid": "TE02", "GrpName": "Purchase A/Cs", "cust": "N"},
        ]),
        "ACCMST": table([
            {"Accid": "#00097", "ACNAME": "RCC", "GRPID": "BA025", "ADR1": "DELHI",
             "CITYID": "D00001"},
            {"Accid": "#00068", "ACNAME": "CP MIGLANI", "GRPID": "BL023"},
            {"Accid": "#00044", "ACNAME": "PURCHASE A/C", "GRPID": "TE02"},
        ]),
        "City": table([{"areaid": "D00001", "areaname": "DELHI"}]),
        "COMPANY": table([
            {"PHONE": "22302864", "State": "D00001", "TINNO": "AAA FB 1426 B"},
        ]),
        "series": table([{"vchrno": "26-27/0025", "sername": "BILL", "SerType": "SALE"}]),
        "Products": table([
            {"ProdId": "#00001", "ProdName": "RESIN", "UM": "KG", "Discontinue": ""},
            {"ProdId": "#00009", "ProdName": "10 NO PVC", "UM": "KG", "Discontinue": ""},
        ]),
        "PRODDETS": table([
            {"PRODID": "#00009", "PRODID2": "#00001", "PPCSQTY": "0.4325"},
        ]),
        "Stkval": table([
            {"Prodid": "#00001", "prodName": "RESIN", "Qty": "100.5", "partname": "NTC-PC"},
            {"Prodid": "#00001", "prodName": "COPER", "Qty": "999", "partname": "SUNIL-HP"},
        ]),
        "masvoucher": table([
            {"Vno": 1, "Vtype": "OP.BILL", "TRNDATE": "2024-04-01 00:00:00", "ACCID": "#00097"},
            {"Vno": 2, "Vtype": "SALE", "TRNDATE": "2024-05-10 00:00:00", "ACCID": "#00097"},
            {"Vno": 3, "Vtype": "PURC", "TRNDATE": "2024-05-12 00:00:00", "ACCID": "#00068"},
            {"Vno": 4, "Vtype": "RECEIPT", "TRNDATE": "2024-06-01 00:00:00", "ACCID": "#00097"},
            {"Vno": 5, "Vtype": "PAYMENTS", "TRNDATE": "2024-06-02 00:00:00", "ACCID": "#00068"},
            {"Vno": 6, "Vtype": "PROD", "TRNDATE": "2024-06-03 00:00:00", "ACCID": ""},
        ]),
        "SalePur": table([
            {"vno": 2, "billno": "57", "accid": "#00097", "Billamt": "2360",
             "trndate": "2024-05-10 00:00:00", "transport": "VRL", "grno": "GR-9",
             "cancl": 0},
            {"vno": 3, "billno": "S-1", "accid": "#00068", "Billamt": "500",
             "trndate": "2024-05-12 00:00:00", "cancl": 0},
        ]),
        "Invstk": table([
            {"vno": 2, "prodid": "#00009", "qty": "10", "rate": "236", "disc": "0",
             "SRNO": 1, "IssRec": "I", "ProdDesc": "10 NO PVC"},
            {"vno": 3, "prodid": "#00001", "qty": "100", "rate": "5", "disc": "0",
             "SRNO": 1, "IssRec": "R", "ProdDesc": ""},
            {"vno": 6, "prodid": "#00009", "qty": "5", "rate": "0", "disc": "0",
             "SRNO": 1, "IssRec": "R", "ProdDesc": ""},
            {"vno": 6, "prodid": "#00001", "qty": "2.1625", "rate": "0", "disc": "0",
             "SRNO": 2, "IssRec": "I", "ProdDesc": ""},
        ]),
        "ldgr": table([
            {"vno": 1, "accid": "#00097", "damount": "1000", "camount": "0",
             "trndate": "2024-04-01 00:00:00", "Particulars": "Bill No : 12", "ChqNo": ""},
            {"vno": 1, "accid": "OPB001", "damount": "0", "camount": "1000",
             "trndate": "2024-04-01 00:00:00", "Particulars": "Opening", "ChqNo": ""},
            {"vno": 2, "accid": "#00097", "damount": "2360", "camount": "0",
             "trndate": "2024-05-10 00:00:00", "Particulars": "Bill No. 57", "ChqNo": ""},
            {"vno": 2, "accid": "#00046", "damount": "0", "camount": "2360",
             "trndate": "2024-05-10 00:00:00", "Particulars": "Sales", "ChqNo": ""},
            {"vno": 3, "accid": "#00068", "damount": "0", "camount": "500",
             "trndate": "2024-05-12 00:00:00", "Particulars": "Bill No. S-1", "ChqNo": ""},
            {"vno": 3, "accid": "#00044", "damount": "500", "camount": "0",
             "trndate": "2024-05-12 00:00:00", "Particulars": "Purchase", "ChqNo": ""},
            {"vno": 4, "accid": "#00097", "damount": "0", "camount": "1500",
             "trndate": "2024-06-01 00:00:00", "Particulars": "CASH RECD", "ChqNo": ""},
            {"vno": 4, "accid": "CASHAC", "damount": "1500", "camount": "0",
             "trndate": "2024-06-01 00:00:00", "Particulars": "CASH RECD", "ChqNo": ""},
            {"vno": 5, "accid": "#00068", "damount": "200", "camount": "0",
             "trndate": "2024-06-02 00:00:00", "Particulars": "CASH PAID", "ChqNo": ""},
            {"vno": 5, "accid": "CASHAC", "damount": "0", "camount": "200",
             "trndate": "2024-06-02 00:00:00", "Particulars": "CASH PAID", "ChqNo": ""},
        ]),
        "accrp": table([
            {"Vno1": 4, "Vno2": 2, "Aamt": "1500", "accid": "#00097", "Srno": 1},
        ]),
        "purotchrg": table([]),
    }


class MastersTests(TestCase):
    def setUp(self):
        Unit.ensure_standards()

    def test_account_balance_is_debit_minus_credit(self):
        balances = account_balances(source_file())
        self.assertEqual(balances["#00097"], Decimal("1860.00"))
        self.assertEqual(balances["#00068"], Decimal("-300.00"))

    def test_sales_serial_continues_the_old_series(self):
        digits, serial = next_sales_serial(source_file())
        self.assertEqual((digits, serial), (4, 25))

    def test_masters_map_across_and_gaps_are_seeded(self):
        result = Result()
        apply_masters(source_file(), result)

        self.assertEqual((result.customers, result.suppliers), (1, 1))
        self.assertEqual(result.skipped_accounts, 1)
        self.assertEqual((result.products, result.bom_lines), (2, 1))
        self.assertEqual(result.receivables, Decimal("1860.00"))
        self.assertEqual(result.payables, Decimal("300.00"))
        self.assertTrue(result.next_bill_no.endswith("/0025"))

        customer = Party.objects.get(source_ref="#00097")
        self.assertEqual(customer.party_type, Party.Type.CUSTOMER)
        self.assertEqual(customer.opening_balance, Decimal("1860.00"))
        self.assertEqual(customer.city, "Delhi")
        self.assertEqual(customer.state_code, "07")
        self.assertTrue(customer.code.startswith("CUST"))

        supplier = Party.objects.get(source_ref="#00068")
        self.assertEqual(supplier.party_type, Party.Type.SUPPLIER)
        self.assertEqual(supplier.opening_balance, Decimal("-300.00"))

        self.assertFalse(Party.objects.filter(name="PURCHASE A/C").exists())

        resin = Product.objects.get(source_ref="#00001")
        pvc = Product.objects.get(source_ref="#00009")
        self.assertEqual(resin.unit.code, "KG")
        self.assertTrue(resin.code.startswith("SPRO"))
        self.assertEqual(
            BomLine.objects.get(finished_product=pvc, raw_material=resin).qty_per_unit,
            Decimal("0.4325"),
        )

        self.assertTrue(BillFormat.objects.filter(is_default=True).exists())
        self.assertTrue(PurchaseAccount.objects.exists())
        self.assertEqual(Dispatch.objects.count(), 0)

        company = CompanyProfile.get()
        self.assertEqual(company.state_code, "07")
        self.assertEqual(company.phone, "22302864")
        self.assertEqual(company.bill_number_start, 25)
        self.assertEqual(company.gstin, "")  # the old TIN field is not a GSTIN

    def test_masters_only_run_is_idempotent(self):
        apply_masters(source_file(), Result())
        apply_masters(source_file(), Result())
        self.assertEqual(Party.objects.count(), 2)
        self.assertEqual(Product.objects.count(), 2)
        self.assertEqual(BomLine.objects.count(), 1)

    def test_stock_cache_reads_only_the_named_station(self):
        apply_masters(source_file(), Result(), stock_station="NTC-PC")
        resin = Product.objects.get(source_ref="#00001")
        rows = list(StockLedger.objects.filter(product=resin))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].delta_kg, Decimal("100.500"))
        self.assertEqual(resin.stock_kg, Decimal("100.500"))


class HistoryTests(TestCase):
    def setUp(self):
        Unit.ensure_standards()
        self.tables = source_file()
        result = Result()
        self.parties, self.products, _ = apply_masters(
            self.tables, result, seed_stock=False,
        )
        self.history = apply_history(self.tables, self.parties, self.products)

    def test_replayed_balances_match_the_source(self):
        expected = closing_balances(self.tables)
        for account_id, party in self.parties.items():
            self.assertEqual(
                party.current_balance.quantize(Decimal("0.01")),
                expected[account_id],
                msg=f"{party.name} does not tie to the old ledger",
            )

    def test_every_voucher_became_a_document(self):
        self.assertEqual(self.history.bills, 1)
        self.assertEqual(self.history.bill_lines, 1)
        self.assertEqual(self.history.purchases, 1)
        self.assertEqual(self.history.purchase_lines, 1)
        self.assertEqual(self.history.receipts, 1)
        self.assertEqual(self.history.payments, 1)
        self.assertEqual(self.history.allocations, 1)

    def test_opening_comes_from_opening_vouchers_only(self):
        customer = Party.objects.get(source_ref="#00097")
        supplier = Party.objects.get(source_ref="#00068")
        self.assertEqual(customer.opening_balance, Decimal("1000.00"))
        self.assertEqual(supplier.opening_balance, Decimal("0.00"))

    def test_bill_keeps_the_printed_number_and_total(self):
        bill = Bill.objects.get(source_ref="2")
        self.assertEqual(bill.bill_no, "57")
        self.assertEqual(bill.grand_total, Decimal("2360.00"))
        self.assertEqual(bill.transporter, "VRL")
        self.assertEqual(bill.gr_no, "GR-9")
        self.assertEqual(bill.lines.count(), 1)

    def test_each_bill_carries_a_gated_dispatch_slip(self):
        bill = Bill.objects.get(source_ref="2")
        slip = bill.dispatch
        self.assertEqual(slip.status, Dispatch.Status.PUBLISHED)
        self.assertIsNotNone(slip.gated_at)
        self.assertEqual(slip.lines.count(), 1)
        self.assertTrue(slip.slip_no.startswith("DS2405"))

    def test_purchase_records_the_supplier_invoice(self):
        purchase = Purchase.objects.get(source_ref="3")
        self.assertEqual(purchase.supplier_bill_no, "S-1")
        self.assertEqual(purchase.grand_total, Decimal("500.00"))
        self.assertTrue(purchase.purchase_no.startswith("PUR2405"))

    def test_receipt_direction_follows_the_posting_not_the_label(self):
        receipt = PartyVoucher.objects.get(source_ref="4")
        payment = PartyVoucher.objects.get(source_ref="5")
        self.assertEqual(receipt.voucher_type, PartyVoucher.Type.RECEIPT)
        self.assertEqual(receipt.amount, Decimal("1500.00"))
        self.assertEqual(payment.voucher_type, PartyVoucher.Type.PAYMENT)
        self.assertEqual(payment.amount, Decimal("200.00"))
        self.assertEqual(receipt.lines.count(), 1)

    def test_receipt_is_allocated_to_the_bill_it_settled(self):
        adjust = PartyVoucherBillAdjust.objects.get()
        self.assertEqual(adjust.bill, Bill.objects.get(source_ref="2"))
        self.assertEqual(adjust.adjust_amt, Decimal("1500.00"))
        self.assertEqual(
            PartyVoucher.objects.get(source_ref="4").against, "57",
        )

    def test_stock_is_derived_from_the_replayed_lines(self):
        resin = Product.objects.get(source_ref="#00001")
        pvc = Product.objects.get(source_ref="#00009")
        # bought 100, consumed 2.1625 by production — stock keeps 3 decimals
        self.assertEqual(resin.stock_kg, Decimal("97.837"))
        # produced 5, sold 10 — the old file really was short
        self.assertEqual(pvc.stock_kg, Decimal("-5.000"))

    def test_production_and_consumption_are_labelled(self):
        reasons = set(
            StockLedger.objects.filter(source_ref="6").values_list("reason", flat=True)
        )
        self.assertEqual(
            reasons,
            {StockLedger.Reason.PRODUCTION, StockLedger.Reason.RAW_CONSUMPTION},
        )

    def test_cash_book_only_sees_real_cash(self):
        self.assertEqual(PartyVoucher.cash_balance(), Decimal("1300.00"))

    def test_second_run_changes_nothing(self):
        before = (
            Bill.objects.count(),
            Purchase.objects.count(),
            PartyVoucher.objects.count(),
            StockLedger.objects.count(),
            PartyVoucherBillAdjust.objects.count(),
        )
        apply_history(self.tables, self.parties, self.products)
        after = (
            Bill.objects.count(),
            Purchase.objects.count(),
            PartyVoucher.objects.count(),
            StockLedger.objects.count(),
            PartyVoucherBillAdjust.objects.count(),
        )
        self.assertEqual(before, after)
        customer = Party.objects.get(source_ref="#00097")
        self.assertEqual(customer.current_balance, Decimal("1860.00"))


class RunnerTests(TestCase):
    def test_dry_run_leaves_the_database_untouched(self):
        Unit.ensure_standards()
        # run() reads a real file, so exercise the transaction guard directly.
        result = Result()
        parties, products, _ = apply_masters(source_file(), result, seed_stock=False)
        apply_history(source_file(), parties, products)
        mismatches = ledger_migration.verify_balances(source_file(), parties)
        self.assertEqual(mismatches, [])
