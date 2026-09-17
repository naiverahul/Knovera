# Report Engine Testing (Tier 1)

Internal chatbot report engine: `core/report_engine/` + `run_report` / `list_reports` tools.
Mobile `/api/mobile/...` JSON stays unchanged (shared query functions; HTTP still returns JSON).

## Setup

```bash
python manage.py write_report_manifest   # regenerates report_manifest.json from registry
python manage.py test core.tests_report_engine core.tests_chat core.tests_mobile --keepdb
```

## Cases (acceptance)

### 1. Narrow filter — TOON under budget

`production_entries` with `from=to=2026-09-16`, `mode=summary`:

- Assert TOON length ≤ `SUMMARY_CHAR_CAP` (2000 chars ≈ 500 tokens).
- Covered by `ReportEngineTests.test_production_summary_under_budget`.

Same for bills via `mobile_bills` summary in savings tests.

### 2. Broad / unfiltered high-volume — rejected

| report_id | mode | expected |
|---|---|---|
| `mobile_stock` | rows, no `q` / `filter=low` | `ok: false` + narrowing message |
| `mobile_party_ledger` | rows, no `from`/`to` | `ok: false` + needs date window |

Covered by `test_stock_rows_rejected_without_narrowing` and `test_party_ledger_rows_rejected_without_dates`.

### 3. Before / after token (char) comparison

Same day filter. **Primary numbers** (what the chatbot used to get via `call_app`):

| Report | Old (`call_app` JSON list page) | New (`run_report` summary TOON) | Savings |
|---|---:|---:|---:|
| `production_entries` (~12 rows) | **2157** | **174** | **~92%** |
| `mobile_bills` (~8 bills) | **2321** | **171** | **~93%** |

Raw query JSON (no chat serialize bound) → summary TOON is larger still (~7.7–8.7 KB → ~174 B, ~98%). Rows-mode TOON (limit 20) for production was ~1.4 KB vs ~7.7 KB JSON (~80% smaller).

Unit tests: `test_json_vs_toon_char_savings_*`.

### 4. Mobile JSON unaffected

`GET /api/mobile/production/?date=…` still returns `{ok, entries, page, limit, …}` without engine keys (`aggregates`, etc.). Covered by `test_mobile_production_json_unchanged_shape` and existing `tests_mobile` production date filters.

### 5. Registry / manifest / list_reports sync

`list_reports()` summary == `build_manifest()` == `report_manifest.json` == `REPORTS` keys. Covered by `test_manifest_matches_registry`.

## Notes

- PyPI `toon_format==0.1.0` ships a stub encoder; we use `core/report_engine/toon_codec.py` (tabular-friendly). Prefer upstream `toon-format/toon-python` when a working wheel is published.
- Party ledger: **no** silent 90-day default (invalid dates still fail validation / mobile 400).
- Pager max remains **80** (same as `mobile_ops._pager`).
