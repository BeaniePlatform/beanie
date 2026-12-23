#!/usr/bin/env bash
# Fail when the code repository holds files of the internal folders
# (planning/, audit/, and contracts/).
#
# Usage:
#   scripts/check_no_internal_dirs.sh            check the tracked files and
#                                                 the staged files
#   scripts/check_no_internal_dirs.sh <base-ref> also check the commits
#                                                 between <base-ref> and HEAD
#                                                 (a file added in the
#                                                 range counts, also when it is
#                                                 removed later; a removal alone does not)
set -euo pipefail

pattern='^(planning|audit|contracts)/'
found="$(git ls-files | grep -E "$pattern" || true)"
found+=$'
'"$(git diff --cached --name-only --diff-filter=AMR | grep -E "$pattern" || true)"
if [ -n "${1:-}" ]; then
  found+=$'
'"$(git log --name-only --diff-filter=AMR --format= "$1..HEAD" | grep -E "$pattern" || true)"
fi

# An import of the internal folders fails too: the folders are not in this
# repository, so the module is not found (#490: tests/mcp/test_eval_stand.py).
imports="$(git grep --cached -n -I -E '^[[:space:]]*(from|import)[[:space:]]+(planning|audit|contracts)([.[:space:]]|$)' -- '*.py' || true)"
if [ -n "$imports" ]; then
  found+=$'
'"$imports"
fi

found="$(echo "$found" | sed '/^$/d')"
if [ -n "$found" ]; then
  echo "Files or imports of the internal folders (planning/, audit/, contracts/) are in this repository:" >&2
  echo "$found" | sort -u >&2
  echo "Remove them from this repository before committing." >&2
  exit 1
fi
echo "no planning/, audit/, or contracts/ files in the repository"
