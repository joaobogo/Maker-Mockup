#!/usr/bin/env bash
# run.sh — Stage 2 driver. Hands a skill its inputs, gets JSON back, and
# dispatches the messages.
#
#   ./scripts/run.sh raid-review
#
# The model writes the words. It does not decide who receives them: this
# script resolves every recipient from config, refuses to DM anyone who is not
# a configured owner, and never lets an "unassigned" bucket become a message
# target. Routing is not a judgement call.
#
# Env:
#   DRY_RUN=1     Write messages to outbox/ instead of sending (default when
#                 Graph credentials are absent).
#   SKIP_MODEL=1  Reuse the last model output in out/ instead of calling the
#                 model — for testing dispatch without burning a call.
#   AUDIT_OUT     Where Stage 1 left its findings (default /tmp/audit.json).

set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"

SKILL_NAME="${1:-}"
[[ -n "$SKILL_NAME" ]] || { echo "run: usage: run.sh <skill-name>" >&2; exit 2; }

SKILL_FILE="$ROOT/skills/$SKILL_NAME/SKILL.md"
CONFIG="${RAID_CONFIG:-$ROOT/config/raid.config.json}"
AUDIT_OUT="${AUDIT_OUT:-/tmp/audit.json}"
OUT_DIR="$ROOT/out"

[[ -f "$SKILL_FILE" ]]  || { echo "run: no skill at $SKILL_FILE" >&2; exit 1; }
[[ -f "$AUDIT_OUT" ]]   || { echo "run: no audit at $AUDIT_OUT — run raid-audit.sh first" >&2; exit 1; }

mkdir -p "$OUT_DIR"
WEEK="$(jq -r '.week_of' "$AUDIT_OUT")"
RESPONSE="$OUT_DIR/$SKILL_NAME-$WEEK.json"

# ── build the prompt ────────────────────────────────────────────────────────
tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT
PROMPT="$tmp/prompt.md"

{
  echo "Here is this week's RAID audit. Follow your skill instructions exactly"
  echo "and reply with the JSON object described in the output contract —"
  echo "no code fence, no commentary."
  echo
  echo "## /tmp/audit.json"
  echo '```json'
  # The findings carry every field the report needs; the raw workbook is not
  # sent, which keeps the prompt small and stops the model from quietly
  # re-deriving numbers that Stage 1 already settled.
  jq '.' "$AUDIT_OUT"
  echo '```'
  echo
  echo "## Owners"
  jq -r '"Configured owners: " + (.owners | join(", ")) + ". Lead: " + .lead + "."' "$CONFIG"
} > "$PROMPT"

# ── call the model ──────────────────────────────────────────────────────────
if [[ "${SKIP_MODEL:-0}" == "1" && -f "$RESPONSE" ]]; then
  echo "run: SKIP_MODEL=1 — reusing $RESPONSE" >&2
else
  echo "run: invoking $SKILL_NAME for week of $WEEK" >&2
  RAW="$tmp/raw.txt"
  claude -p \
    --output-format text \
    --append-system-prompt "$(cat "$SKILL_FILE")" \
    "$(cat "$PROMPT")" > "$RAW" || { echo "run: model call failed" >&2; exit 1; }

  # Models fence JSON even when told not to; strip it rather than fail the run.
  sed -e 's/^```json[[:space:]]*$//' -e 's/^```[[:space:]]*$//' "$RAW" \
    | jq -e '. as $o
             | ($o | has("channel_post")) and ($o.channel_post | type == "string")
               and ($o | has("dms")) and ($o.dms | type == "array")' >/dev/null \
    || { echo "run: model did not return the contracted JSON; raw output kept at $OUT_DIR/$SKILL_NAME-$WEEK.raw.txt" >&2
         cp "$RAW" "$OUT_DIR/$SKILL_NAME-$WEEK.raw.txt"; exit 1; }

  sed -e 's/^```json[[:space:]]*$//' -e 's/^```[[:space:]]*$//' "$RAW" | jq '.' > "$RESPONSE"
fi

# ── dispatch ────────────────────────────────────────────────────────────────
# Channel post first: if the DMs fail halfway, the team still has the report.
jq -r '.channel_post' "$RESPONSE" | "$HERE/graph.sh" channel_post -

# One DM per owner, resolved from config. An owner the config does not know
# gets skipped loudly rather than guessed at.
while read -r entry; do
  owner="$(jq -r '.owner' <<<"$entry")"
  message="$(jq -r '.message' <<<"$entry")"

  if [[ "$owner" == "unassigned" ]]; then
    echo "run: skipping a DM addressed to 'unassigned' — that pile belongs in the lead's DM" >&2
    continue
  fi

  known="$(jq -r --arg o "$owner" '.owners | index($o) // "null"' "$CONFIG")"
  [[ "$known" != "null" ]] || { echo "run: '$owner' is not a configured owner — skipping" >&2; continue; }

  upn="$(jq -r --arg o "$owner" '.teams.dm_targets[$o] // empty' "$CONFIG")"
  if [[ "$upn" =~ ^\$\{([A-Za-z_][A-Za-z0-9_]*)\}$ ]]; then
    upn="${!BASH_REMATCH[1]:-}"
  fi
  [[ -n "$upn" ]] || upn="$owner"

  printf '%s\n' "$message" | "$HERE/graph.sh" dm "$upn" -
done < <(jq -c '.dms[]' "$RESPONSE")

# ── Health column write-back (no-op if the column isn't there) ──────────────
if jq -e '.health_flags | length > 0' "$AUDIT_OUT" >/dev/null; then
  jq '.health_flags' "$AUDIT_OUT" | "$HERE/graph.sh" health_flags -
fi

echo "run: $SKILL_NAME complete — response saved to ${RESPONSE#$ROOT/}" >&2
