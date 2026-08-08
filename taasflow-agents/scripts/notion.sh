#!/usr/bin/env bash
# Notion hands: pull pages edited since the cursor, with a shallow block read.
#
#   notion.sh recent <ISO>   -> normalized JSON array
#   notion.sh check          -> auth smoke test

source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
need_bin curl jq

NOTION_BASE="https://api.notion.com/v1"
NOTION_VERSION="${NOTION_VERSION:-2022-06-28}"

notion_req() {
  local method="$1" path="$2" body="${3:-}"
  require NOTION_TOKEN
  if [[ -n "$body" ]]; then
    curl -sS --max-time 60 -X "$method" "$NOTION_BASE$path" \
      -H "Authorization: Bearer $NOTION_TOKEN" \
      -H "Notion-Version: $NOTION_VERSION" \
      -H "Content-Type: application/json" -d "$body"
  else
    curl -sS --max-time 60 -X "$method" "$NOTION_BASE$path" \
      -H "Authorization: Bearer $NOTION_TOKEN" \
      -H "Notion-Version: $NOTION_VERSION"
  fi
}

# Flatten a page's top-level blocks into one plain-text string.
page_text() {
  local page_id="$1"
  notion_req GET "/blocks/$page_id/children?page_size=${NOTION_BLOCKS:-40}" \
    | jq -r '[.results[]? | (.paragraph, .bulleted_list_item, .numbered_list_item,
                             .to_do, .heading_1, .heading_2, .heading_3, .callout, .quote)
              | select(. != null) | .rich_text[]?.plain_text] | join(" ")' 2>/dev/null \
    | tr -s ' '
}

cmd_recent() {
  local since="${1:?usage: recent <ISO>}"
  if [[ "$MOCK_MODE" == "1" ]]; then
    [[ -f "$MOCK_DIR/notion.json" ]] && cat "$MOCK_DIR/notion.json" || echo '[]'
    return 0
  fi

  local body raw
  body="$(jq -cn --argjson n "${NOTION_LIMIT:-25}" '{
    filter:{property:"object", value:"page"},
    sort:{direction:"descending", timestamp:"last_edited_time"},
    page_size:$n
  }')"
  raw="$(notion_req POST "/search" "$body")"

  if ! jq -e '.results' >/dev/null 2>&1 <<<"$raw"; then
    log "notion: unexpected response: $(head -c 300 <<<"$raw")"
    echo '[]'; return 0
  fi

  local pages out='[]' pid title url ts body_text
  pages="$(jq -c --arg s "$since" '
    .results | map(select((.last_edited_time // "") >= $s))
    | map({id, ts:.last_edited_time, url,
           title: ([.properties[]? | select(.type=="title") | .title[]?.plain_text] | join(""))})' <<<"$raw")"

  while IFS= read -r row; do
    [[ -z "$row" ]] && continue
    pid="$(jq -r '.id' <<<"$row")"
    title="$(jq -r '.title' <<<"$row")"
    url="$(jq -r '.url // ""' <<<"$row")"
    ts="$(jq -r '.ts' <<<"$row")"
    body_text="$(page_text "$pid" | head -c "${NOTION_TEXT_CAP:-2000}")"
    out="$(jq -c --argjson acc "$out" --arg id "$pid" --arg t "$title" --arg u "$url" \
                 --arg ts "$ts" --arg b "$body_text" '
      $acc + [{source:"notion", id:("notion:"+$id), ts:$ts, author:"notion",
               author_email:"", channel:"notion", chat_id:"",
               text:(($t + " — " + $b) | gsub("\\s+";" ")), url:$u}]')"
  done < <(jq -c '.[]' <<<"$pages")

  echo "$out"
}

cmd_check() {
  if [[ "$MOCK_MODE" == "1" ]]; then echo '{"ok":true,"mock":true}'; return 0; fi
  local r; r="$(notion_req GET "/users/me")"
  jq -cn --argjson r "$(jq -c '.' <<<"$r" 2>/dev/null || echo '{}')" \
    '{ok: ($r.object == "user"), detail: ($r.name // $r.bot.owner.type // $r.message // "unknown")}'
}

case "${1:-}" in
  recent) shift; cmd_recent "$@" ;;
  check)  cmd_check ;;
  *) echo "usage: notion.sh {recent <ISO>|check}" >&2; exit 2 ;;
esac
