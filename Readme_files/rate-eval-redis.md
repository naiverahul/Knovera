# Rate live preview + Redis

`POST /rate/eval/` is the hottest HTTP path (bill/purchase typing, product preview, rate-sheet designer). Math is tiny; cost is **request volume** × Django overhead.

This doc covers:

1. Client fixes already in the templates (no debounce change)
2. Server result cache (Redis when configured)
3. Production stack: **gunicorn + `STOCKFLOW_DEBUG=0`**
4. Where every live preview lives

---

## Live preview call sites (all hit `/rate/eval/`)

| UI | Template | When it POSTs |
| ---- | -------- | ------------- |
| Bill voucher rate panel | `core/templates/core/bill_form.html` → `rpEval` | Product pick + each rate input (350ms debounce) |
| Purchase voucher rate panel | `core/templates/core/purchase_form.html` → `rpEval` | Same pattern |
| Product form rate preview | `core/templates/core/product_form.html` → `runPreview` | Category vars typed |
| Rate sheet designer | `core/templates/core/rate_sheet_designer.html` → `runEval` | Draft sheet + test values |

Server entry: `core/views.rate_eval` → `rate_engine.full_eval`. Cache helpers: `core/rate_eval_cache.py`.

---

## Client fixes (shipped; debounce stays 350ms)

On every site above:

1. **Skip no-op** — if payload JSON equals last successful eval for that panel, do **not** POST; reuse last JSON.
2. **AbortController** — new input aborts the in-flight fetch for the **same** panel/product so stale responses cannot race (seq still applied on bill/purchase).

Do **not** raise debounce unless UX asks for it.

---

## Redis cache (server)

### What is cached

Successful `full_eval` JSON, keyed by:

- category id + **category version** (bumped on rate-sheet save)
- **rate-card version** (bumped when rate card values change)
- product id + product rate-value stamp
- normalized overrides  
- or draft definition hash (designer live test)

TTL: `STOCKFLOW_RATE_EVAL_CACHE_TTL` (default **120** seconds). Version bumps make old keys unreachable without waiting for TTL.

### Env on the factory box

```bash
# /etc/stockflow/app.env
STOCKFLOW_DEBUG=0
STOCKFLOW_REDIS_URL=redis://127.0.0.1:6379/1
STOCKFLOW_RATE_EVAL_CACHE_TTL=120
```

Unset `STOCKFLOW_REDIS_URL` → Django **LocMem** cache (dev/tests; **not** shared across gunicorn workers).

### Install Redis (Ubuntu)

```bash
sudo apt-get update
sudo apt-get install -y redis-server
sudo systemctl enable --now redis-server
redis-cli ping   # PONG
```

App dependency: `redis` in `requirements.txt` (Django `RedisCache` backend).

```bash
cd /home/ubuntu/orflax-stockflow
source .venv/bin/activate
pip install -r requirements.txt
```

### Wire gunicorn (production posture)

Never `runserver` / never `STOCKFLOW_DEBUG=1` on the factory box.

```bash
# Force DEBUG off
grep -E '^STOCKFLOW_DEBUG=0$' /etc/stockflow/app.env   || { grep -q '^STOCKFLOW_DEBUG=' /etc/stockflow/app.env        && sudo sed -i 's/^STOCKFLOW_DEBUG=.*/STOCKFLOW_DEBUG=0/' /etc/stockflow/app.env        || echo 'STOCKFLOW_DEBUG=0' | sudo tee -a /etc/stockflow/app.env; }

# Redis URL
grep -q '^STOCKFLOW_REDIS_URL=' /etc/stockflow/app.env   || echo 'STOCKFLOW_REDIS_URL=redis://127.0.0.1:6379/1' | sudo tee -a /etc/stockflow/app.env

# Unit: scripts/systemd/stockflow.service (After= redis-server.service)
sudo cp scripts/systemd/stockflow.service /etc/systemd/system/stockflow.service
sudo systemctl daemon-reload
sudo systemctl enable --now stockflow
sudo systemctl restart stockflow

# Verify
python -c "import os; os.environ.setdefault('DJANGO_SETTINGS_MODULE','stockflow.settings'); import django; django.setup(); from django.conf import settings; print('DEBUG', settings.DEBUG); print('CACHE', settings.CACHES['default']['BACKEND'])"
pgrep -af "gunicorn stockflow.wsgi"
```

Or: `./scripts/start_gunicorn.sh` (exports `STOCKFLOW_DEBUG=0` by default).

See also [deploy.md](deploy.md) § Redeploy / First boot of gunicorn.

### Invalidation

| Event | Action |
| ----- | ------ |
| `POST .../categories/<id>/sheet/save/` | `rate_eval_cache.bump_category(id)` |
| Rate card POST save | `rate_eval_cache.bump_rate_card()` |
| Product rate values change | New product stamp → new key (no bump) |
| Designer draft edits | Definition hash in key |

---

## Ops checklist

- [ ] `redis-server` running; `redis-cli ping` → PONG
- [ ] `STOCKFLOW_REDIS_URL` in `/etc/stockflow/app.env`
- [ ] `STOCKFLOW_DEBUG=0` and gunicorn (not runserver)
- [ ] After pull: `pip install -r requirements.txt` + `systemctl restart stockflow`
- [ ] Spot-check: type same bill rate field twice → second burst should skip client POST; identical server payloads hit Redis

---

## What this does **not** do

- Does not change formula engine / simpleeval
- Does not raise debounce above 350ms
- Does not replace client skip/abort — Redis helps **across** tabs/workers and repeat server hits; client skip stops the HTTP call entirely
