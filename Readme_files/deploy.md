# Deploy: ECS live Postgres + RDS backup, `dev` → `main`

Handoff for humans and agents. Product rules stay in [CONTEXT.md](CONTEXT.md). Docs live in this folder; `manage.py` and `requirements.txt` stay at the **repo root**.

## Database plan (locked)

**Not written this way in CONTEXT until this change.** Earlier notes treated Aurora as the live writer. That is **wrong** for this factory box.

| Store | Role |
| --- | --- |
| **Postgres on the ECS/EC2 instance** (100 GB disk) | **Live app DB.** Django `STOCKFLOW_DB_HOST=127.0.0.1`. All bills, formats, stock, users. |
| **Aurora Serverless (RDS)** | **Backup / DR only.** App does not write here during the day. Hourly (and 2-hourly overnight) `pg_dump` from local → restore or dump-copy onto Aurora. |
| Bill PDFs | **Not stored.** Print on the office PC. Format JSON + bill rows live in both copies of the DB after each backup. |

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

| Job | Database | Writes production? |
| --- | --- | --- |
| `check` (`.github/workflows/ci.yml`) | Ephemeral `postgres:16` service on the runner (`127.0.0.1`, user/db `stockflow`) | **No.** `manage.py test` creates `test_stockflow`, destroys it. |
| `security` | **No Postgres service.** `STOCKFLOW_DB_*` unset → settings default `127.0.0.1` / `stockflow` | **No.** `check --deploy`, pip-audit, bandit. Must not `migrate`. |

**If you `migrate` in CI against real Aurora/ECS:** GitHub has no route (RDS internet gateway **Disabled**), no secrets in the workflow, and a merge would still not update the factory. That is expected. Schema changes land only when **you run migrate on the instance**.

**CI failure modes that look like “no database”:**

1. **`check` job cannot reach the service** — runner postgres not healthy (`pg_isready` in `options`). Symptom: `connection refused` / `could not translate host`. Fix: leave the `services.postgres` block; do not delete it when copying “deploy-shaped” env.
2. **`security` job runs `manage.py migrate` or tests** — no local Postgres on that job. Symptom: `connection refused` on `127.0.0.1:5432`. Fix: keep security to `check --deploy` + scanners only.
3. **PR from `dev` to `main` is the only time `check` runs** — workflow `on:` is `push`/`pull_request` to **`main` only**. Pushing `dev` alone does **not** run CI. Merge via PR so tests run before `main` moves.
4. **`DisallowedHost`** — not CI. Production `STOCKFLOW_ALLOWED_HOSTS` must include the public IP/DNS (e.g. `13.233.158.116`).
5. **Missing `Pillow`** — `qrcode` needs it for 2FA QR. Install via `requirements.txt` on the instance after pull.
6. **Tests creating `Bill` without dispatch** — live schema requires `Bill.dispatch`. Fixed in `Bill.save()` (stub slip). Instance must **pull that commit** or tests stay red on old `models.py`.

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
8. **Deploy is not automatic.** After merge, SSH the instance and pull `main` (or `dev` if you still track `dev` on the box — then switch the clone to `main` for production).

First production track: prefer **`main` on the instance** after this merge so factory code matches GitHub default branch.

---

## Deploy on the instance (after merge)

SSH as `ubuntu`, key `Stockflow.pem`.

```bash
cd ~/orflax-stockflow
git fetch origin
git checkout main
git pull --ff-only origin main

source .venv/bin/activate
pip install -r requirements.txt

# Live DB = local Postgres
export STOCKFLOW_DB_HOST=127.0.0.1
export STOCKFLOW_DB_NAME=stockflow
export STOCKFLOW_DB_USER=stockflow
export STOCKFLOW_DB_PASSWORD='…'
export STOCKFLOW_ALLOWED_HOSTS='localhost,127.0.0.1,13.233.158.116'

python manage.py check
python manage.py migrate --noinput
python manage.py test core --verbosity 1   # uses a throwaway test_* DB on the SAME local server
```

Local Postgres must already exist (`CREATE USER` / `CREATE DATABASE` from [README.md](README.md)). **`migrate` writes schema only on this host.** Aurora is updated by `backup.sh`, not by GitHub.

Then start the app (`runserver` for a trial; systemd/gunicorn for stay-up). Recreate superuser if this is an empty local DB: `python manage.py createsuperuser`.

Passwords are hashed — list users and `changepassword` via `manage.py` (see factory notes). Owner 2FA still required for superusers unless `STOCKFLOW_REQUIRE_OWNER_2FA=0`.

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
- [ ] Instance on `main`, `pip install -r requirements.txt`
- [ ] Django env = **localhost** Postgres, not cluster endpoint
- [ ] `STOCKFLOW_ALLOWED_HOSTS` includes public IP
- [ ] `migrate` run **on the instance only**
- [ ] `backup.sh` dumps local → Aurora on schedule
- [ ] No CI job has Aurora credentials
