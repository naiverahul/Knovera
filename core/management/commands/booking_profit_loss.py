"""CSV of booked rate vs sold rate for a week or month."""

from datetime import datetime, timedelta

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from core.costing import booking_pnl_rows


class Command(BaseCommand):
    help = "Write booking profit/loss CSV (booked rate vs billed sold rate)."

    def add_arguments(self, parser):
        parser.add_argument("--period", choices=["week", "month"], default="week")
        parser.add_argument("--from", dest="date_from", help="YYYY-MM-DD (overrides period)")
        parser.add_argument("--to", dest="date_to", help="YYYY-MM-DD")
        parser.add_argument("--out", help="Output file (default stdout)")

    def handle(self, *args, **opts):
        today = timezone.localdate()
        date_from = _parse(opts.get("date_from"))
        date_to = _parse(opts.get("date_to")) or today
        if date_from is None:
            if opts["period"] == "month":
                date_from = today.replace(day=1)
            else:
                date_from = today - timedelta(days=6)
        rows = booking_pnl_rows(date_from, date_to)
        lines = [
            "booking_no,date,party,status,product,qty,booked_rate,sold_rate,bill_no,margin_unit,margin_total"
        ]
        for r in rows:
            sold = r["sold_rate"] if r["sold_rate"] is not None else ""
            mu = r["margin_unit"] if r["margin_unit"] is not None else ""
            mt = r["margin_total"] if r["margin_total"] is not None else ""
            party = str(r["booking"].party.name).replace(",", " ")
            lines.append(
                f"{r['booking'].booking_no},{r['booking'].booking_date},{party},"
                f"{r['status']},{r['product'].code},{r['qty']},{r['booked_rate']},"
                f"{sold},{r['bill_no']},{mu},{mt}"
            )
        text = "\n".join(lines) + "\n"
        out = opts.get("out")
        if out:
            with open(out, "w", encoding="utf-8") as fh:
                fh.write(text)
            self.stdout.write(f"Wrote {len(rows)} rows to {out} ({date_from} … {date_to})")
        else:
            self.stdout.write(text)


def _parse(raw):
    if not raw:
        return None
    try:
        return datetime.strptime(raw, "%Y-%m-%d").date()
    except ValueError as exc:
        raise CommandError(f"Bad date {raw!r} — use YYYY-MM-DD") from exc
