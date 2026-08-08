#!/usr/bin/env bash
# slack.sh — read-only Slack pull.
#
#   slack.sh mentions_since "yesterday 18:00 BRT"
#   slack.sh channels                 # what the bot can actually see
#
# Token choice matters: search.messages is a *user*-token API (search:read on a
# user token). With only a bot token we fall back to walking the channels the
# bot has been invited to, which is why "misses Slack items" is almost always
# "the bot isn't in that channel".
. "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/lib/common.sh"

API="https://slack.com/api"

s_get() { # s_get <method> <query-string> [token]
  local tok="${3:-${SLACK_USER_TOKEN:-${SLACK_BOT_TOKEN:-}}}"
  http_json GET "$API/$1?$2" "Authorization: Bearer $tok"
}

s_ok() { jq -e '.ok == true' >/dev/null 2>&1 <<<"$1"; }

cmd_channels() {
  require_env SLACK_BOT_TOKEN
  local r
  r="$(s_get conversations.list 'types=public_channel,private_channel&exclude_archived=true&limit=400' "$SLACK_BOT_TOKEN")" || die "slack conversations.list failed"
  jq -c '[.channels[] | select(.is_member) | {id, name}]' <<<"$r"
}

cmd_mentions_since() {
  local since_iso since_ts
  since_iso="$(resolve_time "${1:-yesterday 18:00 BRT}")"
  since_ts="$(epoch_of "$since_iso")"

  if [ -z "${SLACK_USER_TOKEN:-}${SLACK_BOT_TOKEN:-}" ]; then
    err_source slack "no SLACK_USER_TOKEN or SLACK_BOT_TOKEN configured"; return 0
  fi

  local items
  if [ -n "${SLACK_USER_TOKEN:-}" ]; then
    items="$(via_search "$since_ts")" || items=""
  fi
  if [ -z "$items" ] || [ "$items" = "[]" ]; then
    items="$(via_history "$since_ts")" || { err_source slack "slack read failed"; return 0; }
  fi
  ok_source slack "$items"
}

# search.messages — sees every channel the *user* is in, DMs included.
via_search() {
  local since_ts="$1" day query r
  day="$(date -u -d "@$((since_ts - 86400))" +%F)"
  query="after:$day"
  [ -n "${SLACK_SELF_ID:-}" ] && query="$query <@${SLACK_SELF_ID}>"
  r="$(s_get search.messages "query=$(jq -rn --arg s "$query" '$s|@uri')&count=100&sort=timestamp" "$SLACK_USER_TOKEN")" || return 1
  s_ok "$r" || { warn "slack search.messages: $(jq -r '.error // "?"' <<<"$r")"; return 1; }
  jq -c --argjson ts "$since_ts" '[.messages.matches[]
      | select((.ts|tonumber) >= $ts)
      | {channel: (.channel.name // .channel.id), user: (.username // .user),
         ts: .ts, at: ((.ts|tonumber|floor)|todate),
         text: ((.text // "")|gsub("\\s+";" ")|.[0:600]),
         permalink: (.permalink // ""), via:"search"}]' <<<"$r"
}

# conversations.history over joined channels + open DMs.
via_history() {
  local since_ts="$1" chans dms all='[]' id name r
  chans="$(s_get conversations.list 'types=public_channel,private_channel&exclude_archived=true&limit=400' "${SLACK_BOT_TOKEN:-$SLACK_USER_TOKEN}")" || return 1
  s_ok "$chans" || { warn "slack conversations.list: $(jq -r '.error // "?"' <<<"$chans")"; return 1; }
  dms="$(s_get conversations.list 'types=im,mpim&limit=100' "${SLACK_BOT_TOKEN:-$SLACK_USER_TOKEN}" 2>/dev/null || echo '{"channels":[]}')"

  local pairs
  pairs="$( { jq -r '.channels[] | select(.is_member) | "\(.id)\t\(.name)"' <<<"$chans"
              jq -r '.channels[]? | "\(.id)\tDM"' <<<"$dms"; } | head -n "${SLACK_MAX_CHANNELS:-25}" )"

  while IFS=$'\t' read -r id name; do
    [ -n "$id" ] || continue
    r="$(s_get conversations.history "channel=$id&oldest=$since_ts&limit=${SLACK_MSGS_PER_CHANNEL:-30}" "${SLACK_BOT_TOKEN:-$SLACK_USER_TOKEN}" 2>/dev/null || echo '{"messages":[]}')"
    all="$(jq -c --argjson a "$all" --argjson r "$r" --arg ch "$name" '
        $a + [($r.messages // [])[]
              | select((.subtype // "") == "")
              | {channel:$ch, user:(.user // .bot_id // "?"), ts:.ts,
                 at:((.ts|tonumber|floor)|todate),
                 text:((.text // "")|gsub("\\s+";" ")|.[0:600]),
                 permalink:"", via:"history"}]' <<<'null')"
  done <<<"$pairs"

  jq -c --arg self "${SLACK_SELF_ID:-}" '
      sort_by(.ts)
      | map(. + {mentions_me: (if $self == "" then false else (.text | contains("<@" + $self + ">")) end)})' <<<"$all"
}

case "${1:-}" in
  mentions_since) shift; cmd_mentions_since "$@" ;;
  channels)       shift; cmd_channels "$@" ;;
  *) sed -n '2,12p' "$0" >&2; exit 1 ;;
esac
