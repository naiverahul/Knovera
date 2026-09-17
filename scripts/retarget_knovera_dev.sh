#!/usr/bin/env bash
# One-time: retarget ~/YTNA_DEV from GitHub YTNA_DEV → Knovera branch `dev`.
# Run ON the EC2 box as ubuntu. See Readme_files/deploy-dev.md.
set -euo pipefail

ROOT="${1:-$HOME/YTNA_DEV}"
cd "$ROOT"

echo "==> snapshot HEAD"
git rev-parse HEAD | tee /tmp/ytna-dev-pre-retarget.sha

echo "==> remotes → Knovera"
git remote remove origin 2>/dev/null || true
git remote remove ytna-dev 2>/dev/null || true
# EC2 deploy key is SSH; HTTPS will fail without a token.
git remote add origin git@github.com:naiverahul/Knovera.git
git fetch origin
git checkout -B dev origin/dev
git branch -u origin/dev

echo "==> tip"
git status -sb
git log -1 --oneline

echo "==> env + venv"
set -a
# shellcheck disable=SC1091
. /etc/ytna-dev/app.env
set +a
# shellcheck disable=SC1091
source .venv/bin/activate

echo "==> install / migrate / static"
pip install -r requirements.txt
python manage.py migrate --noinput
python manage.py collectstatic --noinput

echo "==> restart ytna-dev"
sudo systemctl restart ytna-dev
sleep 2
systemctl is-active ytna-dev

echo "==> smoke"
curl -sI "http://127.0.0.1:8001/login/" | head -5
curl -sI "http://127.0.0.1/ytna_dev/login/" | head -5

echo "==> done. Confirm demo data, then delete GitHub YTNA_DEV (see deploy-dev.md)."
