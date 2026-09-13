# AWS Cost Forensic Audit

**Target host (MEASURED):** `i-041381eb89f3a0da5` · `t2.medium` · `ap-south-1b` · public IP `13.233.158.116`  
**Audit date:** 2026-09-13  
**Scope:** Repository forensics + read-only SSH inspection of the factory EC2. No code or AWS changes made.  
**Evidence classes:** `MEASURED` = observed on host/DNS · `ESTIMATED` = calculated from measured sizes · `ASSUMED` = from docs/config without console confirmation · `PRICE NOT VERIFIED` = formula only, no live AWS price list / Cost Explorer.

---

## Executive Summary

- **Why AWS cost is likely high for this workload size:** You run a **small factory monolith** (17 MB Postgres, 10 parties, 40 products, 3 users, CPU ~99% idle) on a **24/7 `t2.medium` + 100 GB EBS**, while docs/config also keep an **Aurora cluster** (`stockflow.cluster-c1qwm8yag9qz…`) as DR. App data volume does not justify that footprint.
- **Top 5 cost drivers (ranked by likely $ impact):**
  1. **Aurora / RDS cluster** (DR) — exists in VPC DNS; backup job **not running** → likely paying for little/no DR value
  2. **EC2 `t2.medium` on-demand 24/7** — permanently running, nearly idle
  3. **EBS 100 GB root volume** — only **~4.4 GB used** (~5%)
  4. **Public data transfer / EIP** — modest traffic so far; still a recurring surface
  5. **Optional / unused extras** — bacula-sd, Playwright cache on disk, SSM; S3 bucket env not actively used
- **Top 5 application behaviors causing cost (or blocking cost control):**
  1. All-in-one box: Django + local Postgres + nginx + Chromium PDF on one always-on EC2
  2. DR designed around Aurora, but **`stockflow-backup` timer/service missing** and dump dir empty
  3. `backup.env` points dump **source** at Aurora (inverted vs “local live → Aurora DR” plan in `deploy.md`)
  4. Dashboard still walks `Product.on_hand` (ledger aggregate) instead of `cached_stock` — multiplicative DB work as data grows
  5. Stock reports scan full `StockLedger` in Python (`_qty_maps`, aging) — fine at 282 rows, dangerous later
- **Biggest optimization opportunities:** Confirm Aurora bill line → stop/delete or shrink if unused; right-size EC2 + EBS; install a **correct** local→offsite backup; use `cached_stock` on hot paths. Dollar savings: **REQUIRES AWS BILL / CLOUDWATCH METRICS**.

---

## AWS Architecture

```
Browser / gate phone
  -> (optional Cloudflare Flexible HTTPS — ASSUMED from settings comments)
  -> DNS: app.voltxresources.com / stockflow.voltxresources.com / 13.233.158.116
  -> EC2 public IP (Elastic IP association MEASURED via IMDS ipv4-associations)
       nginx :80  ->  Django runserver :8000
                         -> local PostgreSQL 18 on 127.0.0.1:5432   [LIVE DATA]
                         -> Playwright Chromium (in-process PDF worker)
                         -> optional ntfy HTTP (NOT configured in app.env)
  -> Aurora cluster endpoint (private VPC IP 172.31.33.22)  [DR INTENT]
       currently: DNS resolves; TCP 5432 from EC2 TIMED OUT
  -> Optional S3 dumps (env key present in example; STOCKFLOW_S3_BUCKET not in active backup.env keys)
  -> No Docker / ECS / Lambda / ElastiCache / ALB observed on this host
```

**Networking note (MEASURED):** Instance has a **public IPv4** and default route via VPC internet gateway (`172.31.0.1`). That usually means **no NAT Gateway** on this path — good for cost. Aurora is on a private address in the same VPC (cross-subnet).

---

## AWS Resource Inventory

| Service | Resource | Purpose | Cost Risk | Confidence |
|---|---|---|---|---|
| EC2 | `i-041381eb89f3a0da5` `t2.medium` on-demand, `ap-south-1b` | App + nginx + PDF + local DB | High (24/7 idle) | 5 MEASURED |
| EBS | `xvda` 100 GB root (gp-class ASSUMED) | OS, app, Postgres, Playwright cache | Moderate (oversized) | 5 size / 3 type |
| Elastic IP | `13.233.158.116` associated | Stable public entry | Low while attached+running | 4 MEASURED |
| VPC | `vpc-03ce61794033b0d31` / `subnet-027d6022e1bbff217` | Networking | Low if no NAT | 4 MEASURED |
| Security groups | `sg-02161a2cb60d87e2c`, `sg-05ab4b6bf16013496` | Ingress/egress | Indirect | 4 MEASURED |
| RDS / Aurora | `stockflow.cluster-c1qwm8yag9qz.ap-south-1.rds.amazonaws.com` → `stockflow-instance-1…` @ `172.31.33.22` | Documented DR | **Critical if billed while unused** | 4 DNS / 2 billing |
| S3 | `orflax-stockflow-backups` (example only) | Optional dump offsite | Low / unknown | 2 ASSUMED unused |
| Secrets Manager | Referenced in `backup.env.example` | Aurora password | Low–moderate | 2 ASSUMED |
| Route 53 | `*.voltxresources.com` | DNS for app hosts | Low | 2 ASSUMED (may be external DNS) |
| CloudWatch | Default EC2 metrics; **no CW agent** | Monitoring | Low | 4 MEASURED no agent |
| Systems Manager | `amazon-ssm-agent` snap running | Remote mgmt | Low | 5 MEASURED |
| Data transfer | Internet in/out on `enX0` | User traffic + updates | Low now | 4 MEASURED counters |
| NAT Gateway | Not evidenced | — | N/A unless private-subnet design elsewhere | 3 |
| ALB / CloudFront / Lambda / ECS / ElastiCache / SQS | Not found on host or as live deps | — | N/A | 4 |

**Idle / waste signals (MEASURED):** CPU idle ~98–99% (sar); load 0.15; mem ~961 MiB / 3.8 GiB; disk 4.4/96 GB; `/var/backups/stockflow` empty; backup systemd units **absent**; Aurora port unreachable from app host; `bacula-sd` running with tiny footprint.

---

## Cost Driver Ranking

| Rank | Cost Driver | Estimated Impact | Confidence | Priority |
|---:|---|---:|---:|---:|
| 1 | Aurora/RDS cluster idle or near-idle while still provisioned | 5 | 4 | 20 |
| 2 | EC2 `t2.medium` 24/7 underutilized | 4 | 5 | 20 |
| 3 | 100 GB EBS barely used | 3 | 5 | 15 |
| 4 | Broken/missing backup → paying DR without RPO | 4 | 5 | 20 |
| 5 | Future report/ledger scan growth (app complexity) | 3 | 4 | 12 |
| 6 | Dashboard N+1 `on_hand` ledger aggregates | 2 | 5 | 10 |
| 7 | Playwright Chromium always warm (RAM → forces larger instance) | 2 | 4 | 8 |
| 8 | Public egress / EIP / DNS | 2 | 3 | 6 |
| 9 | Secrets Manager / unused S3 (if present) | 2 | 2 | 4 |
| 10 | Logging / journal (~40 MB) | 1 | 5 | 5 |

---

## Application Workload

| Operation | Requests | DB Queries | Rows | Complexity | Risk |
|---|---:|---:|---:|---|---|
| Login / session | Unknown | Few + session write every request (`SESSION_SAVE_EVERY_REQUEST`) | Tiny | O(1) | Low now |
| Dashboard `/` | Unknown | ~10+ base + **1 aggregate per product** via `on_hand` + low-stock loop | Products≤40; ledger 282 | O(P) queries + O(L) inside aggregates | Medium growth |
| Party list | Unknown | 1 list + cached balances | Parties=10 | O(P) | Low |
| Party ledger | Unknown | Bills+purchases+vouchers window + `balance_as_of` | Small | O(docs) | Low now |
| Stock summary / value / under/over | On demand | Full ledger scan via `_qty_maps` (+ cancel index) | L=282 | O(L) per report | High if L→10⁵+ |
| Stock aging | On demand | Full ledger + FIFO lots in Python | O(L) | O(L) time/space | High at scale |
| Gate scan / scale print | Factory realtime | Few writes + stock bump | 1–few | O(1)–O(BOM) | Low cost |
| Print `?format=pdf` | On demand | Same as HTML view + Chromium render | Page-sized | O(page) + fixed browser RAM | Compute pressure |
| Backup (intended hourly) | **0 runs** (MEASURED) | Would be `pg_dump` + optional Aurora/S3 | DB 17 MB | O(DB size) | Cost risk is **idle Aurora**, not dump CPU |
| ntfy push | Disabled (no URL in app.env) | — | — | — | No AWS ntfy cost observed |

**Current data sizes (MEASURED):** DB `stockflow` **17 MB**; `core_stockledger` **282** live rows; products **40**; parties **10**; users **3**; media **28 KB**.

---

## Database Findings

### D1 — Dashboard stock value ignores `cached_stock`
- **Location:** `core/views.py` `dashboard` → `p.on_hand` → `Product.stock_qty` → ledger `aggregate`
- **Current queries:** ~1 SUM per active product (≈40) every dashboard load
- **Current workload:** ESTIMATED ≤40 aggregates × tiny tables ≈ negligible CPU today
- **Root cause:** Hot path still uses authoritative ledger property instead of denormalized `cached_stock` (migration 0054/0055 + signals already maintain cache)
- **Potential impact:** At P=10,000 products becomes 10k aggregates/dashboard; multiplies with concurrent office users

### D2 — Stock reports full-ledger Python scans
- **Location:** `core/stock_reports.py` `_qty_maps`, `_production_cancel_index`, `aging_report`
- **Current queries:** Scan all ledger rows for selected products (today essentially all 282)
- **Current workload:** ESTIMATED hundreds of row processings per report — fine
- **Root cause:** Correctness (cancel/phantom production) done in app memory
- **Potential impact:** O(L) → O(L) work per report; aging is O(L) FIFO. At L=1e6 this becomes EC2 CPU + memory cost driver

### D3 — Live DB on EC2, Aurora as separate billed DB
- **Location:** `/etc/stockflow/app.env` `STOCKFLOW_DB_HOST=127.0.0.1`; `/etc/stockflow/backup.env` Aurora endpoint
- **Problem:** Two database cost centers for 17 MB of data
- **Root cause:** DR architecture choice
- **Impact:** Aurora often dominates bills for small apps — **REQUIRES Cost Explorer** to confirm share

### D4 — Backup job not installed; dump dir empty
- **Location:** Host systemd — no `stockflow-backup.timer`; `/var/backups/stockflow` 4 KB empty
- **Problem:** You may still pay Aurora while RPO is “last manual state / unknown”
- **Also:** `scripts/backup.sh` dumps **`STOCKFLOW_DB_HOST`**, and backup.env sets that to **Aurora**, which contradicts `deploy.md` “dump local → copy to Aurora”

### D5 — Session write amplification
- **Location:** `stockflow/settings.py` `SESSION_SAVE_EVERY_REQUEST = True`
- **Workload:** 1 DB write per authenticated request
- **Impact:** Low at factory traffic; grows linearly with clicks

### D6 — Per-page notification count
- **Location:** `core/context_processors.notifications`
- **Workload:** `COUNT` on unread notifications every authenticated HTML render
- **Impact:** Low now (66 notification rows)

---

## Complexity Findings

| Function / path | Time | Space | Input | Execution Count | Total Work |
|---|---|---|---:|---:|---:|
| `dashboard` stock_value via `on_hand` | O(P · ℓ) SQL aggregates | O(P) | P=40, ℓ≈ledger/product | 1 / dashboard | ~40 aggregates (ESTIMATED) |
| `_qty_maps` | O(L) | O(P) | L=282 | 1–2 / stock report | ~282–564 row visits |
| `_production_cancel_index` | O(L) | O(L) | L=282 | per stock report | ~282 |
| `aging_report` FIFO | O(L) | O(L) | L=282 | per aging report | ~282 + lot ops |
| `party_balance.movement_sum` | O(1) queries (4 aggregates) | O(1) | party docs | per balance refresh | small |
| `ar_ap_totals` | O(1) | O(1) | parties | 1 / dashboard | good |
| `pdf._Worker` Chromium | O(page) | ~150–300 MB RSS sticky | HTML page | 1 browser / process life | RAM keeps instance large |
| `backup.sh` (if enabled) | O(DB bytes) | dump file | 17 MB | ~20×/day intended | tiny vs Aurora standby |

---

## Network Findings

| Signal | Value | Class |
|---|---|---|
| `enX0` RX since boot (~23d) | ~1.48 GB | MEASURED `/proc/net/dev` |
| `enX0` TX since boot | ~0.17 GB | MEASURED |
| Implied avg egress | ~7 MB/day | ESTIMATED |
| NAT Gateway on this path | Unlikely (public IP + IGW default route) | MEASURED routing |
| Aurora | Private IP same VPC; **TCP 5432 timeout** from EC2 | MEASURED |
| Cross-AZ risk | EC2 `ap-south-1b`; Aurora subnet `172.31.33.0` likely other AZ | ASSUMED until console AZ confirmed |
| Potential NAT cost leak | **Low on this host** (public subnet pattern) | — |
| Cloudflare / browser HTTPS | Settings trust `X-Forwarded-Proto` | ASSUMED external CDN, not AWS bill |

---

## Storage Findings

| Store | Size | Growth | Notes |
|---|---|---|---|
| EBS root | 100 GB provisioned / 4.4 GB used | Low | **~95% spare** — resize candidate after snapshot |
| Postgres `stockflow` | 17 MB | Low | Factory early data |
| Playwright cache | 656 MB | One-time | Disk only |
| venv | 279 MB | One-time | Disk only |
| Local dumps | 0 | — | Backup not running |
| Media uploads | 28 KB | Low | Bill PDFs intentionally not stored |
| Journal + `/var/log` | ~40 MB + 53 MB | Low | Not a CloudWatch log sink |

**GB/month growth:** cannot project from 17 MB baseline without write rate — **REQUIRES** `pg_stat` / dump history once backups exist.

---

## Logging Findings

- Django `runserver` access log → `/tmp/stockflow.log` (**154 lines**, 12 KB) — MEASURED
- `rsyslog` + journald (~40 MB) — MEASURED
- No CloudWatch Agent — logs stay on instance (cheap) but invisible in AWS Ops
- `DEBUG=0` in app.env — good (MEASURED)
- SQL debug logging not enabled in settings — good
- **Logs/day / GB/month to CloudWatch:** ~0 (not shipped) — MEASURED absence

---

## Unit Economics

No Cost Explorer totals available → **cannot produce real `$/request`**. Formulas only:

```
Cost_per_op = (monthly $ attributable to op) / (op count)
```

| Metric | Status |
|---|---|
| $/request | REQUIRES AWS BILL + access logs |
| $/1K requests | REQUIRES AWS BILL + access logs |
| $/order (bill/dispatch) | REQUIRES AWS BILL; ops counts in DB measurable later |
| $/user | With 3 users, almost all cost is **fixed infrastructure** |
| $/dashboard | Dominated by fixed EC2/Aurora share, not query micros |

**Classification:** any number without Cost Explorer would be invented → omitted.

**Qualitative (ESTIMATED):** At current traffic, **>90% of AWS spend is fixed** (instance-hours + Aurora + EBS), not request-proportional.

---

## Scaling Model

Assumptions: current interactive traffic `R` unknown; DB work `D` ≈ tens of queries/request for heavy pages; ledger rows `L=282`, products `P=40`.

| Traffic | Requests | DB Work | Compute Work | Estimated Cost Behavior |
|---:|---:|---:|---:|---|
| 1× (today) | R | ~O(R · q) with q small; reports O(L) | CPU idle 99% | Bill ≈ fixed EC2+Aurora+EBS |
| 10× | 10R | 10× online queries; reports still O(L) | Still likely idle on t2.medium | Still fixed-dominated |
| 100× | 100R | Online OK; concurrent PDF may queue | May need gunicorn workers / larger instance | Step-function compute |
| 1,000× | 1000R | Dashboard O(P) aggregates hurt if P grows; reports O(L) with L≃1000× | Must split DB / cache / workers | Multiplicative if L & P grow with traffic |

**Danger pattern:** If products and ledger grow with years of factory use (`L` and `P` ↑) **and** traffic ↑, stock reports and naive `on_hand` become **O(R × L)** style cost/latency — currently not the bill driver.

---

# TOP 20 COST/PERFORMANCE FINDINGS

### #1 — Aurora / RDS cluster likely billed while DR pipeline dead
Severity: Critical (cost) / High (DR gap)  
Priority Score: 20 (Impact 5 × Confidence 4)  
Location: `stockflow.cluster-c1qwm8yag9qz.ap-south-1.rds.amazonaws.com`; `/etc/stockflow/backup.env`; missing `stockflow-backup.timer`  
Problem: Cluster DNS resolves to live private IP, but EC2 cannot open 5432; no dumps; timer absent.  
Evidence: MEASURED DNS `172.31.33.22`; MEASURED TCP timeout; MEASURED empty backup dir; MEASURED no systemd units.  
Current Complexity: N/A (idle resource)  
Current Workload: ASSUMED near-zero app traffic to Aurora  
AWS Resource Affected: RDS/Aurora (+ storage, possibly ACUs)  
Cost Mechanism: Instance/ACU hours + storage even when app uses local Postgres  
Estimated Impact: Likely largest single line item for this account size — **REQUIRES Cost Explorer**  
Confidence: 4 (existence strong; $ amount unverified)  
Recommended Fix: In console, confirm status/billing. If unused: stop/delete or snapshot→S3. If needed: fix SG + install backup that dumps **local** then restores to Aurora.  
Expected Result: Remove or shrink always-on second database cost; restore real RPO  
How To Measure: Cost Explorer service=RDS; CloudWatch `ServerlessDatabaseCapacity` / `CPUUtilization` / `VolumeBytesUsed`  
Risk: Deleting Aurora without another backup destroys DR  

### #2 — EC2 `t2.medium` permanently underutilized
Severity: High  
Priority Score: 20 (4×5)  
Location: `i-041381eb89f3a0da5`  
Problem: 2 vCPU / 4 GB box at ~99% idle for a 17 MB DB app.  
Evidence: MEASURED type, sar idle ~98.7%, load 0.15, mem available 2.9 GiB  
Current Complexity: N/A  
Current Workload: MEASURED near-idle  
AWS Resource Affected: EC2 instance-hours  
Cost Mechanism: On-demand hourly × 730 h/month  
Estimated Impact: Large fixed cost; **PRICE NOT VERIFIED**  
Confidence: 5  
Recommended Fix: After PDF/Postgres headroom check, trial `t3.small` / `t4g.small` (REQUIRES CLOUD METRICS under real print+gate load).  
Expected Result: Lower instance-hours $; watch CPU credit / PDF concurrency  
How To Measure: `CPUUtilization`, `CPUCreditBalance`, memory under concurrent `?format=pdf`  
Risk: Undersizing causes PDF/Chromium OOM or t2 throttle  

### #3 — 100 GB EBS mostly empty
Severity: Moderate–High  
Priority Score: 15 (3×5)  
Location: `/dev/xvda` 100 GB, 4.4 GB used  
Problem: Paying for ~95 GB unused disk.  
Evidence: MEASURED `df` / `lsblk`  
AWS Resource Affected: EBS GB-month  
Cost Mechanism: Provisioned size × $/GB-month  
Estimated Impact: REQUIRES price × (100−needed)  
Confidence: 5  
Recommended Fix: Snapshot → shrink to 20–30 GB after confirming dump retention needs  
Expected Result: Proportional EBS savings  
How To Measure: Cost Explorer EBS; `VolumeIdleTime`  
Risk: Shrink mistakes; leave headroom for dumps  

### #4 — Backup architecture inverted / not scheduled
Severity: High (ops + cost confusion)  
Priority Score: 20 (4×5)  
Location: `scripts/backup.sh`; `deploy.md`; host env  
Problem: Intended flow is local→Aurora; script dumps `STOCKFLOW_DB_HOST`; backup.env sets Aurora; timer not installed.  
Evidence: Code + MEASURED host state  
AWS Resource Affected: Aurora, EBS, optional S3  
Cost Mechanism: Paying standby DB without successful verified copies  
Recommended Fix: Two-host env (source=127.0.0.1, target=Aurora); enable timer; verify dump files appear  
Expected Result: Real DR; clearer whether Aurora is worth keeping  
How To Measure: BackupRun rows; dump mtimes; Aurora restore test  
Risk: Misconfigured restore can wipe wrong DB  

### #5 — Dashboard N+1 ledger aggregates via `on_hand`
Severity: Moderate (future cost)  
Priority Score: 10 (2×5)  
Location: `core/views.py:185`, `core/models.py` `on_hand`/`stock_qty`  
Problem: Ignores `cached_stock` on hottest screen  
Evidence: Code path; tests exist for cache (`tests_cached_stock.py`, `tests_party_balance.py`)  
Current Workload: ~40 aggregates/load (ESTIMATED)  
AWS Resource Affected: EC2 CPU / local Postgres IOPS (not Aurora today)  
Cost Mechanism: Extra CPU → harder to downsize instance  
Recommended Fix: Use `cached_stock` / `cached_on_hand` for dashboard stock value & low-stock  
Expected Result: O(1) stock reads; safer downsize  
How To Measure: Django Debug Toolbar / `django.db` query count on `/`  
Risk: Cache drift if signals missed (tests already cover main paths)  

### #6 — Stock report O(L) Python scans
Severity: Moderate (scale)  
Priority Score: 12 (3×4)  
Location: `core/stock_reports.py`  
Problem: Full ledger iteration + cancel index + aging FIFO  
Evidence: Code; L=282 MEASURED  
AWS Resource Affected: EC2 CPU/RAM  
Recommended Fix: SQL aggregates where cancel rules allow; materialize daily balances later  
Expected Result: Keeps reports cheap as L grows  
How To Measure: Timing on FY stock summary; `EXPLAIN`  
Risk: Cancel/phantom edge cases  

### #7 — Playwright Chromium sticky memory forces larger compute
Severity: Moderate  
Priority Score: 8 (2×4)  
Location: `core/pdf.py`; host processes  
Problem: Headless Chromium ~130 MB+ RSS plus zygotes; 656 MB on disk  
Evidence: MEASURED `ps` / `du`  
AWS Resource Affected: EC2 memory sizing  
Cost Mechanism: Prevents moving to 1 GB instance class  
Recommended Fix: Keep one worker (already good); ensure single app process; avoid duplicate runservers  
Expected Result: Stable RAM; clearer right-size floor (~2 GB)  
How To Measure: RSS under N concurrent PDFs  
Risk: Cold-start latency if browser torn down  

### #8 — Production uses Django `runserver`
Severity: Ops/reliability (indirect cost)  
Priority Score: 6 (2×3)  
Location: Host process `manage.py runserver 0.0.0.0:8000 --insecure`  
Problem: Dev server — not multi-worker; restart via nohup  
Evidence: MEASURED `ps`, `deploy.md`  
AWS Resource Affected: EC2 efficiency  
Recommended Fix: gunicorn/uvicorn behind nginx (ops change; out of audit apply scope)  
Expected Result: Better concurrency on same instance → easier to stay on smaller size  
Risk: Config mistakes  

### #9 — Public internet exposure instead of private+NAT
Severity: Cost-positive actually  
Priority Score: 6 (informational)  
Location: Public IP + nginx :80  
Problem: Security tradeoff; **avoids NAT Gateway** (~often expensive)  
Evidence: MEASURED  
AWS Resource Affected: Data transfer / EIP vs NAT  
Recommended Fix: Keep public pattern **or** accept NAT $ if locking down; do not add NAT “for best practice” without cost check  
Expected Result: Avoid accidental NAT bill  
How To Measure: Cost Explorer NAT vs EC2 transfer  

### #10 — Elastic IP + DNS hostnames
Severity: Low–Moderate  
Priority Score: 6 (2×3)  
Location: EIP `13.233.158.116`; `*.voltxresources.com`  
Problem: EIP free only while attached to running instance; Route53 if used adds hosted-zone $  
Evidence: MEASURED EIP assoc; ASSUMED Route53  
Recommended Fix: Confirm DNS provider; release unused EIPs  
How To Measure: Cost Explorer EIPAddress / Route53  

### #11 — `bacula-sd` running unused
Severity: Negligible $ / cleanup  
Priority Score: 4  
Location: `bacula-sd.service`  
Evidence: MEASURED process; `/var/lib/bacula` 4 KB  
Recommended Fix: Disable if not part of org backup  
Risk: None if unused  

### #12 — No CloudWatch Agent / weak cost observability
Severity: Process gap  
Priority Score: 8 (2×4)  
Problem: Cannot prove memory pressure or Aurora ACU from app side alone  
Recommended Fix: Enable CW agent + RDS/Aurora dashboards; tag resources `app=stockflow`  
Expected Result: Measured FinOps  
Risk: Small CW ingestion $  

### #13 — Session save every request
Severity: Low  
Priority Score: 6 (2×3)  
Location: `SESSION_SAVE_EVERY_REQUEST = True`  
Recommended Fix: Keep for security/idle timeout; only revisit at high concurrency  
Risk: Longer idle sessions if disabled carelessly  

### #14 — Context processor notification COUNT
Severity: Negligible now  
Priority Score: 4  
Location: `core/context_processors.py`  
Recommended Fix: Cache unread count later if needed  

### #15 — Optional S3 backups unused
Severity: Low  
Priority Score: 4 (2×2)  
Evidence: No `STOCKFLOW_S3_BUCKET` in active backup.env keys; example mentions `s3://orflax-stockflow-backups`  
Recommended Fix: Confirm bucket does not exist or is empty; delete if orphaned  

### #16 — Secrets Manager (documented)
Severity: Low–Moderate  
Priority Score: 4 (2×2)  
Evidence: `backup.env.example` text only  
Recommended Fix: Confirm secret exists; unused secrets still bill  

### #17 — SSM agent always on
Severity: Negligible  
Priority Score: 3  
Evidence: MEASURED snap service  
Note: Useful; keep unless policy forbids  

### #18 — Cross-AZ backup traffic (future)
Severity: Low now / moderate if backups fixed
Priority Score: 6 (2×3)  
Evidence: Different subnet CIDR vs EC2  
Recommended Fix: Same-AZ Aurora writer if keeping cluster; measure bytes  
Cost Mechanism: Cross-AZ data transfer  

### #19 — t2 burstable credit risk
Severity: Latent  
Priority Score: 6 (2×3)  
Evidence: `t2.medium`; idle so credits likely full (ASSUMED)  
Recommended Fix: Prefer `t3`/`t4g` unlimited or right-size; watch `CPUCreditBalance`  
Risk: Silent throttle under PDF bursts  

### #20 — App complexity not the current bill
Severity: Clarifying
Priority Score: 10 (2×5)  
Problem: Easy to “optimize Python” while Aurora+EC2 idle dominate  
Evidence: Tiny DB + idle CPU MEASURED  
Recommended Fix: Fix infrastructure fixed costs first; code multipliers second  
Expected Result: Honest savings  

---

# SAVINGS OPPORTUNITIES

| Recommendation | Category | Expected Cost Reduction | Effort | Risk | Confidence |
|---|---|---:|---|---|---|
| Confirm & stop/delete unused Aurora (after alternate backup) | D. AWS Infrastructure | REQUIRES AWS BILL / CLOUDWATCH METRICS | M | High if no other backup | 4 |
| Right-size EC2 (`t3.small`/`t4g.small` trial) | D. AWS Infrastructure | REQUIRES AWS BILL / CLOUDWATCH METRICS | M | Medium (PDF RAM) | 4 |
| Shrink EBS 100→~30 GB | F. Storage | REQUIRES AWS BILL | M | Medium | 5 |
| Install correct local→offsite backup; then decide Aurora worth | C. Architecture | Cost clarity; may enable Aurora removal | M | Medium | 5 |
| Dashboard/`low_stock` use `cached_stock` | A. Code / B. Database | Indirect (allows smaller EC2) | S | Low | 5 |
| SQL-ize stock report aggregates | B. Database | Future-proof; little $ today | L | Medium | 4 |
| gunicorn + nginx (drop runserver) | C. Architecture | Efficiency, not direct $ | M | Low–Med | 3 |
| Disable bacula-sd if unused | D. AWS Infrastructure | Negligible | S | Low | 4 |
| Delete orphan S3/Secrets if any | F/D | REQUIRES AWS BILL | S | Low | 2 |
| Do **not** add NAT Gateway “for security” without cost model | E. Networking | Avoid new large bill | — | — | 4 |
| Tag + Cost Explorer review | G. Observability | Enables all $ claims | S | Low | 5 |

---

# REQUIRED AWS METRICS

Only for resources discovered above:

**Cost Explorer / Bills**
- Group by service: EC2, RDS/Aurora, EBS, Data Transfer, VPC (NAT?), Route53, S3, Secrets Manager, EIP
- Resource tags / resource IDs: `i-041381eb89f3a0da5`, Aurora cluster `c1qwm8yag9qz`, volume of `xvda`

**EC2**
- `CPUUtilization`, `CPUCreditBalance` / `CPUCreditUsage`
- `NetworkIn`, `NetworkOut`
- Memory: install CW agent (`mem_used_percent`) — not available without agent

**EBS**
- Volume size, type (gp2/gp3), `VolumeReadBytes`/`VolumeWriteBytes`, snapshot costs

**RDS / Aurora**
- Cluster status, engine (Serverless v1/v2 vs provisioned), min/max ACU
- `ServerlessDatabaseCapacity` or `CPUUtilization`, `DatabaseConnections`
- `VolumeBytesUsed`, backup retention storage
- Connectivity: why port 5432 times out (SG `ec2-rds-*` rules)

**Data transfer**
- Regional egress; check NAT Gateway hours/bytes **account-wide** (other stacks)

**Elastic IP / Route53 / S3 / Secrets**
- Unattached EIP hours; hosted zones; bucket size; secret count

---

# FINAL VERDICT

## Where The Money Is Going

1. **Fixed compute:** 24/7 `t2.medium` in `ap-south-1`  
2. **Second database:** Aurora cluster still resolvable in-VPC (billing status console-only)  
3. **Fat disk:** 100 GB EBS for ~4.4 GB used  
4. **Everything else** (transfer, SSM, logs): small relative to the above at measured traffic  

Application query inefficiency is **real but not today’s primary AWS bill** — data is tiny and CPU is idle.

## Why It Is Happening

- Architecture chose **always-on EC2 + always-on DR database** for a factory app that currently holds **17 MB** and **~99% idle CPU**.  
- DR **intent** (Aurora) diverged from **operations** (no backup timer, unreachable 5432, empty dump dir, backup.env source host = Aurora).  
- PDF via Playwright sets a **memory floor** that makes aggressive nano-instance sizing harder.  
- Some hot paths still do ledger work despite caches already existing.

## What Should Be Fixed First

Ordered by Impact × Confidence / Effort:

1. **Cost Explorer:** confirm Aurora + EC2 + EBS $ split (1 hour)  
2. **Decide Aurora fate** after verifying alternate backup (local dump to S3/pen)  
3. **EBS shrink** after snapshot  
4. **EC2 right-size trial** with PDF load test  
5. **Wire correct backup timer** (local source) if Aurora kept  
6. **Code:** dashboard `cached_stock` (cheap win for headroom)  
7. **Later:** stock report SQL / gunicorn  

## What Cannot Yet Be Known

- Exact monthly $ by service (**REQUIRES AWS BILL**)  
- Aurora Serverless ACU hours vs provisioned class vs stopped storage-only (**REQUIRES console**)  
- Whether NAT Gateway exists elsewhere in the account  
- Whether Route53 / Secrets Manager / S3 buckets are actually billed  
- True request rate and $/dashboard (**REQUIRES** access logs + bill)  
- EBS volume type (gp2 vs gp3) exact price tier  
- Whether `13.233.158.116` EIP incurs charges when instance stopped  

---

*Analysis-only audit. No application code, AWS configuration, or host software was modified.*
