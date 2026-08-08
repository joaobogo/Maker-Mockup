#!/usr/bin/env bash
# attio.sh — read-only Attio pull.
#
#   attio.sh tasks_due_or_overdue [horizon-hours]   default 48
#   attio.sh members
. "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/lib/common.sh"

API="https://api.attio.com/v2"

a_get() { http_json GET "$API/$1" "Authorization: Bearer $ATTIO_API_KEY"; }
a_post() { http_json POST "$API/$1" --data "$2" "Authorization: Bearer $ATTIO_API_KEY"; }

members_map() {
  local f="$STATE_DIR/attio-members.json"
  if [ ! -s "$f" ] || [ $(( $(date +%s) - $(stat -c %Y "$f" 2>/dev/null || echo 0) )) -gt 86400 ]; then
    a_get "workspace_members" >"$f" 2>/dev/null || echo '{"data":[]}' >"$f"
  fi
  jq -c '[(.data // [])[] | {key:.id.workspace_member_id,
          value:((.first_name // "") + " " + (.last_name // "") | gsub("^ | $";""))}]
         | from_entries' "$f"
}

cmd_members() { members_map; }

# Cache record names so a busy morning doesn't fan out into dozens of calls.
record_name() { # <object-slug> <record-id>
  local obj="$1" rid="$2" cache="$STATE_DIR/attio-records.json" hit r name
  [ -s "$cache" ] || echo '{}' >"$cache"
  hit="$(jq -r --arg k "$obj/$rid" '.[$k] // empty' "$cache")"
  if [ -n "$hit" ]; then printf '%s' "$hit"; return; fi
  r="$(a_get "objects/$obj/records/$rid" 2>/dev/null)" || { printf ''; return; }
  name="$(jq -r '[.data.values.name[]?.value, .data.values.name[]?.full_name,
                  .data.values.title[]?.value] | map(select(. != null))[0] // ""' <<<"$r")"
  jq -c --arg k "$obj/$rid" --arg v "$name" '. + {($k):$v}' "$cache" >"$cache.tmp" && mv "$cache.tmp" "$cache"
  printf '%s' "$name"
}

cmd_tasks_due_or_overdue() {
  if [ -z "${ATTIO_API_KEY:-}" ]; then err_source attio "ATTIO_API_KEY not configured"; return 0; fi
  local horizon="${1:-${ATTIO_HORIZON_HOURS:-48}}" now cutoff raw tasks members
  now="$(now_utc)"
  cutoff="$(date -u -d "+$horizon hours" +%Y-%m-%dT%H:%M:%SZ)"

  raw="$(a_get "tasks?limit=${ATTIO_TASK_LIMIT:-200}&sort=created_at:desc")" \
    || { err_source attio "attio tasks read failed"; return 0; }
  members="$(members_map)"

  tasks="$(jq -c --arg now "$now" --arg cutoff "$cutoff" --argjson m "$members" '
      [ (.data // [])[]
        | select((.is_completed // false) | not)
        | select((.deadline_at // null) != null)
        | select(.deadline_at <= $cutoff)
        | {
            id: .id.task_id,
            content: ((.content_plaintext // .content // "")|gsub("\\s+";" ")|.[0:300]),
            deadline: .deadline_at,
            overdue: (.deadline_at < $now),
            assignees: [(.assignees // [])[] | ($m[.referenced_actor_id] // .referenced_actor_id)],
            linked: [(.linked_records // [])[] | {object:.target_object, id:.target_record_id}]
          } ]
      | sort_by(.deadline)' <<<"$raw")"

  # Resolve a bounded number of linked-record names — "Task X" is useless without
  # knowing which client it hangs off.
  if [ "${ATTIO_RESOLVE_RECORDS:-1}" = "1" ]; then
    local pairs obj rid nm names='{}'
    pairs="$(jq -r '[.[].linked[]? | "\(.object)\t\(.id)"] | unique[]' <<<"$tasks" | head -n "${ATTIO_RESOLVE_MAX:-20}")"
    while IFS=$'\t' read -r obj rid; do
      [ -n "${rid:-}" ] || continue
      nm="$(record_name "$obj" "$rid")"
      [ -n "$nm" ] || continue
      names="$(jq -c --argjson n "$names" --arg k "$obj/$rid" --arg v "$nm" '$n + {($k):$v}' <<<'null')"
    done <<<"$pairs"
    tasks="$(jq -c --argjson n "$names" '[.[] | . + {linked_names: [.linked[]? | $n[(.object + "/" + .id)] // empty]}]' <<<"$tasks")"
  fi

  ok_source attio "$tasks"
}

case "${1:-}" in
  tasks_due_or_overdue) shift; cmd_tasks_due_or_overdue "$@" ;;
  members)              shift; cmd_members "$@" ;;
  *) sed -n '2,7p' "$0" >&2; exit 1 ;;
esac
