# Deploy: Knovera `dev` → EC2 dev server (`/ytna_dev/`)

Dev used to live in a second GitHub repo (`YTNA_DEV`). That line is retired.
**Source of truth for the demo box is now `naiverahul/Knovera` branch `dev`.**

Prod is unchanged: Knovera `main` → `~/orflax-stockflow` → `http://<host>/` (gunicorn `:8000`).

Dev: Knovera `dev` → same EC2 box → `http://13.233.158.116/ytna_dev/` (gunicorn `:8001`).

---

## Layout


| Item | Prod | Dev |
| --- | --- | --- |
| GitHub | `Knovera` `main` | `Knovera` `dev` |
| Dir on box | `~/orflax-stockflow` | `~/YTNA_DEV` (keep path; only remote/branch change) |
| Env | `/etc/stockflow/app.env` | `/etc/ytna-dev/app.env` |
| Port | `127.0.0.1:8000` | `127.0.0.1:8001` |
| URL | `/` | `/ytna_dev/` |
| DB | `stockflow` | `ytna_dev` |
| Unit | `stockflow.service` | `ytna-dev.service` |


Dev env must keep (already on the box):

```bash
STOCKFLOW_FORCE_SCRIPT_NAME=/ytna_dev
STOCKFLOW_DB_NAME=ytna_dev
STOCKFLOW_SESSION_COOKIE_NAME=ytnadev_sessionid
STOCKFLOW_CSRF_COOKIE_NAME=ytnadev_csrftoken
STOCKFLOW_CACHE_KEY_PREFIX=ytna_dev
STOCKFLOW_REDIS_URL=redis://127.0.0.1:6379/2
STOCKFLOW_APP_NAME=YTNA
STOCKFLOW_DEBUG=0
```

Do **not** point this unit at the prod `stockflow` database.

---

## Laptop: push work to Knovera `dev`

```bash
# Remotes — only Knovera origin. No ytna-dev remote.
git remote -v
# origin  https://github.com/naiverahul/Knovera.git

git checkout dev
git pull --ff-only origin dev
# …commit your work…
git push -u origin dev
```

Promote to factory only via PR `dev` → `main` (see [deploy.md](deploy.md)).

---

## One-time: retarget the box from `YTNA_DEV` repo → Knovera `dev`

SSH:

```bash
ssh -i /Users/admin/Stockflow.pem ubuntu@13.233.158.116
```

On the instance:

```bash
cd ~/YTNA_DEV

# Snapshot current tip (rollback aid)
git remote -v
git rev-parse HEAD > /tmp/ytna-dev-pre-retarget.sha

# Point at Knovera; drop the old YTNA_DEV remote.
# On the EC2 box use SSH — HTTPS has no interactive creds / deploy key is SSH-only.
git remote remove origin 2>/dev/null || true
git remote remove ytna-dev 2>/dev/null || true
git remote add origin git@github.com:naiverahul/Knovera.git
git fetch origin
git checkout -B dev origin/dev
git branch -u origin/dev
git status -sb
git log -1 --oneline    # must match laptop: git log -1 --oneline origin/dev

# Redeploy
set -a; . /etc/ytna-dev/app.env; set +a
source .venv/bin/activate
pip install -r requirements.txt
python manage.py migrate --noinput
python manage.py collectstatic --noinput
sudo systemctl restart ytna-dev
sleep 2
systemctl is-active ytna-dev
curl -sI http://127.0.0.1:8001/login/ | head -5
curl -sI http://127.0.0.1/ytna_dev/login/ | head -5
```

Expect `HTTP/1.1 200` (or `302` to login). Confirm demo rows still in `ytna_dev` (parties / bills / purchases). Do **not** `flush` / `dropdb`.

Optional demo reset (wipes transactional rows in **`ytna_dev` only**):

```bash
set -a; . /etc/ytna-dev/app.env; set +a
python manage.py seed_ytna_dev --username ytna_dev --password '…'
```

Nginx mount and systemd unit stay as already installed (`scripts/nginx/ytna-dev-location.conf`, `scripts/systemd/ytna-dev.service`). WorkingDirectory remains `/home/ubuntu/YTNA_DEV`.

---

## Everyday redeploy (after push to `origin/dev`)

```bash
ssh -i /Users/admin/Stockflow.pem ubuntu@13.233.158.116
cd ~/YTNA_DEV
git fetch origin
git checkout dev
git pull --ff-only origin dev
set -a; . /etc/ytna-dev/app.env; set +a
source .venv/bin/activate
pip install -r requirements.txt
python manage.py migrate --noinput
python manage.py collectstatic --noinput
sudo systemctl restart ytna-dev
```

Verify from laptop:

```bash
curl -sI http://13.233.158.116/ytna_dev/login/ | head -5
```

---

## After retarget is verified

1. Remove local `ytna-dev` remote: `git remote remove ytna-dev`
2. Delete GitHub repo `naiverahul/YTNA_DEV` (irreversible):

```bash
gh auth status   # must be logged in
gh repo delete naiverahul/YTNA_DEV --yes
```

Only delete after `/ytna_dev/` serves from Knovera `dev` and demo data is confirmed.

---

## Rollback

If Knovera `dev` pull breaks the box and you still have the old SHA:

```bash
cd ~/YTNA_DEV
git reset --hard "$(cat /tmp/ytna-dev-pre-retarget.sha)"
sudo systemctl restart ytna-dev
```

If the old GitHub repo is already gone, restore from a local clone / backup of that SHA, or from Knovera history (same commits were pushed to `origin/dev` before delete).
