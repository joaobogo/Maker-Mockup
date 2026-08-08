#!/usr/bin/env bash
# doctor.sh — check every moving part before you trust the 07:30 run.
# Exits non-zero if anything required is broken. Reads only.
. "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/lib/common.sh"

fails=0; warns=0
pass() { printf '  \033[32mok\033[0m    %s\n' "$*"; }
fail() { printf '  \033[31mFAIL\033[0m  %s\n' "$*"; fails=$((fails+1)); }
soft() { printf '  \033[33mwarn\033[0m  %s\n' "$*"; warns=$((warns+1)); }

echo; echo "deps"
for t in curl jq python3 date; do
  command -v "$t" >/dev/null && pass "$t" || fail "$t missing"
done
python3 -c 'import json,sys; assert sys.version_info>=(3,8)' 2>/dev/null \
  && pass "python3 >= 3.8" || fail "python3 too old"

echo; echo "config"
[ -f "$AGENT_ROOT/.env" ] && pass ".env present" || fail ".env missing (cp .env.example .env)"
for f in config/clients.json config/people.json skills/command-center/SKILL.md; do
  if jq -e . "$AGENT_ROOT/$f" >/dev/null 2>&1 || [ "${f##*.}" = "md" ]; then
    [ -f "$AGENT_ROOT/$f" ] && pass "$f" || fail "$f missing"
  else fail "$f is not valid JSON"; fi
done
if [ -f "$AGENT_ROOT/config/people.json" ]; then
  r="${BRIEF_RECIPIENT:-JOHN}"
  jq -e --arg r "$r" '.people[$r]' "$AGENT_ROOT/config/people.json" >/dev/null 2>&1 \
    && pass "recipient $r defined" || fail "recipient $r not in config/people.json"
  [ -n "$(jq -r '._our_domains[0] // ""' "$AGENT_ROOT/config/people.json")" ] \
    && pass "_our_domains set" || soft "_our_domains empty — internal mail will look like client mail"
fi

echo; echo "time"
pass "BRT now $(now_brt)"
pass "window start $(resolve_time "${BRIEF_WINDOW:-yesterday 18:00 BRT}")"

echo; echo "graph"
if [ -z "${AZURE_TENANT_ID:-}${AZURE_CLIENT_ID:-}" ]; then
  fail "AZURE_TENANT_ID / AZURE_CLIENT_ID unset"
else
  if me="$("$AGENT_ROOT/scripts/graph.sh" whoami 2>/dev/null)"; then
    pass "signed in as $(jq -r '.displayName + " <" + (.mail // .userPrincipalName) + ">"' <<<"$me")"
    pass "  object id $(jq -r .id <<<"$me")  ← put this in people.json aad_id"
    n="$("$AGENT_ROOT/scripts/graph.sh" mail_since "${BRIEF_WINDOW:-yesterday 18:00 BRT}" 2>/dev/null | jq -r '.count // "err"')"
    [ "$n" != "err" ] && pass "mail read ($n in window)" || fail "mail read failed"
    n="$("$AGENT_ROOT/scripts/graph.sh" calendar_day today 2>/dev/null | jq -r '.count // "err"')"
    [ "$n" != "err" ] && pass "calendar read ($n today)" || fail "calendar read failed — grant Calendars.Read"
    n="$("$AGENT_ROOT/scripts/graph.sh" chats_since "${BRIEF_WINDOW:-yesterday 18:00 BRT}" 2>/dev/null | jq -r '.count // "err"')"
    [ "$n" != "err" ] && pass "teams read ($n in window)" || soft "teams read failed"
    raid="$("$AGENT_ROOT/scripts/graph.sh" workbook_read ${RAID_TABLES:-tblWorkplan tblWeeklyRAID tblCRM} 2>/dev/null || echo '{}')"
    rows="$(jq -r '.count // 0' <<<"$raid")"
    if [ "${rows:-0}" -gt 0 ]; then
      pass "RAID read ($rows rows: $(jq -r '[.tables|to_entries[]|"\(.key)=\(.value.rows)"]|join(" ")' <<<"$raid"))"
    else
      fail "RAID read returned 0 rows — the brief degrades to a generic inbox summary"
    fi
  else
    fail "not signed in — run: scripts/graph.sh login"
  fi
fi

echo; echo "slack"
if [ -n "${SLACK_USER_TOKEN:-}" ]; then pass "user token set (search.messages available)"
elif [ -n "${SLACK_BOT_TOKEN:-}" ]; then
  soft "bot token only — search unavailable, walking joined channels"
  ch="$("$AGENT_ROOT/scripts/slack.sh" channels 2>/dev/null || echo '[]')"
  pass "bot is in $(jq 'length' <<<"$ch") channel(s): $(jq -r '[.[].name]|join(", ")' <<<"$ch" | head -c 120)"
else soft "no Slack token — Slack section will be empty"; fi

echo; echo "attio"
if [ -n "${ATTIO_API_KEY:-}" ]; then
  n="$("$AGENT_ROOT/scripts/attio.sh" tasks_due_or_overdue 2>/dev/null | jq -r '.count // "err"')"
  [ "$n" != "err" ] && pass "tasks read ($n due/overdue)" || fail "attio read failed — check ATTIO_API_KEY scopes"
else soft "ATTIO_API_KEY unset — TEAM section will be thin"; fi

echo; echo "model"
if [ -n "${ANTHROPIC_API_KEY:-}" ]; then
  if http_json POST "${ANTHROPIC_BASE_URL:-https://api.anthropic.com}/v1/messages" \
      --data "$(jq -n --arg m "${BRIEF_MODEL:-claude-opus-5}" '{model:$m,max_tokens:8,messages:[{role:"user",content:"ping"}]}')" \
      "x-api-key: $ANTHROPIC_API_KEY" "anthropic-version: 2023-06-01" >/dev/null 2>&1; then
    pass "${BRIEF_MODEL:-claude-opus-5} reachable"
  else fail "Anthropic API call failed (key or model id)"; fi
elif [ "${RUNNER:-api}" = "claude" ]; then
  command -v claude >/dev/null && pass "claude CLI present" || fail "RUNNER=claude but CLI missing"
else fail "ANTHROPIC_API_KEY unset"; fi

echo
printf 'result: %d failure(s), %d warning(s)\n' "$fails" "$warns"
[ "$fails" -eq 0 ]
