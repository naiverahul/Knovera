"""Migrate post-cutoff Sales, Purchases, copper drawing, debit notes and cash.

Source: CSV exports (mdbtools, MDB never opened for write):

    masvoucher, SalePur, Invstk, purotchrg, ACCMST, Products, ldgr, accrp

Decisions locked for this run (A2):

* Business date = masvoucher.TRNDATE (date-only). Cutoff inclusive >= 2026-07-16.
* Masters are matched by name only — never created. PVC creditors and
  their cash (CP MIGLANI, METRO ONE PACK, SHREE BALAJI TRADERS ASHU JI,
  JAIN CHEMICALS) are purged/skipped even when TRNDATE is post-cutoff:
  those payments settle pre-cutoff PVC purchases, not copper books.
* PURC → Purchase (historical rate, rate_calc=None).
* DEBIT → Purchase(doc_type=DBN): stock out (IssRec=I), supplier Dr, round_off.
* Copper PROD → ProductionEntry:
    - 1:1 16 No. → finished: native save (BOM consumes Copper 16 No.).
    - 1:1 16 No. SD → finished: finished PRODUCTION + consume SD (website BOM
      would eat 16 No. — wrong raw).
    - finished with no raw issued: finished PRODUCTION only, no BOM.
* SALE → Bill (FY bill_no padded to CompanyProfile.bill_number_digits) +
  ensure_dispatch_slip (one DISPATCH row; implied BOM allowed for the 0.10 kg
  215/8.5 shortfall).
* PAYMENTS/RECEIPT → PartyVoucher + line + accrp bill/purchase adjusts.
  CHQ NO. → bank/cheque (ICICI). NEFT/RTGS/UPI/transfer wording → bank. Else
  cash. Leftover money is then FIFO-allocated by core.auto_adjust. Adjusts whose Vno2 is not a
  migrated Bill/Purchase stay on-account (still hit the party ledger).
* Website catch-up Production #1 (167.05 kg of 215/8.5, no MDB marker) is
  reversed and deleted before import. Append-only reverse leaves the original
  PRODUCTION/BOM rows plus opposite ADJUSTMENTs; those leftover ledger rows
  are then deleted (net stock 0). Tagged existing dispatches are backdated
  to TRNDATE (gated_at + StockLedger.created_at), same as newly gated slips.
* PVC PROD/ISSUE/RECEIVE, CREDIT notes, PVC supplier cash: skipped.
* Idempotent via ``[MDB masvoucher <Vno>]`` on notes/remarks/note.
"""

from __future__ import annotations

import csv
import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, time
from decimal import Decimal
from pathlib import Path

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from core import auto_adjust
from core.models import (
    BankAccount,
    Bill,
    BillChargeLine,
    BillLine,
    CompanyProfile,
    Dispatch,
    EntryMode,
    Party,
    PartyVoucher,
    PartyVoucherBillAdjust,
    PartyVoucherLine,
    Product,
    ProductionEntry,
    ProductionEntryLine,
    Purchase,
    PurchaseAccount,
    PurchaseChargeAccount,
    PurchaseChargeLine,
    PurchaseLine,
    StockLedger,
)

CENT = Decimal("0.01")
MILLI = Decimal("0.001")
MARK_RE = re.compile(r"\[MDB masvoucher (\d+)\]")
AGAINST_RE = re.compile(r"Against Bill Nos:\s*,?\s*(.*)$", re.I)
CHQ_RE = re.compile(r"^CHQ\s*NO\.?\s*(\S+)", re.I)


BANK_WORDS_RE = re.compile(
    r"\b(NEFT|RTGS|IMPS|UPI|UTR|TRF|TRANSFER|ONLINE|BANK|CHQ|CHEQUE|DD|GPAY|PHONEPE|PAYTM)(?:\b|\d)", re.I,
)


def bank_mode(text: str) -> str:
    """'' when the narration reads like cash; else the PartyVoucher.Mode value."""
    m = BANK_WORDS_RE.search(text or "")
    if not m:
        return ""
    word = m.group(1).upper()
    if word in ("UPI", "GPAY", "PHONEPE", "PAYTM"):
        return "upi"
    if word in ("CHQ", "CHEQUE", "DD"):
        return "cheque"
    return "neft"


def marker(vno) -> str:
    return f"[MDB masvoucher {int(vno)}]"


def parse_money_particulars(part: str) -> dict:
    """Split INTAC Particulars into deposit/mode/against/narration."""
    part = (part or "").strip()
    against = ""
    narration = part
    m = AGAINST_RE.search(part)
    if m:
        bits = [x.strip() for x in m.group(1).split(",") if x.strip()]
        against = ", ".join(bits)
        narration = part[: m.start()].strip()
    chq = CHQ_RE.match(part)
    if chq:
        ref = chq.group(1)
        if ref.upper() in ("AGAINST", "NO"):
            ref = ""
        return {
            "deposit": "bank",
            "mode": "cheque",
            "reference": ref,
            "against": against,
            "narration": narration,
        }
    mode = bank_mode(narration)
    if mode:
        return {
            "deposit": "bank",
            "mode": mode,
            "reference": "",
            "against": against,
            "narration": narration,
        }
    return {
        "deposit": "cash",
        "mode": "cash",
        "reference": "",
        "against": against,
        "narration": narration,
    }


def norm_doc_no(s: str) -> str:
    return re.sub(r"[,\.]+$", "", (s or "").strip())


def parse_mdb_date(s: str):
    """mdb-export default: ``07/23/26 00:00:00`` (all MDB dates are date-only)."""
    s = (s or "").strip()
    if not s:
        return None
    return datetime.strptime(s.split()[0], "%m/%d/%y").date()


def dec(s, q=None) -> Decimal:
    v = Decimal(str(s).strip() or "0")
    return v.quantize(q) if q else v


def norm_name(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").strip().upper())


PVC_PARTY_KEYS = frozenset({
    "CP MIGLANI",
    "METRO ONE PACK",
    "SHREE BALAJI TRADERS ASHU JI",
    "JAIN CHEMICALS",
})


def is_pvc_party(name: str) -> bool:
    return norm_name(name) in PVC_PARTY_KEYS


def is_copper(name: str) -> bool:
    return "COPPER" in norm_name(name).replace("COPER", "COPPER")


def is_sd(name: str) -> bool:
    words = product_key(name)[1]
    return "SD" in words


def product_key(name: str):
    """Deterministic product identity: numeric tokens (as a set) + word tokens.

    ``COPER 9.5 /240`` and ``Copper 240/9.5`` -> ({'9.5','240'}, {'COPPER'}).
    ``COPER 16 NO. SD`` -> ({'16'}, {'COPPER','NO','SD'}).
    """
    n = norm_name(name).replace("COPER", "COPPER")
    nums = frozenset(re.findall(r"\d+(?:\.\d+)?", n))
    words = frozenset(w.strip(".") for w in re.findall(r"[A-Z]+\.?", n))
    return (nums, words)


class Rollback(Exception):
    """Raised to unwind the dry-run transaction."""


@dataclass
class Voucher:
    vno: int
    vtype: str
    bill_no: str
    date: date
    accid: str
    party_name: str
    netsale: Decimal
    salesamt: Decimal
    billamt: Decimal
    transport: str
    cancelled: bool
    lines: list = field(default_factory=list)
    charges: list = field(default_factory=list)
    particulars: str = ""
    against: str = ""
    deposit: str = "cash"
    mode: str = "cash"
    reference: str = ""
    grp: str = ""

    @property
    def qty(self) -> Decimal:
        return sum((l["qty"] for l in self.lines), Decimal("0"))

    def copper_lines(self, issrec=None):
        out = [l for l in self.lines if is_copper(l["prodname"])]
        if issrec is not None:
            out = [l for l in out if l["issrec"] == issrec]
        return out


class Command(BaseCommand):
    help = "Migrate post-cutoff Sales/Purchases/copper-PROD/debit notes/receipts/payments from Access CSV."

    def add_arguments(self, parser):
        parser.add_argument("--csv-dir", required=True, help="Directory with mdb-export CSVs.")
        parser.add_argument("--cutoff", default="2026-07-16", help="First TRNDATE to migrate (inclusive).")
        parser.add_argument("--apply", action="store_true", help="Commit. Without it the run is rolled back.")
        parser.add_argument("--fix-existing", action="store_true",
                            help="Correct pre-existing manual entries whose qty lines match but rate/total differ.")
        parser.add_argument("--user", default="", help="Username recorded as created_by (default: first superuser).")
        parser.add_argument("--report", default="", help="Write the JSON reconciliation report to this path.")

    def _csv(self, name):
        path = self.csv_dir / f"{name}.csv"
        if not path.exists():
            raise CommandError(f"Missing {path}")
        with path.open(newline="", encoding="utf-8") as fh:
            return list(csv.DictReader(fh))

    def load(self, cutoff: date) -> list[Voucher]:
        mv = self._csv("masvoucher")
        sp = {r["vno"]: r for r in self._csv("SalePur")}
        inv = defaultdict(list)
        for r in self._csv("Invstk"):
            inv[r["vno"]].append(r)
        chg = defaultdict(list)
        for r in self._csv("purotchrg"):
            chg[r["vno"]].append(r)
        acc = {r["Accid"]: r for r in self._csv("ACCMST")}
        prod = {r["ProdId"]: r for r in self._csv("Products")}
        ldgr = defaultdict(list)
        try:
            for r in self._csv("ldgr"):
                ldgr[r["vno"]].append(r)
        except CommandError:
            ldgr = defaultdict(list)
        accrp = defaultdict(list)
        try:
            for r in self._csv("accrp"):
                accrp[r["Vno1"]].append(r)
        except CommandError:
            accrp = defaultdict(list)
        self.accrp = accrp
        self.acc_grp = {k: (v.get("GRPID") or "").strip() for k, v in acc.items()}

        self.all_dates = [d for d in (parse_mdb_date(r["TRNDATE"]) for r in mv) if d]
        out = []
        for r in mv:
            d = parse_mdb_date(r["TRNDATE"])
            if d is None or d < cutoff:
                continue
            if r["Vtype"] == "PROD":
                copper = [
                    l for l in inv[r["Vno"]]
                    if is_copper((prod.get(l["prodid"]) or {}).get("ProdName", ""))
                ]
                if not copper:
                    continue
                v = Voucher(
                    vno=int(r["Vno"]), vtype="PROD", bill_no=(r["BillNo"] or "").strip(), date=d,
                    accid="", party_name="", netsale=Decimal("0"), salesamt=Decimal("0"),
                    billamt=Decimal("0"), transport="", cancelled=False,
                )
                for l in sorted(copper, key=lambda x: int(x["SRNO"] or 0)):
                    v.lines.append({
                        "srno": int(l["SRNO"] or 0), "prodid": l["prodid"],
                        "prodname": (prod.get(l["prodid"]) or {}).get("ProdName", "").strip(),
                        "um": (prod.get(l["prodid"]) or {}).get("UM", "").strip().upper(),
                        "qty": dec(l["qty"], MILLI), "rate": dec(l["rate"], CENT), "issrec": l["IssRec"],
                    })
                out.append(v)
                continue

            if r["Vtype"] in ("PAYMENTS", "RECEIPT"):
                party_lines = [x for x in ldgr[r["Vno"]] if (x.get("accid") or "") != "CASHAC"]
                if len(party_lines) != 1:
                    raise CommandError(
                        f"masvoucher {r['Vno']} ({r['Vtype']}): expected 1 non-cash ldgr line, "
                        f"got {[(x.get('accid'), x.get('damount'), x.get('camount')) for x in ldgr[r['Vno']]]}"
                    )
                pl = party_lines[0]
                parsed = parse_money_particulars(pl.get("Particulars") or "")
                amt = dec(pl["damount"] if r["Vtype"] == "PAYMENTS" else pl["camount"], CENT)
                if amt <= 0:
                    raise CommandError(f"masvoucher {r['Vno']} ({r['Vtype']}): amount {amt}")
                party_acc = pl["accid"]
                out.append(Voucher(
                    vno=int(r["Vno"]), vtype=r["Vtype"], bill_no=(r["BillNo"] or "").strip(), date=d,
                    accid=party_acc,
                    party_name=(acc.get(party_acc) or {}).get("ACNAME", "").strip(),
                    netsale=amt, salesamt=amt, billamt=amt, transport="", cancelled=False,
                    particulars=(pl.get("Particulars") or "").strip(),
                    against=parsed["against"], deposit=parsed["deposit"], mode=parsed["mode"],
                    reference=parsed["reference"], grp=self.acc_grp.get(party_acc, ""),
                ))
                continue

            if r["Vtype"] not in ("SALE", "PURC", "DEBIT", "CREDIT"):
                continue
            s = sp.get(r["Vno"])
            if s is None:
                raise CommandError(f"masvoucher {r['Vno']} ({r['Vtype']}) has no SalePur row.")
            if parse_mdb_date(s["trndate"]) != d:
                raise CommandError(f"vno {r['Vno']}: SalePur.trndate != masvoucher.TRNDATE")
            v = Voucher(
                vno=int(r["Vno"]), vtype=r["Vtype"], bill_no=(r["BillNo"] or "").strip(), date=d,
                accid=s["accid"], party_name=(acc.get(s["accid"]) or {}).get("ACNAME", "").strip(),
                netsale=dec(s["netsale"]), salesamt=dec(s["salesamt"]), billamt=dec(s["Billamt"]),
                transport=(s["transport"] or "").strip(),
                cancelled=(s["cancl"] or "").strip().upper() == "Y" or (s["cancel"] or "0") not in ("0", ""),
            )
            for l in sorted(inv[r["Vno"]], key=lambda x: int(x["SRNO"] or 0)):
                v.lines.append({
                    "srno": int(l["SRNO"] or 0), "prodid": l["prodid"],
                    "prodname": (prod.get(l["prodid"]) or {}).get("ProdName", "").strip(),
                    "um": (prod.get(l["prodid"]) or {}).get("UM", "").strip().upper(),
                    "qty": dec(l["qty"], MILLI), "rate": dec(l["rate"], CENT), "issrec": l["IssRec"],
                })
            for c in chg[r["Vno"]]:
                v.charges.append({
                    "accid": c["Accid"], "acname": (acc.get(c["Accid"]) or {}).get("ACNAME", "").strip(),
                    "amt": dec(c["Amt"], CENT),
                    "add_less": "add" if (c["Amttype"] or "Add").strip().lower().startswith("add") else "less",
                    "before_after": "before" if "before" in (c["AtBt"] or "").lower() else "after",
                })
            out.append(v)
        out.sort(key=lambda v: (v.date, v.vno))
        return out

    def match_parties(self, vouchers):
        want = {}
        for v in vouchers:
            if v.vtype == "SALE":
                kind = Party.Type.CUSTOMER
            elif v.vtype in ("PURC", "DEBIT"):
                kind = Party.Type.SUPPLIER
            else:
                continue
            want[(v.accid, kind)] = v.party_name
        result, problems = {}, []
        for (accid, kind), name in want.items():
            qs = list(Party.objects.filter(party_type=kind, name__iexact=name.strip()))
            if len(qs) != 1:
                problems.append(f"party {accid} {name!r} ({kind}): {len(qs)} website match(es)")
            else:
                result[(accid, kind)] = qs[0]
        return result, problems

    def match_products(self, vouchers):
        web = {}
        for p in Product.objects.select_related("unit"):
            k = product_key(p.name)
            web.setdefault(k, []).append(p)
        want = {}
        for v in vouchers:
            for l in v.lines:
                want[l["prodid"]] = (l["prodname"], l["um"])
        result, problems = {}, []
        for pid, (name, um) in want.items():
            cands = web.get(product_key(name), [])
            if len(cands) != 1:
                problems.append(
                    f"product {pid} {name!r}: {len(cands)} website candidate(s) {[c.name for c in cands]}"
                )
                continue
            p = cands[0]
            unit = (p.unit.code if p.unit_id else "NOS").upper()
            if um in ("KG", "KGS", "KILOGRAM") and unit != "KG":
                problems.append(f"product {pid} {name!r}: unit {um} vs website {unit}")
                continue
            result[pid] = p
        return result, problems

    def match_money_parties(self, vouchers):
        """Match receipt/payment parties that already exist. Never create masters."""
        result, problems = {}, []
        for v in vouchers:
            if v.accid in result:
                continue
            if is_pvc_party(v.party_name):
                continue
            name = (v.party_name or "").strip()
            if not name:
                problems.append(f"money vno {v.vno}: blank party name accid {v.accid}")
                continue
            kind = Party.Type.SUPPLIER if v.grp == "BL023" else Party.Type.CUSTOMER
            qs = list(Party.objects.filter(name__iexact=name))
            if len(qs) > 1:
                typed = [p for p in qs if p.party_type == kind]
                if len(typed) == 1:
                    qs = typed
                else:
                    problems.append(f"money party {v.accid} {name!r}: {len(qs)} website match(es)")
                    continue
            if len(qs) == 1:
                result[v.accid] = qs[0]
        return result, problems

    def purge_pvc_creditors(self):
        """Remove PVC supplier masters and their imported cash. Idempotent."""
        purged = []
        for party in list(Party.objects.all()):
            if not is_pvc_party(party.name):
                continue
            n_v = PartyVoucher.objects.filter(party=party).count()
            PartyVoucher.objects.filter(party=party).delete()
            PartyVoucherLine.objects.filter(party=party).delete()
            detail = f"{party.code} {party.name} vouchers={n_v}"
            party.delete()
            purged.append(detail)
            self.stdout.write(self.style.WARNING(f"  PURGED_PVC      {detail}"))
        self.report["purged_pvc"] = purged
        return purged

    @staticmethod
    def _series_no(model, field, prefix, digits=4):
        last = (
            model.objects.filter(**{f"{field}__startswith": prefix})
            .order_by(f"-{field}").values_list(field, flat=True).first()
        )
        tail = (last or "")[len(prefix):]
        seq = int(tail) + 1 if tail.isdigit() else 1
        return f"{prefix}{seq:0{digits}d}"

    def slip_no_for(self, d: date) -> str:
        return self._series_no(Dispatch, "slip_no", f"DS{d:%y%m}")

    def purchase_no_for(self, d: date, prefix: str = "PUR") -> str:
        return self._series_no(Purchase, "purchase_no", f"{prefix}{d:%y%m}")

    def voucher_no_for(self, d: date, prefix: str) -> str:
        return self._series_no(PartyVoucher, "voucher_no", f"{prefix}{d:%y%m}")

    def site_bill_no(self, mdb_no: str) -> str:
        """``26-27/0009`` → ``26-27/000009`` using CompanyProfile.bill_number_digits (6)."""
        digits = (CompanyProfile.get().bill_number_digits or 6)
        mdb_no = (mdb_no or "").strip()
        if "/" in mdb_no:
            fy, tail = mdb_no.split("/", 1)
            tail = tail.strip()
            if tail.isdigit():
                return f"{fy}/{int(tail):0{digits}d}"
        return mdb_no

    @staticmethod
    def hist_dt(d: date):
        return timezone.make_aware(datetime.combine(d, time(12, 0)))

    @staticmethod
    def is_tax_charge(ch) -> bool:
        name = ch["acname"].upper()
        return "VAT" in name or "GST" in name

    def charge_account_for(self, ch, taxable_base: Decimal) -> PurchaseChargeAccount:
        if self.is_tax_charge(ch):
            pct = (ch["amt"] / taxable_base * 100).quantize(Decimal("1")) if taxable_base else None
            qs = PurchaseChargeAccount.objects.filter(is_tax=True, is_active=True, name__icontains="LOCAL")
            acct = qs.filter(percent=pct).order_by("sort_order").first() if pct is not None else None
            if acct is None:
                raise CommandError(f"No local GST charge account for {pct}% ({ch})")
            return acct
        acct = self._freight_account
        if acct is None:
            raise CommandError("Charge account 'Freight Inward' not found.")
        return acct

    def handle(self, *args, **opts):
        self.csv_dir = Path(opts["csv_dir"]).expanduser()
        cutoff = date.fromisoformat(opts["cutoff"])
        apply = opts["apply"]
        self.fix_existing = opts["fix_existing"]
        User = get_user_model()
        if opts["user"]:
            self.user = User.objects.get(username=opts["user"])
        else:
            self.user = User.objects.filter(is_superuser=True).order_by("id").first()

        vouchers = self.load(cutoff)
        self.report = {
            "mode": "APPLY" if apply else "DRY-RUN",
            "cutoff": cutoff.isoformat(),
            "source_date_range": [min(self.all_dates).isoformat(), max(self.all_dates).isoformat()],
            "counts": Counter(v.vtype for v in vouchers),
            "results": [],
            "problems": [],
            "reversed_production": [],
            "created_parties": [],
            "purged_pvc": [],
            "created_banks": [],
            "unlinked_adjusts": [],
        }
        self.stdout.write(
            f"{self.report['mode']}: cutoff >= {cutoff}; source vouchers after cutoff: {dict(self.report['counts'])}"
        )

        cancelled = [v for v in vouchers if v.cancelled]
        if cancelled:
            self.report["problems"].append(f"cancelled vouchers present: {[v.vno for v in cancelled]}")
        notes_ = [v for v in vouchers if v.vtype == "DEBIT" and not v.cancelled]
        credits = [v for v in vouchers if v.vtype == "CREDIT" and not v.cancelled]
        purch = [v for v in vouchers if v.vtype == "PURC" and not v.cancelled]
        sales = [v for v in vouchers if v.vtype == "SALE" and not v.cancelled]
        prods = [v for v in vouchers if v.vtype == "PROD"]
        money = [v for v in vouchers if v.vtype in ("PAYMENTS", "RECEIPT") and not v.cancelled]
        for v in credits:
            self._result(v, "SKIPPED_NOTE", f"CREDIT note not migrated; party {v.party_name} amt {v.billamt}")

        party_map, p1 = self.match_parties(purch + sales + notes_)
        prod_map, p2 = self.match_products(purch + sales + prods + notes_)
        self.report["problems"] += p1 + p2
        if p1 or p2:
            for p in p1 + p2:
                self.stderr.write("UNMATCHED: " + p)
            raise CommandError("Master matching incomplete — nothing migrated.")
        self.report["party_map"] = {f"{k[0]}": f"{v.id}:{v.name}" for k, v in party_map.items()}
        self.report["product_map"] = {k: f"{v.id}:{v.name}" for k, v in prod_map.items()}

        self._freight_account = PurchaseChargeAccount.objects.filter(
            name__icontains="freight", is_active=True,
        ).order_by("sort_order").first()
        self._no_gst_account = (
            PurchaseAccount.objects.filter(gst_percent=0, is_active=True, name__icontains="NO GST").first()
            or PurchaseAccount.objects.filter(gst_percent=0, is_active=True, region="na").first()
        )
        if self._no_gst_account is None:
            raise CommandError("No 0% purchase account found.")

        try:
            with transaction.atomic():
                self.purge_pvc_creditors()
                money_map, p3 = self.match_money_parties(money)
                self.report["problems"] += p3
                if p3:
                    for p in p3:
                        self.stderr.write("UNMATCHED: " + p)
                    raise CommandError("Money-party matching incomplete — nothing migrated.")
                self.report["money_party_map"] = {k: f"{v.id}:{v.name}" for k, v in money_map.items()}
                self.reverse_catchup_production()
                for v in purch:
                    self.migrate_purchase(v, party_map[(v.accid, Party.Type.SUPPLIER)], prod_map)
                for v in notes_:
                    self.migrate_debit(v, party_map[(v.accid, Party.Type.SUPPLIER)], prod_map)
                for v in prods:
                    self.migrate_prod(v, prod_map)
                # Tag/rename existing bills before inserting, so 26-27/000001 is freed.
                for v in sales:
                    self.migrate_sale(v, party_map[(v.accid, Party.Type.CUSTOMER)], prod_map, create_new=False)
                for v in sales:
                    self.migrate_sale(v, party_map[(v.accid, Party.Type.CUSTOMER)], prod_map, create_new=True)
                money_keep = []
                for v in money:
                    if is_pvc_party(v.party_name) or v.accid not in money_map:
                        self._result(
                            v, "SKIPPED_PVC",
                            f"{v.party_name} — PVC / no website party; cash not imported",
                        )
                        continue
                    money_keep.append(v)
                    self.migrate_money(v, money_map[v.accid])
                self.reconcile(purch, sales, prods, party_map, prod_map, notes_, money_keep)
                self.audit_bills(sales, cutoff)
                auto_adjust.rebuild_parties(*(p.pk for p in money_map.values()))
                if not apply:
                    raise Rollback
        except Rollback:
            self.stdout.write(self.style.WARNING("DRY-RUN complete — all changes rolled back."))
        else:
            self.stdout.write(self.style.SUCCESS("APPLY complete — committed."))

        self.print_report()
        if opts["report"]:
            Path(opts["report"]).write_text(json.dumps(self.report, indent=2, default=str))
            self.stdout.write(f"report written to {opts['report']}")

    def _result(self, v: Voucher, status: str, detail: str = "", obj=None):
        row = {
            "vno": v.vno, "vtype": v.vtype, "bill_no": v.bill_no, "date": v.date.isoformat(),
            "party": v.party_name, "qty": str(v.qty), "billamt": str(v.billamt),
            "status": status, "detail": detail,
        }
        if obj is not None:
            row["website"] = (
                f"{type(obj).__name__}#{obj.pk} "
                f"{getattr(obj, 'bill_no', None) or getattr(obj, 'purchase_no', None) or getattr(obj, 'voucher_no', None) or getattr(obj, 'doc_no', None)}"
            )
        self.report["results"].append(row)
        self.stdout.write(
            f"  {status:16} {v.vtype} vno={v.vno} {v.bill_no!r} {v.date} "
            f"{v.party_name} qty={v.qty} amt={v.billamt} {detail}"
        )

    def reverse_catchup_production(self):
        """Remove the website-only 167.05 kg 215/8.5 production that is not in the MDB."""
        target = product_key("Copper 215/8.5")
        qty = Decimal("167.050")
        for entry in ProductionEntry.objects.prefetch_related("lines__product"):
            if MARK_RE.search(entry.remarks or ""):
                continue
            lines = list(entry.lines.all())
            if len(lines) != 1:
                continue
            line = lines[0]
            if product_key(line.product.name) != target or line.qty != qty:
                continue
            detail = f"Production #{entry.doc_no} {line.product.name} × {line.qty}"
            entry.delete()  # reverse_stock then delete
            self.report["reversed_production"].append(detail)
            self.stdout.write(self.style.WARNING(f"  REVERSED_PROD   {detail}"))
        self.scrub_catchup_ledger()

    def scrub_catchup_ledger(self):
        """Delete leftover Production #1 ledger after voucher delete.

        ``reverse_stock`` is append-only: original PRODUCTION/BOM stay, plus
        opposite ADJUSTMENT rows. None of that is in the MDB.
        """
        qty = Decimal("167.050")
        ids = []
        for row in StockLedger.objects.filter(note__in=["Production #1", "Reverse production #1"]):
            if abs(row.qty) == qty:
                ids.append(row.pk)
        for row in StockLedger.objects.filter(
            reason=StockLedger.Reason.RAW_CONSUMPTION,
            production_line__isnull=True,
            note__contains="167.050",
        ):
            if abs(row.qty) == qty:
                ids.append(row.pk)
        ids = sorted(set(ids))
        if not ids:
            return
        n, _ = StockLedger.objects.filter(pk__in=ids).delete()
        self.report["reversed_production"].append(f"scrubbed leftover ledger ids {ids}")
        self.stdout.write(self.style.WARNING(f"  SCRUBBED_LEDGER {n} leftover catch-up rows {ids}"))

    def migrate_prod(self, v: Voucher, prod_map):
        mk = marker(v.vno)
        existing = ProductionEntry.objects.filter(remarks__contains=mk).first()
        if existing:
            return self._result(v, "ALREADY_MIGRATED", obj=existing)

        received = v.copper_lines("R")
        issued = v.copper_lines("I")
        if not received:
            return self._result(v, "SKIPPED_PROD", "copper PROD with no receive line")
        if len(received) != 1:
            raise CommandError(f"vno {v.vno}: expected 1 finished receive line, got {received}")

        fin = received[0]
        finished = prod_map[fin["prodid"]]
        raw_qty = sum((l["qty"] for l in issued), Decimal("0"))

        entry = ProductionEntry(
            doc_no=v.vno, entry_date=v.date, remarks=mk, created_by=self.user,
        )
        entry.save()
        line = ProductionEntryLine(entry=entry, product=finished, qty=fin["qty"])

        if not issued:
            line.save(post_stock=False)
            self._post_finished_only(line, v)
            return self._result(v, "CREATED_PROD_FG", "finished only — MDB issued no raw", entry)

        if len(issued) != 1 or issued[0]["qty"] != fin["qty"]:
            raise CommandError(
                f"vno {v.vno}: copper I {[(l['prodname'], l['qty']) for l in issued]} "
                f"!= R {fin['prodname']} {fin['qty']}"
            )
        raw = prod_map[issued[0]["prodid"]]
        if is_sd(issued[0]["prodname"]):
            line.save(post_stock=False)
            self._post_finished_and_raw(line, raw, issued[0]["qty"], v)
            return self._result(v, "CREATED_PROD_SD", f"finished {finished.name} + consume {raw.name}", entry)

        # Native 1:1 16 No. → finished (website BOM).
        if is_sd(fin["prodname"]):
            raise CommandError(f"vno {v.vno}: finished {fin['prodname']} is SD; not mapped to native BOM")
        line.save()  # PRODUCTION + BOM consume 16 No.
        self._backdate_prod_stock(entry, v)
        if raw_qty != fin["qty"]:
            raise CommandError(f"vno {v.vno}: I {raw_qty} != R {fin['qty']}")
        self._result(v, "CREATED_PROD", f"native BOM {raw.name} → {finished.name}", entry)

    def _post_finished_only(self, line: ProductionEntryLine, v: Voucher):
        from core.stock import StockQty

        du, dk = StockQty.to_deltas(line.product, line.qty)
        StockLedger.objects.create(
            product=line.product, delta_units=du, delta_kg=dk,
            reason=StockLedger.Reason.PRODUCTION, entry_mode=EntryMode.MANUAL,
            production_line=line, note=f"Production #{line.entry.doc_no} {marker(v.vno)}",
            created_by=self.user,
        )
        ProductionEntryLine.objects.filter(pk=line.pk).update(stock_posted=True)
        StockLedger.objects.filter(production_line=line).update(created_at=self.hist_dt(v.date))

    def _post_finished_and_raw(self, line: ProductionEntryLine, raw: Product, raw_qty: Decimal, v: Voucher):
        from core.stock import StockQty

        du, dk = StockQty.to_deltas(line.product, line.qty)
        StockLedger.objects.create(
            product=line.product, delta_units=du, delta_kg=dk,
            reason=StockLedger.Reason.PRODUCTION, entry_mode=EntryMode.MANUAL,
            production_line=line, note=f"Production #{line.entry.doc_no} {marker(v.vno)}",
            created_by=self.user,
        )
        ru, rk = StockQty.to_deltas(raw, raw_qty)
        StockLedger.objects.create(
            product=raw, delta_units=-ru, delta_kg=-rk,
            reason=StockLedger.Reason.RAW_CONSUMPTION, entry_mode=EntryMode.MANUAL,
            production_line=line, note=f"MDB raw {raw.name} × {raw_qty} {marker(v.vno)}",
            created_by=self.user,
        )
        ProductionEntryLine.objects.filter(pk=line.pk).update(stock_posted=True)
        StockLedger.objects.filter(production_line=line).update(created_at=self.hist_dt(v.date))

    def _backdate_prod_stock(self, entry: ProductionEntry, v: Voucher):
        mk = marker(v.vno)
        hist = self.hist_dt(v.date)
        for row in StockLedger.objects.filter(production_line__entry=entry):
            note = (row.note or "")
            if mk not in note:
                note = f"{note} {mk}".strip()[:200]
            StockLedger.objects.filter(pk=row.pk).update(created_at=hist, note=note)

    def migrate_purchase(self, v: Voucher, party: Party, prod_map):
        mk = marker(v.vno)
        existing = Purchase.objects.filter(notes__contains=mk).first()
        if existing:
            return self._result(v, "ALREADY_MIGRATED", obj=existing)

        want_lines = sorted((prod_map[l["prodid"]].pk, l["qty"].quantize(MILLI)) for l in v.lines)
        for cand in Purchase.objects.filter(party=party, purchase_date=v.date).exclude(notes__regex=MARK_RE.pattern):
            have = sorted((l.product_id, l.qty.quantize(MILLI)) for l in cand.lines.all())
            if have != want_lines:
                continue
            same_rates = sorted((l.product_id, l.qty, l.rate) for l in cand.lines.all()) == sorted(
                (prod_map[l["prodid"]].pk, l["qty"], l["rate"]) for l in v.lines
            )
            if same_rates and cand.grand_total == v.billamt:
                cand.notes = (cand.notes + " " if cand.notes else "") + mk
                if not cand.supplier_bill_no:
                    cand.supplier_bill_no = v.bill_no
                cand.save(update_fields=["notes", "supplier_bill_no"])
                self._backdate_purchase_stock(cand, v)
                return self._result(v, "TAGGED_EXISTING", "manual entry identical to MDB; tagged", cand)
            if not self.fix_existing:
                return self._result(
                    v, "REQUIRES_REVIEW",
                    f"manual entry {cand.purchase_no} has same lines but rate/total differ "
                    f"(website {cand.grand_total} vs MDB {v.billamt}); rerun with --fix-existing", cand,
                )
            changes = []
            for l in v.lines:
                pl = cand.lines.filter(product=prod_map[l["prodid"]], qty=l["qty"]).exclude(rate=l["rate"]).first()
                if pl:
                    changes.append(f"{pl.product.name} {pl.qty}: rate {pl.rate}->{l['rate']}")
                    pl.rate = l["rate"]
                    pl.rate_calc = None
                    pl.save()
            cand.supplier_bill_no = cand.supplier_bill_no or v.bill_no
            cand.notes = (cand.notes + " " if cand.notes else "") + mk
            cand.save(update_fields=["notes", "supplier_bill_no"])
            cand.recompute_totals()
            if cand.grand_total != v.billamt:
                raise CommandError(f"vno {v.vno}: fixed purchase total {cand.grand_total} != MDB {v.billamt}")
            self._backdate_purchase_stock(cand, v)
            return self._result(v, "FIXED_EXISTING", "; ".join(changes), cand)

        p = Purchase(
            purchase_no=self.purchase_no_for(v.date), party=party, purchase_date=v.date,
            supplier_bill_no=v.bill_no, purchase_account=self._no_gst_account, gst_percent=Decimal("0"),
            transport=v.transport, round_off=False, notes=mk, created_by=self.user,
        )
        p.save()
        for l in v.lines:
            PurchaseLine(
                purchase=p, product=prod_map[l["prodid"]], qty=l["qty"], rate=l["rate"],
                description="", rate_calc=None,
            ).save()
        for c in v.charges:
            acct = self.charge_account_for(c, v.salesamt)
            PurchaseChargeLine(
                purchase=p, charge_account=acct,
                percent=acct.percent if acct.is_tax else Decimal("0"),
                before_after=c["before_after"], add_less=c["add_less"],
                amount=c["amt"], is_tax_line=acct.is_tax,
            ).save()
        p.recompute_totals()
        if p.grand_total != v.billamt:
            self._apply_purchase_source_round(p, v)
        if p.grand_total != v.billamt:
            raise CommandError(f"vno {v.vno}: purchase total {p.grand_total} != MDB Billamt {v.billamt}")
        self._backdate_purchase_stock(p, v)
        self._result(v, "CREATED", obj=p)

    def _backdate_purchase_stock(self, p: Purchase, v: Voucher):
        mk = marker(v.vno)
        hist = self.hist_dt(v.date)
        if p.posts_stock_out:
            StockLedger.objects.filter(
                note__startswith=f"Debit note {p.purchase_no}",
                reason=StockLedger.Reason.PURCHASE_RETURN,
            ).exclude(note__contains=mk).update(
                created_at=hist, note=f"Debit note {p.purchase_no} {mk}",
            )
            return
        StockLedger.objects.filter(
            note__startswith=f"Purchase {p.purchase_no}", reason=StockLedger.Reason.RAW_PURCHASE,
        ).exclude(note__contains=mk).update(
            created_at=hist, note=f"Purchase {p.purchase_no} {mk}",
        )
        StockLedger.objects.filter(
            note__startswith=f"{p.voucher_title} {p.purchase_no}",
            reason=StockLedger.Reason.RAW_PURCHASE,
        ).exclude(note__contains=mk).update(
            created_at=hist, note=f"{p.voucher_title} {p.purchase_no} {mk}",
        )

    def _against_purchase(self, party: Party, bill_no: str):
        want = norm_doc_no(bill_no)
        if not want:
            return None
        cands = [
            p for p in Purchase.objects.filter(party=party).exclude(doc_type__in=Purchase.DEBIT_TYPES)
            if norm_doc_no(p.supplier_bill_no) == want
        ]
        return cands[0] if len(cands) == 1 else None

    def _cheque_bank(self) -> BankAccount:
        BankAccount.ensure_defaults()
        b = (
            BankAccount.objects.filter(bank_name__icontains="ICICI").first()
            or BankAccount.objects.filter(name__icontains="ICICI").first()
        )
        if b is None:
            b = BankAccount.objects.create(
                name="Main ICICI", bank_name="ICICI BANK", account_type="Current",
                is_active=True, sort_order=40,
            )
            self.report["created_banks"].append(b.name)
        return b

    def migrate_debit(self, v: Voucher, party: Party, prod_map):
        mk = marker(v.vno)
        existing = Purchase.objects.filter(notes__contains=mk, doc_type__in=Purchase.DEBIT_TYPES).first()
        if existing:
            return self._result(v, "ALREADY_MIGRATED", obj=existing)
        for l in v.lines:
            if l["issrec"] != "I":
                raise CommandError(f"vno {v.vno}: debit IssRec={l['issrec']} (expected I / stock out)")
        p = Purchase(
            purchase_no=self.purchase_no_for(v.date, Purchase.NUMBER_PREFIX[Purchase.DocType.DEBIT_NOTE]),
            party=party, purchase_date=v.date, supplier_bill_no=v.bill_no,
            purchase_account=self._no_gst_account, gst_percent=Decimal("0"),
            doc_type=Purchase.DocType.DEBIT_NOTE, against_purchase=self._against_purchase(party, v.bill_no),
            transport=v.transport, round_off=True, notes=mk, created_by=self.user,
        )
        p.save()
        for l in v.lines:
            PurchaseLine(
                purchase=p, product=prod_map[l["prodid"]], qty=l["qty"], rate=l["rate"],
                description="", rate_calc=None,
            ).save()
        p.recompute_totals()
        if p.grand_total != v.billamt:
            self._apply_purchase_source_round(p, v)
        if p.grand_total != v.billamt:
            raise CommandError(f"vno {v.vno}: debit total {p.grand_total} != MDB Billamt {v.billamt}")
        self._backdate_purchase_stock(p, v)
        against = f" against {p.against_purchase.purchase_no}" if p.against_purchase_id else " (no original purchase matched)"
        self._result(v, "CREATED_DEBIT", against.strip(), p)

    def _apply_purchase_source_round(self, p: Purchase, v: Voucher):
        unrounded = (p.taxable + p.tax_amount + p.other_charges_at).quantize(CENT)
        delta = (v.billamt - unrounded).quantize(CENT)
        if abs(delta) >= Decimal("1"):
            return
        p.round_off = True
        p.round_off_amount = delta
        p.grand_total = v.billamt
        p.save(update_fields=["round_off", "round_off_amount", "grand_total"])

    def migrate_money(self, v: Voucher, party: Party):
        mk = marker(v.vno)
        existing = PartyVoucher.objects.filter(note__contains=mk).first()
        if existing:
            return self._result(v, "ALREADY_MIGRATED", obj=existing)
        vtype = PartyVoucher.Type.PAYMENT if v.vtype == "PAYMENTS" else PartyVoucher.Type.RECEIPT
        deposit = PartyVoucher.Deposit.BANK if v.deposit == "bank" else PartyVoucher.Deposit.CASH
        mode = PartyVoucher.Mode(v.mode) if v.mode in PartyVoucher.Mode.values else PartyVoucher.Mode.CASH
        bank = self._cheque_bank() if deposit == PartyVoucher.Deposit.BANK else None
        prefix = "PMT" if vtype == PartyVoucher.Type.PAYMENT else "RCT"
        pv = PartyVoucher(
            voucher_type=vtype, voucher_no=self.voucher_no_for(v.date, prefix),
            party=party, voucher_date=v.date, amount=v.billamt,
            deposit=deposit, bank=bank, mode=mode,
            reference=(v.reference or "")[:60], against=(v.against or "")[:120],
            note=mk, created_by=self.user,
        )
        pv.save()
        PartyVoucherLine.objects.create(
            voucher=pv, party=party, amount=v.billamt,
            narration=(v.particulars or "")[:200], sort_order=0,
        )
        linked = self._apply_accrp(pv, v)
        PartyVoucher.objects.filter(pk=pv.pk).update(created_at=self.hist_dt(v.date))
        self._result(v, "CREATED_MONEY", f"{vtype} {pv.voucher_no} linked={linked}", pv)

    def _apply_accrp(self, pv: PartyVoucher, v: Voucher) -> int:
        linked = 0
        for a in self.accrp.get(str(v.vno), []):
            vno2 = a.get("Vno2") or ""
            amt = dec(a.get("Aamt"), CENT)
            if amt <= 0 or not vno2:
                continue
            mk2 = marker(vno2)
            bill = Bill.objects.filter(notes__contains=mk2).first()
            pur = (
                Purchase.objects.filter(notes__contains=mk2)
                .exclude(doc_type__in=Purchase.NON_PAYABLE_TYPES)
                .first()
            )
            if bill:
                PartyVoucherBillAdjust.objects.create(
                    voucher=pv, bill=bill, purchase=None,
                    bill_no=bill.bill_no, bill_date=bill.bill_date,
                    bill_amt=bill.grand_total, due_amt=bill.grand_total, adjust_amt=amt,
                )
                linked += 1
            elif pur:
                PartyVoucherBillAdjust.objects.create(
                    voucher=pv, bill=None, purchase=pur,
                    bill_no=pur.supplier_bill_no or pur.purchase_no,
                    bill_date=pur.purchase_date,
                    bill_amt=pur.grand_total, due_amt=pur.grand_total, adjust_amt=amt,
                )
                linked += 1
            else:
                self.report["unlinked_adjusts"].append({
                    "vno": v.vno, "vno2": vno2, "amt": str(amt),
                    "party": v.party_name, "particulars": v.particulars,
                })
        return linked

    def migrate_sale(self, v: Voucher, party: Party, prod_map, create_new=True):
        mk = marker(v.vno)
        existing = Bill.objects.filter(notes__contains=mk).first()
        if existing:
            if self.fix_existing:
                self._stamp_existing_dispatch(existing, v)
            if create_new and not any(r["vno"] == v.vno for r in self.report["results"]):
                status = "FIXED_DATES" if self.fix_existing else "ALREADY_MIGRATED"
                return self._result(v, status, obj=existing)
            return

        site_no = self.site_bill_no(v.bill_no)
        want_lines = sorted((prod_map[l["prodid"]].pk, l["qty"].quantize(MILLI)) for l in v.lines)
        for cand in Bill.objects.filter(party=party, bill_date=v.date).exclude(notes__regex=MARK_RE.pattern):
            have = sorted((l.product_id, l.units.quantize(MILLI)) for l in cand.lines.all())
            if have != want_lines:
                continue
            same_rates = sorted((l.product_id, l.units, l.rate) for l in cand.lines.all()) == sorted(
                (prod_map[l["prodid"]].pk, l["qty"], l["rate"]) for l in v.lines
            )
            if same_rates and cand.grand_total == v.billamt:
                detail = "manual entry identical to MDB; tagged"
                if cand.bill_no != site_no:
                    clash = Bill.objects.filter(bill_no=site_no).exclude(pk=cand.pk).exists()
                    if clash:
                        return self._result(
                            v, "REQUIRES_REVIEW",
                            f"cannot rename {cand.bill_no} → {site_no}: number in use", cand,
                        )
                    detail += f"; bill_no {cand.bill_no}->{site_no}"
                    cand.bill_no = site_no
                cand.notes = (cand.notes + " " if cand.notes else "") + mk
                cand.save(update_fields=["notes", "bill_no", "fy_label"])
                self._stamp_existing_dispatch(cand, v)
                return self._result(v, "TAGGED_EXISTING", detail, cand)
            return self._result(
                v, "REQUIRES_REVIEW",
                f"manual bill {cand.bill_no} has same lines but rate/total differ "
                f"(website {cand.grand_total} vs MDB {v.billamt})", cand,
            )

        if not create_new:
            return
        if Bill.objects.filter(bill_no=site_no).exists():
            return self._result(v, "REQUIRES_REVIEW", f"bill_no {site_no} already used by a different bill")

        slip = Dispatch(
            slip_no=self.slip_no_for(v.date), party=party, transport_name=v.transport,
            status=Dispatch.Status.DRAFT, notes=f"Stub for new bill {mk}", created_by=self.user,
        )
        slip.save()
        bill = Bill(
            party=party, dispatch=slip, bill_no=site_no, bill_date=v.date,
            transporter=v.transport, notes=mk, created_by=self.user,
        )
        bill.save()
        for l in v.lines:
            product = prod_map[l["prodid"]]
            BillLine(
                bill=bill, product=product, description=product.name, units=l["qty"],
                unit_label=product.unit.code if product.unit_id else "NOS", rate=l["rate"],
                gst_percent=Decimal("0"), hsn_code=product.hsn_code or "", rate_calc=None, components=[],
            ).save()
        taxable_base = v.netsale + sum(
            (c["amt"] for c in v.charges if c["before_after"] == "before" and not self.is_tax_charge(c)),
            Decimal("0"),
        )
        for c in v.charges:
            acct = self.charge_account_for(c, taxable_base)
            BillChargeLine(
                bill=bill, charge_account=acct, percent=acct.percent if acct.is_tax else Decimal("0"),
                before_after=c["before_after"], add_less=c["add_less"], amount=c["amt"],
            ).save()
        bill.recompute_totals()
        self._apply_source_round(bill, v)
        if bill.grand_total != v.billamt:
            raise CommandError(
                f"vno {v.vno} {site_no}: bill total {bill.grand_total} != MDB Billamt {v.billamt} "
                f"(sub {bill.sub_total} bt {bill.other_charges_bt} tax {bill.tax_amount} at {bill.other_charges_at} "
                f"round {bill.round_off})"
            )
        self._finish_dispatch(bill, v)
        self._result(v, "CREATED", obj=bill)

    def _apply_source_round(self, bill: Bill, v: Voucher):
        """Keep MDB Billamt when it is a ±₹1 round of the unrounded total.

        Bill.recompute_totals uses ROUND_HALF_EVEN (139214.50 → 139214).
        The Access ledger rounded that invoice to 139215.
        """
        if bill.grand_total == v.billamt:
            return
        unrounded = (bill.taxable + bill.tax_amount + bill.other_charges_at).quantize(CENT)
        delta = (v.billamt - unrounded).quantize(CENT)
        if abs(delta) >= Decimal("1"):
            return
        bill.round_off = delta
        bill.grand_total = v.billamt
        bill.save(update_fields=["round_off", "grand_total"])


    def _stamp_existing_dispatch(self, bill: Bill, v: Voucher):
        """Already-gated slip: stamp marker and backdate to TRNDATE. Do not re-gate."""
        mk = marker(v.vno)
        slip = bill.dispatch
        if slip is None:
            return
        hist = self.hist_dt(v.date)
        notes = slip.notes or ""
        if mk not in notes:
            notes = f"{notes} {mk}".strip()
        Dispatch.objects.filter(pk=slip.pk).update(gated_at=hist, notes=notes[:2000])
        for r in StockLedger.objects.filter(dispatch=slip):
            note = r.note or ""
            if mk not in note:
                note = f"{note} {mk}".strip()[:200]
            StockLedger.objects.filter(pk=r.pk).update(created_at=hist, note=note)

    def _finish_dispatch(self, bill: Bill, v: Voucher):
        """Gate once. Implied BOM kept (A2: only the 0.10 kg 215/8.5 shortfall should fire)."""
        mk = marker(v.vno)
        slip = bill.ensure_dispatch_slip(user=self.user)
        hist = self.hist_dt(v.date)
        notes = slip.notes or ""
        if mk not in notes:
            notes = (notes.replace("Stub for new bill", "").strip() + f" Auto from bill {bill.bill_no} {mk}").strip()
        Dispatch.objects.filter(pk=slip.pk).update(gated_at=hist, notes=notes[:2000])
        rows = StockLedger.objects.filter(dispatch=slip)
        for r in rows:
            if mk not in (r.note or ""):
                StockLedger.objects.filter(pk=r.pk).update(
                    created_at=hist, note=f"{r.note} {mk}".strip()[:200],
                )
        n_disp = rows.filter(reason=StockLedger.Reason.DISPATCH).count()
        if n_disp != len(v.lines):
            raise CommandError(f"vno {v.vno}: expected {len(v.lines)} dispatch stock rows, found {n_disp}")

    def reconcile(self, purch, sales, prods, party_map, prod_map, notes_=None, money=None):
        notes_ = notes_ or []
        money = money or []
        rep = {"sales": {}, "purchases": {}, "debits": {}, "money": {}, "production": {}, "parties": {}, "stock": {}}
        bills = Bill.objects.filter(notes__regex=MARK_RE.pattern)
        invoices = Purchase.objects.filter(notes__regex=MARK_RE.pattern).exclude(doc_type__in=Purchase.DEBIT_TYPES)
        debits = Purchase.objects.filter(notes__regex=MARK_RE.pattern, doc_type__in=Purchase.DEBIT_TYPES)
        vouchers = PartyVoucher.objects.filter(note__regex=MARK_RE.pattern)
        prod_entries = ProductionEntry.objects.filter(remarks__regex=MARK_RE.pattern)
        rep["sales"] = {
            "source_count": len(sales), "website_count": bills.count(),
            "source_qty": str(sum((v.qty for v in sales), Decimal("0"))),
            "website_qty": str(sum((b.total_qty for b in bills), Decimal("0"))),
            "source_value": str(sum((v.billamt for v in sales), Decimal("0"))),
            "website_value": str(sum((b.grand_total for b in bills), Decimal("0"))),
            "bills_without_gated_dispatch": [b.bill_no for b in bills if b.dispatch.gated_at is None],
            "dispatch_rows": StockLedger.objects.filter(
                dispatch__bill__in=bills, reason=StockLedger.Reason.DISPATCH,
            ).count(),
            "implied_bom_rows": StockLedger.objects.filter(
                dispatch__bill__in=bills, reason=StockLedger.Reason.RAW_CONSUMPTION,
            ).count(),
        }
        rep["purchases"] = {
            "source_count": len(purch), "website_count": invoices.count(),
            "source_qty": str(sum((v.qty for v in purch), Decimal("0"))),
            "website_qty": str(sum((l.qty for p in invoices for l in p.lines.all()), Decimal("0"))),
            "source_value": str(sum((v.billamt for v in purch), Decimal("0"))),
            "website_value": str(sum((p.grand_total for p in invoices), Decimal("0"))),
            "unposted_lines": PurchaseLine.objects.filter(purchase__in=invoices, stock_posted=False).count(),
        }
        rep["debits"] = {
            "source_count": len(notes_), "website_count": debits.count(),
            "source_qty": str(sum((v.qty for v in notes_), Decimal("0"))),
            "website_qty": str(sum((l.qty for p in debits for l in p.lines.all()), Decimal("0"))),
            "source_value": str(sum((v.billamt for v in notes_), Decimal("0"))),
            "website_value": str(sum((p.grand_total for p in debits), Decimal("0"))),
            "return_stock_rows": StockLedger.objects.filter(
                reason=StockLedger.Reason.PURCHASE_RETURN, note__regex=MARK_RE.pattern,
            ).count(),
        }
        pay = [v for v in money if v.vtype == "PAYMENTS"]
        rec = [v for v in money if v.vtype == "RECEIPT"]
        web_pay = vouchers.filter(voucher_type=PartyVoucher.Type.PAYMENT)
        web_rec = vouchers.filter(voucher_type=PartyVoucher.Type.RECEIPT)
        rep["money"] = {
            "source_payments": len(pay), "website_payments": web_pay.count(),
            "source_receipts": len(rec), "website_receipts": web_rec.count(),
            "source_payment_value": str(sum((v.billamt for v in pay), Decimal("0"))),
            "website_payment_value": str(sum((v.amount for v in web_pay), Decimal("0"))),
            "source_receipt_value": str(sum((v.billamt for v in rec), Decimal("0"))),
            "website_receipt_value": str(sum((v.amount for v in web_rec), Decimal("0"))),
            "created_parties": self.report.get("created_parties", []),
            "unlinked_adjusts": self.report.get("unlinked_adjusts", []),
        }
        src_fg = sum((sum((l["qty"] for l in v.copper_lines("R")), Decimal("0")) for v in prods), Decimal("0"))
        web_fg = sum((l.qty for e in prod_entries for l in e.lines.all()), Decimal("0"))
        rep["production"] = {
            "source_copper_vouchers": len(prods),
            "website_count": prod_entries.count(),
            "source_finished_qty": str(src_fg),
            "website_finished_qty": str(web_fg),
            "reversed_catchup": self.report["reversed_production"],
        }
        exp = defaultdict(Decimal)
        for v in purch + sales + notes_:
            if v.vtype == "SALE":
                exp[v.party_name] += v.billamt
            elif v.vtype == "DEBIT":
                exp[v.party_name] += v.billamt
            else:
                exp[v.party_name] -= v.billamt
        for v in money:
            exp[v.party_name] += v.billamt if v.vtype == "PAYMENTS" else -v.billamt
        parties_out = {}
        for party in {p for p in list(party_map.values())}:
            parties_out[party.name] = {
                "opening": str(party.opening_balance),
                "expected_from_migrated_set": str(exp[party.name] + party.opening_balance),
                "website_current_balance_Dr(+)/Cr(-)": str(party.current_balance),
            }
        rep["parties"] = parties_out
        for pid, product in prod_map.items():
            product = Product.objects.get(pk=product.pk)
            src = defaultdict(Decimal)
            for v in purch + sales + prods + notes_:
                for l in v.lines:
                    if l["prodid"] == pid:
                        src[f"{v.vtype}:{l.get('issrec', '')}"] += l["qty"]
            rep["stock"][product.name] = {
                "source_purchased": str(src["PURC:R"] or src["PURC:"]),
                "source_sold": str(src["SALE:I"] or src["SALE:"]),
                "source_debit_return": str(src["DEBIT:I"]),
                "source_prod_in": str(src["PROD:R"]),
                "source_prod_out": str(src["PROD:I"]),
                "website_on_hand": str(product.on_hand),
            }
        self.report["reconciliation"] = rep

    def audit_bills(self, sales, cutoff: date):
        """Every MDB sale from cutoff vs website bill_no / date / party / amount."""
        rows = []
        seen_ids = set()
        for v in sales:
            site = self.site_bill_no(v.bill_no)
            bill = (
                Bill.objects.filter(notes__contains=marker(v.vno)).first()
                or Bill.objects.filter(bill_no=site).first()
            )
            if bill is None:
                rows.append({
                    "vno": v.vno, "mdb_no": v.bill_no, "site_no": site, "date": v.date.isoformat(),
                    "party": v.party_name, "amt": str(v.billamt), "status": "MISSING",
                })
                continue
            seen_ids.add(bill.pk)
            issues = []
            if bill.bill_no != site:
                issues.append(f"bill_no {bill.bill_no} != {site}")
            if bill.bill_date != v.date:
                issues.append(f"date {bill.bill_date} != {v.date}")
            if norm_name(bill.party.name) != norm_name(v.party_name):
                issues.append(f"party {bill.party.name!r} != {v.party_name!r}")
            if bill.grand_total != v.billamt:
                issues.append(f"amt {bill.grand_total} != {v.billamt}")
            if bill.dispatch_id and bill.dispatch.gated_at is None:
                issues.append("ungated")
            rows.append({
                "vno": v.vno, "mdb_no": v.bill_no, "site_no": bill.bill_no,
                "date": v.date.isoformat(), "party": v.party_name, "amt": str(v.billamt),
                "status": "OK" if not issues else "MISMATCH", "issues": issues,
                "website": f"Bill#{bill.pk}",
            })
        extras = []
        for b in Bill.objects.filter(bill_date__gte=cutoff).exclude(pk__in=seen_ids):
            extras.append({
                "bill_no": b.bill_no, "date": b.bill_date.isoformat(),
                "party": b.party.name, "amt": str(b.grand_total),
                "mdb": bool(MARK_RE.search(b.notes or "")),
            })
        self.report["bill_audit"] = {
            "mdb_sales": len(sales),
            "ok": sum(1 for r in rows if r["status"] == "OK"),
            "mismatch": [r for r in rows if r["status"] == "MISMATCH"],
            "missing": [r for r in rows if r["status"] == "MISSING"],
            "website_only_after_cutoff": extras,
            "rows": rows,
        }
        self.stdout.write(
            f"\n=== BILL AUDIT >= {cutoff} ===  "
            f"MDB {len(sales)}  OK {self.report['bill_audit']['ok']}  "
            f"mismatch {len(self.report['bill_audit']['mismatch'])}  "
            f"missing {len(self.report['bill_audit']['missing'])}  "
            f"website-only {len(extras)}"
        )
        for r in rows:
            if r["status"] != "OK":
                self.stdout.write(self.style.WARNING(f"  {r['status']:10} {r}"))

    def print_report(self):
        c = Counter(r["status"] for r in self.report["results"])
        self.stdout.write("\n=== SUMMARY ===")
        for k, n in sorted(c.items()):
            self.stdout.write(f"  {k:18} {n}")
        rec = self.report.get("reconciliation")
        if rec:
            self.stdout.write("\n=== RECONCILIATION ===")
            self.stdout.write(json.dumps(rec, indent=2, default=str))
        audit = self.report.get("bill_audit")
        if audit:
            self.stdout.write("\n=== BILL AUDIT DETAIL ===")
            self.stdout.write(json.dumps(
                {k: audit[k] for k in ("mdb_sales", "ok", "mismatch", "missing", "website_only_after_cutoff")},
                indent=2, default=str,
            ))
        if self.report["problems"]:
            self.stdout.write(self.style.WARNING("\n=== PROBLEMS ==="))
            for p in self.report["problems"]:
                self.stdout.write("  " + p)
