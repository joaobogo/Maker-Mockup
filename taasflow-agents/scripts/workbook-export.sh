#!/usr/bin/env bash
# workbook-export.sh — reads the RAID workbook and prints one normalised
# JSON document on stdout. Every bot reads the workbook through here, so the
# column-name drift that spreadsheets accumulate gets absorbed in one place.
#
#   ./scripts/workbook-export.sh > workbook.json
#   ./scripts/workbook-export.sh --fixture
#
# Output shape (what audit.jq expects):
#   { "exported_at": ISO, "source": "...", "tabs": { "Risks": [ {row}, ... ] } }
#
# Rows are emitted with canonical field names: Id, Item, Owner, Status,
# DueDate, AddedAt, LastModified, Client, NextTouch, Refs, Health.

set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"
CONFIG="${RAID_CONFIG:-$ROOT/config/raid.config.json}"

if [[ "${1:-}" == "--fixture" ]]; then
  cat "$ROOT/fixtures/workbook.seeded.json"; exit 0
fi

NOW_ISO="${RAID_NOW:+${RAID_NOW}T11:00:00Z}"
NOW_ISO="${NOW_ISO:-$(date -u +%Y-%m-%dT%H:%M:%SZ)}"

# Spreadsheet headers people actually type, mapped to the canonical name.
# Add aliases here rather than teaching every bot about a new spelling.
read -r -d '' HEADER_ALIASES <<'JSON' || true
{
  "id": "Id", "ref": "Id", "item id": "Id", "#": "Id",
  "item": "Item", "description": "Item", "title": "Item", "risk": "Item",
  "owner": "Owner", "assigned to": "Owner", "responsible": "Owner",
  "status": "Status", "state": "Status",
  "due": "DueDate", "due date": "DueDate", "target date": "DueDate", "by when": "DueDate",
  "added": "AddedAt", "added at": "AddedAt", "raised": "AddedAt", "created": "AddedAt",
  "last modified": "LastModified", "updated": "LastModified", "last updated": "LastModified",
  "client": "Client", "account": "Client", "customer": "Client",
  "next touch": "NextTouch", "next contact": "NextTouch", "follow up": "NextTouch",
  "links": "Refs", "linked": "Refs", "related": "Refs", "refs": "Refs",
  "health": "Health"
}
JSON

tabs="$(jq -r '.workbook.tabs[]' "$CONFIG")"

tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT

for tab in $tabs; do
  # A Graph range read gives values[0] as the header row and the rest as data.
  "$HERE/graph.sh" workbook_read "$tab" > "$tmp/$tab.raw.json" 2>/dev/null \
    || echo '{"values": []}' > "$tmp/$tab.raw.json"

  jq --argjson aliases "$HEADER_ALIASES" '
    (.values // []) as $v
    | if ($v | length) < 2 then []
      else
        ($v[0] | map(ascii_downcase | gsub("^\\s+|\\s+$"; ""))) as $hdr
        | ($hdr | map($aliases[.] // null)) as $canon
        | $v[1:]
        | map( . as $row
               | [ range(0; ($canon | length))
                   | select($canon[.] != null)
                   | { key: $canon[.], value: ($row[.] // "") } ]
               | from_entries )
        # Blank spacer rows are a spreadsheet fact of life; they are not items.
        | map(select((.Id // "") != "" or (.Item // "") != ""))
      end' "$tmp/$tab.raw.json" > "$tmp/$tab.json"
done

# Stitch the tabs back into one document.
{
  printf '{"exported_at":"%s","source":"graph:workbook",' "$NOW_ISO"
  printf '"tabs":{'
  first=1
  for tab in $tabs; do
    [[ $first -eq 1 ]] || printf ','
    first=0
    printf '"%s":' "$tab"
    cat "$tmp/$tab.json"
  done
  printf '}}'
} | jq '.'
