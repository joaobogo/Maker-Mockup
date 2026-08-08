#!/usr/bin/env bash
# Collect every source since the cursor, normalize, attach a client guess, and
# write one bundle to state/sweep.json (also copied to /tmp/sweep.json).
#
#   sweep.sh [ISO-cursor]
#
# Output bundle:
# { cursor, now, counts:{teams,outlook,attio,notion}, items:[...],
#   existing:{tblWorkplan:[[...]],...}, digest_replies:[...] }
#
# A source that fails does not fail the sweep — it contributes [] and is listed
# in .errors so the digest can say so.

source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
need_bin curl jq

CURSOR="${1:-$(read_cursor)}"
NOW="$(now_iso)"
errors='[]'

collect() {
  # $1 = label, rest = command
  local label="$1"; shift
  local out
  if out="$("$@" 2>>"$LOG_DIR/sweep-errors.log")" && jq -e 'type=="array"' >/dev/null 2>&1 <<<"$out"; then
    echo "$out"
  else
    log "sweep: $label failed or returned non-array; continuing with []"
    errors="$(jq -c --arg l "$label" '. + [$l]' <<<"$errors")"
    echo '[]'
  fi
}

S="$(dirname "${BASH_SOURCE[0]}")"
teams="$(collect teams   "$S/graph.sh"  chats_since "$CURSOR")"
mail="$(collect outlook  "$S/graph.sh"  mail_since  "$CURSOR")"
attio="$(collect attio   "$S/attio.sh"  notes_since "$CURSOR")"
notion="$(collect notion "$S/notion.sh" recent      "$CURSOR")"

# Replies to the previous digest (for "commit 1,3").
replies="$("$S/graph.sh" dm_replies "$CURSOR" 2>/dev/null || echo '[]')"
jq -e 'type=="array"' >/dev/null 2>&1 <<<"$replies" || replies='[]'

# Current RAID rows, for fuzzy dedupe against what is already tracked.
existing="$("$S/graph.sh" raid_export 2>/dev/null || echo '{}')"
jq -e 'type=="object"' >/dev/null 2>&1 <<<"$existing" || existing='{}'

items="$(jq -c -s 'add' <<<"$teams"$'\n'"$mail"$'\n'"$attio"$'\n'"$notion")"

# Attach a client guess: chat id > sender domain > attio company > keyword > default.
items="$(jq -c --slurpfile cfg "$CONFIG_DIR/clients.json" '
  ($cfg[0].clients) as $C | ($cfg[0].default // "Unknown") as $D |
  map(. as $it
    | (($it.text // "") | ascii_downcase) as $lc
    | (($it.author_email // "") | ascii_downcase | split("@") | last // "") as $dom
    | (($it.parent_record // "") | ascii_downcase) as $rec
    | ( [ $C[] | select( (.chat_ids // []) | index($it.chat_id // "") ) ] +
        [ $C[] | select( ($dom != "") and (((.domains // []) | map(ascii_downcase)) | index($dom)) ) ] +
        [ $C[] | select( ($rec != "") and (((.attio_companies // []) | map(ascii_downcase)) | index($rec)) ) ] +
        [ $C[] | select( (.keywords // []) | map(ascii_downcase) | any(. as $k | ($k != "") and ($lc | contains($k))) ) ]
      ) as $hits
    | . + { client: ($hits[0].name // $D),
            client_confident: (($hits | length) > 0) })' <<<"$items")"

bundle="$(jq -cn \
  --arg cursor "$CURSOR" --arg now "$NOW" \
  --argjson items "$items" --argjson existing "$existing" \
  --argjson replies "$replies" --argjson errors "$errors" \
  --argjson t "$teams" --argjson m "$mail" --argjson a "$attio" --argjson n "$notion" '
  { cursor:$cursor, now:$now,
    counts:{teams:($t|length), outlook:($m|length), attio:($a|length), notion:($n|length),
            total:($items|length)},
    errors:$errors, digest_replies:$replies, existing:$existing, items:$items }')"

echo "$bundle" > "$STATE_DIR/sweep.json"
cp "$STATE_DIR/sweep.json" /tmp/sweep.json 2>/dev/null || true
jq -c '{cursor, now, counts, errors, replies:(.digest_replies|length)}' <<<"$bundle"
