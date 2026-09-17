"""Generate report_manifest.json from the registry (no silent drift)."""

from __future__ import annotations

import json
from pathlib import Path

from core.report_engine.registry import REPORTS
from core.report_engine.toon_codec import encode as toon_encode

ROOT = Path(__file__).resolve().parents[2]
MANIFEST_PATH = ROOT / "report_manifest.json"
CATALOG_PATH = ROOT / "report_catalog_draft.json"


def _catalog_row(report_id: str) -> dict:
    if not CATALOG_PATH.exists():
        return {}
    for row in json.loads(CATALOG_PATH.read_text()):
        if row.get("report_id") == report_id:
            return row
    return {}


def _example_toon(report_id: str) -> str:
    sample = {
        "ok": True,
        "report_id": report_id,
        "mode": "summary",
        "row_count": 0,
        "total_count": 3,
        "truncated": False,
        "aggregates": {"count": 3, "note": "example"},
    }
    return toon_encode(sample).rstrip()


def build_manifest() -> list[dict]:
    rows = []
    for report_id, spec in sorted(REPORTS.items()):
        cat = _catalog_row(report_id)
        entry = {
            "report_id": report_id,
            "domain": cat.get("domain") or "",
            "url": cat.get("url") or "",
            "chatbot": spec.chatbot_name,
            "description": spec.description,
            "output_kind": cat.get("output_kind") or ("detail" if spec.detail else "list"),
            "current_filters_enforced": cat.get("current_filters_enforced"),
            "current_output": cat.get("current_output"),
            "file_paths": cat.get("file_paths"),
            "row_volume_estimate": cat.get("row_volume_estimate"),
            "issues": cat.get("issues") or [],
            "proposed_filter_schema": cat.get("proposed_filter_schema") or {},
            "filter_schema": spec.filter_schema,
            "default_days": spec.default_days,
            "silent_date_default": spec.silent_date_default,
            "high_volume": bool(spec.rows_require_any),
            "rows_require_any": list(spec.rows_require_any),
            "rows_require_message": spec.rows_require_message,
            "example_toon": _example_toon(report_id),
        }
        rows.append(entry)
    return rows


def list_reports_summary() -> list[dict]:
    return [
        {
            "report_id": spec.report_id,
            "description": spec.description,
            "chatbot": spec.chatbot_name,
            "high_volume": bool(spec.rows_require_any),
            "rows_require_any": list(spec.rows_require_any),
            "default_days": spec.default_days,
            "filters": sorted(spec.filter_schema.keys()),
            "detail": spec.detail,
        }
        for spec in sorted(REPORTS.values(), key=lambda s: s.report_id)
    ]


def write_manifest(path: Path | None = None) -> Path:
    target = path or MANIFEST_PATH
    target.write_text(json.dumps(build_manifest(), indent=2, ensure_ascii=False) + "\n")
    return target


def main():
    path = write_manifest()
    print(f"Wrote {path} ({len(REPORTS)} reports)")


if __name__ == "__main__":
    main()
