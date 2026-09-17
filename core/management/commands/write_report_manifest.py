"""Generate report_manifest.json from the live report_engine registry."""

from django.core.management.base import BaseCommand

from core.report_engine.manifest import write_manifest


class Command(BaseCommand):
    help = "Write report_manifest.json from core.report_engine.registry (no silent drift)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--out",
            default="",
            help="Optional output path (default: <BASE_DIR>/report_manifest.json)",
        )

    def handle(self, *args, **options):
        from pathlib import Path

        path = Path(options["out"]) if options["out"] else None
        dest = write_manifest(path)
        self.stdout.write(self.style.SUCCESS(f"Wrote {dest}"))
