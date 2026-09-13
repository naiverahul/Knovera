# Deploy: ECS live Postgres + RDS backup, `dev` → `main`

Handoff for humans and agents. Product rules stay in [CONTEXT.md](CONTEXT.md). Docs live in this folder; `manage.py` and `requirements.txt` stay at the **repo root**.

## Database plan (locked)

**Not written this way in CONTEXT until this change.** Earlier notes treated Aurora as the live writer. That is **wrong** for this factory box.


| Store                                              | Role                                                                                                                                                   |
| -------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------ |
| **Postgres on the ECS/EC2 instance** (100 GB disk) | **Live app DB.** Django `STOCKFLOW_DB_HOST=127.0.0.1`. All bills, formats, stock, users.                                                               |
| **Aurora Serverless (RDS)**                        | **Backup / DR only.** App does not write here during the day. Hourly (and 2-hourly overnight) `pg_dump` from local → restore or dump-copy onto Aurora. |
| Bill PDFs                                          | **Not stored.** Print on the office PC. Format JSON + bill rows live in both copies of the DB after each backup.                                       |


```
ECS/EC2 (100 GB)
  Django  →  local Postgres :5432     ← source of truth while instance is up
                 │
                 │  backup.sh  07:00–00:59 every 1h
                 │             01:00–07:00 every 2h (hours 01, 03, 05, 07)
                 ▼
Aurora Writer (private VPC)           ← copy for instance death / rebuild
```

**RPO:** up to 1 hour (day) or 2 hours (01:00–07:00). **RTO:** new instance + restore from last Aurora dump + env + `migrate` (schema only if dump already has data).

**Instance down:** last successful backup on Aurora is the rebuild source. **Instance up:** point Django at **local** Postgres restored from that dump — do not flip the live app to Aurora unless local Postgres cannot start.

Env on the box:

```bash
# Live (Django)
STOCKFLOW_DB_HOST=127.0.0.1
STOCKFLOW_DB_PORT=5432
STOCKFLOW_DB_NAME=stockflow
STOCKFLOW_DB_USER=stockflow
STOCKFLOW_DB_PASSWORD=...          # local role, not the Aurora master unless you chose that

# Backup target (backup.sh — separate from app if you keep two URLs)
# Writer: stockflow.cluster-c1qwm8yag9qz.ap-south-1.rds.amazonaws.com
# User: postgres_stock  (Secrets Manager)
```

`scripts/backup.sh` currently dumps **whatever** `STOCKFLOW_DB_HOST` is. On the instance, keep **two env files** or two prefixes so the app stays on localhost while the dump **source** is local and the **restore target** is Aurora. Do not set Django to the cluster endpoint for daily work.

---



## CI vs production (no production DB write)

GitHub Actions **never** talks to ECS Postgres or Aurora.


| Job                                  | Database                                                                                     | Writes production?                                               |
| ------------------------------------ | -------------------------------------------------------------------------------------------- | ---------------------------------------------------------------- |
| `check` (`.github/workflows/ci.yml`) | Ephemeral `postgres:16` service on the runner (`127.0.0.1`, user/db `stockflow`)             | **No.** `manage.py test` creates `test_stockflow`, destroys it.  |
| `security`                           | **No Postgres service.** `STOCKFLOW_DB_`* unset → settings default `127.0.0.1` / `stockflow` | **No.** `check --deploy`, pip-audit, bandit. Must not `migrate`. |


**If you** `migrate` **in CI against real Aurora/ECS:** GitHub has no route (RDS internet gateway **Disabled**), no secrets in the workflow, and a merge would still not update the factory. That is expected. Schema changes land only when **you run migrate on the instance**.

**CI failure modes that look like “no database”:**

1. `check` **job cannot reach the service** — runner postgres not healthy (`pg_isready` in `options`). Symptom: `connection refused` / `could not translate host`. Fix: leave the `services.postgres` block; do not delete it when copying “deploy-shaped” env.
2. `security` **job runs** `manage.py migrate` **or tests** — no local Postgres on that job. Symptom: `connection refused` on `127.0.0.1:5432`. Fix: keep security to `check --deploy` + scanners only.
3. **PR from** `dev` **to** `main` **is the only time** `check` **runs** — workflow `on:` is `push`/`pull_request` to `main` **only**. Pushing `dev` alone does **not** run CI. Merge via PR so tests run before `main` moves.
4. `DisallowedHost` — not CI. Production `STOCKFLOW_ALLOWED_HOSTS` must include the public IP/DNS (e.g. `13.233.158.116`).
5. **Missing** `Pillow` — `qrcode` needs it for 2FA QR. Install via `requirements.txt` on the instance after pull.
6. **Tests creating** `Bill` **without dispatch** — live schema requires `Bill.dispatch`. Fixed in `Bill.save()` (stub slip). Instance must **pull that commit** or tests stay red on old `models.py`.

GitHub `check --deploy` uses dummy `STOCKFLOW_SECRET_KEY` / `STOCKFLOW_ALLOWED_HOSTS=stockflow.example`. It does not prove ECS networking.

---



## Merge plan: `dev` → `main`

Work stays on `dev` until a release slice is ready.

1. **On laptop:** `git checkout dev && git pull` and confirm the slice (backup scripts, `Bill.save` stub, Pillow, this file).
2. **Do not merge if** uncommitted secrets (`.env`, `backup.env` with passwords). Keep `strix_runs/` off `main` unless you mean to publish the raw pentest dump.
3. **Open PR** `dev` → `main` (GitHub). Title the *why* (e.g. ECS backup schedule + bill stub dispatch).
4. **Wait for CI** on that PR: `Check` (tests against runner Postgres) + `Security scans`.
5. **If Check fails:** fix on `dev`, push, PR updates. Do **not** merge red tests. Do **not** “fix” by pointing CI at Aurora.
6. **If Security fails** (`check --deploy`): usually `DEBUG`, `SECRET_KEY`, `ALLOWED_HOSTS`, or email backend — those env vars are already set in the workflow. Do not add a migrate step to silence it.
7. **Merge** the PR (merge commit or squash — match existing `main` history).
8. **Deploy is not automatic.** GitHub CI never SSHs the box. After merge, follow **Redeploy after GitHub changes** below.

First production track: `main` **on the instance** so factory code matches GitHub default branch.

---



## Redeploy after GitHub changes

Do this every time `main` moves. **Pull + migrate + collectstatic + restart. Do not drop the database.**

### Everyday rules (read once)


| Do                                                           | Don't                                                                  |
| ------------------------------------------------------------ | ---------------------------------------------------------------------- |
| Keep `STOCKFLOW_DEBUG=0` in `/etc/stockflow/app.env` forever | Never set `DEBUG=1` / `STOCKFLOW_DEBUG=1` on the factory box           |
| Set `STOCKFLOW_REDIS_URL` for shared cache (rate live preview) | See [rate-eval-redis.md](rate-eval-redis.md)                         |
| Restart with `sudo systemctl restart stockflow` after pull   | Do not use `manage.py runserver` or `--insecure` in production         |
| Run `collectstatic` when static/CSS/JS or deps change        | Do not `pkill` + `nohup` as the normal path (systemd owns the process) |
| `migrate --noinput` for schema only                          | Do not `flush` / `dropdb` / recreate `stockflow`                       |


Happy path after systemd is installed once:

```text
laptop:  PR dev → main (CI green) → merge
box:     pull main → pip install → migrate → collectstatic → systemctl restart stockflow
verify:  /login/ returns 200
```



### Box facts (current factory instance)


| Item       | Value                                                                                                       |
| ---------- | ----------------------------------------------------------------------------------------------------------- |
| SSH        | `ssh -i /Users/admin/Stockflow.pem ubuntu@13.233.158.116`                                                   |
| App dir    | `~/orflax-stockflow`                                                                                        |
| Branch     | `main` (track `origin/main`)                                                                                |
| Env file   | `/etc/stockflow/app.env` — Django reads this; do not type passwords in the shell                            |
| Process    | `gunicorn` via `scripts/systemd/stockflow.service` (or `scripts/start_gunicorn.sh`)                         |
| Log        | `/var/log/stockflow/access.log` + `error.log` (systemd) or stdout if using the start script                 |
| Front door | nginx → `127.0.0.1:8000`. Hosts: `13.233.158.116`, `app.voltxresources.com`, `stockflow.voltxresources.com` |
| Live DB    | local Postgres `stockflow` on `127.0.0.1`                                                                   |
| DEBUG      | **Always** `STOCKFLOW_DEBUG=0` (systemd also forces this)                                                   |




### A. On the laptop (before SSH)

1. Finish work on `dev`, push, open PR `dev` → `main`.
2. Wait until GitHub **Check** + **Security scans** are green.
3. Merge the PR.
4. Confirm GitHub has the commit:

```bash
git fetch origin
git log -1 --oneline origin/main
```

Nothing is live yet. The factory still runs the old `main` until you pull on the box.

### B. SSH and pull

```bash
ssh -i /Users/admin/Stockflow.pem ubuntu@13.233.158.116
```

On the instance:

```bash
cd ~/orflax-stockflow
git status -sb
```

- Clean (`## main...origin/main` and no `M` files): continue.
- Dirty (local edits on the box, often leftover `settings.py`): **look at the diff**. If it is already in GitHub (CSRF/hosts now come from `STOCKFLOW_ALLOWED_HOSTS` / `app.env`), discard with `git checkout -- .` then continue. Do not discard unknown factory patches.

```bash
git fetch origin
git checkout main
git pull --ff-only origin main
git log -1 --oneline    # must match origin/main from the laptop
```

If `pull --ff-only` refuses, stop. Do not `reset --hard` unless you intend to throw away box-only commits.

Only if a leftover `runserver` or orphan gunicorn is still bound to :8000 (unusual after systemd is live):

```bash
sudo systemctl stop stockflow 2>/dev/null || true
pkill -f "manage.py runserver" || true
pkill -f "gunicorn stockflow.wsgi" || true
```



### C. Install, migrate, restart

```bash
set -a
. /etc/stockflow/app.env
set +a
# Must stay 0. Do not flip to 1 for deploy.
grep -E '^STOCKFLOW_DEBUG=0$' /etc/stockflow/app.env \
  || { grep -q '^STOCKFLOW_DEBUG=' /etc/stockflow/app.env \
       && sudo sed -i 's/^STOCKFLOW_DEBUG=.*/STOCKFLOW_DEBUG=0/' /etc/stockflow/app.env \
       || echo 'STOCKFLOW_DEBUG=0' | sudo tee -a /etc/stockflow/app.env; }

source .venv/bin/activate
pip install -r requirements.txt
python -m playwright install chromium
sudo python -m playwright install-deps chromium

python manage.py check
python manage.py migrate --noinput
python manage.py collectstatic --noinput

# Normal restart (systemd installed once — see “First boot of gunicorn”).
sudo systemctl restart stockflow
sleep 2
systemctl is-active stockflow
systemctl status stockflow --no-pager -l | head -30
sudo tail -20 /var/log/stockflow/error.log
```

If `stockflow.service` is **not** installed yet, use the one-time install under **First boot of gunicorn**, then the restart block above. Fallback only:

```bash
nohup ./scripts/start_gunicorn.sh > /tmp/stockflow.log 2>&1 &
sleep 2
pgrep -af "gunicorn stockflow.wsgi"
tail -20 /tmp/stockflow.log
```

`migrate` is **schema only**. It does not delete data. Do **not** run `flush`, `dropdb`, or recreate `stockflow` unless you are deliberately wiping the factory (that is a separate, irreversible action).

### D. Verify

From the laptop:

```bash
curl -sI http://13.233.158.116/login/ | head -5
curl -sI https://app.voltxresources.com/login/ | head -5
```

Expect `HTTP/1.1 200`. Open `/login/` in the browser and sign in. If a new migration added columns, smoke the screen that uses them (bill, purchase, user manager).

Confirm production posture on the box:

```bash
# DEBUG must be False
python -c "import os; os.environ.setdefault('DJANGO_SETTINGS_MODULE','stockflow.settings'); import django; django.setup(); from django.conf import settings; print('DEBUG', settings.DEBUG)"
pgrep -af "gunicorn stockflow.wsgi"   # expect gunicorn, not runserver
```



### If something fails


| Symptom                                  | What to do                                                                                                                         |
| ---------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------- |
| `DisallowedHost`                         | `STOCKFLOW_ALLOWED_HOSTS` in `/etc/stockflow/app.env` must include the hostname you typed (IP and/or `app.voltxresources.com`)     |
| Login 500 after pull                     | `sudo tail -50 /var/log/stockflow/error.log` (or `/tmp/stockflow.log`). Usually missing `pip install`, migrate, or `collectstatic` |
| `pull` conflict / not ff                 | `git status`; do not force. Fix or discard box-only files, then pull again                                                         |
| Port 8000 already in use                 | `sudo systemctl stop stockflow`; `pkill -f "gunicorn stockflow.wsgi"`; `pkill -f "manage.py runserver"` then start again           |
| CSS/JS 404 after switch to gunicorn      | Run `python manage.py collectstatic --noinput`; confirm WhiteNoise + `STATIC_ROOT`                                                 |
| Unit not found / inactive                | Run **First boot of gunicorn** once, then `sudo systemctl restart stockflow`                                                       |
| Empty users / missing bills after deploy | You wiped the DB. Restore `/home/ubuntu/stockflow-pre-wipe-*.dump` — this path is **not** a normal redeploy                        |




### First boot of an empty DB only

Skip on a normal redeploy. Only after a deliberate wipe or a brand-new local Postgres:

```bash
python manage.py createsuperuser
```

Owner 2FA is required on `main` unless `STOCKFLOW_REQUIRE_OWNER_2FA=0` in `app.env`. Passwords are hashed — to reset one: `python manage.py changepassword <username>`.

### First boot of gunicorn (once per instance)

nginx already proxies to `:8000`. Point it at **127.0.0.1:8000** (not the public interface). Then:

```bash
sudo mkdir -p /var/log/stockflow
sudo chown ubuntu:ubuntu /var/log/stockflow

# Force DEBUG off in the live env file
grep -E '^STOCKFLOW_DEBUG=' /etc/stockflow/app.env || echo 'STOCKFLOW_DEBUG=0' | sudo tee -a /etc/stockflow/app.env
sudo sed -i 's/^STOCKFLOW_DEBUG=.*/STOCKFLOW_DEBUG=0/' /etc/stockflow/app.env

sudo cp ~/orflax-stockflow/scripts/systemd/stockflow.service /etc/systemd/system/stockflow.service
sudo systemctl daemon-reload
sudo systemctl enable --now stockflow
systemctl status stockflow --no-pager
```

Kill any leftover `runserver` / old nohup gunicorn before enabling the unit.

If nginx still proxies to `0.0.0.0:8000` and you temporarily need a public bind, set `Environment=STOCKFLOW_BIND=0.0.0.0:8000` in an override or use `scripts/start_gunicorn.sh` with that env — prefer localhost + nginx.

---



## Deploy on the instance (first time / notes)

Same SSH and `app.env` as above. Local Postgres must already exist (`CREATE USER` / `CREATE DATABASE` from [README.md](README.md)). `migrate` **writes schema only on this host.** Aurora is updated by `backup.sh`, not by GitHub.

Optional extra check (creates a throwaway `test_*` database on the **same** local Postgres — safe, not the live `stockflow` data):

```bash
python manage.py test core --verbosity 1
```

`gunicorn` + WhiteNoise is the stay-up process. Unit file: `scripts/systemd/stockflow.service`. Env source remains `/etc/stockflow/app.env` with `STOCKFLOW_DEBUG=0`.

---



## Backup job on the instance

- Timer: hourly systemd (`scripts/systemd/stockflow-backup.timer`) or `scripts/cron/stockflow-backup.cron`.
- Script throttles 01:00–07:00 to hours 01/03/05/07.
- Dump **local** `stockflow` → `/var/backups/stockflow/` → optional S3 / pen → push dump into Aurora (restore or `pg_restore` into a dedicated backup database — do not overwrite a live Aurora writer the app is using).
- No invoice PDF files in the dump tree.

First dump: `STOCKFLOW_BACKUP_FORCE=1 ./scripts/backup.sh` after env is correct.

---



## Rebuild if the instance dies

1. New EC2 in **same VPC**, SG `ec2-rds-1` (or equivalent) so Aurora inbound 5432 works.
2. Install Postgres locally, clone `main`, venv, `requirements.txt`.
3. Restore latest dump **into local Postgres** (`scripts/restore_dump.sh` pointing at `127.0.0.1`).
4. If the dump lived only on Aurora, `pg_dump` from the Writer **from this box**, then restore locally.
5. Set Django to `127.0.0.1`, `migrate` (should be no-op), start app.
6. Re-enable hourly backup to Aurora.

---



## Checklist (release)

- [ ] PR `dev` → `main` green (`Check` + `Security`)
- [ ] Merged; laptop `git log -1 origin/main` is the commit you want
- [ ] Instance pulled `main` (SSH recipe above), `pip install -r requirements.txt`
- [ ] `migrate --noinput` on the instance only (schema; **no** `dropdb`)
- [ ] `collectstatic --noinput`; `stockflow` systemd (or `start_gunicorn.sh`) restarted; `/login/` returns 200 on IP and `app.voltxresources.com`
- [ ] `STOCKFLOW_DEBUG=0` in `/etc/stockflow/app.env` (no `manage.py runserver --insecure`)
- [ ] Django env = **localhost** Postgres via `/etc/stockflow/app.env`, not Aurora
- [ ] `STOCKFLOW_ALLOWED_HOSTS` includes public IP and the voltx hostnames
- [ ] `backup.sh` dumps local → Aurora on schedule
- [ ] No CI job has Aurora credentials