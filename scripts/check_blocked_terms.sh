#!/usr/bin/env bash
# Pre-commit hook: blocks commits whose staged files contain terms listed in a
# private, local-only file. The list never lives in this repo; if it is missing
# (for example in CI), the check passes.
set -euo pipefail

terms_file="${VEIL_BLOCKED_TERMS:-$HOME/veil-private/blocked-terms.txt}"
[ -f "$terms_file" ] || exit 0

patterns="$(mktemp)"
trap 'rm -f "$patterns"' EXIT
# Drop blank lines and comments: an empty pattern would match every line.
grep -v -E '^[[:space:]]*(#|$)' "$terms_file" > "$patterns" || true
[ -s "$patterns" ] || exit 0

if grep -n -i -F -f "$patterns" -- "$@"; then
  echo "Commit blocked: staged files contain private terms (list: $terms_file)." >&2
  exit 1
fi
