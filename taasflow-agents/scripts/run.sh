#!/usr/bin/env bash
# Runner for the TaaSFlow agents. Usage: ./scripts/run.sh crm-followup [--dry-run]
#
# Invoked by the schedule (see README "Scheduling"). Does the preflight in bash
# so a misconfigured run fails in a second instead of after a model call.

set -euo pipefail

AGENT="${1:-}"
shift || true
DRY_RUN=0
for arg in "$@"; do
  [[ "$arg" == "--dry-run" ]] && DRY_RUN=1
done

BASE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REPO_DIR="$(cd "$BASE_DIR/.." && pwd)"
LOG_DIR="$BASE_DIR/state/logs"
cd "$BASE_DIR"

if [[ -z "$AGENT" ]]; then
  echo "usage: ./scripts/run.sh <agent> [--dry-run]" >&2
  echo "agents: crm-followup" >&2
  exit 2
fi

if [[ "$AGENT" != "crm-followup" ]]; then
  echo "unknown agent: $AGENT" >&2
  exit 2
fi

mkdir -p "$LOG_DIR"
STAMP="$(date -u +%Y-%m-%dT%H-%M-%SZ)"
LOG_FILE="$LOG_DIR/$AGENT-$STAMP.log"

log() { echo "[$(date -u +%H:%M:%S)] $*" | tee -a "$LOG_FILE"; }

# ---- preflight -----------------------------------------------------------
log "preflight: $AGENT"

for required in config/crm.json config/stages.json config/voice.md; do
  if [[ ! -f "$required" ]]; then
    log "FATAL: missing $required"
    exit 1
  fi
done

# A voice file that is still the untouched template produces bot-sounding
# drafts, which is the one failure mode this bot exists to avoid.
if grep -q "PASTE A REAL FOLLOW-UP HERE" config/voice.md; then
  log "FATAL: config/voice.md still holds template placeholders."
  log "       Paste in real sent follow-ups before running. See README."
  exit 1
fi

if ! python3 -c "import json,sys; json.load(open('config/crm.json')); json.load(open('config/stages.json'))" 2>>"$LOG_FILE"; then
  log "FATAL: config JSON does not parse"
  exit 1
fi

log "preflight: engine self-test"
if ! python3 tests/test_followups.py >>"$LOG_FILE" 2>&1; then
  log "FATAL: engine tests failed — see $LOG_FILE"
  exit 1
fi

log "preflight: due list"
DUE_JSON="$(python3 scripts/followups.py due 2>>"$LOG_FILE")" || {
  log "FATAL: could not read the CRM source — see $LOG_FILE"
  exit 1
}
echo "$DUE_JSON" >>"$LOG_FILE"

DUE_COUNT="$(printf '%s' "$DUE_JSON" | python3 -c 'import json,sys; print(json.load(sys.stdin)["due_count"])')"
log "due today: $DUE_COUNT"

if [[ "$DRY_RUN" == "1" ]]; then
  log "dry run — stopping before any model call or mailbox write"
  printf '%s\n' "$DUE_JSON"
  exit 0
fi

if [[ "$DUE_COUNT" == "0" ]]; then
  log "nothing due; posting summary only"
  python3 scripts/followups.py summary | tee -a "$LOG_FILE"
  exit 0
fi

# ---- hand off to the agent ----------------------------------------------
if ! command -v claude >/dev/null 2>&1; then
  log "FATAL: the 'claude' CLI is not on PATH."
  log "       The skill needs the Outlook and Attio connectors, which are"
  log "       authenticated inside a Claude session. See README 'Scheduling'."
  exit 1
fi

log "invoking the crm-followup skill"
cd "$REPO_DIR"
claude -p "/crm-followup" 2>&1 | tee -a "$LOG_FILE"

log "done — log at $LOG_FILE"
