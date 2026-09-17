# Report Catalog Audit (Phase 1)

Audit of what exists. No engine design. Filters listed here are those actually applied in `.filter()` / Python post-filters, not URL docs.

**Method:** read `stockflow/urls.py`, report engines (`sales_reports`, `purchase_reports`, `stock_reports`, `ar_reports`, `supplier_reports`, `detail_reports`, `booking_reports`, `factory_stock`, `expense`, `returnable`), desktop views in `core/views.py` / `core/expense_views.py`, mobile JSON in `core/mobile.py` / `core/mobile_ops.py` / `core/api.py`, chatbot in `core/chat/`. No production row counts — volume notes are estimates.

**No Django REST serializers.** Mobile/API payloads are hand-built dicts. Desktop reports render HTML (CSV on some). Chat `call_app` dumps that JSON/HTML-text into the LLM, then `serialize.bounded` rejects payloads over `CHAT_TOOL_MAX_BYTES` (default 16 KiB).

---

## Out of scope (exist; not for chatbot exposure)

Auth, 2FA, sessions, trusted devices, user admin, device list:

- `/login/`, `/logout/`, `/login/2fa/`, `/choose/`
- `/security/**`, `/settings/devices/`, `/settings/users/**`
- `/api/mobile/users/` (`mobile_ops.mobile_users`)
- `/api/mobile/devices/` (`mobile_ops.mobile_devices`)
- Chat itself (`/chat/`, `/chat/api/`)

Chat already blocks these in `core/chat/tools.py` (`_ALWAYS_BLOCK`) and `core/chat/api_catalog.py` (`EXCLUDED_SECURITY`). Not catalogued in depth.

---

## Shared parsers / caps

| Helper | File | Behaviour |
|---|---|---|
| `stock_reports.parse_period` | `core/stock_reports.py` 94–117 | GET `from`/`to` `%Y-%m-%d`. Invalid → FY start (or `default_days`) … today. Swaps if from>to. **Always a window.** |
| `stock_reports.parse_as_of` | same 120–125 | GET `as_of` or `date`. Invalid → today. |
| `views._date_range` | `core/views.py` 108–118 | GET `from`/`to`. Invalid from → today−`default_days`; to → today. **Does not swap** if from>to. |
| `expense_views._dates` | `core/expense_views.py` 54–64 | Same, but `default_days=0` means **month start**. |
| `mobile._period` | `core/mobile.py` 87–108 | `range=today\|yesterday\|week\|month\|custom`. Default **today**. Custom needs both from+to or falls back to today. **Never ALL.** |
| `mobile_ops._doc_date_window` | `core/mobile_ops.py` 171–192 | `date` or `range` or `from`/`date_from` + `to`/`date_to`. Unset/invalid date → `(None,None)` → **no date filter = ALL rows**. Never 400 (except party ledger). |
| `mobile_ops._pager` | `core/mobile_ops.py` 64–83 | `page` default 1; `limit` default 30, **max 80**. Django `Paginator` — slices queryset. |
| Sales/purchase `_capped` | `sales_reports.py` / `purchase_reports.py` | `DETAIL_CAP=2000`, `SUMMARY_CAP=800`, `PAIR_CAP=1200`. |
| Chat caps | `core/chat/serialize.py` | `CHAT_TOOL_MAX_ROWS` default 50; `CHAT_TOOL_MAX_BYTES` default 16 KiB; ledger line cap 20. |

**Date field split (cross-cutting):**

- Document dates: `bill_date`, `purchase_date`, `entry_date`, `voucher_date`, `booking_date`, `expense_date`, `sale_date` (commission).
- Stock “doc date”: `Coalesce(production_line__entry__entry_date, bill__bill_date, TruncDate(created_at))` via `filter_stock_dates`.
- Dispatch: desktop report uses **`created_at__date`**; mobile home/reports dispatch KPIs use **`gated_at__date`**.
- Qty: some reports live `StockLedger` SUM (`StockQty.qty_map` / `Product.on_hand`); others `Product.cached_stock`. They can disagree.

---

## Chatbot wiring today

**Named compact report tools** (`core/chat/tools.py` `_REPORT_HANDLERS`): `find_party`, `party_ledger_summary`, `stock_snapshot`, `sales_summary`, `purchase_summary`, `ar_ap_totals`, `dashboard_kpis`.

**Named `api_*` tools:** every `Endpoint` in `core/chat/api_catalog.py` — implemented as `call_app` against the live view. **This is the token-burn path:** full JSON page dumped into the model.

**Generic `call_app`:** any allowed HTML/JSON path, including all `/reports/...`. HTML stripped to text then byte-capped.

**Not a named tool (only `call_app` HTML):** almost every desktop `/reports/...` page.

---

## Catalog vs code mismatches (chat docs)

| Catalog claim | Actual code |
|---|---|
| `api_gate_lookup` query `token`, `slip` | `_resolve_dispatch` reads **`qr_token`** and **`slip_no`** |
| `api_backup_report` GET | `api.backup_report` is **POST only** (creates `BackupRun`) |
| `api_mobile_analytics` `section=sales\|purchase\|inventory` | also **`factory`**, **`profit`** |
| `api_mobile_notifications` `page`/`limit` | hard `[:80]`, no pager |
| `api_mobile_products` query `q` + page | also enforces **`goods`**, **`active`** |
| `api_mobile_stock_detail` query `date` | also accepts **`from`** |
| Invalid mobile dates “ignored” | production/bills/purchases/vouchers/bookings: invalid/omitted date → **ALL rows** (paged). Party ledger **does** 400 on bad `from`/`to`. |

---

# Production

### `production_entries`

- **Paths:** `core/mobile_ops.py` `mobile_production` 1133–1170; row `_production_list_row` 1079–1092. URL `/api/mobile/production/`.
- **Output:** row-level list. Each: `id`, `doc_no`, `date` (display), `entry_date` ISO, `product` (first line name only), `qty` (sum of lines), `remarks`, `status` always `"POSTED"`. Plus `next_doc_no`, pager meta (`page`,`pages`,`count`,`has_next`,`has_prev`,`limit`).
- **Filters enforced:** `entry_date__gte/lte` from `_doc_date_window`; `q` → `remarks__icontains` \| `lines__product__name__icontains` \| numeric `doc_no`. Distinct only when `q` set.
- **Proposed filters:** `from`/`to`/`date` date on `entry_date`; `q` string; `page`/`limit` int; `product_id` int (not implemented).
- **Issues:** omitted/invalid dates → **ALL history** (paged 30/80). List row hides extra products. POST is a write (chat can call it via `api_mobile_production`).
- **Volume:** ESTIMATED tens–hundreds/day; unfiltered = all production vouchers ever.
- **Chat:** named `api_mobile_production`.

### `production_entry_detail`

- **Paths:** `mobile_ops.py` `mobile_production_detail` 1173–1196; `_production_detail_payload` 1095–1124. URL `/api/mobile/production/{pk}/`.
- **Output:** one voucher: `id`, `doc_no`, `date`, `entry_date`, `remarks`, `print_url`, `lines[]` (`id`,`product_id`,`name`,`qty`,`remarks`,`unit`,`posted`,`bom[]` name/qty/per/unit).
- **Filters:** pk only.
- **Issues:** BOM loaded per line (`bom_lines.select_related`) — fine for one voucher. GET/POST/DELETE all on same route.
- **Volume:** one header + few lines.
- **Chat:** named `api_mobile_production_detail`.

### `production_list`

- **Paths:** `core/views.py` `production_list` 1392–1417. URL `/production/`.
- **Output:** HTML list of `ProductionEntry` annotated `line_count`, `total_qty`. Prefetch `lines__product`.
- **Filters:** optional GET `from`/`to` on `entry_date`. Invalid → no date filter. Cap `[:300]`.
- **Proposed:** `from`/`to` date on `entry_date`; `q` (not implemented).
- **Issues:** no dates → last 300 by `-entry_date,-doc_no,-pk` (not full history, but still large HTML for `call_app`).
- **Volume:** cap 300.
- **Chat:** `call_app` only.

### `production_loss`

- **Paths:** `views.py` `report_loss` 4439–4473. URL `/reports/loss/`.
- **Output:** aggregate per finished product: `p`, `units` (Sum `delta_units`), `kg` (Sum `delta_kg`), `raw_used` (= BOM `qty_per_unit` SUM × units), `loss` (= raw_used − kg), `yield_pct`.
- **Filters:** `_date_range(default_days=90)` via `filter_stock_dates` on `StockLedger.reason=PRODUCTION`, `product__is_active=True`.
- **Proposed:** `from`/`to` date (stock doc date); `product_id`/`category_id` (not implemented).
- **Issues:** “raw consumed” is **BOM formula**, not `reason=raw_consumption` ledger. No cancel/phantom filter. `_date_range` does not swap inverted from/to.
- **Volume:** one row per produced SKU in window (typically tens–hundreds).
- **Chat:** `call_app`.

---

# Stock

### `stock_on_hand`

- **Paths:** `views.py` `report_stock` 4152–4185; `core/stock.py` `StockQty.qty_map`. URL `/reports/stock/`.
- **Output:** row-level all active products: `p`, `qty` (live ledger SUM), `unit`, `machine_kg`, `manual_kg`, `value` (`qty * sale_rate`), `negative`.
- **Filters:** none. Production kg split: `StockLedger.reason=PRODUCTION` **all-time** (no date).
- **Proposed:** `category_id`, `goods_type`, `q`, `negative_only` bool — none exist.
- **Issues:** unbounded active SKUs; live qty ≠ `cached_stock`; machine/manual never date-scoped; value uses sale_rate not cost.
- **Volume:** ESTIMATED hundreds of SKUs.
- **Chat:** `call_app`.

### `stock_negative`

- **Paths:** `views.py` `report_negative_stock` 4189–4207. URL `/reports/negative-stock/`.
- **Output:** same live `qty_map`, rows with `qty < 0`: `p`, `qty`, `unit`, `unit_name`.
- **Filters:** none (post-filter qty<0).
- **Issues:** full live SUM over all active products first.
- **Volume:** handful–tens of SKUs typically.
- **Chat:** `call_app`.

### `stock_ledger`

- **Paths:** `views.py` `report_stock_ledger` 4231–4256; `stock_reports.ledger_for_product` 564–588; `ledgers_for_period` 591–629. URL `/reports/stock-ledger/`.
- **Output:** both. Per product: `opening`, `rows[]` (`date`,`doc_no`,`receipts`,`issue`,`returned`,`return_lines`,`balance`,`rate`,`packing`,`party`,`reason`,`cancelled`), `total_in/out/returned`, `closing`. No product GET → **every** active SKU with opening or movement.
- **Filters:** `parse_period` FY default on stock **doc date**; `product` digit → single SKU else all.
- **Proposed:** `from`/`to` date; `product_id` int **required for LLM**; `party_id` (not in SQL).
- **Issues:** **unbounded** all-SKU mode. Cancel-index rebuild. Heavy HTML. Dangerous without product + date + row cap.
- **Volume:** one SKU = hundreds–thousands of ledger rows/FY; all-SKU = SKUs × that.
- **Chat:** `call_app`.

### `stock_summary`

- **Paths:** `views.py` 4260–4270; `stock_reports.stock_summary` 632–661. URL `/reports/stock-summary/`.
- **Output:** aggregate per product: `p`, `unit`, `op`, `receipts`, `issued`, `balance` + totals `tot_op/in/out/bal`. Zero rows skipped.
- **Filters:** FY `from`/`to` doc date; optional `category` → `category_id`.
- **Issues:** two full ledger walks + cancel index. No cap. High CPU.
- **Volume:** one row per moving SKU (hundreds).
- **Chat:** `call_app`.

### `stock_day_book`

- **Paths:** `views.py` 4274–4290; `stock_reports.day_book` 664–727. URL `/reports/stock-day-book/`.
- **Output:** row-level: `date`, `doc_no`, `product`, `receipt`, `issue`, `rate`, `party`, `remarks`, `cancelled` + `total_in/out`.
- **Filters:** FY `from`/`to` doc date; `category` → `product__category_id`; `party` **Python post-filter** after `qs[:3000]`.
- **Issues:** party filter after hard cap → can silently drop matching rows. Cap 3000 before cancel/party.
- **Volume:** up to 3000 rows/request.
- **Chat:** `call_app`.

### `stock_value`

- **Paths:** `views.py` 4294–4304; `stock_reports.value_analysis` 730–757. URL `/reports/stock-value/`.
- **Output:** `p`, `unit`, `qty`, `rate`, `value` + `tot_qty`,`tot_val`. Qty=0 skipped.
- **Filters:** `as_of`/`date`; optional `category`.
- **Issues:** `as_of==today` uses **`cached_stock`**; historical uses live `_qty_maps`. Rate: latest `RawMaterialPrice.effective_from__lte=as_of` else `sale_rate`. Today path skips cancel logic.
- **Volume:** hundreds of SKUs.
- **Chat:** `call_app`.

### `stock_under`

- **Paths:** `views.py` 4308–4322; `stock_reports.under_stock` 760–773. URL `/reports/stock-under/`.
- **Output:** `p`, `unit`, `qty` where `0 ≤ cached_stock < below`.
- **Filters:** `below` (default `CompanyProfile.low_stock_threshold`); `category`. `below≤0` → empty (`threshold_unset`).
- **Issues:** cached only; excludes negative qty.
- **Volume:** tens–hundreds.
- **Chat:** `call_app`.

### `stock_over`

- **Paths:** `views.py` 4326–4335; `over_stock` 776–789. URL `/reports/stock-over/`.
- **Output:** `p`, `unit`, `qty` where `cached_stock > above` (default above=0 → all positive).
- **Filters:** `above`, `category`. Cached.
- **Volume:** hundreds if above=0.
- **Chat:** `call_app`.

### `stock_aging`

- **Paths:** `views.py` 4339–4353; `aging_report` 792–860. URL `/reports/stock-aging/`.
- **Output:** FIFO buckets: `p`, `unit`, `cells[]`, `total` + labels/totals. `mode=value` → qty×rate.
- **Filters:** `as_of`/`date`; `category`; `d1`–`d4` (default 30,60,90,120); `mode=value`.
- **Issues:** full ledger ≤ as_of iterator, **no cap**. Slow.
- **Volume:** all SKUs × lots. High.
- **Chat:** `call_app`.

### `factory_stock`

- **Paths:** `views.py` `factory_stock_dashboard` 4357–4435; `core/factory_stock.py` `build` ~565–1085. URL `/reports/factory-stock/`.
- **Output:** both KPIs + truncated tables. Keys include `kpis[]`, `flow`, `recon_rm/fg`, `rm_rows[:40]`, `fg_rows[:40]`, `wastage`, returns, `stock_value`, `health`, `variance[:40]`, `yield`, 12-month `series`, `insights[:5]`. RM rows: material, opening/received/returned/consumed/wastage/closing, avg, value, unit, status. FG: produced/dispatched/returns/wastage/closing/value/dispatchPct.
- **Filters:** `range` today\|7d\|month\|last-month\|quarter\|fy (default month) OR `from`/`to`; `category`/`product` **Python after load**.
- **Issues:** recursive previous-period `build`; full ledger collect; category/product not SQL. Very heavy HTML for `call_app`.
- **Volume:** tables capped 40; underlying walk is all ledger in range.
- **Chat:** `call_app`.

### `cost_margin`

- **Paths:** `views.py` 4477–4509. URL `/reports/cost-margin/`.
- **Output:** `p`, `unit_cost` (bom or avg), `avg`, `bom`, `sale`, `margin`, `on_hand` (live `qty_map`). Skip SKUs with no cost/sale/price/bom.
- **Filters:** none.
- **Issues:** unbounded active products; live on_hand vs cache elsewhere.
- **Volume:** hundreds of SKUs.
- **Chat:** `call_app`.

### `mobile_stock`

- **Paths:** `core/mobile.py` `mobile_stock` 571–637. URL `/api/mobile/stock/`.
- **Output:** `{ok, raw[], finished[], threshold}`. Row: `id`,`name`,`code`,`qty`,`reserved`,`available`,`incoming`,`avg_cost`,`unit`,`value`,`value_raw`,`status`,`min`. Qty = **cached_stock**.
- **Filters:** products `[:400]` **then** Python `q` (name/code) and `filter=low` vs threshold.
- **Issues:** cap-then-filter can hide matches; **N+1** `average_raw_cost`/`unit_cost` per row; cached ≠ live detail.
- **Volume:** up to 400 products, two lists, costing strings — easy to blow 16 KiB.
- **Chat:** named `api_mobile_stock`.

### `mobile_stock_detail`

- **Paths:** `mobile.py` 642–700. URL `/api/mobile/stock/{pk}/`.
- **Output:** one product live `on_hand`; day totals received/consumed/produced/dispatched/returned (doc date); `wastage` hard `"0"`; last 12 ledger rows `at`,`reason`,`qty`,`note`.
- **Filters:** `date` or `from` (default today) for day totals.
- **Issues:** list vs detail qty source mismatch (cached vs live).
- **Volume:** one SKU + 12 moves.
- **Chat:** named `api_mobile_stock_detail`.

### `mobile_materials`

- **Paths:** `mobile_ops.py` 1636–1647; `_factory_block` in `mobile.py`. URL `/api/mobile/materials/`.
- **Output:** `{ok, raw, finished}` factory blocks: opening **live** `_qty_maps(before=day)`, closing **cached**, day reason totals, wastage 0.
- **Filters:** `date`/`from` (default today).
- **Issues:** mixed live/cached sources.
- **Volume:** two compact blocks.
- **Chat:** named `api_mobile_materials`.

### `mobile_products` / `mobile_product_detail`

- **Paths:** `mobile_ops.py` 470–551. URLs `/api/mobile/products/`, `/api/mobile/product/{pk}/`.
- **Output:** list row via `_product_row`: `id,name,code,category,category_id,unit,gst,hsn,sale_rate,sale_rate_raw,avg_cost,avg_cost_raw,qty,reserved,available,incoming,value,status,goods,is_active`. Detail adds `bom[:]` and `prices[:12]`. Qty cached.
- **Filters list:** `q`; `goods=raw|finished`; `active=1`; `_pager` 30/80.
- **Volume:** 30–80 products with cost strings.
- **Chat:** `api_mobile_products`, `api_mobile_product_detail`.

### `chat_stock_snapshot`

- **Paths:** `core/chat/tools.py` `stock_snapshot` 100–118.
- **Output:** `{id,name,code,qty (cached str),unit}` matches.
- **Filters:** required `query` → `name__icontains` \| `code__icontains`, `is_active=True`. Cap `CHAT_TOOL_MAX_ROWS` (50).
- **Volume:** ≤50. Already compact.
- **Chat:** named tool `stock_snapshot`.

### `reels_outstanding`

- **Paths:** `views.py` `report_reels` 2352–2367; `returnable.plant_balances` / `customer_balances`. URL `/reports/reels/`.
- **Output:** plant `{type, qty, empty, loaded}`; customers `{party_id, party_name, party_code, type, qty}` skip qty==0.
- **Filters:** GET `party` digit → customer subset; plant always full. `ReturnableLedger` Sum `delta_qty`.
- **Volume:** packaging types × parties with outstanding (tens–hundreds).
- **Chat:** `call_app`.

### `reel_statement`

- **Paths:** `views.py` 2371–2381. URL `/reports/reels/party/{pk}/`.
- **Output:** one party’s `customer_balances` + plant + `as_of` today.
- **Filters:** path pk.
- **Volume:** handful of packing types.
- **Chat:** `call_app`.

### `reel_ledger`

- **Paths:** `views.py` `report_reel_ledger` 2203–2282. URL `/reports/reels/ledger/`.
- **Output:** `ReturnableLedger` rows + `shown_at`, `running`; aggregates `opening,closing,total_in,total_out`. Cap `[:1000]`.
- **Filters:** `type` digit → `packaging_type_id`; `party=plant` → `party__isnull`; `party` digit → `party_id`; `from`/`to` on annotated `doc_date` = Coalesce(production.entry_date, empty_return.return_date, dispatch.created_at, created_at). Running balance only if type **and** party set.
- **Issues:** no dates → first 1000 by doc_date; display `ledger_when` may differ from filter `doc_date`.
- **Volume:** up to 1000.
- **Chat:** `call_app`.

### `empty_return_list`

- **Paths:** `views.py` 2286–2288. URL `/reels/returns/`.
- **Output:** `EmptyReturn` `[:200]` with party + lines.
- **Filters:** none.
- **Volume:** cap 200.
- **Chat:** `call_app`.

### `product_list` / `product_print_list`

- **Paths:** `views.py` 453–460, print ~680–695. URLs `/products/`, `/products/print/`.
- **Output:** all `Product` (+ party, unit). Print same.
- **Filters:** `type=standard|customised` → `product_type`. **No is_active, no q, no page.**
- **Issues:** unbounded.
- **Volume:** all SKUs.
- **Chat:** `call_app`.

### `product_price_history`

- **Paths:** `views.py` ~567+ (product prices page). URL `/products/{pk}/prices/`.
- **Output:** `RawMaterialPrice` rows for one product, `_date_range(365)` on `effective_from`.
- **Volume:** tens–hundreds of price rows.
- **Chat:** `call_app`.

### `api_raw_material_price_history`

- **Paths:** `core/api.py` `raw_material_price_history` ~309–350. URL `/api/raw-material-price/{product_code}/history/`.
- **Output:** JSON history on `effective_from`; params `as_of`,`from`; cap 500.
- **Chat:** named `api_raw_material_price_history`.

---

# Sales

Shared: `sales_reports.parse_period` = FY `from`/`to` on **`bill_date`**. Caps 2000/800/1200.

### `sales_book`

- **Paths:** `views.py` `report_sales` 3790–3794 → `_sales_book_response` 3754–3786; `sales_reports.book` 335–406; `_bills` 125–149. URL `/reports/sales/`.
- **Output:** both. Daily rows: `bill,date,bill_no,party,qty,unit,qty_by_unit,amount,tax,others,bill_amount,salesman,doc_type,is_credit,is_debit,is_return,note_label,row_class`. Monthly: `period,amount,tax,others,bill_amount,n,qty,unit,qty_by_unit`. Totals include book/return/debit split.
- **Filters:** `bill_date__range`; default `note=sales` → exclude `CREDIT_DOC_TYPES` + `doc_type__in=(INVOICE,SERVICE)` unless GET `note` is credit/all; optional `party`, salesperson (`salesman__iexact` OR `commission_entries__salesperson`), `q` (`bill_no` \| `party__name`); `group=monthly|daily`; `csv`.
- **Proposed:** `from`/`to` date `bill_date`; `party_id` int; `salesperson_id` int; `q` string; `note` enum sales\|credit\|debit\|all; `group` enum; `page`/`limit` (not implemented — slice cap only).
- **Issues:** no pager; monthly path loads all lines for qty. Duplicate of invoice register.
- **Volume:** daily FY can exceed 2000 (`truncated`).
- **Chat:** compact totals via `sales_summary`; HTML via `call_app`.

### `sales_invoice_register`

- Same engine as `sales_book` (`report_sales_invoice_register` 3798–3801). Title/filename only.
- **Chat:** `call_app`.

### `sales_credit_book` / `sales_journal_debit`

- **Paths:** 3806–3815. Forced `note=credit` (`CREDIT_DOC_TYPES`) / `note=debit` (`DEBIT_NOTE`).
- Same row shape and FY `bill_date` filters otherwise.
- **Chat:** `call_app`.

### `sales_product`

- **Paths:** `views.py` 3820–3845; `product_wise` 429–494.
- **Output:** detail `date,bill_no,party,product,units,amount,bill`; summary `period?,product,code,units,amount`; totals units/amount.
- **Filters:** `bill__bill_date__range`; exclude credits; party/sp/product/`category`/`goods_type`; `summary` default on; `bucket=monthly|quarterly`. GET `q`/`group`/`note` **not applied**.
- **Volume:** summary ≤800; detail ≤2000.
- **Chat:** `call_app`.

### `sales_party`

- **Paths:** 3849–3867; `party_wise` 538–652.
- **Output:** summary `period,party,city,amount,n,qty,unit,qty_by_unit`; detail groups of bill rows. Default **detail** (`summary=1` to aggregate).
- **Filters:** `_bills(note=sales)`; `party__state`/`city`; `min_amount` on signed grand_total.
- **Issues:** detail sorts in Python after cap.
- **Chat:** top 8 parties inside `sales_summary`; full report `call_app`.

### `sales_party_product`

- **Paths:** 3871–3888; `party_product_wise` 655–705.
- **Output:** summary `party,product,units,amount`; detail adds `date,bill_no`.
- **Filters:** `_line_qs` date/party/sp/product. **`goods_type` read into template, NOT passed to query.** `layout` order only.
- **Volume:** PAIR_CAP 1200 / DETAIL_CAP 2000.
- **Chat:** `call_app`.

### `sales_forms_due`

- **Paths:** 3892–3902; `ar_reports.load_invoice_rows`.
- **Output:** open AR invoice rows (see AR engine) + totals. `only_due=True` always.
- **Filters:** `as_of`/`date`; optional `party`. No from/to.
- **Issues:** **uncapped**; rebuilds global receipt maps.
- **Volume:** all open customer invoices (thousands possible).
- **Chat:** `call_app`.

### `salesman_commission`

- **Paths:** 3906–3954; `commission_entries` / `commission_summary` / unassigned bills.
- **Output:** both. Entries (CommissionEntry + `ui_status`); summary `salesperson,sale,commission,n`; `open_bills` list.
- **Filters:** entries `sale_date__range`; optional salesperson/party. Open bills on **`bill_date`**. GET `rtype` **UI only** — both always loaded. `q` unused.
- **Issues:** entries **uncapped** `list(...)`; unassigned `[:200]`; assignable `[:400]`; date basis `sale_date` vs `bill_date`.
- **Volume:** all commission rows in FY.
- **Chat:** `call_app`.

### `gst`

- **Paths:** `views.py` `report_gst` 4513–4542. URL `/reports/gst/`.
- **Output:** aggregate. Outward by `lines__gst_percent`: `rate,taxable,tax` (taxable = Sum units×rate, **no discount**). Totals signed `sub,cgst,sgst,igst,grand`. Inward purchase `taxable,tax,grand`.
- **Filters:** `_date_range(default_days=30)` on `bill_date` / `purchase_date`. **No doc_type filter.** Not FY parser.
- **Issues:** includes credit/debit notes; discount ignored on by-rate; default 30d ≠ sales book FY.
- **Volume:** handful of rate buckets + 3 inward numbers.
- **Chat:** `call_app`. Safe-ish size; logic caveats.

### `mobile_bills` / `mobile_bill_detail`

- **Paths:** `mobile_ops.py` 650–719. URLs `/api/mobile/bills/`, `/api/mobile/bill/{pk}/`.
- **Output:** list `_bill_row`: `id,no,date,date_iso,party,party_id,kind,kind_label,total,total_raw,tax,qty,dispatch_id` + pager. Detail adds gstin, salesman, transport, vehicle, notes, tax breakdown, `lines[]`.
- **Filters list:** `_apply_date_filter` on **`bill_date`**; `q`; `kind`/`filter` (export special-cases supply_type); `party`/`customer` id. Empty dates → **ALL** paged 30/80.
- **Volume:** 30–80 fat invoice rows; detail one bill.
- **Chat:** `api_mobile_bills`, `api_mobile_bill_detail`.

### `bill_list`

- **Paths:** `views.py` 1756–1778. URL `/bills/`.
- **Output:** HTML `Bill[:300]` + party/dispatch.
- **Filters:** `kind` invoice\|service\|credit\|credit_no_inv\|export\|debit. **No dates.**
- **Volume:** 300.
- **Chat:** `call_app`.

### `chat_sales_summary`

- **Paths:** `chat/tools.py` `sales_summary` 153–175 → `sales_reports.book(..., group=monthly)` + `party_wise(summary=True)` top 8.
- **Output:** aggregate `invoice_count`, packed money totals, `top_parties[{name,amount,bills}]`.
- **Filters:** period (default month) `date_from`/`date_to`/`period`; optional `party_id`.
- **Volume:** monthly buckets + 8 parties. Compact.
- **Chat:** named `sales_summary`.

---

# Purchase

Same FY `from`/`to` on **`purchase_date`**. Caps identical.

### `purchase_book`

- **Paths:** `views.py` 4011–4014; `purchase_reports.book` 202–268; `_purchases` 99–127. URL `/reports/purchase/`.
- **Output:** daily `purchase,date,bill_no,party,qty,amount,tax,others,bill_amount,salesman,doc_type,is_debit,is_credit,is_return,note_label,row_class`. Monthly period aggregates. Split book/return/debit.
- **Filters:** `purchase_date__range`; default exclude `NON_BOOK_TYPES` (debits + journal credit + challan) + `PURCHASE_DOC_TYPES`; `party`; `salesman__iexact`; `q` purchase_no \| supplier_bill_no \| party name; `group`; `note`.
- **Issues:** no unit packing (unlike sales). Qty via prefetch `lines`.
- **Volume:** FY daily can hit 2000 cap.
- **Chat:** `purchase_summary` compact; HTML `call_app`.

### `purchase_register`

- **Paths:** 4019–4041; `register` 291–335.
- **Output:** line rows `purchase,date,bill_no,party,product,qty,rate (net disc),bill_amount (header),tax (header)`.
- **Filters:** `_line_qs` date + exclude NON_BOOK + party/salesman/product; extra `q` on nos/names/description.
- **Issues:** header amounts repeated per line; totals de-dupe purchase_id.
- **Volume:** ≤2000 lines.
- **Chat:** `call_app`.

### `purchase_product`

- **Paths:** 4045–4070; `product_wise` 338–405.
- **Output:** like sales product. Detail `money(ln.amount)` vs summary `line_amount_expr` (qty×rate×(1−disc%)) — can disagree.
- **Filters:** date, exclude NON_BOOK, party/salesman/product/category/goods_type. `q` unused.
- **Chat:** `call_app`.

### `purchase_party`

- **Paths:** 4074–4091; `party_wise` 408–453.
- **Output:** aggregate only `period,party,city,amount,n`. **No qty.** Always grouped.
- **Filters:** date, note=purchase, party/salesman, state/city, min_amount.
- **Volume:** ≤800 parties.
- **Chat:** tops via `purchase_summary`.

### `purchase_party_product`

- **Paths:** 4095–4112; `party_product_wise` 456–509.
- **Output:** same shape as sales pair.
- **Filters:** `_line_qs` **including `goods_type`** (unlike sales). layout/summary.
- **Chat:** `call_app`.

### `purchase_st2`

- **Paths:** 4116–4134; `supplier_reports.load_invoice_rows`.
- **Output:** AP invoice rows or party_summary. GET `limit` = **min balance**, not row cap.
- **Filters:** `as_of`/`date`; `party`; `rtype` summary\|detail; `only_due=True`; Python `balance > min_amount`.
- **Issues:** uncapped open payables.
- **Volume:** all open supplier invoices.
- **Chat:** `call_app`.

### `purchase_debit_book` / `purchase_journal_credit`

- Forced `note=debit` (DEBIT_NOTE, DEBIT_NO_INV) / `note=journal` (`JOURNAL_CREDIT`).
- Journal rows land in `"book"` bucket of split totals (`_bucket_key`).
- **Chat:** `call_app`.

### `mobile_purchases` / `mobile_purchase_detail`

- **Paths:** `mobile_ops.py` 844–856+. Date field **`purchase_date`**. Empty → ALL paged. `q`; `supplier`/`party` id.
- Row: `id,no,date,party,party_id,kind,kind_label,total,total_raw`.
- **Chat:** `api_mobile_purchases`, `api_mobile_purchase_detail`.

### `purchase_list`

- **Paths:** `views.py` 1053–1065. URL `/purchases/`.
- **Filters:** `kind` only. **No dates, no cap.**
- **Issues:** unbounded HTML.
- **Chat:** `call_app`.

### `chat_purchase_summary`

- Same shape as sales_summary against `purchase_reports.book` monthly + party_wise top 8.
- **Chat:** named `purchase_summary`.

---

# Parties (AR / AP)

Shared AR engine `ar_reports.load_invoice_rows` 166–247:

```
Bill.filter(is_cash=False, bill_date__lte=as_of, party__is_active=True,
            party__party_type__in=CUSTOMER_TYPES)
    .exclude(doc_type__in=Bill.CREDIT_TYPES)
```

optional `party`, `salesman`, `party__state`, `party__city`. Python: drop `balance<=0`; `only_due` skips `not_due`; `min_days` on `(as_of - bill_date).days`. Row: `bill,party,bill_no,bill_date,amount,received,balance,days,not_due,trndate,salesman`.

AP twin `supplier_reports.load_invoice_rows`: `Purchase.is_cash=False`, `purchase_date__lte`, suppliers, exclude `NON_PAYABLE_TYPES`. Same row shape (`purchase` set, `bill=None`).

**Every OS report rebuilds global receipt/payment maps and walks matching invoices in Python. No SQL pagination.**

Aging days = **bill_date/purchase_date**, not due_date (due used only for `not_due`).

### `party_list`

- **Paths:** `views.py` 308–344. URL `/parties/`.
- **Output:** `(party, cached_balance)` all matching. Cities distinct.
- **Filters:** `type` customer\|supplier → `party_type__in`; `name`/`city`/`code` icontains; `q` name|code|address|mobile|phone|city. **No `is_active`. No page.**
- **Issues:** unbounded; includes inactive.
- **Volume:** all parties of type (hundreds–thousands).
- **Chat:** `call_app`. Lookup better via `find_party`.

### `party_ledger`

- **Paths:** `views.py` 437–449; `Party.ledger_rows`. URL `/parties/{pk}/ledger/`.
- **Output:** rows `date,particular,lf,debit,credit,balance,obj` + opening/closing/total_dr/cr. `_date_range(365)` default.
- **Filters:** path pk; `from`/`to` on bill_date / purchase_date / voucher_date streams.
- **Issues:** **no row cap** on desktop.
- **Volume:** FY ledger can be thousands of lines.
- **Chat:** named `party_ledger_summary` (last 20 lines); page via `call_app` or `api_mobile_party_ledger`.

### `ar_customer_ledger`

- **Paths:** `views.py` 2915–2943. URL `/reports/customer-ledger/`.
- **Output:** no party → index `{party, balance}` from OS as of `date_to`. With party → `ledger_period` full rows.
- **Filters:** FY `from`/`to`; `all=1` sets from=`2000-01-01`; `party` required for ledger.
- **Issues:** index loads all open invoices; ledger unbounded.
- **Chat:** `call_app`.

### `ar_receivable_statement`

- **Paths:** 2947–2972. URL `/reports/receivable-statement/`.
- **Output:** invoice rows + totals + `unadjusted` + `current_balance`. Empty rows unless `party`.
- **Filters:** `as_of`; `party` **required for data**; `only_due`; `auto_adjust`.
- **Chat:** `call_app`.

### `ar_receivable_summary`

- **Paths:** 2976–3030. URL `/reports/receivable-summary/`. `rtype=aging` same view.
- **Output:** party rollup `party,station,amount,received,balance` OR aging `party,station,cells[],total`.
- **Filters:** `as_of`,`only_due`,`rtype`,`salesman`,`state`,`city`,`party`,`min_balance`,`d1`–`d4`, csv.
- **Volume:** all customers with OS (hundreds).
- **Chat:** `call_app`.

### `ar_age_analysis`

- **Paths:** 3034–3065. URL `/reports/age-analysis/`.
- **Output:** invoice cells or party summary. **Party required.**
- **Filters:** `as_of`,`party`,`only_due`,`auto_adjust`,`print_summary`,`weekly` (buckets 7/14/21/28 vs 30/60/90/120).
- **Chat:** `call_app`.

### `ar_invoice_outstanding`

- **Paths:** 3069–3093. URL `/reports/invoice-outstanding/`.
- **Filters:** `as_of`,`party`,`only_due`,`salesman`. Uncapped invoice list.
- **Chat:** `call_app`.

### `ar_customer_grading`

- **Paths:** 3097–3112; `customer_grading` 321–371.
- **Output:** `party,sales,outstanding,credit_limit,avg_days,last_bill,days_passed`.
- **Filters:** `as_of` only. Walks **all bills** `bill_date__lte=as_of` for active customers.
- **Volume:** one row per customer with history (hundreds) but scans all historical bills.
- **Chat:** `call_app`.

### `ar_customer_outstanding_days`

- **Paths:** 3116–3150.
- **Filters:** `as_of`; `days` (min_days, default 30, clamp 1..36500); `print_summary` default true until `go`; **`auto_adjust=True` always**.
- **Issues:** summary nested scan per party O(n²) over invoice list.
- **Chat:** `call_app`.

### `ar_customer_detailed`

- **Paths:** 3174–3191; `detail_reports.customer_rows` 226–246.
- **Output:** packing lines `no,doc_no,date,party,size,packing_material,pcs,gw,nw,rb_lines,processing_rate,value,voucher,voucher_kind,url_name` + groups/totals.
- **Filters:** FY / `all`; `party`. `BillLine` `bill__doc_type=INVOICE`, `bill__bill_date` range.
- **Issues:** unbounded.
- **Chat:** `call_app`.

### AP mirrors

Same filters/engines with supplier QS and `purchase_date`:

| report_id | URL | view |
|---|---|---|
| `ap_supplier_ledger` | `/reports/supplier-ledger/` | 3234–3263 |
| `ap_payable_statement` | `/reports/payable-statement/` | 3267–3294 |
| `ap_payable_summary` | `/reports/payable-summary/` | 3298–3355 (`rtype` default payable) |
| `ap_age_analysis` | `/reports/supplier-age-analysis/` | 3359–3391 |
| `ap_invoice_outstanding` | `/reports/supplier-invoice-outstanding/` | 3395–3421 |
| `ap_supplier_outstanding_days` | `/reports/supplier-outstanding-days/` | 3425–3462 |
| `ap_supplier_detailed` | `/reports/supplier-detailed/` | 3466–3484 (`PurchaseLine` INVOICE) |

All `call_app` only. Same unbounded / map-rebuild issues.

### `mobile_parties`

- **Paths:** `mobile_ops.py` 220–262. URL `/api/mobile/parties/`.
- **Output:** `_party_row` + pager. Outstanding mode `[:300]` **not paged**.
- **Filters:** `type` customer\|supplier; `q`; `filter` all\|active\|inactive\|outstanding (`cached_balance__gt/lt 0`).
- **Chat:** `api_mobile_parties`.

### `mobile_party`

- **Paths:** `mobile.py` 765–805. Profile + `cached_balance`.
- **Chat:** `api_mobile_party`.

### `mobile_party_ledger`

- **Paths:** `mobile_ops.py` 335–408. URL `/api/mobile/party/{pk}/ledger/`.
- **Output:** paginated ledger lines `date,particular,debit,credit,*_raw,balance,side,route` + opening/closing.
- **Filters:** optional `from`/`to` — **400 if invalid**; `page`/`limit` default 40 max 80. Uses `ledger_rows(limit, offset)`.
- **Issues:** omitted dates → **full ledger** but paged (OK). Prefix walk for running balance still happens.
- **Chat:** `api_mobile_party_ledger` + compact `party_ledger_summary`.

### `mobile_party_bills`

- **Paths:** 413–421. `Bill.filter(party=party)` only — **not outstanding**, **no purchases**, **no date**. Pager default 20.
- **Chat:** `api_mobile_party_bills`.

### `receipt_party_bills`

- **Paths:** `views.py` 970–1027. URL `/api/receipt/bills/{party_id}/`.
- **Output:** `kind,bill_id,purchase_id,bill_no,bill_date,bill_amt,due_amt` from `party.outstanding_bills()`. GET `voucher` exclude id.
- **Filters:** no date. Uncapped open docs.
- **Chat:** `api_receipt_party_bills`.

### `chat_find_party`

- `name__icontains` \| `code__icontains`, `is_active=True`, ACL type. Cap 50. Fields `id,name,code,type`.
- **Chat:** named `find_party`.

### `chat_party_ledger_summary`

- `ledger_period` + last 20 lines + `balance_as_of`. Period default FY.
- **Chat:** named `party_ledger_summary`.

### `chat_ar_ap_totals`

- `party_balance.ar_ap_totals()`: Sum `cached_balance` by type. Fields `receivables` and/or `payables` money. **No party names.**
- **Chat:** named `ar_ap_totals`.

---

# Dispatch

### `mobile_dispatches`

- **Paths:** `mobile.py` 705–725; `_dispatch_row` 328–355. URL `/api/mobile/dispatches/`.
- **Output:** `id,slip_no,party,product,quantity,vehicle,status,time,gated,party_id,billed,billing,transport`. Hard `[:80]`.
- **Filters:** `filter=all|pending|unbilled|today`; `q` slip/party/vehicle. **No from/to.** `today` = `gated_at__date` OR `created_at__date` OR ungated published. Default: exclude cancelled.
- **Issues:** no date window; mixed gate/created; not `_pager`.
- **Volume:** ≤80.
- **Chat:** `api_mobile_dispatches`.

### `mobile_dispatch_detail`

- **Paths:** `mobile.py` 730–743; `api._dispatch_payload` 121–162.
- **Output:** slip + lines + gate + `dispatch_date` from **`created_at.date`**.
- **Chat:** `api_mobile_dispatch_detail`.

### `report_dispatch`

- **Paths:** `views.py` 4552–4579. URL `/reports/dispatch/`.
- **Output:** HTML dispatch headers + lines (template). Cap `[:500]`.
- **Filters:** `from`/`to` default last **30** days on **`created_at__date`** (ISO strings); `status` if in `Dispatch.Status`; `billing=billed|unbilled`.
- **Issues:** date field ≠ mobile `gated_at`. Desktop `/dispatch/` **redirects here**.
- **Volume:** ≤500.
- **Chat:** `call_app`.

### `report_pending_slips`

- **Paths:** 4546–4548. URL `/reports/pending-slips/`.
- **Output:** `Dispatch.pending_gate()` + party. **No date, no cap.**
- **Volume:** current ungated published slips (tens–hundreds).
- **Chat:** `call_app`.

---

# Bookings

### `booking_list`

- **Paths:** `views.py` 2431–2497. URL `/booking/`.
- **Output:** HTML bookings `[:500]` + filter widgets.
- **Filters:** `_date_range(365)` `booking_date__range`; `status`; `kind`; `party`; `category` on lines; `goods_type` on lines; `due_from`/`due_to` → `required_date`; `shortage=1` **post-filter** via FIFO/BOM `_booking_line_rows`.
- **Issues:** shortage path heavy on up to 500 bookings. `due_from`/`due_to` compared as strings.
- **Chat:** `call_app`.

### `booking_detail`

- **Paths:** 2618–2639. One booking + line state/shortage/insights.
- **Chat:** `call_app` + `api_mobile_booking_detail`.

### `booking_ledger`

- **Paths:** 2788–2812; `booking_reports.party_groups` → `_walk` 136–194. URL `/reports/booking-ledger/`.
- **Output:** party×product groups with opening/rows/closing (`kind,party,product,doc,booking_id,bill_id,qty_in,qty_out,rate,date,remaining,average_rate,last_rate,last_qty`).
- **Filters:** FY/`all`; `party`; `product`.
- **Issues:** loads **full history** of BookingMaterial + CustomerMaterialUsage, gates dates in Python. No cap.
- **Volume:** high — all material lots.
- **Chat:** `call_app`.

### `booking_product`

- Same `_walk` regrouped by product (`product_groups` 201–215). URL `/reports/booking-product/`.
- **Chat:** `call_app`.

### `booking_age`

- **Paths:** 2847–2867; `age_rows` 218–264. URL `/reports/booking-age/`.
- **Output:** `party` [,product], `cells`, `total`, rate snaps. Age from FIFO **lot booking_date**.
- **Filters:** `as_of`; `party`; `product`; buckets default 7,14,21,28; `print_summary`.
- **Issues:** still full-history walk.
- **Chat:** `call_app`.

### `booking_pnl`

- **Paths:** 3518–3542; `costing.booking_pnl_rows` 271–315. URL `/reports/booking-pnl/`.
- **Output:** `booking,line,product,qty,booked_rate,sold_rate,bill_no,margin_unit,margin_total,status`.
- **Filters:** `_date_range(30)` on `booking__booking_date`; exclude CANCELLED. **No party filter.**
- **Issues:** sold rate matched by `product_id` on dispatch bill only; unbounded lines; N bills prefetched by dispatch_id.
- **Volume:** all booking lines in window (hundreds–thousands).
- **Chat:** `call_app`.

### `material_dashboard`

- **Paths:** `views.py` 3488–3514; `booking_position` ~487–579. URL `/materials/`.
- **Output:** per-product board: stock, mfg_required, sale_committed, reserved, available, incoming, projected, shortage, average_cost, inventory_value, dependents, demand/sale bookings, insights. `prices[:40]`.
- **Filters:** `product`/`product_id`.
- **Issues:** per-FG `product_state` loop (N-ish).
- **Chat:** `call_app`.

### `mobile_bookings` / `mobile_booking_detail`

- **Paths:** `mobile_ops.py` 959–998. Date `booking_date` via `_apply_date_filter` (empty=ALL paged). `q`; `status`.
- List row: `id,no,party,party_id,status,kind,date,product,qty,rate,dispatch_id` (**first line only**).
- Detail: `api._booking_payload` (full lines, materials, rates, on_hand).
- **Chat:** `api_mobile_bookings`, `api_mobile_booking_detail`.

### `api_booking_standing`

- **Paths:** `api.py` 665–712. Requires `party_id`; `kind` sale\|purchase; exclude bill/purchase.
- Output: open booking lines qty/drawn/remaining/booked_rate.
- **Chat:** `api_booking_standing`.

### `api_booking_material_balances`

- **Paths:** `api.py` 522–573. `party_id`; optional `product_id` multi; remaining/average/last/fifo rates.
- **Chat:** `api_booking_material_balances`.

### `api_booking_default_rate`

- **Paths:** `api.py` 486–517. Quote via costing + position. Query `product_id`/`qty`/`required_date`.
- **Chat:** `api_booking_default_rate`.

---

# Vouchers

### `voucher_list`

- **Paths:** `views.py` 701–717. URL `/vouchers/{vtype}/` receipt\|payment.
- **Output:** all `PartyVoucher` of type + party/bank. **No cap.**
- **Filters:** optional `from`/`to` on **`voucher_date`** (string compare). Empty → ALL.
- **Chat:** `call_app`.

### `mobile_vouchers` / `mobile_voucher_detail`

- **Paths:** `mobile_ops.py` 1201–1288. `vtype`; `_apply_date_filter` `voucher_date` (empty=ALL paged); `q`.
- List: `id,no,date,party,party_id,amount,mode,against`.
- **Chat:** `api_mobile_vouchers`, `api_mobile_voucher_detail`.

---

# Expenses

### `expense_dashboard`

- **Paths:** `expense_views.py` 87–131; `expense.dashboard_kpis` 529–567. URL `/expenses/`.
- **Output:** KPIs `today,month_start,total_month,total_today,total_year,pending,pending_n,overdue,overdue_n`, category buckets, purchase vs operating; chart JSON.
- **Filters:** none (implicit today / month start). Ledger `expense_date`. Pending/overdue by payment status / `due_date`.
- **Volume:** compact aggregates.
- **Chat:** `call_app`; also expenses block of `dashboard_kpis`.

### `expense_ledger` (`expense_report` is alias)

- **Paths:** 162–215; `_ledger_filtered` 134–158. URLs `/expenses/ledger/`, `/expenses/report/`.
- **Output:** `ExpenseLedger` page of 50: date, category, description, paid_to, amount, source, status, no. Export xlsx/csv `[:5000]`.
- **Filters:** `_dates(0)` month start–today; `basis` expense→`expense_date` or payment→`payment_date`; `category`,`source`,`status`,`paid_to`,`employee`,`salesperson`,`party`,`group` purchase\|operating, `q`; `sort` whitelist of date/amount/category/paid_to.
- **Volume:** 50/page; export 5000.
- **Chat:** `call_app`.

### `expense_category_summary`

- **Paths:** 219–238. URL `/expenses/summary/`.
- **Output:** `{code,label,amount,group}` per category + grand.
- **Filters:** same date/basis; `group`; `hide_empty`.
- **Volume:** ~dozen categories.
- **Chat:** `call_app`.

### `electricity_list`

- **Paths:** 245–265. URL `/expenses/electricity/`.
- **Filters:** `status` (overdue = not paid/cancelled AND `due_date__lt` today); `q` bill_number|provider|bill_no. Cap `[:400]`. **No date.**
- **Chat:** `call_app`.

### `salary_dashboard` / `salary_list` / `dihadi_list`

- **Paths:** salary dashboard ~348; `salary_list` 373–411 (dihadi via url_name).
- **List filters:** kind monthly vs DIHADI; `status` including due/upcoming/overdue; `employee`; `_dates(0)` overlap `period_start/end`. Page 50.
- **Chat:** `call_app`.

### `commission_list` (expense module)

- **Paths:** 558–582. URL `/expenses/commission/`. Distinct from sales `salesman_commission` report.
- **Filters:** status/overdue; `salesperson`; `_dates(0)` on **`sale_date`**. Cap `[:400]`.
- **Chat:** `call_app`.

### `other_expense_list`

- **Paths:** ~644–655. `_dates(0)` on `expense_date`. Cap `[:400]`.
- **Chat:** `call_app`.

### `employee_list`

- **Paths:** 306–319. `status`, `q`. **No cap.** Master data, not a numbers report.
- **Chat:** `call_app`.

### `mobile_expenses`

- **Paths:** `mobile_ops.py` 1370–1451. URL `/api/mobile/expenses/`.
- **Output:** no `kind` → KPI dict today/month/pending/overdue + category money. With kind electricity\|salary\|dihadi\|commission\|other → paged rows. **Kind lists have no date filter.**
- **Volume:** KPI compact; lists 30/80 of full history.
- **Chat:** `api_mobile_expenses`.

---

# Gate / ops

### `gate_lookup`

- **Paths:** `api.py` 165–175; `_resolve_dispatch` 66–91. URL `/api/gate/lookup/`.
- **Output:** `_dispatch_payload` (slip, party, lines, stock_impact, gate flags).
- **Filters:** **`qr_token`** or **`slip_no`** (GET or POST body). Catalog names `token`/`slip` are wrong.
- **Volume:** one slip.
- **Chat:** `api_gate_lookup`.

### `gate_pending_cache`

- **Paths:** `api.py` 272–276. Payload `issued_at,expires_at,slips[]` (id,slip_no,qr_token,party,vehicle,can_dispatch,cache_seq,…) + signature.
- **Volume:** all currently pending gate slips (tokens included).
- **Chat:** `api_gate_pending_cache`. Contains QR tokens — treat as ops, not LLM-friendly.

### `gate_health`

- `{ok: true}`. Named `api_gate_health`.

### `gate_scan_page`

- HTML `/gate/`. `call_app`. Scan POST is a write (`api_gate_scan`).

### `mobile_search`

- **Paths:** `mobile.py` 1021–1086. Required `q`. Caps 6–8 hits per group (dispatch, product, party, bill, purchase, booking).
- **Chat:** `api_mobile_search`.

---

# Misc

### `dashboard` / `chat_dashboard_kpis`

- **Paths:** `views.py` `_dashboard_snapshot` 177–294 + `hot_cache.get_dashboard`; chat `dashboard_kpis` 273–281.
- **Output (snapshot):** `prod_today` kg/units (stock doc date today), `dispatches_today` (**gated_at**), `stock_value` (cached×sale_rate), AR/AP, 12-month charts, `top_customers` 365d, recent ledger 6, `backup_age_h`, `pending_slips`, `unbilled_slips`, `low_stock`, `pending_bookings`. Chat packs a compact subset + expense KPIs.
- **Filters:** none (always today / cached).
- **Volume:** compact if using named tool; HTML `/` is a full dashboard page.
- **Chat:** named `dashboard_kpis`; HTML `call_app`.

### `mobile_home`

- **Paths:** `mobile.py` 444–566. URL `/api/mobile/home/`.
- **Output:** `kpis[]` (production/sales/purchase/dispatch/AR/AP/expenses/stock_value), `factory` blocks, `attention[]`, `low_stock[:8]`, `backup`, `recent[:8]`, `dispatches[:12]`.
- **Issues:** `stock_value` loops `p.on_hand` (live) for `[:400]` finished products — **N live qty**. Dispatch KPI gated_at; recent list mixed.
- **Volume:** medium JSON; can exceed 16 KiB with factory+dispatches.
- **Chat:** `api_mobile_home`.

### `mobile_analytics`

- **Paths:** 848–918. `section` sales\|purchase\|inventory\|factory\|profit.
- Sales/purchase: today + month totals, 6-month trend, top 5. Inventory: cached qty sums + today movement. Profit: month revenue − purchase − expenses (**not statutory P&L**); `wastage` hard `"0"`; `leakage` = count of SKUs with live qty<0 (scans all ledger grouped).
- **Filters:** none beyond implicit today/month_start. Catalog omits factory/profit.
- **Chat:** `api_mobile_analytics`.

### `mobile_reports`

- **Paths:** 923–1016. Always `_period` (default today). `cards[]` of desktop report links. Optional `kind` sales\|purchase\|dispatch\|expenses\|receivables\|payables\|backups (+ aliases).
- Kind rows: bills/purchases/dispatches **`[:40]`**. Dispatch kind filters **`gated_at__date`**. Expenses = Sum `ExpenseLedger.expense_date` (no cancelled filter here). AR/AP = company totals only.
- **Chat:** `api_mobile_reports`.

### `mobile_bootstrap`

- User/company/greeting/date/unread/nav. Named `api_mobile_bootstrap`. Not a report.

### `mobile_lookups`

- **Paths:** `mobile_ops.py` 1492–1557. Form helpers: parties/products/banks/packaging/… hard caps 40–80 by kind. Query `kind`.
- **Chat:** `api_mobile_lookups`.

### `mobile_company`

- Company profile GET/POST. Named. Settings, not a report.

### `report_backups`

- **Paths:** `views.py` 4583–4587. `BackupRun[:60]` + `age_h`.
- **Chat:** `call_app`.

### `api_backup_report`

- POST creates a backup run. Catalog lists GET. Not a data report.

### `report_ai`

- **Paths:** `core/chat/views.py` 67–110. URL `/reports/ai/`. Today’s token spend per user + company totals. Owner sees per-user list.
- **Volume:** one row per chat user today.
- **Chat:** `call_app`. Adjacent to chat itself.

### `mobile_notifications`

- **Paths:** `mobile.py` 1091–1121. Hard `[:80]`; `tab=all|unread|critical|action`. Misc ops, not a business report.
- **Chat:** `api_mobile_notifications`. Catalog claims page/limit — **not enforced**.

### `packaging_type_list`

- Master list `/packaging/`. Not a movement report (`reels_*` cover balances).

---

## Chat token-burn map (what exists)

Already compact (named report tools): `find_party`, `stock_snapshot`, `sales_summary`, `purchase_summary`, `ar_ap_totals`, `party_ledger_summary` (20 lines), `dashboard_kpis`.

Full JSON via `api_*` → `call_app` (paged or hard-sliced, still fat): production list, bills, purchases, bookings, vouchers, stock list (400 SKUs + costing), home, reports kind rows, parties, expenses kind lists, dispatches (80), search.

Full HTML via `call_app` (then 16 KiB truncate or reject): every `/reports/...` page. Worst: stock ledger all-SKU, factory stock, AR invoice walks, booking FIFO walks, sales/purchase books at DETAIL_CAP 2000.

Empty-date mobile lists that can page through **all history**: production, bills, purchases, vouchers, bookings, expense kind lists.

---

## Intentionally not catalogued as reports

Write/mutation endpoints (POST save/cancel/pay/scan/bill-from-dispatch). Form screens. PDF print. Rate-card designer. Bill format designer. Company settings. User/device admin (out of scope).
