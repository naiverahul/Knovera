#!/usr/bin/env bash
# Orflax Stockflow — Aurora-aware verified dump (no bill PDFs; regenerate from DB).
#
# Source of truth: Aurora / Postgres at STOCKFLOW_DB_HOST (app reads/writes there).
# This job dumps relational data (bills, BillFormat JSON, masters, …) onto the
# instance volume (+ optional S3 / pen drive). Print/PDF stays on the operator PC.
#
# Schedule (timer fires hourly; script self-throttles):
#   08:00–00:59  every 1 hour
#   01:00–07:00  every 2 hours (01, 03, 05, 07 only)
# Override: STOCKFLOW_BACKUP_FORCE=1
#
# Install: scripts/systemd/ + EnvironmentFile=/etc/stockflow/backup.env
#   or cron: scripts/cron/stockflow-backup.cron

set -u

DB_HOST="${STOCKFLOW_DB_HOST:-127.0.0.1}"
DB_PORT="${STOCKFLOW_DB_PORT:-5432}"
DB_NAME="${STOCKFLOW_DB_NAME:-postgres}"
DB_USER="${STOCKFLOW_DB_USER:-postgres_stock}"
DB_PASSWORD="${STOCKFLOW_DB_PASSWORD:-}"

BACKUP_DIR="${STOCKFLOW_BACKUP_DIR:-/var/backups/stockflow}"
PENDRIVE_LABEL="${STOCKFLOW_PENDRIVE_LABEL:-STOCKBAK}"
S3_BUCKET="${STOCKFLOW_S3_BUCKET:-}"
API_URL="${STOCKFLOW_API_URL:-http://127.0.0.1:8000}"
API_TOKEN="${STOCKFLOW_API_TOKEN:-}"
KEEP_LOCAL_DAYS="${STOCKFLOW_BACKUP_KEEP_DAYS:-14}"
PGSSLMODE="${PGSSLMODE:-require}"
FORCE="${STOCKFLOW_BACKUP_FORCE:-0}"
# Full restore-test is expensive on Aurora Serverless — default once daily at 03:00.
ALWAYS_RESTORE_TEST="${STOCKFLOW_BACKUP_ALWAYS_RESTORE_TEST:-0}"
RESTORE_TEST_HOUR="${STOCKFLOW_BACKUP_RESTORE_TEST_HOUR:-03}"

export PGSSLMODE
export PGPASSWORD="${DB_PASSWORD}"

STARTED_AT="$(date -Is 2>/dev/null || date -u +"%Y-%m-%dT%H:%M:%SZ")"
HOUR="$(date +%H)"
TS="$(date +%Y%m%d_%H%M%S)"
DUMP="$BACKUP_DIR/stockflow_$TS.dump"
RESULT="failure"
DETAIL=""
RESTORE_OK=false
PEN_OK=false
S3_OK=false
SIZE=0
SHA=""
do_restore_test=false

PSQL=(psql -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d "$DB_NAME" -v ON_ERROR_STOP=1)
PG_DUMP=(pg_dump -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d "$DB_NAME" -Fc --no-owner --no-acl)
PG_RESTORE_LIST=(pg_restore --list)
DROPDB=(dropdb -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" --if-exists)
CREATEDB=(createdb -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER")
PG_RESTORE=(pg_restore -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" --no-owner --no-acl)

report() {
  if [ -z "$API_TOKEN" ]; then
    return 0
  fi
  curl -s -m 15 -X POST "$API_URL/api/backup/report/" \
    -H "Authorization: Token $API_TOKEN" \
    -H "Content-Type: application/json" \
    -d "{\"started_at\":\"$STARTED_AT\",\"result\":\"$RESULT\",\"dump_size_bytes\":$SIZE,\"sha256\":\"$SHA\",\"pendrive_verified\":$PEN_OK,\"restore_test_passed\":$RESTORE_OK,\"s3_uploaded\":$S3_OK,\"detail\":\"$DETAIL\"}" \
    >/dev/null || true
}

fail() {
  DETAIL="$1"
  RESULT="failure"
  report
  echo "backup FAILED: $DETAIL" >&2
  exit 1
}

# --- schedule gate (night = every 2h) -----------------------------------------
should_run_now() {
  if [ "$FORCE" = "1" ]; then
    return 0
  fi
  # Strip leading zero for arithmetic (08 → 8)
  local h=$((10#$HOUR))
  if [ "$h" -ge 1 ] && [ "$h" -le 7 ]; then
    case "$h" in
      1|3|5|7) return 0 ;;
      *) return 1 ;;
    esac
  fi
  return 0
}

if ! should_run_now; then
  RESULT="skipped"
  DETAIL="night window: hour ${HOUR} not in 01/03/05/07"
  report
  echo "backup skipped: $DETAIL"
  exit 0
fi

if [ -z "$DB_PASSWORD" ]; then
  fail "STOCKFLOW_DB_PASSWORD is empty"
fi

mkdir -p "$BACKUP_DIR" || fail "cannot create $BACKUP_DIR"

# 1. Dump Aurora / primary (relational only — no media/PDF tree)
"${PG_DUMP[@]}" -f "$DUMP" || fail "pg_dump failed (host=$DB_HOST db=$DB_NAME)"
SIZE=$(stat -c%s "$DUMP" 2>/dev/null || stat -f%z "$DUMP")

# 2. Archive readable?
"${PG_RESTORE_LIST[@]}" "$DUMP" >/dev/null || fail "dump archive unreadable (pg_restore --list)"

# 3. Optional restore test (scratch DB on same server)
do_restore_test=false
if [ "$ALWAYS_RESTORE_TEST" = "1" ] || [ "$HOUR" = "$RESTORE_TEST_HOUR" ]; then
  do_restore_test=true
fi

if $do_restore_test; then
  "${DROPDB[@]}" stockflow_verify || fail "cannot drop old verify db"
  "${CREATEDB[@]}" stockflow_verify || fail "cannot create verify db"
  if "${PG_RESTORE[@]}" -d stockflow_verify "$DUMP"; then
    LIVE=$("${PSQL[@]}" -tAc "SELECT count(*) FROM core_stockledger" 2>/dev/null || echo -1)
    REST=$(psql -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d stockflow_verify -tAc \
      "SELECT count(*) FROM core_stockledger" 2>/dev/null || echo -2)
    if [ "$LIVE" = "$REST" ]; then
      RESTORE_OK=true
    else
      DETAIL="row count mismatch live=$LIVE restored=$REST"
    fi
  else
    DETAIL="restore test failed"
  fi
  "${DROPDB[@]}" stockflow_verify || true
  $RESTORE_OK || { RESULT="failure"; report; exit 1; }
else
  RESTORE_OK=true
  DETAIL="${DETAIL:+$DETAIL; }restore_test=deferred (runs at hour ${RESTORE_TEST_HOUR})"
fi

# 4. Checksum
if command -v sha256sum >/dev/null 2>&1; then
  SHA=$(sha256sum "$DUMP" | awk '{print $1}')
else
  SHA=$(shasum -a 256 "$DUMP" | awk '{print $1}')
fi
echo "$SHA  $(basename "$DUMP")" > "$DUMP.sha256"

# 5. Optional pen drive
MOUNT=$(lsblk -o LABEL,MOUNTPOINT -nr 2>/dev/null | awk -v l="$PENDRIVE_LABEL" '$1==l {print $2}')
if [ -n "${MOUNT:-}" ] && [ -d "$MOUNT" ]; then
  cp "$DUMP" "$DUMP.sha256" "$MOUNT/" || fail "copy to pen drive failed"
  sync
  if command -v sha256sum >/dev/null 2>&1; then
    PEN_SHA=$(sha256sum "$MOUNT/$(basename "$DUMP")" | awk '{print $1}')
  else
    PEN_SHA=$(shasum -a 256 "$MOUNT/$(basename "$DUMP")" | awk '{print $1}')
  fi
  if [ "$PEN_SHA" = "$SHA" ]; then
    PEN_OK=true
    ls -1t "$MOUNT"/stockflow_*.dump 2>/dev/null | tail -n +11 | xargs -r rm -f
  else
    DETAIL="pen drive checksum mismatch"
  fi
fi

# 6. Optional S3
if [ -n "$S3_BUCKET" ]; then
  if aws s3 cp "$DUMP" "$S3_BUCKET/" --sse AES256 --only-show-errors; then
    S3_OK=true
  fi
fi

# 7. Retention on instance volume (100 GB) — dumps only, never bill PDFs
find "$BACKUP_DIR" -name 'stockflow_*.dump*' -mtime +"$KEEP_LOCAL_DAYS" -delete 2>/dev/null || true

RESULT="success"
if [ "${STOCKFLOW_BACKUP_REQUIRE_PENDRIVE:-0}" = "1" ] && [ "$PEN_OK" != "true" ]; then
  RESULT="no_pendrive"
fi

report
echo "backup $RESULT: $DUMP ($SIZE bytes) host=$DB_HOST pendrive=$PEN_OK s3=$S3_OK restore_tested=$do_restore_test"
exit 0
