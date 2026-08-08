#!/usr/bin/env bash
# graph.sh — Microsoft Graph client for the TaaSFlow fleet.
#
#   graph.sh login                              interactive device-code sign-in (once)
#   graph.sh whoami
#   graph.sh mail_since   "yesterday 18:00 BRT"
#   graph.sh calendar_day today
#   graph.sh chats_since  "yesterday 18:00 BRT"
#   graph.sh workbook_read tblWorkplan tblWeeklyRAID tblCRM
#   graph.sh dm JOHN "…text…"
#
# Auth modes (GRAPH_AUTH_MODE):
#   delegated (default) — device code + cached refresh token; acts as the signed-in
#                         user. No admin-consented protected APIs needed.
#   app                 — client credentials; requires application permissions and,
#                         for Teams reads/writes, Protected API approval from MS.
. "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/lib/common.sh"

GRAPH="https://graph.microsoft.com/v1.0"
AUTH_MODE="${GRAPH_AUTH_MODE:-delegated}"
TOKEN_FILE="$STATE_DIR/graph-token.json"
DELEGATED_SCOPE="${GRAPH_SCOPE:-offline_access openid profile User.Read Mail.Read Mail.Send Calendars.Read Chat.Read Chat.ReadWrite ChatMessage.Send Files.Read.All Sites.Read.All}"

# ---------------------------------------------------------------------------
# auth
# ---------------------------------------------------------------------------
oauth_url() { echo "https://login.microsoftonline.com/${AZURE_TENANT_ID}/oauth2/v2.0/$1"; }

form_post() { # form_post <endpoint> <urlencoded-body>
  curl -sS --max-time "${HTTP_TIMEOUT:-45}" -X POST "$(oauth_url "$1")" \
    -H 'Content-Type: application/x-www-form-urlencoded' --data "$2"
}

save_token() { # save_token <json from token endpoint>
  local j="$1" exp
  exp=$(( $(date +%s) + $(jq -r '.expires_in // 3600' <<<"$j") - 120 ))
  jq -n --argjson t "$j" --argjson exp "$exp" \
     --arg keep "$(jq -r '.refresh_token // empty' "$TOKEN_FILE" 2>/dev/null || true)" \
     '{access_token:$t.access_token, expires_at:$exp,
       refresh_token:(($t.refresh_token // empty) // (if $keep=="" then null else $keep end))}' \
     >"$TOKEN_FILE.tmp"
  mv "$TOKEN_FILE.tmp" "$TOKEN_FILE"
  chmod 600 "$TOKEN_FILE"
}

cmd_login() {
  require_env AZURE_TENANT_ID AZURE_CLIENT_ID
  local dc code url interval expires j err
  dc="$(form_post devicecode "client_id=${AZURE_CLIENT_ID}&scope=$(jq -rn --arg s "$DELEGATED_SCOPE" '$s|@uri')")"
  jq -e '.device_code' >/dev/null <<<"$dc" || die "device code request failed: $dc"
  code=$(jq -r .user_code <<<"$dc")
  url=$(jq -r .verification_uri <<<"$dc")
  interval=$(jq -r '.interval // 5' <<<"$dc")
  expires=$(( $(date +%s) + $(jq -r '.expires_in // 900' <<<"$dc") ))

  printf '\n  Open %s and enter code:  %s\n\n' "$url" "$code" >&2
  while [ "$(date +%s)" -lt "$expires" ]; do
    sleep "$interval"
    j="$(form_post token "grant_type=urn:ietf:params:oauth:grant-type:device_code&client_id=${AZURE_CLIENT_ID}&device_code=$(jq -r .device_code <<<"$dc")")"
    if jq -e '.access_token' >/dev/null <<<"$j"; then
      save_token "$j"; log "signed in — token cached at $TOKEN_FILE"; cmd_whoami; return 0
    fi
    err=$(jq -r '.error // "unknown"' <<<"$j")
    case "$err" in
      authorization_pending) ;;
      slow_down) interval=$((interval + 5)) ;;
      *) die "device-code sign-in failed: $(jq -r '.error_description // .error' <<<"$j")" ;;
    esac
  done
  die "device-code sign-in timed out"
}

access_token() {
  if [ "$AUTH_MODE" = "app" ]; then
    require_env AZURE_TENANT_ID AZURE_CLIENT_ID AZURE_CLIENT_SECRET
    if [ -f "$TOKEN_FILE" ] && [ "$(jq -r '.expires_at // 0' "$TOKEN_FILE")" -gt "$(date +%s)" ]; then
      jq -r .access_token "$TOKEN_FILE"; return
    fi
    local j
    j="$(form_post token "grant_type=client_credentials&client_id=${AZURE_CLIENT_ID}&client_secret=$(jq -rn --arg s "$AZURE_CLIENT_SECRET" '$s|@uri')&scope=https%3A%2F%2Fgraph.microsoft.com%2F.default")"
    jq -e '.access_token' >/dev/null <<<"$j" || die "client-credentials auth failed: $j"
    save_token "$j"; jq -r .access_token "$TOKEN_FILE"; return
  fi

  require_env AZURE_TENANT_ID AZURE_CLIENT_ID
  [ -f "$TOKEN_FILE" ] || die "not signed in — run: scripts/graph.sh login"
  if [ "$(jq -r '.expires_at // 0' "$TOKEN_FILE")" -gt "$(date +%s)" ]; then
    jq -r .access_token "$TOKEN_FILE"; return
  fi
  local rt j
  rt="$(jq -r '.refresh_token // empty' "$TOKEN_FILE")"
  [ -n "$rt" ] || die "no refresh token — run: scripts/graph.sh login"
  j="$(form_post token "grant_type=refresh_token&client_id=${AZURE_CLIENT_ID}&refresh_token=$(jq -rn --arg s "$rt" '$s|@uri')&scope=$(jq -rn --arg s "$DELEGATED_SCOPE" '$s|@uri')")"
  jq -e '.access_token' >/dev/null <<<"$j" || die "token refresh failed (re-run graph.sh login): $(jq -r '.error_description // .' <<<"$j")"
  save_token "$j"
  jq -r .access_token "$TOKEN_FILE"
}

# ---------------------------------------------------------------------------
# request plumbing
# ---------------------------------------------------------------------------
user_base() {
  if [ "$AUTH_MODE" = "app" ]; then
    require_env GRAPH_USER_ID
    echo "$GRAPH/users/$GRAPH_USER_ID"
  else
    echo "$GRAPH/me"
  fi
}

g_get() { # g_get <url-or-path> [extra header...]
  local url="$1"; shift
  [[ "$url" == http* ]] || url="$GRAPH$url"
  http_json GET "$url" "Authorization: Bearer $(access_token)" "$@"
}

g_post() { # g_post <url-or-path> <json> [extra header...]
  local url="$1" body="$2"; shift 2
  [[ "$url" == http* ]] || url="$GRAPH$url"
  http_json POST "$url" --data "$body" "Authorization: Bearer $(access_token)" "$@"
}

# g_pages <url> [max-pages] -> concatenated .value arrays
g_pages() {
  local url="$1" max="${2:-3}" page=1 body all='[]'
  local tok; tok="$(access_token)"
  while [ -n "$url" ] && [ "$page" -le "$max" ]; do
    body="$(http_json GET "$url" "Authorization: Bearer $tok" "Prefer: outlook.body-content-type=\"text\"")" || return 1
    all="$(jq -c --argjson a "$all" '$a + (.value // [])' <<<"$body")"
    url="$(jq -r '."@odata.nextLink" // empty' <<<"$body")"
    page=$((page + 1))
  done
  printf '%s' "$all"
}

urlq() { jq -rn --arg s "$1" '$s|@uri'; }

# ---------------------------------------------------------------------------
# commands
# ---------------------------------------------------------------------------
cmd_whoami() {
  local me
  me="$(g_get "$(user_base)?\$select=id,displayName,userPrincipalName,mail")" || die "whoami failed"
  jq -c '{id,displayName,userPrincipalName,mail}' <<<"$me"
}

my_id() {
  local f="$STATE_DIR/graph-me.json"
  if [ ! -s "$f" ] || [ -n "${GRAPH_REFRESH_ME:-}" ]; then
    g_get "$(user_base)?\$select=id,displayName,userPrincipalName,mail" >"$f" || return 1
  fi
  jq -r .id "$f"
}

cmd_mail_since() {
  local since; since="$(resolve_time "${1:-yesterday 18:00 BRT}")"
  local top="${MAIL_TOP:-60}" items
  items="$(g_pages "$(user_base)/mailFolders/inbox/messages?\$filter=receivedDateTime%20ge%20$since&\$orderby=receivedDateTime%20desc&\$top=$top&\$select=id,subject,receivedDateTime,from,toRecipients,ccRecipients,isRead,flag,importance,hasAttachments,conversationId,bodyPreview,webLink" 2)" \
    || { err_source mail "graph inbox read failed"; return 0; }
  ok_source mail "$(jq -c --arg cut "${BODY_CHARS:-500}" '[.[] | {
      id, subject,
      received: .receivedDateTime,
      from: (.from.emailAddress.address // "?"),
      from_name: (.from.emailAddress.name // ""),
      to: [(.toRecipients // [])[].emailAddress.address],
      cc: [(.ccRecipients // [])[].emailAddress.address],
      unread: (.isRead|not),
      flagged: ((.flag.flagStatus // "notFlagged") != "notFlagged"),
      importance, hasAttachments,
      thread: .conversationId,
      preview: ((.bodyPreview // "")|gsub("\\s+";" ")|.[0:($cut|tonumber)])
    }]' <<<"$items")"
}

cmd_calendar_day() {
  local day; day="$(resolve_day "${1:-today}")"
  local start end items
  start="$(TZ="$BRT_TZ" date -d "$day 00:00" -u +%Y-%m-%dT%H:%M:%SZ)"
  end="$(TZ="$BRT_TZ" date -d "$day 23:59" -u +%Y-%m-%dT%H:%M:%SZ)"
  items="$(g_pages "$(user_base)/calendarView?startDateTime=$start&endDateTime=$end&\$orderby=start/dateTime&\$top=50&\$select=id,subject,start,end,isCancelled,isAllDay,location,organizer,attendees,onlineMeeting,bodyPreview,webLink" 2)" \
    || { err_source calendar "graph calendarView failed"; return 0; }
  ok_source calendar "$(jq -c --arg tz "$BRT_TZ" '[.[] | select(.isCancelled|not) | {
      id, subject,
      start_utc: .start.dateTime, end_utc: .end.dateTime,
      all_day: .isAllDay,
      organizer: (.organizer.emailAddress.address // ""),
      attendees: [(.attendees // [])[] | {name:.emailAddress.name, email:.emailAddress.address, response:(.status.response // "none")}],
      external: ([(.attendees // [])[].emailAddress.address] | map(select(. != null)) | length),
      location: (.location.displayName // ""),
      online: ((.onlineMeeting.joinUrl // "") != ""),
      preview: ((.bodyPreview // "")|gsub("\\s+";" ")|.[0:300])
    }]' <<<"$items")"
}

# Teams messages. Primary: /chats/getAllMessages (one call). Fallback: walk chats.
cmd_chats_since() {
  local since; since="$(resolve_time "${1:-yesterday 18:00 BRT}")"
  local raw=""
  raw="$(g_pages "$(user_base)/chats/getAllMessages?\$filter=lastModifiedDateTime%20gt%20$since&\$top=50" 2 2>/dev/null || true)"
  if [ -z "$raw" ] || [ "$raw" = "[]" ]; then
    raw="$(chats_fallback "$since")" || { err_source teams "graph chat read failed"; return 0; }
  fi
  ok_source teams "$(jq -c --arg since "$since" '[.[]
      | select((.messageType // "message") == "message")
      | select((.body.content // "") != "")
      | select(.createdDateTime >= $since)
      | {
          id, chat: (.chatId // ""),
          created: .createdDateTime,
          from: (.from.user.displayName // .from.application.displayName // "?"),
          from_id: (.from.user.id // ""),
          mentions: [(.mentions // [])[].mentionText],
          text: ((.body.content // "")
                 | gsub("<[^>]*>";" ") | gsub("&nbsp;";" ") | gsub("&amp;";"&")
                 | gsub("&lt;";"<") | gsub("&gt;";">") | gsub("\\s+";" ") | .[0:600])
        }] | sort_by(.created)' <<<"$raw")"
}

chats_fallback() {
  local since="$1" chats ids all='[]' msgs id
  chats="$(g_pages "$(user_base)/chats?\$top=${CHAT_LIST_TOP:-25}&\$orderby=lastMessagePreview/createdDateTime%20desc&\$expand=members" 1)" || return 1
  ids="$(jq -r '.[].id' <<<"$chats")"
  while read -r id; do
    [ -n "$id" ] || continue
    msgs="$(g_pages "$(user_base)/chats/$(urlq "$id")/messages?\$top=20" 1 2>/dev/null || echo '[]')"
    all="$(jq -c --argjson a "$all" --argjson m "$msgs" --arg cid "$id" \
      '$a + ($m | map(. + {chatId:$cid}))' <<<'null')"
  done <<<"$ids"
  printf '%s' "$all"
}

cmd_workbook_read() {
  [ $# -gt 0 ] || set -- tblWorkplan tblWeeklyRAID tblCRM
  local wb tables='{}' t cols rows obj
  wb="$(workbook_base)" || { err_source raid "no workbook configured (set RAID_WORKBOOK_PATH or RAID_WORKBOOK_ITEM_ID)"; return 0; }
  for t in "$@"; do
    cols="$(g_get "$wb/tables/$(urlq "$t")/columns?\$select=name&\$top=100" 2>/dev/null | jq -c '[.value[].name]' || echo 'null')"
    rows="$(g_get "$wb/tables/$(urlq "$t")/rows?\$top=${TABLE_TOP:-500}" 2>/dev/null | jq -c '[.value[].values[0]]' || echo 'null')"
    if [ "$cols" = "null" ] || [ "$rows" = "null" ]; then
      warn "workbook table '$t' unreadable"
      tables="$(jq -c --argjson x "$tables" --arg t "$t" '$x + {($t): {ok:false, rows:0, error:"unreadable", records:[]}}' <<<'null')"
      continue
    fi
    obj="$(jq -c --argjson c "$cols" --argjson r "$rows" \
      '[$r[] | [$c, .] | transpose | map({(.[0]|tostring): .[1]}) | add
       | with_entries(select(.value != null and .value != ""))]
       | map(select(length > 0))' <<<'null')"
    tables="$(jq -c --argjson x "$tables" --arg t "$t" --argjson o "$obj" \
      '$x + {($t): {ok:true, rows:($o|length), records:$o}}' <<<'null')"
  done
  jq -n --argjson t "$tables" \
    '{ok:([$t[].ok]|any), source:"raid", count:([$t[].rows]|add // 0), tables:$t}'
}

workbook_base() {
  if [ -n "${RAID_DRIVE_ID:-}" ] && [ -n "${RAID_WORKBOOK_ITEM_ID:-}" ]; then
    echo "$GRAPH/drives/$RAID_DRIVE_ID/items/$RAID_WORKBOOK_ITEM_ID/workbook"
  elif [ -n "${RAID_WORKBOOK_ITEM_ID:-}" ]; then
    echo "$(user_base)/drive/items/$RAID_WORKBOOK_ITEM_ID/workbook"
  elif [ -n "${RAID_WORKBOOK_PATH:-}" ]; then
    echo "$(user_base)/drive/root:${RAID_WORKBOOK_PATH}:/workbook"
  else
    return 1
  fi
}

# ---------------------------------------------------------------------------
# the one write: a Teams DM
# ---------------------------------------------------------------------------
cmd_dm() {
  local key="${1:-JOHN}" text="${2:-}"
  [ -n "$text" ] || text="$(cat)"
  [ -n "$text" ] || die "dm: empty message"

  local people="$AGENT_ROOT/config/people.json" aad email name
  [ -f "$people" ] || die "missing $people"
  aad="$(jq -r --arg k "$key" '.people[$k].aad_id // ""' "$people")"
  email="$(jq -r --arg k "$key" '.people[$k].email // ""' "$people")"
  name="$(jq -r --arg k "$key" '.people[$k].name // $k' "$people")"
  [ -n "$aad$email" ] || die "dm: recipient '$key' not found in config/people.json"

  if [ "${BRIEF_DELIVERY:-teams}" = "email" ]; then send_mail "$email" "$name" "$text"; return; fi

  local me chat
  me="$(my_id)" || die "dm: cannot resolve signed-in user"
  if [ -z "$aad" ] || [ "$aad" = "$me" ]; then
    # Teams has no API-addressable self-chat; mail-to-self is the reliable path.
    log "dm: recipient is the signed-in user — delivering by email instead"
    send_mail "${email:-}" "$name" "$text"; return
  fi

  chat="$(find_one_on_one "$me" "$aad")"
  if [ -z "$chat" ]; then
    chat="$(g_post "/chats" "$(jq -n --arg me "$me" --arg them "$aad" '{
        chatType:"oneOnOne",
        members:[
          {"@odata.type":"#microsoft.graph.aadUserConversationMember", roles:["owner"],
           "user@odata.bind":("https://graph.microsoft.com/v1.0/users('"+$me+"')")},
          {"@odata.type":"#microsoft.graph.aadUserConversationMember", roles:["owner"],
           "user@odata.bind":("https://graph.microsoft.com/v1.0/users('"+$them+"')")}
        ]}')" | jq -r '.id // empty')"
  fi
  [ -n "$chat" ] || { warn "dm: could not open a chat with $name — falling back to email"; send_mail "$email" "$name" "$text"; return; }

  local html
  html="$(printf '%s' "$text" | python3 "$AGENT_ROOT/lib/to_teams_html.py")"
  g_post "/chats/$(urlq "$chat")/messages" \
    "$(jq -n --arg h "$html" '{body:{contentType:"html", content:$h}}')" >/dev/null \
    || { warn "dm: Teams post failed — falling back to email"; send_mail "$email" "$name" "$text"; return; }
  log "dm delivered to $name via Teams (chat $chat)"
}

find_one_on_one() { # <me> <them>
  g_pages "$(user_base)/chats?\$filter=chatType%20eq%20%27oneOnOne%27&\$expand=members&\$top=50" 2 2>/dev/null \
    | jq -r --arg them "$2" '[.[] | select([(.members // [])[].userId] | index($them))][0].id // empty'
}

send_mail() { # <to> <name> <text>
  local to="$1" name="$2" text="$3" html subject
  [ -n "$to" ] || to="$(jq -r '.mail // .userPrincipalName' "$STATE_DIR/graph-me.json" 2>/dev/null || echo "")"
  [ -n "$to" ] || die "send_mail: no recipient address"
  subject="${BRIEF_SUBJECT:-Command Center — $(TZ="$BRT_TZ" date +'%a %d %b')}"
  html="$(printf '%s' "$text" | python3 "$AGENT_ROOT/lib/to_teams_html.py")"
  g_post "$(user_base)/sendMail" "$(jq -n --arg s "$subject" --arg h "$html" --arg to "$to" '{
      message:{subject:$s, body:{contentType:"HTML", content:$h},
               toRecipients:[{emailAddress:{address:$to}}]}, saveToSentItems:false}')" >/dev/null \
    || die "send_mail failed"
  log "brief delivered to $name <$to> by email"
}

# ---------------------------------------------------------------------------
case "${1:-}" in
  login)         shift; cmd_login "$@" ;;
  whoami)        shift; cmd_whoami "$@" ;;
  token)         shift; access_token ;;
  mail_since)    shift; cmd_mail_since "$@" ;;
  calendar_day)  shift; cmd_calendar_day "$@" ;;
  chats_since)   shift; cmd_chats_since "$@" ;;
  workbook_read) shift; cmd_workbook_read "$@" ;;
  dm)            shift; cmd_dm "$@" ;;
  *) sed -n '2,20p' "$0" >&2; exit 1 ;;
esac
