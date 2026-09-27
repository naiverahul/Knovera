# Link old slips to a bill number

**Runs on:** `python manage.py migrate` (migration `0078_backfill_dispatch_linked_bill`), after `0077` adds `Dispatch.linked_bill`.

From now on a challan is billed by picking an existing bill number. The slip stores that number. It does not copy customer or item lines onto the bill.

Old data used a different link: `Bill.dispatch` points at one slip (the slip the bill was fetched from, or the stub a blank bill created). This backfill fills `linked_bill` so those slips show the bill number the new screen uses. It does not rewrite invoices.

## Rules

1. **Already fetched.** A real slip that a bill already owns (`Bill.dispatch` = that slip, and the slip is not a stub) gets `linked_bill` = that bill.
2. **Challan typed on the bill.** A real slip that is not cancelled, has no number yet, and whose slip number equals **exactly one** bill's challan number **for the same party**, gets that bill.
3. **Stub slips stay alone.** Notes starting with `Stub for new bill` are the blank-bill stock slip. They are not office challans. Do not set `linked_bill` on them.
4. **Do not clear `Bill.dispatch`.** The next save of an old fetched bill would otherwise create a second stub and can post stock again. Ownership of the slip stays where it is. The new field is only the number the slip displays.
5. **Ambiguous rows stay unbilled.** Two bills with the same challan number, or a challan whose party is not the slip's party: leave the slip for someone to link by hand.
6. **Idempotent.** A slip that already has `linked_bill` is left as it is. Running migrate again does not overwrite a number someone picked in the app.

Cancelled slips are not linked by rule 2.

## What changes on screen

| Slip before | After migrate |
| --- | --- |
| Billed because a bill was fetched from it | Still billed. Same bill number, now also in `linked_bill`. |
| Unbilled, but that slip number is the only challan on a same-party bill | Billed, showing that bill number. Bill lines unchanged. |
| Unbilled, no matching challan | Still unbilled. Use **link bill**. |
| Stub created by a blank bill | Unchanged. |

## Check after migrate

On the box, with the app env loaded:

```bash
python manage.py shell -c "
from core.models import Dispatch, Bill
stub = Dispatch.STUB_NOTE_PREFIX
real = Dispatch.objects.exclude(notes__startswith=stub)
print('real slips', real.count())
print('real with bill number', real.exclude(linked_bill_id=None).count())
print('stubs with bill number (want 0)', Dispatch.objects.filter(notes__startswith=stub).exclude(linked_bill_id=None).count())
print('bills whose dispatch moved (want 0 new stubs)', Bill.objects.filter(dispatch__notes__startswith=stub).count())
"
```

The last line is only a sanity count of blank-bill stubs, not a before/after. Compare it to the count you noted before migrate if you want proof that no second stub appeared. `Bill.dispatch_id` values must be unchanged by this migration.

## Deploy

Schema and this backfill run only on the instance (`migrate --noinput`). GitHub CI does not touch the factory database. Do not `flush` or `dropdb`.
