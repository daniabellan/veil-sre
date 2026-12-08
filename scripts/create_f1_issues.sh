#!/usr/bin/env bash
# Creates the Phase 1 issues from docs/issues/F1-*.md.
# Requires an authenticated `gh` inside the repo. Run once: it does not check for duplicates.
set -euo pipefail

cd "$(git rev-parse --show-toplevel)"

gh label create F1 --color 0E8A16 --description "Phase 1: lab and baseline" 2>/dev/null || true
gh label create manual-zone --color B60205 --description "Human writes this first" 2>/dev/null || true

body="$(mktemp)"
trap 'rm -f "$body"' EXIT

for f in docs/issues/F1-*.md; do
  title="$(head -n 1 "$f" | sed 's/^# //')"
  labels="F1"
  if grep -q "MANUAL ZONE" "$f"; then
    labels="F1,manual-zone"
  fi
  tail -n +2 "$f" > "$body"
  gh issue create --title "$title" --body-file "$body" --label "$labels"
done
