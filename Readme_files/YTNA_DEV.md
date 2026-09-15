# YTNA_DEV — separate git remote + EC2 mount

Prod stays on **orflax-stockflow** / **Knovera** at `/` (gunicorn `:8000`).

Dev work lives in GitHub **YTNA_DEV** and runs on the same box at:

**http://13.233.158.116/ytna_dev/**

## Remotes (laptop)

```bash
# Prod / main line (existing)
git remote -v   # origin → Knovera or orflax-stockflow

# Dev line
git remote add ytna-dev https://github.com/naiverahul/YTNA_DEV.git
git push -u ytna-dev HEAD:main
```

Push day-to-day work to `ytna-dev`. Merge/promote to prod repo only when ready for factory `/`.

## Box layout


| Item | Prod | Dev |
| --- | --- | --- |
| Dir | `~/orflax-stockflow` | `~/YTNA_DEV` |
| Git | `orflax-stockflow` `main` | `YTNA_DEV` `main` |
| Env | `/etc/stockflow/app.env` | `/etc/ytna-dev/app.env` |
| Port | `127.0.0.1:8000` | `127.0.0.1:8001` |
| URL | `/` | `/ytna_dev/` |
| DB | `stockflow` | `ytna_dev` (copy) |
| Unit | `stockflow.service` | `ytna-dev.service` |


Dev env must set:

```bash
STOCKFLOW_FORCE_SCRIPT_NAME=/ytna_dev
STOCKFLOW_DB_NAME=ytna_dev
STOCKFLOW_SESSION_COOKIE_NAME=ytnadev_sessionid
STOCKFLOW_CSRF_COOKIE_NAME=ytnadev_csrftoken
STOCKFLOW_CACHE_KEY_PREFIX=ytna_dev
STOCKFLOW_REDIS_URL=redis://127.0.0.1:6379/2
STOCKFLOW_APP_NAME=YTNA
```

## Redeploy YTNA_DEV

```bash
ssh -i Stockflow.pem ubuntu@13.233.158.116
cd ~/YTNA_DEV
git pull --ff-only origin main
source .venv/bin/activate
set -a; . /etc/ytna-dev/app.env; set +a
pip install -r requirements.txt
python manage.py migrate --noinput
python manage.py collectstatic --noinput
sudo systemctl restart ytna-dev
```
