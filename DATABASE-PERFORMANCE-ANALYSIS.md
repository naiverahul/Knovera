# Database Performance & Cost Analysis

**Target host:** `ubuntu@13.233.158.116` (`ip-172-31-14-206`)  
**SSH key:** `/Users/admin/Stockflow.pem`  
**Analyzed at:** 2026-09-13 ~18:00 UTC  
**Mode:** Read-only forensics (repo + live Postgres). No code, schema, index, or AWS changes.

**Evidence tags:** `MEASURED` · `CALCULATED` · `ESTIMATED` · `ASSUMED` · `REQUIRES METRICS` · `REQUIRES EXPLAIN`

---

## 1. Executive Summary — Top 10 Findings

1. **Live DB is tiny and healthy at current size.** PostgreSQL 18.6 on localhost; DB `stockflow` = **17 MB**; largest fact table `core_stockledger` = **282** rows. Cache hit **99.9756%**. Deadlocks **0**. Temp files **0**. (**MEASURED**)
2. **Application N+1 dominates DB shape, not missing indexes on hot PK paths.** Dashboard `stock_value` calls `Product.on_hand` → ledger `SUM` **once per active product** (~40 aggregates/request) even though `cached_stock` exists. (**CALCULATED** from code + row counts)
3. **Classic N+1: `Party.outstanding_bills()`** runs one `SUM(adjust_amt)` aggregate **per open bill/purchase**. At B≈42 bills / 51 purchases this is O(docs) round-trips. (**CALCULATED**)
4. **Seq scans are frequent but currently cheap.** Lifetime `core_stockledger`: **8,266** seq_scans, **1,456,862** seq_tup_read; planner prefers seq scan for product-filtered aggregates because the heap is ~88 kB. Index exists and works when seqscan disabled. (**MEASURED** via `pg_stat` + `EXPLAIN ANALYZE`)
5. **Index overweight on empty/low-use tables.** `core_expenseledger`: table **16 kB**, indexes **432 kB**, **27** indexes, **57** live rows. Write amplification risk when expense module grows; no material read benefit today. (**MEASURED**)
6. **Reports pull up to 2,000 rows into Python** (`sales_reports` / `purchase_reports` / booking ledger). Stock reports walk full ledger via `_qty_maps` / aging iterators. Bound today; O(L) / O(n) growth risk. (**CALCULATED** from code)
7. **Connection pool risk is low today.** Single `manage.py runserver` process; no `CONN_MAX_AGE`; `max_connections=100`; ~9 cluster connections observed. Formula `containers × workers × conn/worker` ≈ **1×1×1**. (**MEASURED** / **CALCULATED**)
8. **Session write churn.** `SESSION_SAVE_EVERY_REQUEST=True` → `django_session` **4,684** updates, **9,393** seq_scans lifetime. Extra writes per authenticated request. (**MEASURED** + code)
9. **AWS DB cost is mostly not local Postgres IOPS.** Live data sits on EC2 local disk. Aurora cluster DNS resolves to `172.31.33.22` and **TCP 5432 is open** from the app host (changed vs earlier closed observation). Idle Aurora instance-hours are the plausible DB $ line, not local buffer reads. Dollar amount: **PRICE NOT PROVIDED**. (**MEASURED** connectivity; billing **REQUIRES METRICS**)
10. **Highest HTTP volume is not the heaviest DB path.** nginx current log: `/rate/eval/` **161**, `/` **62**, `/api/booking/material-balances/` **49**. Rate eval is mostly CPU; material balances = 2 querysets + in-Python FIFO. (**MEASURED** / **CALCULATED**)

---

## 2. Database Architecture

```text
Browser / public IP 13.233.158.116
  → nginx :80
  → Django manage.py runserver 0.0.0.0:8000 --insecure
       (STOCKFLOW_DEBUG=0 in process env)
  → Django ORM (psycopg / django.db.backends.postgresql)
  → PostgreSQL 18.6 @ 127.0.0.1:5432  DB=stockflow  USER=stockflow
       [LIVE]

Side path (DR intent, not app runtime):
  → Aurora endpoint stockflow.cluster-c1qwm8yag9qz.ap-south-1.rds.amazonaws.com
       → stockflow-instance-1… @ 172.31.33.22:5432  [TCP OPEN from EC2 — MEASURED]

No Redis / ElastiCache / read replica / PgBouncer / Celery workers observed on host.
Background DB work: Django signals + `@transaction.atomic` model methods;
  management commands (rebuild balances, backups) — backup timer absent (prior audit).
```

**Request path:** `HTTP → nginx → Django view/API → ORM QuerySet → SQL → Postgres → Python serialize → HTML/JSON`

**Write path examples:** bill/purchase/dispatch/gate → `@transaction.atomic` → StockLedger insert → signal bumps `cached_stock`; party docs → `refresh_cached_balance` (4 aggregates via `movement_sum`).

---

## 3. Database Inventory

| Database | Engine | ORM / driver | Location | Evidence |
|---|---|---|---|---|
| `stockflow` (live) | PostgreSQL **18.6** (Ubuntu) | Django 6.x `django.db.backends.postgresql` | `127.0.0.1:5432` on EC2 | `MEASURED` `SELECT version()`, `app.env` |
| `postgres` / templates | same cluster | — | local | `MEASURED` `\l+` |
| Aurora `stockflow` cluster | RDS/Aurora (endpoint DNS) | not used by running app | `172.31.33.22:5432` private | `MEASURED` `getent hosts` + TCP open |
| Cache | Django default local-memory (ASSUMED; no Redis in env) | — | in-process | no `CACHES` Redis config in `settings.py` |
| Migrations | Django migrations under `core/migrations/` | — | repo | code |
| Pooling | none (`CONN_MAX_AGE` unset → disconnect per request default) | — | settings | code |
| Workers | 1 runserver parent + 1 reloader child | — | host | `MEASURED` `ps` |

**Key sizes (MEASURED):**

| Object | Live rows | Total size | Notes |
|---|---:|---|---|
| DB `stockflow` | — | 17 MB | |
| `core_stockledger` | 282 | 288 kB | 89 dead tuples |
| `core_bill` | 42 | 288 kB | index-heavy |
| `core_purchase` | 51 | 224 kB | |
| `core_dispatch` | 49 | 216 kB | |
| `core_product` | 40 | 120 kB | |
| `core_party` | 10 | 104 kB | |
| `core_expenseledger` | 57 | 480 kB | **indexes 432 kB** |

**Postgres settings (MEASURED):** `max_connections=100`, `shared_buffers=128MB`, `work_mem=4MB`, `effective_cache_size=4GB`, `statement_timeout=0`, `idle_in_transaction_session_timeout=0`.

---

## 4. Query Workload

| Endpoint / function | Queries/Request (ESTIMATED) | Rows scanned | Rows returned | Frequency (nginx sample) | Risk |
|---|---:|---|---|---|---|
| `GET /` dashboard | ~15–25 base + **~P** `on_hand` aggregates (P≈40) ≈ **55–65** | L_p per product (often full heap via seqscan) | 1 scalar × P | 62 hits current log | **HIGH @ scale** |
| `Party.outstanding_bills` (voucher UI) | ~2 list + **~B+P** adjust aggregates | adjust rows per doc | 1 × open docs | on receipt/payment screens | **HIGH @ scale** |
| `Party.ledger_rows` | 4 querysets (+ optional `balance_as_of`) | party docs in window | D rows | ledger / mobile | MEDIUM |
| `refresh_cached_balance` | lock + **4** `movement_sum` aggregates (+ snapshot upsert) | party bills/purchases/vouchers | 4 scalars | on every ledger write | MEDIUM |
| `/api/booking/material-balances/` | **2** (+ optional product name fetch) | all materials+usages for party | M+U events | 49 hits | MEDIUM (app CPU) |
| `/rate/eval/` | 1–2 category/product loads | tiny | graph | **161** hits (highest) | LOW DB |
| Sales/purchase reports | 1–few QS + Python over `[:2000]` | ≤2000 | ≤2000 | on demand | MEDIUM growth |
| Stock reports `_qty_maps` / aging | 1–2 ledger scans + cancel index | ≤L (282) | L | on demand | **HIGH if L→10⁵** |
| Gate / dispatch payload `_stock_impact_rows` | **1 aggregate per line** via `product.on_hand` | L_p | 1 × lines | gate confirm | MEDIUM |
| Context `notifications` + `branding` | 1 count + `CompanyProfile.get` | small | 1 | every HTML page | LOW now |
| Session middleware | 1 session read/write | session row | 1 | every request (`SESSION_SAVE_EVERY_REQUEST`) | LOW–MEDIUM |

**Lifetime window (MEASURED):** current `access.log` 2026-09-13 01:52→17:48 (~676 lines); prior day file ~1911 lines. App traffic is low hundreds of requests/day after subtracting scanners (**ESTIMATED**).

**Cluster lifetime stats (MEASURED, `stats_reset` null → since cluster start):** `xact_commit=166,372`, `tup_returned=43,503,655` → **~261 tuples returned / commit** (**CALCULATED**).

---

## 5. N+1 Queries

| Location | Caller | Query | N (current) | Queries now | Est. monthly* | Root cause |
|---|---|---|---:|---:|---:|---|
| `Product.on_hand` → `stock_qty` | `views.dashboard` `stock_value` | `SUM` on `core_stockledger` per product | P≈40 | **1+P** | ~40 × dashboard hits/mo | Hot path ignores `cached_stock` / `cached_on_hand` |
| same | `dashboard` `cost_rows` | same + costing | ≤8 | ≤8 | small | Same property |
| same | `api._stock_impact_rows` | same per dispatch line | lines≈1–5 | 1+N | gate volume | Loop + property |
| `Party.outstanding_bills` | voucher adjust UI (`views` ~926) | `bill.voucher_adjusts.aggregate(Sum)` | open bills ≈ tens | **2+B+P** (+ legacy text lookup) | O(docs)×voucher opens | Per-row aggregate instead of grouped annotate |
| `purchase_reports._qty` | report loops | `obj.lines.all()` if not prefetched | per purchase | extra | report clicks | Mitigated when `prefetch_related("lines")` used |
| `BookingLine.drawn_qty` | `Booking.ledger_rows` | uses prefetch cache when present | 0 extra if prefetched | 0 | — | **Already fixed pattern** when prefetch present |

\*Monthly = frequency × per-request count. Absolute traffic low; **scale risk** is the story, not current IOPS.

**Dashboard low-stock double-call trap (code):** if `low_stock_threshold > 0`, loop does `p.on_hand` twice per product (compare + store) → up to **2×500** aggregates. **MEASURED threshold today = 0.000** → path inactive. Still a latent multiplier.

---

## 6. Repeated Queries

| Query / operation | Calls | Rows/call | Total rows | Frequency |
|---|---:|---:|---:|---|
| Per-product ledger `SUM` (`on_hand`) | P per dashboard | ~L/P (avg ~7) | ~L scanned repeatedly | every dashboard |
| `CompanyProfile.objects.first()` via `.get()` | ≥1 per branded page (+ dashboard threshold) | 1 | 1 | every HTML request |
| `AppNotification` unread `COUNT` | 1 | ≤66 | small | every authenticated HTML |
| `movement_sum` 4× aggregates | 1 set per party cache refresh | party docs | 4 scans | each bill/purchase/voucher write |
| Stock report ledger iterator | 1 full pass | 282 | 282 | each stock report |
| `django_session` update | 1 write | 1 | 1 | every request |

Identical-params pattern: dashboard asks “what is on-hand?” P times instead of one `GROUP BY product_id` or reading `cached_stock`.

---

## 7. Complexity Hotspots

| Function | Time (app) | Space | Input (MEASURED) | Calls | Total work |
|---|---|---|---|---|---|
| `dashboard` → `on_hand` | O(P) queries; each SUM O(L_p) in engine | O(P) | P=40, L=282 | 1 / dashboard | ~40 aggregates |
| `outstanding_bills` | O(B+P) queries | O(open docs) | ~40–50 docs | voucher UI | O(docs) RTTs |
| `customer_material_balances` | O(M+U) Python merge | O(M+U + lots) | small today | 49 hits sampled | CPU-bound |
| `stock_reports._qty_maps` | O(L) | O(P) maps | L=282 | report | full ledger walk |
| `stock_reports.aging_report` | O(L) + FIFO lots | O(L) | L=282 | report | full ledger |
| `sales/purchase` report builders | O(min(n,2000)) | O(min(n,2000)) | n≪2000 | report | capped |
| `refresh_cached_balance` | O(1) sets of 4 aggregates | O(1) | party docs | writes | write amplification |
| `rebuild_all` | O(parties × docs) | O(1) | 10 parties | rare CLI | full rebuild |

Do **not** assert engine Big-O beyond plans below; app-side Big-O is from call structure.

---

## 8. Index Analysis

| Query pattern | Filter / order | Existing index | Risk | Evidence |
|---|---|---|---|---|
| Ledger by product | `product_id` (+ `created_at`) | `core_stockledger_product_id_*`, `core_stockl_product_c471bd_idx` (product, created_at) | Planner **seq-scans** at 282 rows; index used historically (`idx_scan` 11,935 on product_id) | MEASURED |
| Bills by party/date | party, `-bill_date` | `bill_party_date_recent`, `bill_date_recent` | Good match; used (`idx_scan` 852 / 1138) | MEASURED |
| Purchases by type/date | doc_type, date | `pur_type_date_recent` | Present | MEASURED schema |
| Voucher adjusts by bill | `bill_id` | `…_bill_id_…` | **Low usage** (`idx_scan=17`) vs N+1 call volume → many queries still seq-scan tiny adjust table | MEASURED EXPLAIN + stats |
| Party list search | `name/city/code ILIKE %…%` | code unique only; **no** trigram/GIN | LIKELY FULL SCAN at large N; today 10 rows | MEASURED EXPLAIN ILIKE |
| AR filters | `is_active`, `party_type`, `cached_balance` | **no** composite on party | Fine at 10 rows; gap if parties → 10⁴ | MEASURED `\d core_party` |
| Product active stock | `is_active`, `cached_stock` | `Index(is_active, cached_stock)` | Present but dashboard bypasses column | code + schema |
| Expense ledger | many composites | **27 indexes** | Index overhead ≫ table; write cost when used | MEASURED sizes |
| Unused indexes (sample) | various FKs | e.g. bill `irn`, dispatch `qr_token`, many `*_like` | Storage noise only at this size | MEASURED `idx_scan=0` |

**Tradeoff note (analysis only):** adding indexes is **not** recommended here as a fix — at current cardinality most “missing index” gaps are theoretical. The actionable gap is **application query shape** (N+1 / ignoring denormalized columns), not absent B-trees on 282-row tables.

---

## 9. Full Scan Risks

| Table | Query | Why may scan | Table size | Confidence | EXPLAIN? |
|---|---|---|---|---|---|
| `core_stockledger` | `SUM` filtered by `product_id` | Planner cost model prefers seq at tiny heap | 282 / 88 kB | **MEASURED FULL SCAN** (default plan) | Done — 0.1 ms |
| `core_stockledger` | `GROUP BY product_id` | Full heap aggregate | 282 | **MEASURED** seq scan | Done — 0.9 ms |
| `core_stockledger` | `ORDER BY created_at` | No standalone created_at index; sort after seq | 282 | **MEASURED** | Done |
| `core_partyvoucherbilladjust` | `SUM` by `bill_id` | Seq preferred; 135 rows | 135 | **MEASURED** | Done — 0.085 ms |
| `core_party` | `name ILIKE '%a%'` | Leading wildcard | 10 | **MEASURED** | Done |
| `core_unit`, `core_purchaseaccount` | ORM `.all()` / FK resolve | Tiny catalogs, huge seq_scan counts | 14 / 10 | LIKELY intentional seq | Stats only |
| Reports `icontains` party search | multi-OR ILIKE | No trigram | 10 now | LIKELY FULL SCAN @ scale | Optional |

Label: never claim “slow full scan” at this size — scans are **correct** for tiny tables. Risk is **scan amplification × frequency × growth**.

---

## 10. Join & Aggregation Analysis

| Work | Tables | Join / agg | Input sizes | Frequency | Potential work |
|---|---|---|---|---|---|
| Dashboard stock value | product × ledger | per-SKU SUM (not join) | 40 × ~7 | dashboard | Repeated small aggs |
| `movement_sum` | bill, purchase, voucher, voucherline | 4 independent SUMs + Exists | tens/party | writes | Write path CPU |
| Bill monthly chart | bill | `TruncMonth` + SUM | 42 | dashboard | Cheap |
| Top customers | bill ⋈ party name | GROUP BY party | 42 / 365d | dashboard | Cheap |
| Material balances | bookingmaterial, customermaterialusage | app-side merge (not SQL join) | small | high relative HTTP | App CPU |
| Stock value report | ledger ⋈ product ⋈ purchases/dispatch | Python indexes after scan | L=282 | reports | O(L) |
| Theoretical large×large | none evidenced in hot path | — | — | — | N/A today |

Separate **theoretical** join space from **actual**: Postgres is not joining million-row fact tables; Python is re-aggregating small sets repeatedly.

---

## 11. Connection Analysis

| Factor | Value | Evidence |
|---|---|---|
| App containers / hosts | 1 EC2 | MEASURED |
| Workers / process | 1 runserver worker | MEASURED `ps` |
| Connections / worker | ~1 (Django default; no pool) | ASSUMED/CALCULATED |
| **Max potential app** | **≈ 1** | CALCULATED |
| Observed `pg_stat_activity` | 9 cluster-wide; 1 active on `stockflow` during probe | MEASURED |
| `max_connections` | 100 | MEASURED |
| Headroom | large | CALCULATED |

**Not a bottleneck today.** Would become one only if deploying multi-worker Gunicorn/uWSGI **without** pooling/`CONN_MAX_AGE` math vs Aurora `max_connections`.

---

## 12. Transaction Analysis

| Pattern | Scope | Risk | Evidence |
|---|---|---|---|
| Many `@transaction.atomic` on model save/publish paths | document write + ledger + cache refresh | Correct for integrity; holds locks for duration of Python work inside | code |
| `refresh_cached_balance` | `select_for_update` on party + 4 aggregates + snapshot upsert | Fine at 10 parties; watch lock wait if concurrent cashiers | code |
| `idle_in_transaction_session_timeout=0` | unlimited | Long idle-in-tx possible if future code nests network I/O inside atomic | MEASURED setting |
| `statement_timeout=0` | unlimited | Runaway query unbounded | MEASURED |
| No measured lock contention | deadlocks=0 | — | MEASURED |

Do **not** claim lock contention without `pg_locks` / wait_event sampling under load (**REQUIRES METRICS**).

---

## 13. Bulk Operation Analysis

| Location | Pattern | Statement count | Batched equivalent |
|---|---|---|---|
| Voucher save (`views`) | delete lines/adjusts then insert loop | 1+1+N inserts | `bulk_create` |
| `migrate_mdb` / seeds | atomic blocks with loops | migration-time only | N/A runtime |
| `rebuild_all` | per-party refresh | O(parties) transactions | single SQL projection (conceptual) |
| Stock writers | append-only per movement | 1 insert / movement | appropriate |
| Expense empty tables | — | 0 | — |

No evidence of millions of per-row inserts in production traffic.

---

## 14. Database Network Work

Local socket Postgres → **near-zero network $** for live DB.

| Path | Estimate | Notes |
|---|---|---|
| Dashboard | ~40–65 result sets × tiny payloads (~100 B) | ESTIMATED |
| Material balances JSON | tens of rows × ~200 B | ESTIMATED |
| Report HTML | up to 2000 rows × ~0.5–2 KB rendered | ESTIMATED; app→browser not DB→app |
| Aurora (if backup/replication used) | cross-AZ / VPC | connectivity open; dump traffic **not observed** this session |

Formula: `rows × avg_payload × queries × frequency` — absolute bytes negligible vs EC2 egress user traffic. **PRICE NOT PROVIDED.**

---

## 15. AWS Database Cost Drivers

| Database work | AWS resource | Billing driver | Usage | Cost status |
|---|---|---|---|---|
| Live OLTP | EC2 local disk + Postgres process | EC2 instance-hours + EBS GB | Always-on t2.medium; DB 17 MB on 100 GB volume | Infra dominates; **PRICE NOT PROVIDED** |
| Buffer hits | local RAM (`shared_buffers` 128 MB) | none separate | 12.3M hits / 3k reads | MEASURED |
| Aurora cluster endpoint reachable | RDS/Aurora | instance-hours, storage, I/O | TCP open; app not pointed at it | **Likely largest DB $**; bill **REQUIRES METRICS** |
| Backups to S3 (intended) | S3 | GB-month, PUT | backup job absent / dump dir empty (prior audit) | not driving IOPS now |
| ElastiCache / OpenSearch | — | — | not present | N/A |
| Data transfer DB | none material (localhost) | — | — | N/A |

**Chain:** `N+1 query volume → still fits in memory → does not explain AWS bill → idle EC2 + possible idle Aurora do.`

---

## 16. Unit Economics

| Metric | Value | Class |
|---|---|---|
| Queries / dashboard request | ~55–65 (with P=40) | CALCULATED |
| Queries / open voucher adjust screen | ~2 + open docs | CALCULATED |
| Queries / material-balances API | ~2–3 | CALCULATED |
| Tuples returned / commit (lifetime) | ~261 | CALCULATED from MEASURED |
| DB size | 17 MB | MEASURED |
| Approx app requests / day | low hundreds (after scanners) | ESTIMATED from nginx |
| Queries / day (order of magnitude) | thousands–tens of thousands | ESTIMATED |
| Cost / request (DB) | **PRICE NOT PROVIDED** | — |
| Cost / request (infra allocated) | dominated by always-on host, not per-query | ASSUMED from sister audits |

---

## 17. Top 20 Database Problems

### P01 — Dashboard ignores `cached_stock`
- **Severity:** HIGH (scale) / LOW (absolute now)
- **Location:** `core/views.py` `dashboard` → `Product.on_hand` → `stock_qty`
- **Path:** GET `/` → sum(on_hand × sale_rate)
- **Problem:** N product ledger aggregates per page; denormalized column unused
- **Evidence:** code + P=40 MEASURED
- **Query count:** ~1+P (~41)
- **Rows:** scan amplification ≈ L_p / 1 per call; often seq over 282
- **Complexity:** O(P) queries
- **Frequency:** 62 hits in current access.log
- **Monthly work:** ESTIMATED hundreds–thousands of aggregates
- **AWS:** local Postgres CPU (tiny)
- **Cost driver:** future instance sizing pressure, not current $
- **Impact 4 × Freq 3 × Volume 2 × Conf 5 = 120**
- **Measure:** Django Debug Toolbar / `django.db.connection.queries` on one dashboard load; compare to `SUM(cached_stock*sale_rate)`

### P02 — `outstanding_bills` per-document aggregates
- **Severity:** HIGH @ scale
- **Location:** `core/models.py` `Party.outstanding_bills`
- **Path:** voucher form → outstanding list → optional exclude adjust
- **Problem:** classic N+1 `aggregate(Sum)` inside loops
- **Evidence:** code
- **Query count:** 2 + B + P (+ legacy)
- **Complexity:** O(open docs)
- **Impact 4 × Freq 2 × Volume 2 × Conf 5 = 80**
- **Measure:** count queries opening receipt screen for busiest party

### P03 — Stock reports full-ledger Python walks
- **Severity:** HIGH if L grows
- **Location:** `core/stock_reports.py` `_qty_maps`, cancel index, aging
- **Problem:** O(L) iterators; cancel matching in Python
- **Evidence:** code; L=282 MEASURED
- **Impact 4 × Freq 2 × Volume 3 × Conf 5 = 120**
- **Measure:** `EXPLAIN ANALYZE` on report QS; time report with L synthetic

### P04 — Seq-scan preference on ledger (correct now, dangerous later)
- **Severity:** MEDIUM
- **Location:** planner + `core_stockledger`
- **Evidence:** EXPLAIN ANALYZE MEASURED (seq 0.1 ms; indexed 0.25 ms with seqscan off)
- **Impact 3 × Freq 4 × Volume 2 × Conf 5 = 120**
- **Measure:** re-EXPLAIN when L > 50k

### P05 — Gate/dispatch `on_hand` per line
- **Severity:** MEDIUM
- **Location:** `core/api.py` `_stock_impact_rows`
- **Impact 3 × Freq 2 × Volume 2 × Conf 5 = 60**

### P06 — Expense table index bloat
- **Severity:** MEDIUM (writes)
- **Location:** `core_expenseledger` 27 indexes / 16 kB heap
- **Impact 2 × Freq 1 × Volume 2 × Conf 5 = 20**

### P07 — Session save every request
- **Severity:** LOW–MEDIUM
- **Location:** `SESSION_SAVE_EVERY_REQUEST=True`; `django_session` 4684 updates
- **Impact 2 × Freq 4 × Volume 1 × Conf 5 = 40**

### P08 — Unbounded `statement_timeout` / idle-in-tx timeout
- **Severity:** MEDIUM (ops)
- **Location:** Postgres settings both `0`
- **Impact 3 × Freq 1 × Volume 3 × Conf 5 = 45**

### P09 — Party search leading-wildcard ILIKE
- **Severity:** LOW now / HIGH @ 10k parties
- **Location:** `views` party list filters
- **Impact 2 × Freq 2 × Volume 1 × Conf 5 = 20**

### P10 — Reports cap 2000 then Python aggregate
- **Severity:** MEDIUM
- **Location:** `sales_reports.py`, `purchase_reports.py`
- **Impact 3 × Freq 2 × Volume 3 × Conf 5 = 90**

### P11 — `CompanyProfile.get()` / notification count every page
- **Severity:** LOW
- **Impact 1 × Freq 5 × Volume 1 × Conf 5 = 25**

### P12 — `refresh_cached_balance` 4-aggregate write tax
- **Severity:** MEDIUM
- **Location:** `party_balance.movement_sum`
- **Impact 3 × Freq 3 × Volume 2 × Conf 5 = 90**

### P13 — Dead tuples on hot tables without recent manual vacuum
- **Severity:** LOW
- **Location:** stockledger 89 dead / 282 live; bill/purchase dead ratios high
- **Impact 2 × Freq 2 × Volume 2 × Conf 4 = 32**
- **Measure:** bloat query / `pgstattuple` optional

### P14 — No connection pooling before multi-worker deploy
- **Severity:** LOW now / HIGH if scaled naively
- **Impact 2 × Freq 1 × Volume 1 × Conf 4 = 8**

### P15 — Aurora provisioned while app uses local Postgres
- **Severity:** HIGH for **$**, LOW for latency
- **Evidence:** DNS + TCP open MEASURED; app `DB_HOST=127.0.0.1`
- **Impact 5 × Freq 5 × Volume 1 × Conf 4 = 100** (freq = always-on billing)
- **Cost:** PRICE NOT PROVIDED — check Cost Explorer RDS line

### P16 — Material balances high frequency, moderate DB
- **Severity:** LOW DB / MEDIUM app CPU
- **Impact 2 × Freq 4 × Volume 2 × Conf 5 = 80**

### P17 — Catalog table seq_scan storms (`core_unit` 17k scans)
- **Severity:** LOW (tiny)
- **Impact 1 × Freq 4 × Volume 1 × Conf 5 = 20**

### P18 — Adjust-table N+1 vs underused bill_id index
- **Severity:** MEDIUM
- **Tied to P02**
- **Impact 3 × Freq 2 × Volume 2 × Conf 5 = 60**

### P19 — Production/dispatch annotate paths that SUM ledger in SQL (good) vs property (bad)
- **Severity:** INFO / inconsistency
- **Location:** production/dispatch forms use `.annotate(su=Sum(ledger…))` while dashboard uses property
- **Evidence:** `views.py` ~1256–1578 vs dashboard ~185
- **Impact 2 × Freq 2 × Volume 2 × Conf 5 = 40** (shows fix pattern already in repo)

### P20 — No read replica / no statement logging in prod
- **Severity:** observability gap
- **Impact:** cannot rank slow queries without enabling `pg_stat_statements` / log_min_duration
- **Conf 5** that visibility is missing

---

## 18. Priority Matrix

Score = Impact × Frequency × Data Volume × Confidence (1–5 each).

| Priority | Problem | Impact | Freq | Volume | Conf | Score |
|---:|---|---:|---:|---:|---:|---:|
| 1 | P01 Dashboard `on_hand` N+1 | 4 | 3 | 2 | 5 | 120 |
| 2 | P03 Stock report O(L) walks | 4 | 2 | 3 | 5 | 120 |
| 3 | P04 Ledger seq-scan @ growth | 3 | 4 | 2 | 5 | 120 |
| 4 | P15 Idle Aurora billing risk | 5 | 5 | 1 | 4 | 100 |
| 5 | P10 Report `[:2000]` Python | 3 | 2 | 3 | 5 | 90 |
| 6 | P12 Balance refresh 4-agg writes | 3 | 3 | 2 | 5 | 90 |
| 7 | P02 `outstanding_bills` N+1 | 4 | 2 | 2 | 5 | 80 |
| 8 | P16 Material-balances frequency | 2 | 4 | 2 | 5 | 80 |
| 9 | P05 Gate on_hand per line | 3 | 2 | 2 | 5 | 60 |
| 10 | P18 Adjust aggregates | 3 | 2 | 2 | 5 | 60 |
| 11 | P08 Timeouts disabled | 3 | 1 | 3 | 5 | 45 |
| 12 | P07 Session every request | 2 | 4 | 1 | 5 | 40 |
| 13 | P19 Inconsistent stock read APIs | 2 | 2 | 2 | 5 | 40 |
| 14 | P13 Dead tuples / bloat watch | 2 | 2 | 2 | 4 | 32 |
| 15 | P11 Per-page chrome queries | 1 | 5 | 1 | 5 | 25 |
| 16 | P06 Expense index overweight | 2 | 1 | 2 | 5 | 20 |
| 17 | P09 Party ILIKE | 2 | 2 | 1 | 5 | 20 |
| 18 | P17 Catalog seq scans | 1 | 4 | 1 | 5 | 20 |
| 19 | P14 Pooling before scale-out | 2 | 1 | 1 | 4 | 8 |
| 20 | P20 Missing pg_stat_statements | — | — | — | 5 | observability |

---

## 19. Measurement Plan

Only metrics that close gaps found above:

1. **`EXPLAIN (ANALYZE, BUFFERS)`** on: dashboard-equivalent `SUM` per product vs single `GROUP BY`; `outstanding_bills` adjust sums; stock report ledger filters — re-run when L > 10k.
2. **Enable `pg_stat_statements`** (read-only extension) — top total_time / calls / rows.
3. **Django query count** on `/`, receipt new, material-balances, one stock report (`connection.queries` in a staging request or middleware counter).
4. **Postgres:** `pg_stat_activity` (connections, `wait_event`), `pg_stat_database` (xact, blks, temp), `pg_stat_user_tables` (seq vs idx) — already sampled; trend weekly.
5. **IOPS / CPU:** CloudWatch on EC2 + (if Aurora billed) RDS CPU, ReadIOPS, FreeableMemory — **REQUIRES AWS console**.
6. **Lock waits:** sample `pg_locks` during concurrent bill+receipt entry — only if users report hangs.
7. **Cache hit:** already 99.98%; alert if `< 95%`.
8. **Aurora:** Cost Explorer RDS line items; confirm whether instance is provisioned 24/7; compare to local-only architecture.
9. **Row growth:** weekly `n_live_tup` for `core_stockledger`, bills, voucher adjusts.
10. **Network:** ignore localhost; measure only if app `DB_HOST` ever points at Aurora.

---

## 20. Final Verdict

**Worst bottleneck today:** not Postgres engine time — **application query multiplication** (`on_hand` / `outstanding_bills`) plus **always-on AWS footprint** (EC2 + reachable Aurora). Local DB latency for sampled plans is **sub-millisecond**.

**Biggest source of repeated work:** per-product ledger `SUM` via `Product.on_hand` on dashboard (and gate stock impact), despite `cached_stock` maintenance.

**Highest-query endpoint:** `GET /` dashboard (~55–65 queries ESTIMATED at P=40). Highest **hit count** endpoint: `/rate/eval/` (low DB).

**Biggest scan:** lifetime `core_stockledger` seq_tup_read **1.46M** across **8.3k** seq scans — full-heap habits at tiny cardinality (**MEASURED**).

**Where N+1s are:** `views.dashboard` stock value; `Party.outstanding_bills`; `api._stock_impact_rows`; latent double `on_hand` in low-stock loop when threshold > 0.

**Queries needing EXPLAIN ANALYZE next (after growth or under load):** stock report date-filtered ledger; party ledger four-way movement; voucher outstanding grouped adjust query (conceptual replacement — do not implement here).

**Indexes worth investigating (not adding blindly):** whether `cached_stock` composite is ever used in plans once hot paths read it; expenseledger index set vs write cost; party `(is_active, party_type)` only if party count grows. Composite for ledger already exists — planner correctly ignores it at 282 rows.

**Connection usage:** **not excessive** (≈1 app connection vs max 100).

**What likely drives AWS $ related to “database”:** **Aurora/RDS idle capacity** (TCP open, not app DSN) + **EC2/EBS** hosting local Postgres — **not** query IOPS. Confirm with Cost Explorer (**PRICE NOT PROVIDED**).

### First 5 investigations (measure only — no fixes in this engagement)

1. Capture exact `connection.queries` length + SQL for one dashboard load.  
2. Cost Explorer: RDS/Aurora monthly $ vs EC2.  
3. Install/enable `pg_stat_statements`; pull top 20 by `total_exec_time`.  
4. Re-`EXPLAIN ANALYZE` ledger `GROUP BY product_id` after estimating 12-month row growth.  
5. Trace one receipt screen through `outstanding_bills` query count for the largest party.

---

*Analysis-only deliverable. Sister docs: `COMPLEXITY-COST-ANALYSIS.md`, `AWS-COST-FORENSIC-AUDIT.md`.*
