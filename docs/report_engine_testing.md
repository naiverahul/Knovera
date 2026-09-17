# Report engine testing notes (Tier 1)

Internal chatbot path: `run_report` / `list_reports` → `core.report_engine` → TOON text.  
Mobile HTTP `/api/mobile/...` stays JSON and calls the same query functions.

## Commands

```bash
python manage.py write_report_manifest   # regenerates report_manifest.json from registry
python manage.py test core.tests_report_engine core.tests_chat --keepdb
python manage.py test core.tests_mobile.MobilePwaTests.test_mobile_production_date_filter_uses_entry_date --keepdb
```

## Narrow-filter budget (TOON under caps)

| Report | Mode | Filter | Cap | Result |
|---|---|---|---|---|
| `production_entries` | summary | `from=to=2026-09-16` | 2000 chars (~500 tok) | under budget |
| `production_entries` | rows | same + `limit=20` | 8000 chars | tabular `rows[n]{…}` under budget |
| `mobile_bills` | summary | `date=today` | 2000 | under budget |
| `mobile_party_ledger` | summary | `pk` + date window | 2000 | under budget |

Hard caps in `core/report_engine/engine.py`: `SUMMARY_CHAR_CAP=2000`, `ROWS_CHAR_CAP=8000`.  
Pager max stays **80** (same as `mobile_ops._pager`).

## High-volume rejection (no row dump)

| Report | Call | Expected |
|---|---|---|
| `mobile_stock` | `mode=rows` with no `q` / `filter=low` | `ok: false` + narrowing message |
| `mobile_party_ledger` | `mode=rows` without `from`/`to` | `ok: false` (no silent full-ledger dump) |
| `mobile_expenses` | `mode=rows` with `kind` but no date | rejected |
| `mobile_dispatches` | `mode=rows` with `filter=all` only | rejected |

Covered by `core.tests_report_engine.ReportEngineTests`.

## Before / after token proxy (measured in tests)

Character count is the proxy (TOON is dense; ~4 chars ≈ 1 token is a rough guide).

Measured on 2026-09-17 via `ReportEngineTests.test_json_vs_toon_char_savings_*`:

| Report | Old path (JSON via `call_app` list page) | New path (`run_report` mode=summary TOON) | Savings |
|---|---|---|---|
| **production_entries** (12 rows that day) | **2157 chars** | **174 chars** | **~92%** |
| **mobile_bills** (8 bills that day) | **2321 chars** | **171 chars** | **~93%** |

Notes:

- Old path still returns a full JSON page of rows (what the named `api_mobile_*` tools used to dump into the model).
- New default is **aggregates only** — the right answer for “production total for 2026-09-16” in one tool call.
- For row browsing, `mode=rows` is paginated (default 20 / max 80) and still TOON-tabular, far smaller than pretty-printed JSON of the same rows.

## Mobile JSON contract

`GET /api/mobile/production/` (and other wired list endpoints) still return JSON with `entries`/`bills`/pager meta.  
`ReportEngineTests.test_mobile_production_json_unchanged_shape` and existing `MobilePwaTests` production date-filter tests guard this.

## Manifest sync

`list_reports()` summary ↔ `report_manifest.json` ↔ `REPORTS` registry must match.  
`test_manifest_matches_registry` fails on drift. Regenerate with `write_report_manifest` after registry edits.
