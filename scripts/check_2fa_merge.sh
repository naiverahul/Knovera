#!/usr/bin/env bash
# Guard main: block dev-only 2FA bypass and flag auth-flow diffs on PRs.
set -euo pipefail

BASE="${GITHUB_BASE_REF:-main}"

if [[ -n "${GITHUB_BASE_SHA:-}" && -n "${GITHUB_SHA:-}" ]]; then
  CHANGED="$(git diff --name-only "${GITHUB_BASE_SHA}...${GITHUB_SHA}")"
elif git rev-parse --verify "origin/${BASE}" >/dev/null 2>&1; then
  CHANGED="$(git diff --name-only "origin/${BASE}...HEAD")"
else
  echo "ERROR: cannot resolve base branch for 2FA merge check."
  echo "       Set GITHUB_BASE_SHA/GITHUB_SHA (CI) or fetch origin/${BASE} (local)."
  exit 1
fi

fail=0

if echo "${CHANGED}" | grep -qx 'dev/local_settings.py'; then
  echo "ERROR: dev/local_settings.py must not merge to ${BASE}."
  echo "       That file disables Google Authenticator on dev only."
  fail=1
fi

PROTECTED=(
  core/totp.py
  core/security.py
  core/two_factor_policy.py
  core/views_auth.py
  core/middleware.py
  stockflow/settings.py
)

for path in "${PROTECTED[@]}"; do
  if echo "${CHANGED}" | grep -qx "${path}"; then
    echo "NOTICE: ${path} changed — review Google Authenticator flow before merge to ${BASE}."
  fi
done

if [[ "${fail}" -ne 0 ]]; then
  exit 1
fi

echo "2FA merge check passed."
