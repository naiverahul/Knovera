#!/usr/bin/env bash
# Restore a verified dump into a target database (DR / new Aurora / scratch).
# Does NOT restore bill PDFs (none stored). Regenerates from restored rows.
#
# Usage:
#   STOCKFLOW_DB_PASSWORD=... ./scripts/restore_dump.sh /var/backups/stockflow/stockflow_YYYYMMDD_HHMMSS.dump
# Optional:
#   STOCKFLOW_RESTORE_DB_NAME=stockflow_restored   # default: STOCKFLOW_DB_NAME
#   STOCKFLOW_RESTORE_DROP=1                       # drop target DB first (dangerous)

set -euo pipefail

DUMP="${1:-}"
[ -n "$DUMP" ] && [ -f "$DUMP" ] || {
  echo "Usage: $0 /path/to/stockflow_*.dump" >&2
  exit 2
}

DB_HOST="${STOCKFLOW_DB_HOST:-127.0.0.1}"
DB_PORT="${STOCKFLOW_DB_PORT:-5432}"
DB_USER="${STOCKFLOW_DB_USER:-postgres_stock}"
DB_PASSWORD="${STOCKFLOW_DB_PASSWORD:-}"
TARGET="${STOCKFLOW_RESTORE_DB_NAME:-${STOCKFLOW_DB_NAME:-postgres}}"
DROP="${STOCKFLOW_RESTORE_DROP:-0}"
export PGPASSWORD="$DB_PASSWORD"
export PGSSLMODE="${PGSSLMODE:-require}"

[ -n "$DB_PASSWORD" ] || { echo "STOCKFLOW_DB_PASSWORD required" >&2; exit 1; }

echo "Verifying archive: $DUMP"
pg_restore --list "$DUMP" >/dev/null

if [ "$DROP" = "1" ]; then
  echo "Dropping database $TARGET on $DB_HOST (STOCKFLOW_RESTORE_DROP=1)"
  dropdb -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" --if-exists "$TARGET"
  createdb -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" "$TARGET"
fi

echo "Restoring into $DB_USER@$DB_HOST:$DB_PORT/$TARGET"
pg_restore -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d "$TARGET" \
  --no-owner --no-acl --verbose "$DUMP"

echo "Restore OK. Point STOCKFLOW_DB_NAME=$TARGET and run scripts/bootstrap_instance.sh"
