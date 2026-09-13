#!/usr/bin/env bash
# Start Stockflow under gunicorn (replaces manage.py runserver --insecure).
# Usage on the factory box, after sourcing /etc/stockflow/app.env:
#   ./scripts/start_gunicorn.sh
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

if [ -x "$ROOT/.venv/bin/gunicorn" ]; then
  GUNI="$ROOT/.venv/bin/gunicorn"
elif command -v gunicorn >/dev/null 2>&1; then
  GUNI=gunicorn
else
  echo "gunicorn missing — pip install -r requirements.txt" >&2
  exit 1
fi

export STOCKFLOW_DEBUG="${STOCKFLOW_DEBUG:-0}"

"$ROOT/.venv/bin/python" manage.py collectstatic --noinput

# Bind 127.0.0.1 when nginx fronts the app; override with STOCKFLOW_BIND for LAN.
BIND="${STOCKFLOW_BIND:-127.0.0.1:8000}"
WORKERS="${STOCKFLOW_GUNICORN_WORKERS:-2}"
THREADS="${STOCKFLOW_GUNICORN_THREADS:-2}"

exec "$GUNI" stockflow.wsgi:application \
  --bind "$BIND" \
  --workers "$WORKERS" \
  --threads "$THREADS" \
  --timeout 120 \
  --access-logfile - \
  --error-logfile -
