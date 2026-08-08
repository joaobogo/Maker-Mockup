#!/usr/bin/env bash
# Turn one classified item into a row in the right RAID table.
#
#   write-row.sh '<json item>'
#   echo '<json item>' | write-row.sh -
#
# Item shape (from the skill's step 4):
#   {client, type, item, owner, due, priority, source_url, confidence, contact}
#   type ∈ deliverable | risk | issue | decision | crm
#
# Refuses to write when confidence != "high" or when the hash is already seen.
# Column order always comes from config/raid-schema.json, never from the item.

source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
need_bin jq sha256sum

raw="${1:?usage: write-row.sh '<json>' | write-row.sh -}"
[[ "$raw" == "-" ]] && raw="$(cat)"

jq -e '.' >/dev/null 2>&1 <<<"$raw" || die "write-row: input is not valid JSON"

type="$(jq -r '.type // "" | ascii_downcase' <<<"$raw")"
client="$(jq -r '.client // "Unknown"' <<<"$raw")"
text="$(jq -r '.item // ""' <<<"$raw")"
conf="$(jq -r '.confidence // "low"' <<<"$raw")"

[[ -z "$text" ]] && die "write-row: .item is empty"

if ! jq -e --arg t "$type" '.tables[$t]' "$CONFIG_DIR/raid-schema.json" >/dev/null; then
  die "write-row: unknown type '$type' (known: $(jq -r '.tables|keys|join(", ")' "$CONFIG_DIR/raid-schema.json"))"
fi

if [[ "$conf" != "high" ]]; then
  jq -cn --arg r "confidence=$conf" '{ok:false, skipped:true, reason:$r}'
  exit 0
fi

hash="$(item_hash "$client" "$text")"
if seen_has "$hash"; then
  jq -cn --arg h "$hash" '{ok:false, skipped:true, reason:"duplicate", hash:$h}'
  exit 0
fi

table="$(jq -r --arg t "$type" '.tables[$t].table' "$CONFIG_DIR/raid-schema.json")"

# Build the values array strictly in schema column order.
values="$(jq -c --arg t "$type" --arg now "$(now_iso)" --arg today "$(date -u +%Y-%m-%d)" \
              --argjson item "$raw" --arg client "$client" '
  .tables[$t] as $T
  | ($item + {client:$client, raised:($item.raised // $today)}) as $it
  | [ $T.columns[] as $c
      | if   $c == "AddedBy" then "raid-updater"
        elif $c == "AddedAt" then $now
        else ( ($T.map[$c] // null) as $k
               | if $k == null then ($T.defaults[$c] // "")
                 else ( ($it[$k] // null)
                        | if . == null or . == "" then ($T.defaults[$c] // "") else . end )
                 end )
        end
      | if type == "array" or type == "object" then tojson else (. // "" | tostring) end ]' \
  "$CONFIG_DIR/raid-schema.json")"

result="$("$(dirname "${BASH_SOURCE[0]}")/graph.sh" append_row "$table" "$values")"
rc=$?

if [[ $rc -eq 0 ]]; then
  seen_add "$hash"
  jq -cn --arg t "$table" --arg h "$hash" --argjson v "$values" --argjson r "$result" \
    '{ok:true, table:$t, hash:$h, values:$v, result:$r}'
else
  jq -cn --arg t "$table" --argjson r "$result" '{ok:false, table:$t, result:$r}'
fi
exit 0
