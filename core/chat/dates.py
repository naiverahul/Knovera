"""Natural-language periods. FY from CompanyProfile.fy_start_month (default April)."""

from __future__ import annotations

import calendar
import re
from datetime import date, timedelta

from django.utils import timezone

from core.factory_stock import fy_start, parse_range
from core.models import CompanyProfile

_MONTHS = {
    "january": 1, "jan": 1, "february": 2, "feb": 2, "march": 3, "mar": 3,
    "april": 4, "apr": 4, "may": 5, "june": 6, "jun": 6, "july": 7, "jul": 7,
    "august": 8, "aug": 8, "september": 9, "sep": 9, "sept": 9,
    "october": 10, "oct": 10, "november": 11, "nov": 11, "december": 12, "dec": 12,
}

_ISO = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
_DMY = re.compile(r"^(\d{1,2})\s+([A-Za-z]+)$")
_MONTH_YEAR = re.compile(r"^([A-Za-z]+)\s+(\d{4})$")
_RANGE_TO = re.compile(r"\s+(?:to|-|–)\s+", re.I)


def fy_month() -> int:
    profile = CompanyProfile.objects.first()
    month = getattr(profile, "fy_start_month", None) if profile else None
    return month if month and 1 <= month <= 12 else 4


def _today() -> date:
    return timezone.localdate()


def _parse_iso(raw: str) -> date | None:
    m = _ISO.match(raw.strip())
    if not m:
        return None
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def _parse_day_month(raw: str, year: int) -> date | None:
    m = _DMY.match(raw.strip())
    if not m:
        return None
    month = _MONTHS.get(m.group(2).lower())
    if not month:
        return None
    try:
        day = int(m.group(1))
        last = calendar.monthrange(year, month)[1]
        return date(year, month, min(day, last))
    except ValueError:
        return None


def resolve_period(
    period: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    *,
    default: str = "month",
) -> tuple[date, date, str]:
    today = _today()
    month = fy_month()
    iso_from = _parse_iso(date_from or "")
    iso_to = _parse_iso(date_to or "")
    if iso_from and iso_to:
        if iso_from > iso_to:
            iso_from, iso_to = iso_to, iso_from
        return iso_from, iso_to, "custom"
    if iso_from and not iso_to:
        return iso_from, today, "custom"

    raw = (period or "").strip().lower()
    if not raw:
        raw = default

    if raw in {"yesterday"}:
        d = today - timedelta(days=1)
        return d, d, "yesterday"
    if raw in {"last 30 days", "last30", "30d", "last 30"}:
        return today - timedelta(days=29), today, "last-30"
    if raw in {"this month", "month"}:
        return parse_range("month", today, month)
    if raw in {"last month", "last-month"}:
        return parse_range("last-month", today, month)
    if raw in {"this fy", "this financial year", "fy", "financial year"}:
        return parse_range("fy", today, month)
    if raw in {"today"}:
        return today, today, "today"
    if raw in {"this quarter", "quarter"}:
        return parse_range("quarter", today, month)

    my = _MONTH_YEAR.match((period or "").strip())
    if my:
        mo = _MONTHS.get(my.group(1).lower())
        year = int(my.group(2))
        if mo:
            start = date(year, mo, 1)
            end = date(year, mo, calendar.monthrange(year, mo)[1])
            if start.year == today.year and start.month == today.month:
                end = today
            return start, end, "month-name"

    parts = _RANGE_TO.split((period or "").strip(), maxsplit=1)
    if len(parts) == 2:
        a = _parse_iso(parts[0]) or _parse_day_month(parts[0], today.year)
        b = _parse_iso(parts[1]) or _parse_day_month(parts[1], today.year)
        if a and b:
            if a > b:
                a, b = b, a
            return a, b, "custom"

    if default == "fy":
        start = fy_start(today, month)
        return start, today, "fy"
    return parse_range("month", today, month)
