#!/usr/bin/env bash
# Orflax Stockflow nightly backup.
# pg_dump -> integrity check -> REAL restore test -> checksum -> pen drive copy+verify -> S3 -> report to app (ntfy push).
# Install: systemd timer (see scripts/systemd/) or cron: 30 22 * * * /opt/stockflow/scripts/backup.sh

set -u

DB_NAME="${STOCKFLOW_DB_NAME:-stockflow}"
DB_USER="${STOCKFLOW_DB_USER:-stockflow}"
BACKUP_DIR="${STOCKFLOW_BACKUP_DIR:-/var/backups/stockflow}"
PENDRIVE_LABEL="${STOCKFLOW_PENDRIVE_LABEL:-STOCKBAK}"
S3_BUCKET="${STOCKFLOW_S3_BUCKET:-}"              # e.g. s3://orflax-stockflow-backups
API_URL="${STOCKFLOW_API_URL:-http://127.0.0.1:8000}"
API_TOKEN="${STOCKFLOW_API_TOKEN:-}"              # DRF token for the backup user
KEEP_LOCAL_DAYS=14

STARTED_AT="$(date -Is)"
TS="$(date +%Y%m%d_%H%M%S)"
DUMP="$BACKUP_DIR/stockflow_$TS.dump"
RESULT="failure"
DETAIL=""
RESTORE_OK=false
PEN_OK=false
S3_OK=false
SIZE=0
SHA=""

report() {
  curl -s -m 15 -X POST "$API_URL/api/backup/report/" \
    -H "Authorization: Token $API_TOKEN" \
    -H "Content-Type: application/json" \
    -d "{\"started_at\":\"$STARTED_AT\",\"result\":\"$RESULT\",\"dump_size_bytes\":$SIZE,\"sha256\":\"$SHA\",\"pendrive_verified\":$PEN_OK,\"restore_test_passed\":$RESTORE_OK,\"s3_uploaded\":$S3_OK,\"detail\":\"$DETAIL\"}" \
    >/dev/null || true
}
fail() { DETAIL="$1"; RESULT="failure"; report; exit 1; }

mkdir -p "$BACKUP_DIR" || fail "cannot create $BACKUP_DIR"

# 1. Dump (custom format, compressed)
pg_dump -U "$DB_USER" -Fc -f "$DUMP" "$DB_NAME" || fail "pg_dump failed"
SIZE=$(stat -c%s "$DUMP" 2>/dev/null || stat -f%z "$DUMP")

# 2. Verify archive is readable
pg_restore --list "$DUMP" >/dev/null || fail "dump archive unreadable (pg_restore --list)"

# 3. REAL restore test into a scratch database
dropdb -U "$DB_USER" --if-exists stockflow_verify || fail "cannot drop old verify db"
createdb -U "$DB_USER" stockflow_verify || fail "cannot create verify db"
if pg_restore -U "$DB_USER" -d stockflow_verify --no-owner "$DUMP"; then
  LIVE=$(psql -U "$DB_USER" -d "$DB_NAME" -tAc "SELECT count(*) FROM core_stockledger" || echo -1)
  REST=$(psql -U "$DB_USER" -d stockflow_verify -tAc "SELECT count(*) FROM core_stockledger" || echo -2)
  if [ "$LIVE" = "$REST" ]; then RESTORE_OK=true; else DETAIL="row count mismatch live=$LIVE restored=$REST"; fi
else
  DETAIL="restore test failed"
fi
dropdb -U "$DB_USER" --if-exists stockflow_verify || true
$RESTORE_OK || { RESULT="failure"; report; exit 1; }

# 4. Checksum
SHA=$(sha256sum "$DUMP" | cut -d' ' -f1)
echo "$SHA  $(basename "$DUMP")" > "$DUMP.sha256"

# 5. Pen drive copy + re-read verification
MOUNT=$(lsblk -o LABEL,MOUNTPOINT -nr 2>/dev/null | awk -v l="$PENDRIVE_LABEL" '$1==l {print $2}')
if [ -n "${MOUNT:-}" ] && [ -d "$MOUNT" ]; then
  cp "$DUMP" "$DUMP.sha256" "$MOUNT/" || fail "copy to pen drive failed"
  sync
  PEN_SHA=$(sha256sum "$MOUNT/$(basename "$DUMP")" | cut -d' ' -f1)
  if [ "$PEN_SHA" = "$SHA" ]; then
    PEN_OK=true
    # keep newest dumps that fit; drop oldest beyond 10
    ls -1t "$MOUNT"/stockflow_*.dump 2>/dev/null | tail -n +11 | xargs -r rm -f
  else
    DETAIL="pen drive checksum mismatch"
  fi
else
  RESULT="no_pendrive"
fi

# 6. Offsite: S3 (server-side encryption)
if [ -n "$S3_BUCKET" ]; then
  if aws s3 cp "$DUMP" "$S3_BUCKET/" --sse AES256 --only-show-errors; then S3_OK=true; fi
fi

# 7. Local retention
find "$BACKUP_DIR" -name 'stockflow_*.dump*' -mtime +$KEEP_LOCAL_DAYS -delete

if [ "$RESULT" != "no_pendrive" ]; then
  if $RESTORE_OK && [ -z "$DETAIL" ]; then RESULT="success"; fi
fi
report
echo "backup $RESULT: $DUMP ($SIZE bytes) pendrive=$PEN_OK s3=$S3_OK"
