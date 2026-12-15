# Stockflow review rules

Django accounting + factory app. PostgreSQL only.

Focus:
- GST / e-invoice math (CGST+SGST vs IGST, line vs header reconcile)
- StockLedger: dispatch does not reduce stock until gate scan; bookings hold available qty without ledger writes
- Never delete or silently skip ledger rows
- Money and qty: Decimal, not float
- Authz on money / stock / gate endpoints
- Do not leak secrets, GSTIN dumps, or tokens in logs

Ignore:
- Style, naming, formatting
- Speculative refactors
