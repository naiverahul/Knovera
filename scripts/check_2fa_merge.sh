#!/usr/bin/env bash
# Guard main: block dev-only 2FA bypass and flag auth-flow diffs on PRs.
set -euo pipefail

BASE="${GITHUB_BASE_REF:-main}"
HEAD="${GITHUB_HEAD_REF:-HEAD}"

if ! git rev-parse --verify "origin/${BASE}" >/dev/null 2>&1; then
  BASE_REF="main"
else
  BASE_REF="origin/${BASE}"
fi

if ! git merge-base --is-ancestor "${BASE_REF}" HEAD 2>/dev/null; then
  git fetch origin "${BASE}" --depth=1 2>/dev/null || true
fi

MERGE_BASE="$(git merge-base "${BASE_REF}" HEAD 2>/dev/null || echo "${BASE_REF}")"
CHANGED="$(git diff --name-only "${MERGE_BASE}...HEAD" 2>/dev/null || git diff --name-only "${BASE_REF}...HEAD")"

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
