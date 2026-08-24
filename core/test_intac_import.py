"""INTAC .mdb → Stockflow import (masters + opening balances)."""

from decimal import Decimal

from django.test import TestCase

from core.intac_import import apply_intac, ledger_closing, next_bill_serial
from core.models import (
    BillFormat,
    BomLine,
    CompanyProfile,
    Dispatch,
    Party,
    Product,
    PurchaseAccount,
    StockLedger,
    Unit,
)


def _col(rows, *keys):
    """Build access-parser shaped {col: [values]} from dict rows."""
    cols = {}
    for row in rows:
        for k, v in row.items():
            cols.setdefault(k, []).append(v)
    return cols


class IntacImportTests(TestCase):
    def setUp(self):
        Unit.ensure_standards()

    def _tables(self):
        return {
            "grpmst": _col([
                {"grpid": "BA025", "GrpName": "Sundry Debtors A/R", "cust": "Y"},
                {"grpid": "BL023", "GrpName": "Sundry Creditors (A/P)", "cust": "N"},
                {"grpid": "TE02", "GrpName": "Purchase A/Cs", "cust": "N"},
            ]),
            "ACCMST": _col([
                {"Accid": "#00097", "ACNAME": "RCC", "GRPID": "BA025", "CAT": "B",
                 "ADR1": "DELHI", "ADR2": "", "ADR3": "", "CITYID": "D00001",
                 "TLNO": "", "MOBL": "", "EMAIL": "", "FAXN": "", "PAN": "",
                 "TINNO": "", "CSTNO": "", "BNKNM": "", "CPER": ""},
                {"Accid": "#00068", "ACNAME": "CP MIGLANI", "GRPID": "BL023", "CAT": "B",
                 "ADR1": "", "ADR2": "", "ADR3": "", "CITYID": "",
                 "TLNO": "", "MOBL": "", "EMAIL": "", "FAXN": "", "PAN": "",
                 "TINNO": "", "CSTNO": "", "BNKNM": "", "CPER": ""},
                {"Accid": "#00044", "ACNAME": "PURCHASE A/C", "GRPID": "TE02", "CAT": "T",
                 "ADR1": "", "ADR2": "", "ADR3": "", "CITYID": "",
                 "TLNO": "", "MOBL": "", "EMAIL": "", "FAXN": "", "PAN": "",
                 "TINNO": "", "CSTNO": "", "BNKNM": "", "CPER": ""},
            ]),
            "ldgr": _col([
                {"accid": "#00097", "damount": "1000.00", "camount": "0"},
                {"accid": "#00097", "damount": "0", "camount": "250.50"},
                {"accid": "#00068", "damount": "0", "camount": "80.00"},
                {"accid": "#00044", "damount": "500", "camount": "0"},
            ]),
            "City": _col([
                {"areaid": "D00001", "stateid": "D00001", "areaname": "DELHI"},
            ]),
            "COMPANY": _col([
                {"PHONE": "22302864", "State": "D00001", "TINNO": "AAA FB 1426 B"},
            ]),
            "series": _col([
                {"vchrno": "26-27/0025", "sername": "BILL", "SerType": "SALE"},
            ]),
            "Products": _col([
                {"ProdId": "#00001", "ProdName": "RESIN", "UM": "KG", "PRODCAT": "R",
                 "Discontinue": ""},
                {"ProdId": "#00009", "ProdName": "10 NO PVC", "UM": "KG", "PRODCAT": "F",
                 "Discontinue": ""},
            ]),
            "PRODDETS": _col([
                {"PRODID": "#00009", "PRODID2": "#00001", "PPCSQTY": "0.4325"},
            ]),
            "Stkval": _col([
                {"Prodid": "#00001", "prodName": "RESIN", "Qty": "100.5",
                 "partname": "NTC-PC", "prodcat": "R"},
                {"Prodid": "#00001", "prodName": "COPER", "Qty": "999",
                 "partname": "SUNIL-HP", "prodcat": "R"},
            ]),
        }

    def test_ledger_closing_is_debit_minus_credit(self):
        bal = ledger_closing(self._tables())
        self.assertEqual(bal["#00097"], Decimal("749.50"))
        self.assertEqual(bal["#00068"], Decimal("-80.00"))

    def test_next_bill_serial_reads_intac_series(self):
        digits, serial = next_bill_serial(self._tables())
        self.assertEqual(digits, 4)
        self.assertEqual(serial, 25)

    def test_import_maps_masters_and_fills_gaps(self):
        result = apply_intac(self._tables())
        self.assertEqual(result.customers, 1)
        self.assertEqual(result.suppliers, 1)
        self.assertEqual(result.skipped_gl, 1)
        self.assertEqual(result.products, 2)
        self.assertEqual(result.bom_lines, 1)
        self.assertEqual(result.stock_rows, 0)
        self.assertEqual(result.receivables, Decimal("749.50"))
        self.assertEqual(result.payables, Decimal("80.00"))
        self.assertTrue(result.next_bill_no.endswith("/0025"))

        rcc = Party.objects.get(intac_accid="#00097")
        self.assertEqual(rcc.party_type, Party.Type.CUSTOMER)
        self.assertEqual(rcc.opening_balance, Decimal("749.50"))
        self.assertEqual(rcc.opening_side, Party.OpeningSide.DR)
        self.assertEqual(rcc.city, "Delhi")
        self.assertEqual(rcc.state_code, "07")
        self.assertTrue(rcc.code.startswith("CUST"))

        mig = Party.objects.get(intac_accid="#00068")
        self.assertEqual(mig.party_type, Party.Type.SUPPLIER)
        self.assertEqual(mig.opening_balance, Decimal("-80.00"))
        self.assertTrue(mig.code.startswith("SUP"))

        self.assertFalse(Party.objects.filter(name="PURCHASE A/C").exists())

        resin = Product.objects.get(intac_prodid="#00001")
        pvc = Product.objects.get(intac_prodid="#00009")
        self.assertEqual(resin.product_type, Product.ProductType.STANDARD)
        self.assertEqual(pvc.product_type, Product.ProductType.STANDARD)
        self.assertIsNone(resin.party_id)
        self.assertEqual(resin.unit.code, "KG")
        self.assertTrue(resin.code.startswith("SPRO"))

        bom = BomLine.objects.get(finished_product=pvc, raw_material=resin)
        self.assertEqual(bom.qty_per_unit, Decimal("0.4325"))

        self.assertTrue(BillFormat.objects.filter(is_default=True).exists())
        self.assertEqual(Dispatch.objects.count(), 0)
        self.assertTrue(PurchaseAccount.objects.exists())

        company = CompanyProfile.get()
        self.assertEqual(company.state_code, "07")
        self.assertEqual(company.phone, "22302864")
        self.assertEqual(company.bill_number_digits, 4)
        self.assertEqual(company.bill_number_start, 25)
        self.assertEqual(company.gstin, "")  # INTAC TIN is not a GSTIN

    def test_import_is_idempotent(self):
        apply_intac(self._tables())
        apply_intac(self._tables())
        self.assertEqual(Party.objects.count(), 2)
        self.assertEqual(Product.objects.count(), 2)
        self.assertEqual(BomLine.objects.count(), 1)

    def test_stock_machine_imports_matching_rows_only(self):
        apply_intac(self._tables(), stock_machine="NTC-PC")
        resin = Product.objects.get(intac_prodid="#00001")
        rows = list(StockLedger.objects.filter(product=resin))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].delta_kg, Decimal("100.500"))
        self.assertEqual(rows[0].reason, StockLedger.Reason.ADJUSTMENT)
        # SUNIL-HP name mismatch must not double-count
        self.assertEqual(resin.stock_kg, Decimal("100.500"))
