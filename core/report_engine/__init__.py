"""Internal chatbot report engine. Mobile HTTP stays JSON; chat gets TOON."""

from .engine import run_report
from .manifest import build_manifest, list_reports_summary, write_manifest
from .registry import ENGINE_CHATBOT_NAMES, REPORTS, get_report

__all__ = [
    "ENGINE_CHATBOT_NAMES",
    "REPORTS",
    "build_manifest",
    "get_report",
    "list_reports_summary",
    "run_report",
    "write_manifest",
]
