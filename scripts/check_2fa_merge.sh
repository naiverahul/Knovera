#!/usr/bin/env bash
# Guard main: block dev-only 2FA bypass and flag auth-flow diffs on PRs.
# CI passes BASE_SHA/HEAD_SHA from the pull_request event; locally it falls back
# to origin/<base>...HEAD.
set -euo pipefail

BASE="${GITHUB_BASE_REF:-main}"

have_commit() {
  git cat-file -e "${1}^{commit}" 2>/dev/null
}

changed_files() {
  if [[ -n "${BASE_SHA:-}" && -n "${HEAD_SHA:-}" ]]; then
    have_commit "${BASE_SHA}" || git fetch --no-tags --depth=1 origin "${BASE_SHA}" >/dev/null 2>&1 || true
    have_commit "${HEAD_SHA}" || git fetch --no-tags --depth=1 origin "${HEAD_SHA}" >/dev/null 2>&1 || true
    if have_commit "${BASE_SHA}" && have_commit "${HEAD_SHA}"; then
      git diff --name-only "${BASE_SHA}" "${HEAD_SHA}"
      return 0
    fi
  fi

  git rev-parse --verify "origin/${BASE}" >/dev/null 2>&1 \
    || git fetch --no-tags --depth=1 origin "${BASE}" >/dev/null 2>&1 || true

  if git rev-parse --verify "origin/${BASE}" >/dev/null 2>&1; then
    git diff --name-only "origin/${BASE}...HEAD"
    return 0
  fi

  return 1
}

if ! CHANGED="$(changed_files)"; then
  echo "ERROR: cannot resolve base branch for 2FA merge check."
  echo "       Set BASE_SHA/HEAD_SHA (CI) or fetch origin/${BASE} (local)."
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
