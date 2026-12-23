#!/usr/bin/env bash
# List commits that landed on origin/main after the license audit snapshot
# and were not written by the maintainer. Any line printed here is a new
# external contribution that must be added to the list of external contributions (internal repository).
#
# Usage: scripts/check_external_merges.sh [maintainer-name]
# The name is the exact name of the author (default: Roman Right); a name that
# only starts with it no longer matches.
set -euo pipefail

AUDIT_HEAD="${AUDIT_HEAD:-226b3cd5a0523a72b868407ea7b34f0fe951a1cc}"
MAINTAINER="${1:-Roman Right}"

git fetch -q origin main
git rev-parse --verify "${AUDIT_HEAD}^{commit}" >/dev/null
git rev-parse --verify "origin/main^{commit}" >/dev/null

# fields are told apart by the unit separator, so a subject cannot pose as an author
log=$(git log --format='%h%x1f%ad%x1f%an%x1f%s' --date=short "${AUDIT_HEAD}..origin/main")
external=""
if [ -n "$log" ]; then
  external=$(printf '%s\n' "$log" | awk -F '\037' -v maintainer="$MAINTAINER" '$3 != maintainer' | tr '\037' '|')
fi

if [ -n "$external" ]; then
  printf '%s\n' "$external"
  exit 1
fi

echo "no new external commits since the audit"
