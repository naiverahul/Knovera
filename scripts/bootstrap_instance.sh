#!/usr/bin/env bash
# Bring an ECS/EC2 instance up against Aurora (source of truth).
# No bill PDF restore — print regenerates from Bill + BillFormat rows.
#
# Usage (on the instance, after checkout of branch e.g. dev):
#   export $(grep -v '^#' /etc/stockflow/backup.env | xargs)   # or source a dotenv
#   ./scripts/bootstrap_instance.sh
#
# Env required: STOCKFLOW_DB_HOST, STOCKFLOW_DB_USER, STOCKFLOW_DB_PASSWORD
# Optional: STOCKFLOW_DB_NAME (default postgres), STOCKFLOW_DB_PORT (5432)

set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

DB_HOST="${STOCKFLOW_DB_HOST:-}"
DB_USER="${STOCKFLOW_DB_USER:-}"
DB_PASSWORD="${STOCKFLOW_DB_PASSWORD:-}"
DB_NAME="${STOCKFLOW_DB_NAME:-postgres}"
DB_PORT="${STOCKFLOW_DB_PORT:-5432}"

die() { echo "bootstrap FAILED: $*" >&2; exit 1; }

[ -n "$DB_HOST" ] || die "set STOCKFLOW_DB_HOST (Aurora Writer endpoint)"
[ -n "$DB_USER" ] || die "set STOCKFLOW_DB_USER"
[ -n "$DB_PASSWORD" ] || die "set STOCKFLOW_DB_PASSWORD"

if [ -x "$ROOT/.venv/bin/python" ]; then
  PY="$ROOT/.venv/bin/python"
elif command -v python3 >/dev/null 2>&1; then
  PY=python3
else
  die "python3 or .venv missing"
fi

export STOCKFLOW_DB_HOST="$DB_HOST"
export STOCKFLOW_DB_PORT="$DB_PORT"
export STOCKFLOW_DB_NAME="$DB_NAME"
export STOCKFLOW_DB_USER="$DB_USER"
export STOCKFLOW_DB_PASSWORD="$DB_PASSWORD"
export PGSSLMODE="${PGSSLMODE:-require}"

echo "==> DB check ($DB_USER@$DB_HOST:$DB_PORT/$DB_NAME)"
"$PY" "$ROOT/scripts/db_check.py" || die "cannot reach Aurora — fix SG/VPC/credentials"

echo "==> Django system check"
"$PY" manage.py check || die "manage.py check failed"

echo "==> Migrate (schema only; data already on Aurora)"
"$PY" manage.py migrate --noinput || die "migrate failed"

echo "==> Bootstrap OK — app may start (gunicorn/systemd)."
echo "    Bill PDFs are not stored; Print uses live Bill + BillFormat data."
