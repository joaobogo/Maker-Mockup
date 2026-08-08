#!/usr/bin/env bash
# raid-audit.sh — Stage 1 of Bot 3 (Weekly RAID Review).
#
# Pulls the RAID workbook, runs the deterministic hygiene checks, and writes
# the findings to /tmp/audit.json for Stage 2 (the raid-review skill) to read.
#
# Nothing in here is a judgement call — that is the point. The model never
# gets to decide whether a date is in the past, and the health score is
# reproducible byte for byte from the same workbook.
#
#   ./scripts/raid-audit.sh                       # live workbook
#   ./scripts/raid-audit.sh --fixture             # seeded copy, for tests
#   RAID_NOW=2026-08-10 ./scripts/raid-audit.sh --fixture
#
# Env:
#   RAID_NOW    Pin "today" to YYYY-MM-DD. Tests rely on this; leave unset in
#               production so it tracks the real Monday.
#   AUDIT_OUT   Override the output path (default /tmp/audit.json).
#   STATE_FILE  Override the snapshot store.

set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"

CONFIG="${RAID_CONFIG:-$ROOT/config/raid.config.json}"
STATE_FILE="${STATE_FILE:-$ROOT/state/status-snapshots.json}"
AUDIT_OUT="${AUDIT_OUT:-/tmp/audit.json}"
WORKBOOK="${WORKBOOK:-}"
USE_FIXTURE=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --fixture)   USE_FIXTURE=1; shift ;;
    --workbook)  WORKBOOK="$2"; shift 2 ;;
    --out)       AUDIT_OUT="$2"; shift 2 ;;
    --state)     STATE_FILE="$2"; shift 2 ;;
    -h|--help)   sed -n '2,25p' "$0"; exit 0 ;;
    *) echo "raid-audit: unknown argument '$1'" >&2; exit 2 ;;
  esac
done

command -v jq >/dev/null || { echo "raid-audit: jq is required" >&2; exit 1; }
[[ -f "$CONFIG" ]] || { echo "raid-audit: no config at $CONFIG" >&2; exit 1; }

# ── 1. get the workbook ─────────────────────────────────────────────────────
TMPDIR_RUN="$(mktemp -d)"
trap 'rm -rf "$TMPDIR_RUN"' EXIT

if [[ -z "$WORKBOOK" ]]; then
  if [[ $USE_FIXTURE -eq 1 ]]; then
    WORKBOOK="$ROOT/fixtures/workbook.seeded.json"
  else
    WORKBOOK="$TMPDIR_RUN/workbook.json"
    "$HERE/workbook-export.sh" > "$WORKBOOK"
  fi
fi

[[ -s "$WORKBOOK" ]] || { echo "raid-audit: workbook is empty: $WORKBOOK" >&2; exit 1; }
jq -e 'has("tabs")' "$WORKBOOK" >/dev/null \
  || { echo "raid-audit: workbook has no .tabs — is the export broken?" >&2; exit 1; }

# ── 2. resolve "now" ────────────────────────────────────────────────────────
# Everything downstream is dated off these two strings, so a pinned RAID_NOW
# makes an entire run reproducible.
if [[ -n "${RAID_NOW:-}" ]]; then
  NOW_DATE="$RAID_NOW"
  NOW_ISO="${RAID_NOW}T11:00:00Z"
else
  NOW_DATE="$(date -u +%Y-%m-%d)"
  NOW_ISO="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
fi

[[ "$NOW_DATE" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]] \
  || { echo "raid-audit: RAID_NOW must be YYYY-MM-DD, got '$NOW_DATE'" >&2; exit 1; }

# ── 3. carry the previous snapshot forward ──────────────────────────────────
# Without a LastModified column there is no staleness signal at all, so we
# keep our own: what each row's status/owner/date looked like last run, and
# when it last actually moved.
mkdir -p "$(dirname "$STATE_FILE")"
[[ -f "$STATE_FILE" ]] || echo '{}' > "$STATE_FILE"
jq -e 'type == "object"' "$STATE_FILE" >/dev/null 2>&1 || echo '{}' > "$STATE_FILE"

# ── 4. run the checks ───────────────────────────────────────────────────────
RAW="$TMPDIR_RUN/raw.json"
jq -n -f "$HERE/lib/audit.jq" \
  --slurpfile wbf    "$WORKBOOK" \
  --slurpfile cfgf   "$CONFIG" \
  --slurpfile statef "$STATE_FILE" \
  --arg now    "$NOW_DATE" \
  --arg nowiso "$NOW_ISO" \
  > "$RAW"

# A workbook that reads as empty scores a perfect 100 — which is exactly what a
# broken export looks like from the outside. Refuse to hand that to Stage 2;
# "no findings" and "no data" must never be reported the same way.
ROWS="$(jq '.row_count' "$RAW")"
MIN_ROWS="${MIN_ROWS:-1}"
if (( ROWS < MIN_ROWS )); then
  echo "raid-audit: workbook yielded $ROWS rows (minimum $MIN_ROWS) — refusing to" >&2
  echo "  report a clean bill of health on what is probably a failed export." >&2
  echo "  Check credentials and config/raid.config.json .workbook, or set MIN_ROWS=0" >&2
  echo "  if the RAID really is empty." >&2
  exit 1
fi

# ── 5. split the result: state persists, the rest goes to Stage 2 ───────────
# Written via temp files so a crash mid-run can never leave a half-written
# snapshot behind — that would silently corrupt next week's staleness.
jq -S '._next_state' "$RAW" > "$TMPDIR_RUN/state.json"
mv "$TMPDIR_RUN/state.json" "$STATE_FILE"

mkdir -p "$(dirname "$AUDIT_OUT")"
jq 'del(._next_state)' "$RAW" > "$TMPDIR_RUN/audit.json"
mv "$TMPDIR_RUN/audit.json" "$AUDIT_OUT"

# Keep a dated copy so week-over-week score drift can be inspected later.
mkdir -p "$ROOT/out"
cp "$AUDIT_OUT" "$ROOT/out/audit-$NOW_DATE.json"

# ── 6. one-line summary for the cron log ────────────────────────────────────
jq -r --arg out "$AUDIT_OUT" '
  "raid-audit: week of \(.week_of) · score \(.score)/100 · \(.counts.total) findings"
  + " (unowned \(.counts.unowned), undated \(.counts.undated),"
  + " overdue \(.counts.overdue), stale \(.counts.stale),"
  + " contradictions \(.counts.contradiction), crm \(.counts.crm_overdue),"
  + " dupes \(.counts.duplicate)) → \($out)"' "$AUDIT_OUT" >&2
