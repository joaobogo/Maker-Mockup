#!/usr/bin/env bash
# Wrapper: run one agent skill through Claude Code, log it, alert on failure.
#
#   ./scripts/run.sh raid-updater          # normal run
#   DRY_RUN=1 ./scripts/run.sh raid-updater  # classify + print, never write
#
# A run is considered failed if claude exits non-zero OR the last JSON line
# reports is_error. Both alert.

source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
need_bin jq

AGENT="${1:?usage: run.sh <skill-name>}"
SKILL="$AGENT_ROOT/.claude/skills/$AGENT/SKILL.md"
[[ -f "$SKILL" ]] || die "no skill at $SKILL"
command -v claude >/dev/null 2>&1 || die "claude CLI not found — npm install -g @anthropic-ai/claude-code"

cd "$AGENT_ROOT"
mkdir -p "$LOG_DIR"

LOCK="$STATE_DIR/$AGENT.lock"
exec 9>"$LOCK"
if ! flock -n 9; then
  log "$AGENT already running (lock held); skipping this tick"
  exit 0
fi

started="$(now_iso)"
log "$AGENT: run start (cursor=$(read_cursor) dry_run=$DRY_RUN mock=$MOCK_MODE)"

prompt="Run your instructions now."
[[ "$DRY_RUN" == "1" ]] && prompt="DRY RUN: follow your instructions but do NOT call write-row.sh or graph.sh append_row or graph.sh dm. Instead print the rows you would have written and the digest you would have sent."

set +e
# Tool grants are deliberately narrow: the agent may run this repo's scripts and
# nothing else. It cannot reach curl, git, or the workbook except through them.
claude -p "$prompt" \
  --append-system-prompt "$(cat "$SKILL")" \
  --allowedTools \
    "Bash(./scripts/sweep.sh)" \
    "Bash(./scripts/write-row.sh:*)" \
    "Bash(./scripts/hash.sh:*)" \
    "Bash(./scripts/graph.sh:*)" \
    Read Write \
  --permission-mode acceptEdits \
  --max-turns "${MAX_TURNS:-45}" \
  --output-format json >> "$LOG_DIR/$AGENT.jsonl" 2>>"$LOG_DIR/$AGENT.err"
rc=$?
set -e

if [[ $rc -ne 0 ]]; then
  "$AGENT_ROOT/scripts/alert.sh" "$AGENT run failed (exit $rc) — see logs/$AGENT.err"
  exit $rc
fi

if tail -n1 "$LOG_DIR/$AGENT.jsonl" | jq -e 'select(.is_error == true)' >/dev/null 2>&1; then
  "$AGENT_ROOT/scripts/alert.sh" "$AGENT reported is_error — see logs/$AGENT.jsonl"
  exit 1
fi

# $AGENT.log is the agent's own stats line; wrapper accounting goes to runs.log
# so the two never interleave.
cost="$(tail -n1 "$LOG_DIR/$AGENT.jsonl" | jq -r '.total_cost_usd // "?"' 2>/dev/null)"
turns="$(tail -n1 "$LOG_DIR/$AGENT.jsonl" | jq -r '.num_turns // "?"' 2>/dev/null)"
printf '%s\t%s\tstart=%s\tend=%s\tturns=%s\tcost=%s\n' \
  "$(now_iso)" "$AGENT" "$started" "$(now_iso)" "$turns" "$cost" >> "$LOG_DIR/runs.log"
log "$AGENT: run ok (turns=$turns cost=$cost)"

# The digest the agent persisted is the operator-facing record, not its final
# message — models like to prefix that with chatter.
if [[ -s "$STATE_DIR/last-digest.txt" ]]; then
  log "$AGENT: digest — $(head -1 "$STATE_DIR/last-digest.txt")"
fi
