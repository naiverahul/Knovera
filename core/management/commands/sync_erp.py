"""Copy masters and factory stock from Orflax ERP, and send voucher stock back.

Safe to rerun: it posts only differences.

--listen keeps running (orflax-erp-sync.service): both apps' tables fire
NOTIFY orflax_sync on every change, and each change is synced within about a
second. A full run also happens every --every seconds as a safety net.
"""

import logging
import time

import psycopg
from django.core.management.base import BaseCommand, CommandError
from django.db import connection

from core import erp_sync

log = logging.getLogger(__name__)

CHANNEL = "orflax_sync"
SETTLE_SECONDS = 0.5


class Command(BaseCommand):
    help = "Sync parties, products and stock with Orflax ERP."

    def add_arguments(self, parser):
        parser.add_argument("--masters-only", action="store_true", help="Skip stock.")
        parser.add_argument("--listen", action="store_true", help="Keep running and sync on every change.")
        parser.add_argument("--every", type=int, default=300, help="With --listen: full run at least this often (seconds).")

    def handle(self, *args, **options):
        if not erp_sync.configured():
            raise CommandError("Set STOCKFLOW_ERP_DB_SCHEMA (shared database) or STOCKFLOW_ERP_DB_NAME.")
        stock = not options["masters_only"]
        if options["listen"]:
            self.listen(stock, options["every"])
            return
        self.report(erp_sync.run(stock=stock))

    def report(self, result):
        for note in result.notes:
            self.stdout.write(f"  {note}")
        self.stdout.write(str(result))

    def listen(self, stock, every):
        db = connection.settings_dict
        conninfo = psycopg.conninfo.make_conninfo(
            dbname=db["NAME"], user=db["USER"], password=db["PASSWORD"] or None,
            host=db["HOST"] or None, port=db["PORT"] or None,
        )
        with psycopg.connect(conninfo, autocommit=True) as listener:
            listener.execute(f"LISTEN {CHANNEL}")
            self.stdout.write(f"Listening on {CHANNEL}")
            own_pid = self.sync(stock)
            while True:
                self.wait(listener, own_pid, every)
                own_pid = self.sync(stock)

    def wait(self, listener, own_pid, timeout):
        """Return when another session changed a watched table, or after timeout.

        Notices sent by our own sync runs are ignored, so a sync does not
        trigger itself.
        """
        woken = False
        for note in listener.notifies(timeout=timeout):
            if note.pid != own_pid:
                woken = True
                break
        if woken:
            for _ in listener.notifies(timeout=SETTLE_SECONDS):
                pass

    def sync(self, stock):
        """One run. Returns the backend pid it ran on."""
        try:
            result = erp_sync.run(stock=stock)
            if result.changed:
                self.report(result)
            with connection.cursor() as cur:
                cur.execute("SELECT pg_backend_pid()")
                return cur.fetchone()[0]
        except Exception:
            log.exception("ERP sync failed")
            connection.close()
            time.sleep(2)
            return None
