#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

# git grep returns 1 for no matches. Other errors must fail CI.
reject_matches() {
  if git grep -nE "$@"; then
    echo "Forbidden external smallmodel import or dependency detected." >&2
    exit 1
  else
    local status=$?
    if [[ $status != 1 ]]; then exit "$status"; fi
  fi
}

reject_matches '(^|[^A-Za-z0-9_])(import|from)[[:space:]]+smallmodel' -- \
  'veritasgraph/*.py' 'studio_api/*.py' 'veritasgraph_mcp/*.py'
reject_matches '^[[:space:]]*"?smallmodel([<>=!~][^"]*)?"?[[:space:]]*,?[[:space:]]*$' -- \
  pyproject.toml requirements.txt
echo "OK: no forbidden smallmodel imports/dependencies found."
