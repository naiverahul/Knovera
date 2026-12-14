# Complexity & Cost Analysis

**Target host:** `ubuntu@13.233.158.116` (SSH key `/Users/admin/Stockflow.pem`)  
**Analyzed at:** 2026-09-13 UTC  
**Mode:** Analysis only — no code, schema, or AWS changes.

**Applied 2026-09-15 (code):** Redis/LocMem snapshots so repeat reads skip Postgres.

- `POST /rate/eval/` cache HIT no longer loads product/category (`rate_eval_cache` product version + prod→category map).
- Dashboard KPIs (`/`) snapshot keyed by date + write epoch (`hot_cache`).
- Booking picker APIs `material-balances` + `standing` snapshot keyed by party/filters + write epoch.
- Signals bump epochs on stock/bill/purchase/dispatch/booking/voucher/product writes; `ProductRateValue` bumps rate-eval product version.
- Booking product report HTML no longer walks events twice (CSV vs HTML split).
- Low-stock notify reads `cached_stock`, not ledger `on_hand`.

Prod 2026-09-15: gunicorn + `STOCKFLOW_DEBUG=0` + Redis `PONG` on db1. Rate-eval result keys were empty (TTL 120s); only version keys present — HIT path still paid ORM before this change.

---

## Executive Summary

1. **Bill is almost all idle compute.** Host is `t2.medium` (2 vCPU / 4 GiB) in `ap-south-1b`, CPU idle ≈ **99.5%**, load ≈ **0.1–0.26**. Application work is not driving the AWS bill today.
2. **Dataset is tiny.** PostgreSQL DB ≈ **17 MB**. Approx rows: 10 parties, 42 bills, 51 purchases, 49 dispatches, 282 stock ledger, 40 products. Algorithmic hotspots exist but current absolute work is small.
3. **Infrastructure cost dominates algorithm cost.** On-Demand `t2.medium` in Mumbai ≈ **$0.0496/hr ≈ $36.21/mo** (published regional list). Plus **100 GB** root EBS (~5% used). Formula: `hours × $/hr + GB × $/GB-mo`.
4. **Always-on Playwright Chromium** holds ~**350–400+ MiB RSS** for PDF printing even when idle. Disk cache **656 MB**. Memory tax permanent for rare print path.
5. **App runs as** `manage.py runserver … --insecure` **with** `DEBUG=True`**.** Single-process Django; not multi-worker. DEBUG adds CPU/memory/query overhead and is unsafe for public internet.
6. **Dashboard still uses** `Product.on_hand` **(ledger aggregate) per finished product** even though `cached_stock` exists. At P≈40 this is cheap; at 10×–100× products × ledger growth it becomes an N×L multiplier.
7. `Party.outstanding_bills()` **does one aggregate query per open bill/purchase** (classic N+1). Current B≈40 → ~O(B) queries; scales linearly with open documents.
8. **Hottest HTTP path in nginx logs:** `POST /rate/eval/` (161 hits in current log). CPU work is O(variables+formulas) via simpleeval — small per call, high relative frequency.
9. **Reports (**`sales`**/**`purchase`**/**`stock`**/**`customer-detailed`**) load up to ~2,000 rows into Python** and iterate. Caps bound worst case; still O(n) memory + CPU per report request.
10. **Postgres healthy at this size:** cache hit **99.98%**, DB on local disk (same EC2 — no RDS line item). Cost driver is EC2+EBS hours, not IOPS.

---

## 1. Application Architecture

```text
Browser / Cloudflare / public IP
 ↓
nginx :80 (proxy)
 ↓
Django manage.py runserver :8000 --insecure  (DEBUG=True)
 ↓
PostgreSQL 18 on localhost:5432  (DB name: stockflow)
 ↓
Side processes:
  - Playwright Chromium (PDF via PdfRenderMiddleware)
  - amazon-ssm-agent
  - bacula-sd (misconfigured; archive path missing)
 ↓
AWS
  - EC2 t2.medium i-041381eb89f3a0da5
  - EBS 100 GB root (xvda), ~4.4 GB used
  - Public IPv4 13.233.158.116 (ap-south-1b)
  - No Docker / no RDS / no ElastiCache observed
```

**App:** Django 6.x inventory/ERP (Orflax ERP / Stockflow) — parties, bills, purchases, dispatch/gate, booking, production, rate engine, reports, mobile/PWA APIs, PDF print.

---

## 2. Complexity Hotspots


| Rank | Location                              | Operation                           | Time                       | Space           | Input (MEASURED)      | Total Work (ESTIMATED)       | Severity                 |
| ---- | ------------------------------------- | ----------------------------------- | -------------------------- | --------------- | --------------------- | ---------------------------- | ------------------------ |
| 1    | `views.dashboard` → `Product.on_hand` | Per-product ledger SUM              | O(P × L_p) or O(P) queries | O(P)            | P≈40, L≈282           | ~40 aggregates / dashboard   | HIGH (scale) / LOW (now) |
| 2    | `Party.outstanding_bills`             | Aggregate per bill/purchase         | O(B) queries               | O(B)            | B≈40–50               | ~B DB round-trips / call     | HIGH (scale)             |
| 3    | `Party.ledger_rows`                   | Load bills+purchases+vouchers, sort | O(D log D)                 | O(D)            | D≈ party docs (~tens) | tens of rows + sort          | MEDIUM                   |
| 4    | `stock_reports` ledger walk           | Iterator over ledger                | O(L)                       | O(P) maps       | L=282                 | 282 row inspections / report | MEDIUM                   |
| 5    | `pdf._Worker` + Chromium              | HTML→PDF render                     | O(DOM)                     | O(100s MiB RSS) | always-on             | resident memory tax          | HIGH (infra)             |
| 6    | `rate_eval` / `rate_engine.full_eval` | Formula graph eval                  | O(V+F)                     | O(V+F)          | V≈15, F≈6             | cheap × high frequency       | MEDIUM                   |
| 7    | Report builders `[:2000]`             | Cap then Python loop                | O(min(n,2000))             | O(min(n,2000))  | n≪2000 now            | bounded                      | MEDIUM                   |
| 8    | `dashboard` low-stock loop            | Scan products × `on_hand`           | O(P) queries               | O(P)            | P≤500 slice           | up to 500 aggregates         | MEDIUM                   |
| 9    | Django DEBUG + runserver              | Extra instrumentation               | —                          | elevated RSS    | every request         | constant overhead            | MEDIUM                   |
| 10   | `ar_ap_totals`                        | 1 CASE SUM on `cached_balance`      | O(1) aggregates            | O(1)            | 10 parties            | cheap                        | LOW                      |


---

## 3. Database Hotspots


| Endpoint / path        | Queries                                      | Rows Scanned     | Rows Returned    | Repetition           | Severity   |
| ---------------------- | -------------------------------------------- | ---------------- | ---------------- | -------------------- | ---------- |
| Dashboard stock value  | ~1 + P `on_hand` aggregates                  | L_p per product  | 1 scalar each    | every dashboard hit  | HIGH@scale |
| Dashboard AR/AP        | 1                                            | parties          | 2 scalars        | every dashboard      | LOW        |
| `outstanding_bills`    | ~2 + B aggregates (+ legacy lookup)          | adjusts per bill | 1 each           | voucher / receipt UI | HIGH@scale |
| `ledger_rows`          | 4 querysets (bills/purchases/lines/vouchers) | all in window    | D rows           | ledger / mobile      | MEDIUM     |
| `/rate/eval/`          | 1–2 category/product fetches                 | tiny             | 1 category graph | highest log volume   | LOW DB     |
| Stock reports          | 1 ledger scan (+ related)                    | ≤L               | L                | report clicks        | MEDIUM     |
| Sales/purchase reports | capped QS ≤2000                              | ≤2000            | ≤2000            | report clicks        | MEDIUM     |


**MEASURED DB health:** `blks_hit/(hit+read)` = **99.98%**. `tup_returned / xact_commit` ≈ **261**. Lifetime commits ≈ **166k** (since stats reset / cluster life — not per-day alone).

Execution plans: **not captured.** Exact index vs seq-scan complexity requires `EXPLAIN ANALYZE` on production queries.

---

## 4. Network Hotspots


| Operation                                        | Calls                     | Payload     | Frequency               | Potential Impact                 |
| ------------------------------------------------ | ------------------------- | ----------- | ----------------------- | -------------------------------- |
| `/rate/eval/`                                    | 161 in current access.log | small JSON  | highest among app paths | CPU on app process, not egress $ |
| Dashboard `/`                                    | 61                        | HTML+charts | session start           | multi-query page                 |
| `/api/booking/material-balances/`                | 49                        | JSON        | booking UI              | DB + CPU                         |
| `/reports/customer-detailed/`                    | 30                        | HTML/PDF?   | reporting               | heavier page                     |
| PDF `?format=pdf`                                | rare in sampled paths     | PDF binary  | print                   | Chromium CPU spike               |
| Internet scan noise (`/.env`, TLS garbage → 400) | present                   | tiny        | continuous              | negligible $; security noise     |


No S3 / CloudFront / NAT Gateway observed on host. Egress cost = EC2 public-IP data transfer only (PRICE NOT PROVIDED for exact GB).

Nginx access logs sampled: **~669** lines current + **~1911** rotated ≈ **2580** requests across ~2 calendar days of log retention visible — **ESTIMATED** low hundreds of real user requests/day after subtracting scanners.

---

## 5. Memory Hotspots


| Location                         | Data Size                  | Space Complexity | Potential Issue                       |
| -------------------------------- | -------------------------- | ---------------- | ------------------------------------- |
| Playwright Chromium + driver     | ~350–400+ MiB RSS MEASURED | O(1) resident    | Always allocated; ~10% of 3.8 GiB     |
| Django runserver worker          | ~135 MiB RSS MEASURED      | O(1)+request     | DEBUG grows with query logging        |
| Playwright browser cache on disk | 656 MiB MEASURED           | O(1)             | Disk; not EBS cost-critical at 100 GB |
| `ledger_rows` row list           | O(D) dicts                 | O(D)             | Amplifies at large party history      |
| Report `[:2000]` materialization | ≤2000 ORM rows × copies    | O(n)             | Cap prevents unbounded; still heavy   |
| Postgres `shared_buffers`        | 128 MB MEASURED            | O(1)             | Fine for 17 MB DB                     |


Host: **3.8 GiB total**, **~946 MiB used**, **~2.9 GiB available** — not memory-starved now.

---

## 6. Cost Drivers


| Operation / resource          | AWS Resource               | Workload Driver     | Billing Dimension                               | Cost Status                                                         |
| ----------------------------- | -------------------------- | ------------------- | ----------------------------------------------- | ------------------------------------------------------------------- |
| Instance always on 24×7       | EC2 `t2.medium`            | wall-clock hours    | instance-hours                                  | **PRIMARY** — ESTIMATED ~$36.21/mo On-Demand list                   |
| Root volume 100 GB            | EBS                        | provisioned GB      | GB-month                                        | **SECONDARY** — PRICE NOT PROVIDED (region/type); usage only 4.4 GB |
| Public IPv4                   | EC2 networking             | association         | IP-hour (if Elastic/public IPv4 charge applies) | ASSUMED possible; confirm in Cost Explorer                          |
| App CPU from reports/PDF/rate | EC2 CPU credits (t2)       | bursts              | included / CPU-credit if exhausted              | LOW now (idle 99.5%)                                                |
| Postgres I/O                  | same EBS                   | queries             | included in EBS                                 | LOW (tiny DB, 99.98% cache)                                         |
| Logging                       | CloudWatch / local journal | 41 MB journal local | if CW agent shipping                            | SSM present; CW agent not observed                                  |
| Data transfer                 | Internet egress            | HTML/PDF/API        | GB-out                                          | LOW at current traffic                                              |
| RDS / Lambda / S3 / NAT       | —                          | —                   | —                                               | **Not present on this host**                                        |


**Do not invent bill total.** Actual invoice needs Cost Explorer / CUR.

**Formula (compute):**

```text
EC2_monthly ≈ 730 × $0.0496  ≈ $36.21   (ap-south-1 t2.medium On-Demand list; ESTIMATED)
EBS_monthly = 100 × $/GB-mo               (PRICE NOT PROVIDED — verify gp2/gp3 rate)
Total_infra ≈ EC2_monthly + EBS_monthly + IPv4 + egress
```

---

## 7. Unit Economics

```text
$/request:
  ESTIMATED — if monthly infra ≈ $40–50 ASSUMED band and
  ~5,000–15,000 app requests/month ESTIMATED from log density:
  ≈ $0.003 – $0.01 / request
  Label: ESTIMATED (traffic incomplete; bill not pulled)

$/1,000 requests: ESTIMATED ≈ $3 – $10

$/order (bill create):
  Cannot allocate — request mix dominated by /rate/eval/ previews.
  Status: REQUIRES MEASUREMENT (tag costs by feature)

$/user:
  Concurrent users appear single-digit from sessions (usersession≈19).
  Infra ≈ fixed monthly / active users → high $/user because fixed EC2.
  Status: ESTIMATED qualitatively; no Cognito/user-hour meter
```

Only values supported by evidence above; no claim of measured AWS invoice.

---

## 8. Scaling Model

Baseline inputs (MEASURED): P_party=10, P_prod=40, L=282, B=42, Voucher≈78.


| Scale  | Input                                 | CPU Work                                                  | DB Work                                   | Network Work                            | Cost Behavior                               |
| ------ | ------------------------------------- | --------------------------------------------------------- | ----------------------------------------- | --------------------------------------- | ------------------------------------------- |
| 1×     | current                               | negligible vs idle EC2                                    | tiny; cache hit ~100%                     | low hundreds req/day                    | **Bill ≈ fixed EC2+EBS**                    |
| 10×    | ~400 products, ~3k ledger, ~400 bills | dashboard/on_hand & reports noticeable                    | N+1 outstanding_bills bites               | still usually <1 t2.medium              | still mostly instance-hours                 |
| 100×   | ~4k products, ~28k ledger, ~4k bills  | dashboard O(P) aggregates + report scans dominate latency | query storms; need indexes/plans          | may need multi-worker / larger instance | **may force larger EC2 or split RDS**       |
| 1,000× | ~40k products, ~280k ledger           | O(P×L) style paths unsafe without caches                  | DB CPU/IOPS become real $ if moved to RDS | PDF concurrency queues on one Chromium  | cost shifts DB+compute; not “O(n²)=$” alone |


```text
CODE → WORK → RESOURCE → USAGE → COST

Today: CODE hotspots exist, but USAGE is so low that RESOURCE (t2.medium 24×7) sets COST.
```

---

## 9. Top 20 Findings

### Finding #1

```text
Severity: CRITICAL (cost) / LOW (app CPU)

Location: EC2 host i-041381eb89f3a0da5
Function: n/a (infrastructure)
Execution Path: Instance running 24×7 → billed instance-hours
Time Complexity: n/a
Space Complexity: n/a
Input Size: 2 vCPU, 4 GiB, idle ≈99.5% (MEASURED)
Execution Frequency: continuous
Approximate Work: wall-clock hours, not algorithm ops
Database Queries: n/a
Rows Scanned: n/a
Network Calls: n/a
AWS Resource: EC2 t2.medium ap-south-1
Cost Driver: instance-hours (~$0.0496/hr list)
Evidence: MEASURED metadata + sar; ESTIMATED price from public list
Impact: 5
Confidence: 5
Priority: 25
Why It Matters: Nearly all monthly spend is paying for idle capacity relative to current dataset and traffic.
```

### Finding #2

```text
Severity: HIGH (cost)

Location: EBS /dev/xvda 100 GB
Function: n/a
Execution Path: Root volume provisioned 100 GB → 4.4 GB used (5%)
Time / Space: n/a
Input Size: 100 GB provisioned (MEASURED)
Execution Frequency: continuous
Approximate Work: storage GB-month
AWS Resource: EBS
Cost Driver: provisioned GB (not used GB)
Evidence: MEASURED df/lsblk; PRICE NOT PROVIDED
Impact: 4
Confidence: 4
Priority: 16
Why It Matters: Storage bill tracks provisioned size; ~95% unused headroom at current growth.
```

### Finding #3

```text
Severity: HIGH (memory / reliability)

Location: core/pdf.py _Worker + Playwright Chromium
Function: html_to_pdf / PdfRenderMiddleware
Execution Path: Request ?format=pdf → middleware → Playwright page.pdf
Time Complexity: O(DOM size) per conversion
Space Complexity: O(100s MiB) resident process
Input Size: always-on browser after first PDF (MEASURED processes since 14:05)
Execution Frequency: print actions (low in logs) but process stays warm
Approximate Work: ~200ms render (code comment) + permanent RSS
Database Queries: 0 extra (uses already-rendered HTML)
Network Calls: 0 (assets rewritten to file://)
AWS Resource: EC2 memory / CPU burst on print
Cost Driver: forces larger instance sooner; burns RAM on t2.medium
Evidence: MEASURED process list + 656 MB cache dir
Impact: 4
Confidence: 5
Priority: 20
Why It Matters: Rare feature holds permanent memory on a 4 GiB box.
```

### Finding #4 -Done

```text
Severity: HIGH @scale / LOW absolute now

Location: core/models.py Product.stock_qty / on_hand
Function: on_hand property
Execution Path: Dashboard → finished products → p.on_hand → ledger aggregate
Time Complexity: O(P) queries × O(L_p) scan per product (plan unknown)
Space Complexity: O(1) per call
Input Size: P≈40 active products, L=282 (MEASURED)
Execution Frequency: each dashboard load (+ low-stock loop up to 500)
Approximate Work: ~40–500 aggregate queries / dashboard (ESTIMATED)
Database Queries: one aggregate per product touched
Rows Scanned: ledger rows for that product (EXPLAIN not run)
Network Calls: 0
AWS Resource: EC2 CPU + local Postgres
Cost Driver: CPU/latency; at scale may inflate instance size
Evidence: MEASURED counts + code path; ESTIMATED query count
Impact: 4
Confidence: 4
Priority: 16
Why It Matters: cached_stock exists but dashboard still uses on_hand (ledger path).
```

### Finding #5 -Done

```text
Severity: HIGH @scale

Location: core/models.py Party.outstanding_bills
Function: outstanding_bills
Execution Path: Receipt/payment UI → outstanding_bills → per-bill aggregate
Time Complexity: O(B) DB round-trips
Space Complexity: O(B)
Input Size: B≈42 bills + purchases (MEASURED)
Execution Frequency: voucher screens
Approximate Work: ≈ B aggregates + note loops
Database Queries: ~2 list queries + B Sum aggregates (+ optional legacy)
Rows Scanned: adjust rows per bill
Network Calls: 0
AWS Resource: Postgres on EC2
Cost Driver: query amplification → CPU
Evidence: code inspection; ESTIMATED from row counts
Impact: 4
Confidence: 5
Priority: 20
Why It Matters: Classic N+1; cost multiplies linearly with open documents.
```

### Finding #6 - Done

```text
Severity: MEDIUM

Location: core/models.py Party.ledger_rows
Function: ledger_rows
Execution Path: Party ledger / AR reports / mobile → load docs → sort → running balance
Time Complexity: O(D log D) sort + O(D) balance walk
Space Complexity: O(D)
Input Size: D ≈ bills+purchases+vouchers for party (tens today)
Execution Frequency: ledger views, reports
Approximate Work: tens of rows today; grows with party history
Database Queries: up to 4 filtered querysets
Rows Scanned: in-window docs
Network Calls: 0
AWS Resource: EC2 CPU + memory
Cost Driver: CPU/memory per ledger view
Evidence: code; MEASURED small D
Impact: 3
Confidence: 5
Priority: 15
Why It Matters: Seeds balance via snapshot path (good) but still materializes all window rows in Python.
```

### Finding #7 - Done

```text
Severity: MEDIUM (ops / security / waste)

Location: process cmdline + settings
Function: manage.py runserver --insecure; DEBUG=True
Execution Path: Every HTTP request through single-threaded-ish dev server
Time Complexity: extra DEBUG work per request
Space Complexity: elevated
Input Size: all traffic
Execution Frequency: continuous
Approximate Work: debug toolbar/query logging overhead (qualitative)
Database Queries: possibly duplicated logging cost
AWS Resource: EC2
Cost Driver: CPU/memory overhead; weaker concurrency → larger instance sooner
Evidence: MEASURED process + django.setup() DEBUG True
Impact: 4
Confidence: 5
Priority: 20
Why It Matters: Production traffic on development server increases resource use and risk.
```

### Finding #8 - Done

```text
Severity: MEDIUM

Location: /rate/eval/ → rate_engine.full_eval
Function: rate_eval
Execution Path: Bill UI keystrokes → POST JSON → simpleeval formulas
Time Complexity: O(V + F) topological eval
Space Complexity: O(V + F)
Input Size: V≈15 variables, F≈6 formulas (MEASURED table sizes)
Execution Frequency: highest path in access.log (161)
Approximate Work: tiny CPU × many calls
Database Queries: 1–2
Rows Scanned: category definition
Network Calls: 1 HTTP per eval
AWS Resource: EC2 CPU
Cost Driver: request volume, not heavy math
Evidence: MEASURED logs + table counts
Impact: 3
Confidence: 5
Priority: 15
Why It Matters: Dominant request type; still cheap per call at current formula size.


```

### Finding #9 -Done

```text
Severity: MEDIUM

Location: core/stock_reports.py ledger accumulation
Function: stock period / inventory report helpers
Execution Path: Report → iterator over StockLedger
Time Complexity: O(L)
Space Complexity: O(P) for maps
Input Size: L=282 (MEASURED)
Execution Frequency: report pages
Approximate Work: 282 inspections / run
Database Queries: 1 (+ cancel index)
Rows Scanned: ≤L
Network Calls: 0
AWS Resource: EC2 + Postgres
Cost Driver: grows linearly with ledger history
Evidence: MEASURED L + code
Impact: 3
Confidence: 4
Priority: 12
Why It Matters: Correct streaming pattern (iterator) but full-history reports still O(L).
Mitigation (Tier 1, applied): under/over stock, value_analysis(as_of=today), and mobile
current-qty reads use Product.cached_stock / _cached_qty_map — O(P), no ledger walk.
Period opening, historical as_of, aging, stock_summary still O(L) via _qty_maps.
```

### Finding #10

```text
Severity: MEDIUM

Location: sales_reports / purchase_reports
Function: various builders with [:2000] / [:1200] / [:800]
Execution Path: Report request → QS slice → Python group/sort
Time Complexity: O(n) with n≤2000
Space Complexity: O(n)
Input Size: n≪2000 now
Execution Frequency: report UI
Approximate Work: ≤2000 line objects in memory
Database Queries: 1–few with prefetch sometimes
Rows Scanned: ≤2000
Network Calls: 0–1 PDF
AWS Resource: EC2 memory
Cost Driver: memory spikes on report+PDF combo
Evidence: code caps; MEASURED small tables
Impact: 3
Confidence: 4
Priority: 12
Why It Matters: Caps bound blast radius; still heavy if many concurrent report users.
```

### Finding #10 -Done

```text
Severity: MEDIUM

Location: sales_reports / purchase_reports
Function: various builders with [:2000] / [:1200] / [:800]
Execution Path: Report request → QS slice → Python group/sort
Time Complexity: O(n) with n≤2000
Space Complexity: O(n)
Input Size: n≪2000 now
Execution Frequency: report UI
Approximate Work: ≤2000 line objects in memory
Database Queries: 1–few with prefetch sometimes
Rows Scanned: ≤2000
Network Calls: 0–1 PDF
AWS Resource: EC2 memory
Cost Driver: memory spikes on report+PDF combo
Evidence: code caps; MEASURED small tables
Impact: 3
Confidence: 4
Priority: 12
Why It Matters: Caps bound blast radius; still heavy if many concurrent report users.
```

### Finding #11 - Done

```text
Severity: MEDIUM

Location: views.dashboard low_stock + cost_rows
Function: dashboard
Execution Path: Loop products → on_hand / costing.average_raw_cost
Time Complexity: O(P) + costing history work
Space Complexity: O(P)
Input Size: up to 500 products scanned for low stock
Execution Frequency: dashboard
Approximate Work: up to hundreds of on_hand reads
Database Queries: multi
Rows Scanned: price_history / ledger
Network Calls: 0
AWS Resource: EC2 + Postgres
Cost Driver: dashboard latency → perceived need for bigger box
Evidence: code path
Impact: 3
Confidence: 4
Priority: 12
Why It Matters: Multiple independent scans on one page multiply work.
Mitigation: low_stock filters cached_stock__lt (SQL, [:8]). cost_rows uses
average_raw_cost_map + latest_purchase_map (grouped / DISTINCT ON), on_hand from
cached_stock. No per-SKU ledger SUM or price/purchase lookup on this page.
```

### Finding #12 Done

```text
Severity: LOW–MEDIUM

Location: Party.current_balance / ar_ap_totals
Function: cached_balance read path
Execution Path: Party list uses cached_balance; AR/AP uses one CASE SUM(cached_balance)
Time Complexity: O(1) / O(P) aggregate SQL
Space Complexity: O(1)
Input Size: 10 parties
Execution Frequency: high
Approximate Work: small
Database Queries: 1
Rows Scanned: parties
Network Calls: 0
AWS Resource: Postgres
Cost Driver: minimal
Evidence: MEASURED + code
Impact: 2
Confidence: 5
Priority: 10
Why It Matters: Positive control — balance caching already removes old O(P×T) ledger walks for balances.
Mitigation: ar_ap_totals is one Party scan (CASE SUM AR + AP). Lists read cached_balance column; current_balance stays a PK re-fetch for stale instances.
```

### Finding #13

```text
Severity: LOW (direct $) / note

Location: bacula-sd.service
Function: Bacula storage daemon
Execution Path: systemd enabled; device path /nonexistent/...
Time Complexity: n/a
Space Complexity: ~2 MiB
Input Size: n/a
Execution Frequency: always on
Approximate Work: near-zero (broken config)
AWS Resource: EC2 tiny CPU/mem
Cost Driver: negligible $; operational noise
Evidence: MEASURED systemctl status
Impact: 1
Confidence: 5
Priority: 5
Why It Matters: Not a bill driver; shows unused services on box.
```

### Finding #14

```text
Severity: LOW $ / security note

Location: nginx access log scanners
Function: GET /.env, TLS handshake garbage → 400
Execution Path: Internet → :80
Time Complexity: O(1) reject
Space Complexity: O(1)
Input Size: continuous background noise
Execution Frequency: ongoing
Approximate Work: tiny
AWS Resource: negligible CPU
Cost Driver: near-zero; indicates exposed origin
Evidence: MEASURED access.log
Impact: 2
Confidence: 5
Priority: 10
Why It Matters: Not cost; confirms public exposure of origin IP.
```

### Finding #15

```text
Severity: MEDIUM (future cost shape)

Location: co-located Postgres on same EC2
Function: postgresql@18-main
Execution Path: App → localhost:5432
Time Complexity: query-dependent
Space Complexity: 72 MB data dir (MEASURED)
Input Size: 17 MB DB
Execution Frequency: all writes/reads
Approximate Work: 166k commits lifetime stats
AWS Resource: currently EC2 only (no RDS line)
Cost Driver: today bundled; split to RDS later adds instance-hours+storage+IOPS
Evidence: MEASURED
Impact: 3
Confidence: 5
Priority: 15
Why It Matters: Current architecture hides DB as separate AWS product; scaling may create new bill lines.
```

### Finding #16

```text
Severity: MEDIUM

Location: core/mobile_ops.py / mobile dashboard parallels
Function: on_hand / current_balance / ledger_rows usage
Execution Path: Mobile API → same model properties
Time Complexity: same as desktop hotspots
Space Complexity: same
Input Size: same DB
Execution Frequency: mobile sessions
Approximate Work: duplicates desktop patterns
AWS Resource: EC2
Cost Driver: extra clients multiply same expensive properties
Evidence: code references
Impact: 3
Confidence: 4
Priority: 12
Why It Matters: Mobile + desktop both hit shared hot paths.
```

### Finding #17

```text
Severity: LOW now

Location: booking APIs material-balances / standing
Function: API endpoints
Execution Path: Booking UI → JSON APIs (49+19 log hits)
Time Complexity: depends on booking/stock math (see booking modules)
Space Complexity: response-sized
Input Size: 9 bookings (MEASURED)
Execution Frequency: high relative to writes
Approximate Work: small
AWS Resource: EC2
Cost Driver: chatter, not heavy compute
Evidence: MEASURED logs + booking count
Impact: 2
Confidence: 3
Priority: 6
Why It Matters: Chatty UI; verify caching only if traffic grows.
```

### Finding #18

```text
Severity: MEDIUM (measurement)

Location: Postgres tup_returned vs commits
Function: n/a
Execution Path: cumulative stats
Time Complexity: n/a
Space Complexity: n/a
Input Size: tup_returned ≈ 43.4M, commits ≈ 166k
Execution Frequency: lifetime
Approximate Work: ≈261 tuples returned per commit (MEASURED ratio)
Database Queries: cumulative
Rows Scanned: high relative to tiny base tables → suggests repeated scans / seq reads over time
AWS Resource: Postgres buffers (99.98% hit → mostly RAM)
Cost Driver: CPU time inside instance
Evidence: MEASURED pg_stat_database
Impact: 3
Confidence: 3
Priority: 9
Why It Matters: Hint of repeated work historically; not proof of current hot query without pg_stat_statements.
```

### Finding #19

```text
Severity: LOW–MEDIUM

Location: Disk /home/ubuntu dumps + app
Function: n/a
Execution Path: manual dump files on root volume
Time Complexity: n/a
Space Complexity: ~2 MB dumps + 302 MB app + 737 MB cache
Input Size: MEASURED du
Execution Frequency: rare
Approximate Work: storage bytes
AWS Resource: EBS
Cost Driver: negligible vs 100 GB provision
Evidence: MEASURED
Impact: 1
Confidence: 5
Priority: 5
Why It Matters: Not material to bill; Playwright cache is largest home consumer.
```

### Finding #20

```text
Severity: HIGH (scaling risk classification)

Location: Cross-cutting — loops calling properties that hit DB
Function: on_hand, outstanding_bills, ledger_rows, report builders
Execution Path: Request → view → per-entity property → SQL
Time Complexity: multiplicative (entities × inner query)
Space Complexity: multiplicative
Input Size: small now
Execution Frequency: interactive
Approximate Work: see findings 4–6, 9–11
AWS Resource: EC2 CPU / future RDS
Cost Driver: forces vertical scale when data grows without changing AWS architecture
Evidence: code patterns + MEASURED small n
Impact: 4
Confidence: 4
Priority: 16
Why It Matters: Cost curve bends when data grows; today bill is flat fixed cost.
```

---

## 10. Biggest Cost Multipliers

Patterns present in code (impact deferred until data/traffic grow):

```text
queries inside loops          → Product.on_hand on dashboard/low-stock
                               Party.outstanding_bills per-bill aggregate
N+1 queries                   → outstanding_bills
full-history ledger walks     → stock_reports O(L); ledger_rows O(D)
unbounded risk mitigated      → many reports capped at 800–2000
repeated aggregation          → dashboard charts + stock value recalculation
always-on heavy side process  → Playwright Chromium
dev server in prod            → runserver + DEBUG
oversized idle capacity       → t2.medium + 100 GB EBS vs tiny workload
public origin chatter         → scanners (low $)
frequent light API            → /rate/eval/ (volume multiplier, low per-call cost)
```

---

## 11. Measurement Gaps


| Gap                                    | Required measurement                                                       |
| -------------------------------------- | -------------------------------------------------------------------------- |
| Actual AWS bill / Cost Explorer        | Pull EC2, EBS, IPv4, data-transfer line items for this account/region      |
| Exact EBS type & $/GB-mo               | AWS console volume type (gp2/gp3) + pricing page                           |
| Elastic vs auto-assigned public IPv4   | EC2 console / billing for Public IPv4 charge                               |
| Exact request volume                   | Longer nginx retention or access log shipping; exclude bots                |
| Query plans                            | `EXPLAIN ANALYZE` on dashboard stock aggregates, outstanding_bills, ledger |
| Hot queries                            | Enable `pg_stat_statements`                                                |
| CPU credit balance (t2)                | CloudWatch `CPUCreditBalance` / `CPUUtilization`                           |
| Memory under PDF concurrency           | Load-test parallel `?format=pdf`                                           |
| App vs scanner traffic split           | Filter UA / auth’d sessions                                                |
| Feature unit cost                      | Request tagging or APM (dashboard vs reports vs rate_eval)                 |
| Whether Cloudflare proxies all traffic | DNS/CDN config vs direct IP hits                                           |


---

## 12. Final Verdict

1. **5 most computationally expensive operations (today’s absolute cost of work):**
  (a) idle EC2 wall time, (b) Playwright resident Chromium, (c) Django DEBUG/runserver overhead, (d) dashboard multi-aggregate `on_hand` loops, (e) report/PDF pages.
2. **5 most database-expensive operations (pattern severity):**
  (a) `outstanding_bills` N+1 aggregates, (b) per-product `stock_qty`/`on_hand` aggregates, (c) `ledger_rows` multi-queryset materialization, (d) stock report full ledger scan, (e) report builders loading ≤2000 lines.
3. **5 biggest potential AWS cost drivers:**
  (a) EC2 instance-hours (t2.medium), (b) EBS 100 GB provisioned, (c) public IPv4 charges if applicable, (d) future right-size/upsize if PDF+DEBUG+growth collide, (e) possible future RDS split (not present now).
4. **Which operations scale dangerously?**
  `on_hand` in product loops; `outstanding_bills`; unbounded party `ledger_rows` history; stock ledger O(L) reports; single Chromium PDF queue under concurrency.
5. **Unnecessary repeated work (at current design):**
  Dashboard recalculates stock via ledger despite `cached_stock`; open-bill due amounts via per-row SQL; rate UI may re-eval often (by design); DEBUG instrumentation every request.
6. **Measured:** instance type/id/AZ, CPU idle, RAM, disk use, process list, DB size/row counts, PG cache hit, nginx path frequencies, DEBUG=True, Playwright RSS/disk, no Docker/RDS.
7. **Estimated:** monthly On-Demand EC2 dollars from public list price; request $/economics; query counts per dashboard; “work at 10×/100×”.
8. **Need production/AWS metrics:** actual invoice, EBS price/type, IPv4 billing, CloudWatch credits, EXPLAIN plans, pg_stat_statements, multi-day clean traffic counts.
9. **Where optimization investigation should start (analysis priority, not implementation):**
  (1) Confirm bill composition in Cost Explorer (EC2 vs EBS vs IP).  
   (2) Right-size narrative: workload fits far smaller footprint than t2.medium+100GB **as capacity question**.  
   (3) PDF memory residency vs print frequency.  
   (4) Replace/measure dashboard `on_hand` vs `cached_stock` paths.  
   (5) Quantify `outstanding_bills` query counts with Django Debug Toolbar / connection.queries on one receipt screen.

---

*End of report. No code or infrastructure was modified.*