#!/usr/bin/env bash
# run.sh — run a skill against the pulled input and deliver the result.
#
#   run.sh command-center [--dry-run] [--stdout] [--input FILE]
#
# RUNNER=api    (default) one Messages API call — cheapest, deterministic, and
#               the model never needs tool access because the script owns the
#               single write.
# RUNNER=claude use the Claude Code CLI instead (agentic; for local debugging).
. "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/lib/common.sh"

SKILL="${1:-command-center}"; shift || true
DRY=0; STDOUT_ONLY=0
INPUT="${BRIEF_INPUT:-/tmp/brief-input.json}"
while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) DRY=1 ;;
    --stdout)  STDOUT_ONLY=1; DRY=1 ;;
    --input)   INPUT="$2"; shift ;;
    *) die "unknown flag: $1" ;;
  esac
  shift
done

SKILL_FILE="$AGENT_ROOT/skills/$SKILL/SKILL.md"
[ -f "$SKILL_FILE" ] || die "no skill at $SKILL_FILE"
[ -f "$INPUT" ] || die "no input at $INPUT — run scripts/brief-pull.sh first"

RUNNER="${RUNNER:-api}"
MODEL="${BRIEF_MODEL:-claude-opus-5}"
MAX_TOKENS="${BRIEF_MAX_TOKENS:-1200}"
WORK="$(mktemp -d)"; trap 'rm -rf "$WORK"' EXIT

# System prompt = the skill body with its YAML front matter stripped.
awk 'NR==1 && $0=="---" {fm=1; next} fm && $0=="---" {fm=0; next} !fm' \
  "$SKILL_FILE" >"$WORK/system.txt"
[ -s "$WORK/system.txt" ] || die "skill body is empty after front-matter strip"

python3 "$AGENT_ROOT/lib/build_prompt.py" "$INPUT" >"$WORK/prompt.txt"
log "skill=$SKILL runner=$RUNNER model=$MODEL prompt=$(wc -c <"$WORK/prompt.txt" | tr -d ' ')B"

# ---------------------------------------------------------------------------
call_api() { # call_api <messages-json-array> -> assistant text
  require_env ANTHROPIC_API_KEY
  local msgs="$1" body resp
  body="$(jq -n --arg m "$MODEL" --argjson mt "$MAX_TOKENS" \
    --rawfile sys "$WORK/system.txt" --argjson msgs "$msgs" \
    '{model:$m, max_tokens:$mt, temperature:0, system:$sys, messages:$msgs}')"
  resp="$(retry 3 http_json POST "${ANTHROPIC_BASE_URL:-https://api.anthropic.com}/v1/messages" \
      --data "$body" \
      "x-api-key: $ANTHROPIC_API_KEY" "anthropic-version: 2023-06-01")" \
    || die "Anthropic API call failed"
  jq -r '[.content[]? | select(.type=="text") | .text] | join("")' <<<"$resp"
  jq -r '"  usage: in=\(.usage.input_tokens) out=\(.usage.output_tokens)"' <<<"$resp" >&2 || true
}

call_claude_cli() {
  command -v claude >/dev/null || die "RUNNER=claude but the claude CLI is not installed"
  claude -p --model "$MODEL" --append-system-prompt "$(cat "$WORK/system.txt")" \
    <"$WORK/prompt.txt"
}

# ---------------------------------------------------------------------------
if [ "$RUNNER" = "claude" ]; then
  call_claude_cli >"$WORK/out.txt"
else
  msgs="$(jq -n --rawfile p "$WORK/prompt.txt" '[{role:"user", content:$p}]')"
  call_api "$msgs" >"$WORK/out.txt"
fi
[ -s "$WORK/out.txt" ] || die "model returned nothing"

# One corrective retry — the caps are worth a second call, but only one.
if ! python3 "$AGENT_ROOT/lib/validate_brief.py" "$WORK/out.txt" 2>"$WORK/violations.txt"; then
  warn "format violations:"; sed 's/^/    /' "$WORK/violations.txt" >&2
  if [ "$RUNNER" != "claude" ]; then
    log "one corrective retry"
    msgs="$(jq -n --rawfile p "$WORK/prompt.txt" --rawfile a "$WORK/out.txt" \
      --rawfile v "$WORK/violations.txt" \
      '[{role:"user",content:$p},{role:"assistant",content:$a},
        {role:"user",content:("That draft breaks the format contract:\n" + $v +
          "\nRe-emit the whole brief, same content priorities, fixing every violation. " +
          "Cut the lowest-priority lines rather than compressing all of them. Output the brief only.")}]')"
    call_api "$msgs" >"$WORK/out2.txt" && [ -s "$WORK/out2.txt" ] && mv "$WORK/out2.txt" "$WORK/out.txt"
  fi
  if ! python3 "$AGENT_ROOT/lib/validate_brief.py" "$WORK/out.txt" 2>/dev/null; then
    warn "still non-conformant — applying deterministic truncation"
    python3 "$AGENT_ROOT/lib/validate_brief.py" "$WORK/out.txt" --fix >"$WORK/fixed.txt" \
      && mv "$WORK/fixed.txt" "$WORK/out.txt"
  fi
fi

# ---------------------------------------------------------------------------
stamp="$(TZ="$BRT_TZ" date +%Y-%m-%d)"
mkdir -p "$AGENT_ROOT/logs"
cp "$WORK/out.txt"  "$AGENT_ROOT/logs/brief-$stamp.txt"
cp "$INPUT"         "$AGENT_ROOT/logs/input-$stamp.json" 2>/dev/null || true
chmod 600 "$AGENT_ROOT/logs/"*-"$stamp".* 2>/dev/null || true

if [ "$STDOUT_ONLY" = 1 ]; then cat "$WORK/out.txt"; exit 0; fi
if [ "$DRY" = 1 ]; then
  log "dry run — not sending. Brief follows:"; echo; cat "$WORK/out.txt"; exit 0
fi

"$AGENT_ROOT/scripts/graph.sh" dm "${BRIEF_RECIPIENT:-JOHN}" "$(cat "$WORK/out.txt")"
log "done — archived at logs/brief-$stamp.txt"
