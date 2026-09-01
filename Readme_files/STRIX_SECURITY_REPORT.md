# Strix Security Report — Orflax Stockflow

**Date:** 2026-08-21  
**Tool:** Strix 1.5.3 (quick, `--max-budget 10`)  
**Model:** `anthropic/claude-sonnet-4-6`  
**Cost:** ~$8.79 (12.3M input / 121.9K output tokens; heavy cache)  
**Duration:** ~18 minutes  
**Run folder:** `strix_runs/host-docker-internal-8000_7515/`  
**Verdict:** **Moderate risk** — 1 confirmed Medium finding; several unconfirmed observations.

---

## Scope

| Target | Role |
|--------|------|
| `http://127.0.0.1:8000/login/` | Password login |
| `http://127.0.0.1:8000/api/gate/lookup/` | Gate slip preview |
| `http://127.0.0.1:8000/api/gate/scan/` | Gate confirm + stock out |

Auth account used: `strix_gate` (full grants, no 2FA).  
Environment notes: Colima Docker + `DOCKER_HOST`; sandbox image `ghcr.io/usestrix/strix-sandbox:1.3.0`.

---

## Summary table

| ID | Severity | Status | Finding |
|----|----------|--------|---------|
| vuln-0001 | **MEDIUM** (CVSS 5.4) | **Confirmed** | CSRF bypass on gate APIs via DRF `BasicAuthentication` |
| OBS-1 | — | Unconfirmed | Guessable slip numbers / possible IDOR |
| OBS-2 | — | Observed | No login rate limit / lockout seen |
| OBS-3 | — | Observed | No `Content-Security-Policy` header |
| OBS-4 | — | Expected on LAN HTTP | Session/CSRF cookies without `Secure` (dev/`STOCKFLOW_HTTPS=0`) |

Unauthenticated gate calls correctly return **403** — credentials required. Session auth **does** enforce CSRF (403 without token). Problem is the **Basic Auth** path.

---

## Confirmed: vuln-0001 — CSRF bypass via Basic Auth

**CWE:** CWE-352  
**Endpoint:** `POST /api/gate/scan/` (also affects lookup)  
**Fix effort:** Low  

### What happened

DRF’s default auth includes `BasicAuthentication`. That path does **not** run Django CSRF checks. With valid `Authorization: Basic …` and **no** CSRF token, Strix:

1. Looked up slip `DS26080003`
2. Called `POST /api/gate/scan/`
3. Got `"gated": true`, `"stock_reduced": true`

Same request with **session cookie only** (no CSRF) correctly returned **403 CSRF Failed**.

### Impact

Anyone who already has gate credentials can script gate + stock reduction without browser CSRF. Not a pure anonymous cross-site cookie attack (Basic Auth is not auto-sent like cookies), but it removes a defence-in-depth control and enables easy scripted abuse of the gate workflow.

### Remediation (recommended)

1. Restrict DRF auth on gate (and other browser-facing state-changing) APIs to **session only**, or drop `BasicAuthentication` from `DEFAULT_AUTHENTICATION_CLASSES` if unused.
2. If devices need non-browser auth, use a dedicated **token / device key** endpoint, not HTTP Basic on the same views.
3. Audit all DRF `POST`/`PUT`/`PATCH`/`DELETE` endpoints for the same pattern.

Example direction (do not apply blindly — verify scale/backup clients first):

```python
# settings or per-view
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "rest_framework.authentication.SessionAuthentication",
        # avoid BasicAuthentication on browser-facing mutating APIs
    ],
}
```

### Retest

After the change, `POST /api/gate/scan/` with Basic Auth and no CSRF should fail auth (401) or be unavailable; session + CSRF should still work from `/gate/`.

---

## Unconfirmed / observations

### OBS-1 — Slip IDOR risk

Slip format `DS` + YYMM + seq is guessable. Lookup returns rich slip data when authenticated. Full cross-user / ownership enumeration was **not** finished (budget). Worth a focused follow-up.

### OBS-2 — Login rate limiting

No HTTP 429 / lockout observed on failed logins in this pass. Consider `django-axes` or similar before public exposure.

### OBS-3 — No CSP

No `Content-Security-Policy` header. Reduces XSS blast radius if you add one later.

### OBS-4 — Cookie `Secure` flag

Expected while running plain HTTP locally (`STOCKFLOW_HTTPS=0`). Set `STOCKFLOW_HTTPS=1` (and HTTPS) for any internet-facing host.

---

## Side effects of this scan (important)

Strix **actually gated** dispatch slip **`DS26080003`** and **reduced stock** during the PoC. Check that slip / stock in the app and reverse or note it if this was live business data.

---

## Setup fixes applied for this run

1. Removed `"credsStore": "desktop"` from `~/.docker/config.json` (Colima has no `docker-credential-desktop`) — backup was written beside the file.
2. Pulled `ghcr.io/usestrix/strix-sandbox:1.3.0`.
3. Used `DOCKER_HOST=unix://$HOME/.colima/default/docker.sock`.

For future runs in a new shell:

```bash
export DOCKER_HOST="unix://${HOME}/.colima/default/docker.sock"
export STRIX_LLM="anthropic/claude-sonnet-4-6"
export LLM_API_KEY="…"   # do not paste into chat
```

---

## Artifacts

| Path | Contents |
|------|----------|
| `strix_runs/host-docker-internal-8000_7515/penetration_test_report.md` | Full Strix narrative |
| `strix_runs/host-docker-internal-8000_7515/vulnerabilities/vuln-0001.md` | Detailed vuln + PoC |
| `strix_runs/host-docker-internal-8000_7515/vulnerabilities.json` | Machine-readable findings |
| `strix_runs/host-docker-internal-8000_7515/findings.sarif` | SARIF export |

View UI: `strix view host-docker-internal-8000_7515`

---

## Remediation applied (2026-08-21)

| Finding | Change |
|---------|--------|
| vuln-0001 | `REST_FRAMEWORK["DEFAULT_AUTHENTICATION_CLASSES"]` is now `SessionAuthentication` only, so every DRF endpoint runs the CSRF check. Basic Auth on `/api/gate/lookup/` and `/api/gate/scan/` now returns 403. Covered by `core.tests.ApiAuthHardeningTests`. |
| OBS-1 | No cross-tenant model exists (single `CompanyProfile`), and `AccessControlMiddleware` already gates `/api/gate/*` behind the `gate` grant. With Basic Auth removed, API calls are session-authenticated, so the middleware grant check now runs on every API request — previously Basic-authed calls reached the view as anonymous at middleware time. |
| OBS-2 | Failed password attempts are counted per username+IP in the cache; `LOGIN_MAX_ATTEMPTS` (default 8) misses lock the pair out for `LOGIN_LOCKOUT_SECONDS` (default 15 min) and `/login/` answers 429. Covered by `core.tests.LoginThrottleTests`. |
| OBS-3 | `django.middleware.csp.ContentSecurityPolicyMiddleware` plus a baseline `SECURE_CSP`. Scripts and styles still need `'unsafe-inline'` because screens carry inline blocks; tightening that to nonces is follow-up work. |
| OBS-4 | `STOCKFLOW_HTTPS=1` now also switches on `SECURE_SSL_REDIRECT` and one-year HSTS. `SECURE_CONTENT_TYPE_NOSNIFF`, `SECURE_REFERRER_POLICY`, and `X_FRAME_OPTIONS=DENY` are on always. |
| Pipeline | New CI `security` job: `pip-audit`, `bandit`, and `manage.py check --deploy --fail-level WARNING` against production-shaped env vars. |
| Dependency | `pip-audit` flagged `simpleeval` 1.0.3 (PYSEC-2026-132) — the rate-formula evaluator — bumped to 1.0.5. |

Still open:

- `scripts/backup.sh` sends `Authorization: Token …`, but `rest_framework.authtoken` is not installed, so that call was already unauthenticated (403). Wire up token auth for a dedicated device/service endpoint if that script must post results.
- Dispatch slip `DS26080003` is still gated from the scan PoC (see below).

## Suggested next steps

1. ~~Fix DRF Basic Auth on gate APIs~~ — done (session only). Leave Token auth for `backup.sh` / scale agent as a dedicated device endpoint when needed.
2. Inspect / correct slip `DS26080003` stock/gate state from the PoC if that DB is still live.
3. Optional: second Strix pass focused only on slip IDOR (`--max-budget 10`).
4. Rotate Anthropic API key if it was ever pasted into chat; keep new key out of logs.
5. CI already runs pip-audit, Bandit, and `check --deploy`. Keep it.

Raw run still on disk: `strix_runs/host-docker-internal-8000_7515/`.

---

*Report summarized from Strix run `host-docker-internal-8000_7515`. Passwords and live tokens intentionally omitted from this file. Status reviewed 30 Aug 2026.*
