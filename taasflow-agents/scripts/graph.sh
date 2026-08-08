#!/usr/bin/env bash
# Microsoft Graph hands for the RAID Updater.
#
#   graph.sh chats_since <ISO>      -> normalized JSON array of Teams messages
#   graph.sh mail_since  <ISO>      -> normalized JSON array of Outlook messages
#   graph.sh raid_export            -> current rows of every RAID table (for dedupe)
#   graph.sh table_columns <table>  -> JSON array of that table's header names
#   graph.sh append_row <table> <json-array-of-values>
#   graph.sh dm <text>              -> Teams DM to John
#   graph.sh dm_replies <ISO>       -> John's replies in the bot DM since ISO
#   graph.sh check                  -> preflight: token, workbook, tables, columns
#
# Every subcommand prints JSON on stdout and diagnostics on stderr.

source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
need_bin curl jq sha256sum

CMD="${1:-}"; shift || true

# --------------------------------------------------------------------------
mock_or() {
  # $1 = fixture name; if MOCK_MODE, print the fixture and exit 0
  if [[ "$MOCK_MODE" == "1" ]]; then
    local f="$MOCK_DIR/$1.json"
    [[ -f "$f" ]] || { echo '[]'; return 0; }
    cat "$f"
    return 0
  fi
  return 1
}

# --------------------------------------------------------------------------
cmd_chats_since() {
  local since="${1:?usage: chats_since <ISO>}"
  mock_or "chats" && return 0
  require JOHN_ID

  local chats
  chats="$(graph_get_all "/users/$JOHN_ID/chats?\$top=50&\$expand=lastMessagePreview")"

  # Only walk chats whose last message is at or after the cursor.
  local ids
  ids="$(jq -r --arg s "$since" '
    map(select((.lastMessagePreview.createdDateTime // "1970-01-01T00:00:00Z") >= $s))
    | .[].id' <<<"$chats")"

  local out='[]' chat_id msgs topic
  while IFS= read -r chat_id; do
    [[ -z "$chat_id" ]] && continue
    topic="$(jq -r --arg id "$chat_id" '.[]|select(.id==$id)|(.topic // "")' <<<"$chats")"
    msgs="$(graph_get "/users/$JOHN_ID/chats/$chat_id/messages?\$top=${MSG_TOP:-30}")"
    out="$(jq -c --argjson acc "$out" --arg s "$since" --arg cid "$chat_id" --arg topic "$topic" '
      ($acc) + ((.value // [])
        | map(select((.createdDateTime // "") >= $s))
        | map(select((.messageType // "message") == "message"))
        | map(select(((.body.content // "") | gsub("<[^>]*>";" ") | gsub("&nbsp;";" ")
                      | gsub("\\s+";" ") | ltrimstr(" ") | rtrimstr(" ")) != ""))
        | map({
            source: "teams",
            id: ("teams:" + $cid + ":" + (.id // "")),
            ts: (.createdDateTime // ""),
            author: (.from.user.displayName // "unknown"),
            author_email: "",
            channel: (if $topic == "" then $cid else $topic end),
            chat_id: $cid,
            text: ((.body.content // "") | gsub("<[^>]*>";" ") | gsub("&nbsp;";" ")
                   | gsub("\\s+";" ") | ltrimstr(" ") | rtrimstr(" ")),
            url: (.webUrl // ("https://teams.microsoft.com/l/chat/" + $cid + "/0"))
          }))' <<<"$msgs")"
  done <<<"$ids"

  echo "$out"
}

# --------------------------------------------------------------------------
cmd_mail_since() {
  local since="${1:?usage: mail_since <ISO>}"
  mock_or "mail" && return 0
  require JOHN_ID

  local filter sel url msgs
  filter="$(urlenc "receivedDateTime ge $since")"
  sel="$(urlenc "id,subject,receivedDateTime,from,bodyPreview,webLink,conversationId")"
  url="/users/$JOHN_ID/messages?\$filter=$filter&\$select=$sel&\$top=${MAIL_TOP:-50}&\$orderby=$(urlenc 'receivedDateTime desc')"
  msgs="$(graph_get_all "$url")"

  jq -c 'map({
      source: "outlook",
      id: ("mail:" + (.id // "")),
      ts: (.receivedDateTime // ""),
      author: (.from.emailAddress.name // "unknown"),
      author_email: (.from.emailAddress.address // ""),
      channel: "email",
      chat_id: "",
      text: (((.subject // "") + " — " + (.bodyPreview // ""))
             | gsub("\\s+";" ") | ltrimstr(" ") | rtrimstr(" ")),
      url: (.webLink // "")
    })' <<<"$msgs"
}

# --------------------------------------------------------------------------
# Read every RAID table so the classifier can fuzzy-match against open rows.
cmd_raid_export() {
  mock_or "raid_export" && return 0
  local wb tables out='{}'
  wb="$(workbook_base)"
  tables="$(jq -r '[.tables[].table] | unique | .[]' "$CONFIG_DIR/raid-schema.json")"
  local t rows
  while IFS= read -r t; do
    [[ -z "$t" ]] && continue
    rows="$(graph_get "$wb:/workbook/tables/$t/range?\$select=values")"
    out="$(jq -c --argjson acc "$out" --arg t "$t" '$acc + {($t): (.values // [])}' <<<"$rows")"
  done <<<"$tables"
  echo "$out"
}

cmd_table_columns() {
  local t="${1:?usage: table_columns <table>}"
  mock_or "columns_$t" && return 0
  graph_get "$(workbook_base):/workbook/tables/$t/columns?\$select=name" \
    | jq -c '[.value[].name]'
}

# --------------------------------------------------------------------------
# append_row <table> <json-array-of-values>
# Handles 423 (workbook locked) with 3 retries at 60s, then parks the row.
cmd_append_row() {
  local table="${1:?usage: append_row <table> <json-array>}"
  local values="${2:?usage: append_row <table> <json-array>}"

  # Graph wants values as an array of rows.
  local body
  body="$(jq -cn --argjson v "$values" '{index:null, values:[$v]}')"

  if [[ "$DRY_RUN" == "1" || "$MOCK_MODE" == "1" ]]; then
    jq -cn --arg t "$table" --argjson v "$values" \
      '{dry_run:true, table:$t, values:$v}'
    if [[ "$MOCK_MODE" == "1" ]]; then
      echo "$body" | jq -c --arg t "$table" '{table:$t} + .' >> "$STATE_DIR/mock-appends.jsonl"
    fi
    return 0
  fi

  local wb resp attempt=0 max=3
  wb="$(workbook_base)"
  while :; do
    resp="$(graph_post "$wb:/workbook/tables/$table/rows/add" "$body")"
    case "$GRAPH_HTTP_STATUS" in
      2*)
        jq -cn --arg t "$table" '{ok:true, table:$t}'
        return 0 ;;
      423)
        attempt=$((attempt+1))
        if (( attempt > max )); then
          log "append_row: workbook locked after $max retries, parking row for $table"
          park_row "$table" "$values" "workbook locked (423)"
          jq -cn --arg t "$table" '{ok:false, parked:true, reason:"423 locked", table:$t}'
          return 3
        fi
        log "append_row: 423 locked, retry $attempt/$max in 60s"
        sleep 60 ;;
      404)
        log "append_row: 404 for table '$table' — check Table Design > Table Name matches raid-schema.json"
        jq -cn --arg t "$table" --arg r "$(jq -r '.error.message // "not found"' <<<"$resp" 2>/dev/null)" \
          '{ok:false, table:$t, reason:$r}'
        return 4 ;;
      *)
        attempt=$((attempt+1))
        if (( attempt > max )); then
          park_row "$table" "$values" "HTTP $GRAPH_HTTP_STATUS"
          jq -cn --arg t "$table" --arg c "$GRAPH_HTTP_STATUS" \
            '{ok:false, parked:true, reason:("HTTP " + $c), table:$t}'
          return 5
        fi
        log "append_row: HTTP $GRAPH_HTTP_STATUS, retry $attempt/$max in $((attempt*10))s: $(head -c 300 <<<"$resp")"
        sleep $((attempt*10)) ;;
    esac
  done
}

# --------------------------------------------------------------------------
# Teams DM to John. Requires a chat the app can post into; JOHN_DM_CHAT_ID is
# resolved once and cached in state/.dm-chat-id.
resolve_dm_chat() {
  if [[ -n "${JOHN_DM_CHAT_ID:-}" ]]; then echo "$JOHN_DM_CHAT_ID"; return 0; fi
  local cache="$STATE_DIR/.dm-chat-id"
  [[ -s "$cache" ]] && { cat "$cache"; return 0; }
  require JOHN_ID
  local id
  id="$(graph_get_all "/users/$JOHN_ID/chats?\$top=50&\$expand=members" \
        | jq -r --arg t "${DM_CHAT_TOPIC:-RAID Updater}" \
            'map(select((.topic // "") == $t)) | .[0].id // empty')"
  [[ -z "$id" ]] && die "no DM chat found — set JOHN_DM_CHAT_ID in .env, or create a Teams chat titled '${DM_CHAT_TOPIC:-RAID Updater}'"
  echo "$id" > "$cache"
  echo "$id"
}

cmd_dm() {
  local text="${1:?usage: dm <text>}"
  if [[ "$DRY_RUN" == "1" || "$MOCK_MODE" == "1" ]]; then
    jq -cn --arg t "$text" '{dry_run:true, dm:$t}'
    [[ "$MOCK_MODE" == "1" ]] && printf '%s\n' "$text" >> "$STATE_DIR/mock-digests.txt"
    return 0
  fi
  local chat body
  chat="$(resolve_dm_chat)"
  # Send as HTML so the numbered list renders; newlines become <br/>.
  body="$(jq -cn --arg t "$(printf '%s' "$text" | sed 's/&/\&amp;/g; s/</\&lt;/g; s/>/\&gt;/g' | sed ':a;N;$!ba;s/\n/<br\/>/g')" \
    '{body:{contentType:"html", content:$t}}')"
  graph_post "/chats/$chat/messages" "$body" | jq -c '{id, createdDateTime}'
}

cmd_dm_replies() {
  local since="${1:?usage: dm_replies <ISO>}"
  mock_or "dm_replies" && return 0
  local chat
  chat="$(resolve_dm_chat)" || return 0
  graph_get "/chats/$chat/messages?\$top=20" \
    | jq -c --arg s "$since" --arg me "${BOT_DISPLAY_NAME:-RAID Updater}" '
        (.value // [])
        | map(select((.createdDateTime // "") >= $s))
        | map(select((.from.user.displayName // "") != $me))
        | map({ts:.createdDateTime, from:(.from.user.displayName // "unknown"),
                text:((.body.content // "") | gsub("<[^>]*>";" ") | gsub("\\s+";" "))})'
}

# --------------------------------------------------------------------------
cmd_check() {
  local problems='[]' wb tables t want got
  if [[ "$MOCK_MODE" != "1" ]]; then
    graph_token >/dev/null || problems="$(jq -c '. + ["token acquisition failed"]' <<<"$problems")"
  fi
  wb="$(workbook_base)"
  tables="$(jq -r '.tables | keys[]' "$CONFIG_DIR/raid-schema.json")"
  while IFS= read -r t; do
    [[ -z "$t" ]] && continue
    local tbl
    tbl="$(jq -r --arg k "$t" '.tables[$k].table' "$CONFIG_DIR/raid-schema.json")"
    want="$(jq -c --arg k "$t" '.tables[$k].columns' "$CONFIG_DIR/raid-schema.json")"
    got="$(cmd_table_columns "$tbl" 2>/dev/null || echo '[]')"
    if [[ "$got" == "[]" ]]; then
      problems="$(jq -c --arg m "table '$tbl' not readable (404? name mismatch?)" '. + [$m]' <<<"$problems")"
    elif [[ "$(jq -c 'sort' <<<"$want")" != "$(jq -c 'sort' <<<"$got")" ]]; then
      problems="$(jq -c --arg m "column mismatch on '$tbl': schema=$want workbook=$got" '. + [$m]' <<<"$problems")"
    fi
  done <<<"$tables"
  jq -cn --argjson p "$problems" --arg wb "$wb" \
    '{workbook:$wb, ok:($p|length==0), problems:$p}'
}

# --------------------------------------------------------------------------
case "$CMD" in
  chats_since)   cmd_chats_since "$@" ;;
  mail_since)    cmd_mail_since "$@" ;;
  raid_export)   cmd_raid_export "$@" ;;
  table_columns) cmd_table_columns "$@" ;;
  append_row)    cmd_append_row "$@" ;;
  dm)            cmd_dm "$@" ;;
  dm_replies)    cmd_dm_replies "$@" ;;
  check)         cmd_check "$@" ;;
  *) echo "usage: graph.sh {chats_since|mail_since|raid_export|table_columns|append_row|dm|dm_replies|check} [args]" >&2; exit 2 ;;
esac
