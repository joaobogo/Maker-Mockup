#!/usr/bin/env bash
# brief-pull.sh — assemble everything the Command Center brief reads.
# Writes one JSON document (default /tmp/brief-input.json). No LLM here.
#
# Every source is captured independently: a dead Slack token must not cost you
# the RAID diff. Failures land in .warnings so the brief can say so out loud
# instead of quietly getting generic.
. "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/lib/common.sh"

WINDOW="${BRIEF_WINDOW:-yesterday 18:00 BRT}"
OUT="${BRIEF_INPUT:-/tmp/brief-input.json}"
S="$AGENT_ROOT/scripts"

window_start="$(resolve_time "$WINDOW")"
window_end="$(now_utc)"
log "pulling window $window_start .. $window_end (BRT now: $(now_brt))"

pull() { # pull <label> <cmd...>
  local label="$1"; shift
  local out
  if out="$("$@" 2>>"${PULL_LOG:-/dev/stderr}")" && [ -n "$out" ] && jq -e . >/dev/null 2>&1 <<<"$out"; then
    printf '%s' "$out"
  else
    warn "$label pull failed"
    jq -n --arg s "$label" '{ok:false, source:$s, count:0, error:"pull failed — see logs", items:[]}'
  fi
}

mail="$(pull mail      "$S/graph.sh" mail_since   "$WINDOW")"
cal="$(pull calendar   "$S/graph.sh" calendar_day today)"
teams="$(pull teams    "$S/graph.sh" chats_since  "$WINDOW")"
slack="$(pull slack    "$S/slack.sh" mentions_since "$WINDOW")"
attio="$(pull attio    "$S/attio.sh" tasks_due_or_overdue "${RAID_HORIZON_HOURS:-48}")"
raid="$(pull raid      "$S/graph.sh" workbook_read ${RAID_TABLES:-tblWorkplan tblWeeklyRAID tblCRM})"

clients='[]'
[ -f "$AGENT_ROOT/config/clients.json" ] && clients="$(jq -c '.clients // []' "$AGENT_ROOT/config/clients.json")"
people='{}'
[ -f "$AGENT_ROOT/config/people.json" ] && people="$(jq -c '.people // {}' "$AGENT_ROOT/config/people.json")"

jq -n \
  --arg gen "$window_end" --arg brt "$(now_brt)" \
  --arg ws "$window_start" --arg we "$window_end" \
  --arg tz "$BRT_TZ" \
  --argjson mail "$mail" --argjson cal "$cal" --argjson teams "$teams" \
  --argjson slack "$slack" --argjson attio "$attio" --argjson raid "$raid" \
  --argjson clients "$clients" --argjson people "$people" '
  {
    generated_at_utc: $gen,
    generated_at_brt: $brt,
    window: {start_utc: $ws, end_utc: $we, timezone: $tz},
    clients: $clients,
    people: $people,
    sources: {mail:$mail, calendar:$cal, teams:$teams, slack:$slack, attio:$attio, raid:$raid},
    counts: {
      mail:  $mail.count,  calendar: $cal.count, teams: $teams.count,
      slack: $slack.count, attio:   $attio.count, raid:  $raid.count
    },
    warnings: ([ {s:"mail",v:$mail}, {s:"calendar",v:$cal}, {s:"teams",v:$teams},
                 {s:"slack",v:$slack}, {s:"attio",v:$attio}, {s:"raid",v:$raid} ]
               | map(select(.v.ok != true) | (.s + ": " + (.v.error // "unavailable"))))
      + (if ($raid.count // 0) == 0 then ["raid: workbook read returned 0 rows — the plan/reality diff is degraded to a plain inbox summary"] else [] end)
  }' >"$OUT.tmp"

mv "$OUT.tmp" "$OUT"
chmod 600 "$OUT"

log "wrote $OUT ($(wc -c <"$OUT" | tr -d ' ') bytes)"
jq -r '"  counts: " + (.counts|to_entries|map("\(.key)=\(.value)")|join(" "))' "$OUT" >&2
jq -r '.warnings[]? | "  ! " + .' "$OUT" >&2 || true
