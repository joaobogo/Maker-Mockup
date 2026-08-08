#!/usr/bin/env bash
# Attio hands: pull call notes created since the cursor.
#
#   attio.sh notes_since <ISO>   -> normalized JSON array
#   attio.sh check               -> auth smoke test

source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
need_bin curl jq

ATTIO_BASE="https://api.attio.com/v2"

attio_post() {
  local path="$1" body="$2"
  require ATTIO_API_KEY
  curl -sS --max-time 60 -X POST "$ATTIO_BASE$path" \
    -H "Authorization: Bearer $ATTIO_API_KEY" \
    -H "Content-Type: application/json" -d "$body"
}

attio_get() {
  require ATTIO_API_KEY
  curl -sS --max-time 60 "$ATTIO_BASE$1" -H "Authorization: Bearer $ATTIO_API_KEY"
}

cmd_notes_since() {
  local since="${1:?usage: notes_since <ISO>}"
  if [[ "$MOCK_MODE" == "1" ]]; then
    [[ -f "$MOCK_DIR/attio.json" ]] && cat "$MOCK_DIR/attio.json" || echo '[]'
    return 0
  fi

  local raw
  raw="$(attio_get "/notes?limit=${ATTIO_LIMIT:-50}&sort=-created_at")"
  if ! jq -e '.data' >/dev/null 2>&1 <<<"$raw"; then
    log "attio: unexpected response: $(head -c 300 <<<"$raw")"
    echo '[]'; return 0
  fi

  jq -c --arg s "$since" '
    .data
    | map(select((.created_at // "") >= $s))
    | map({
        source: "attio",
        id: ("attio:" + (.id.note_id // .id // "")),
        ts: (.created_at // ""),
        author: (.created_by_actor.name // .created_by_actor.id // "unknown"),
        author_email: "",
        channel: "call-notes",
        chat_id: "",
        parent_record: (.parent_record_id // ""),
        text: (((.title // "") + " — " + (.content_plaintext // .content // ""))
               | gsub("\\s+";" ") | ltrimstr(" ") | rtrimstr(" ")),
        url: ((.web_url // "") // "")
      })' <<<"$raw"
}

cmd_check() {
  if [[ "$MOCK_MODE" == "1" ]]; then echo '{"ok":true,"mock":true}'; return 0; fi
  local r; r="$(attio_get "/self")"
  jq -cn --argjson r "$(jq -c '.' <<<"$r" 2>/dev/null || echo '{}')" \
    '{ok: ($r.data != null), detail: ($r.data.workspace_name // $r.error // "unknown")}'
}

case "${1:-}" in
  notes_since) shift; cmd_notes_since "$@" ;;
  check)       cmd_check ;;
  *) echo "usage: attio.sh {notes_since <ISO>|check}" >&2; exit 2 ;;
esac
