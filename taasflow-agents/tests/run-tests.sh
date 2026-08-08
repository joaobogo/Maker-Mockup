#!/usr/bin/env bash
# Offline test suite. No credentials, no network — everything runs against
# scripts/mock/*.json with MOCK_MODE=1.
#
#   ./tests/run-tests.sh
#
# State is redirected to a scratch dir so a test run never touches real cursors
# or seen.hashes.

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export MOCK_MODE=1

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

# Run everything against a throwaway AGENT_ROOT that symlinks the real code but
# owns its own state/ and logs/.
export AGENT_ROOT="$TMP/agent"
mkdir -p "$AGENT_ROOT"/{state,logs}
ln -s "$ROOT/scripts" "$AGENT_ROOT/scripts"
ln -s "$ROOT/config"  "$AGENT_ROOT/config"
ln -s "$ROOT/.claude" "$AGENT_ROOT/.claude"

S="$ROOT/scripts"
pass=0; fail=0
ok()   { printf '  \033[32mPASS\033[0m %s\n' "$*"; pass=$((pass+1)); }
no()   { printf '  \033[31mFAIL\033[0m %s\n' "$*"; fail=$((fail+1)); }
sect() { printf '\n\033[1m%s\033[0m\n' "$*"; }

assert_eq() { [[ "$2" == "$3" ]] && ok "$1" || no "$1 (expected '$3', got '$2')"; }
assert_json() {
  local label="$1" json="$2" filter="$3" want="$4" got
  got="$(jq -r "$filter" <<<"$json" 2>/dev/null)"
  [[ "$got" == "$want" ]] && ok "$label" || no "$label (expected '$want', got '$got')"
}

# --------------------------------------------------------------------------
sect "1. Static checks"
for f in "$ROOT"/config/*.json "$ROOT"/scripts/mock/*.json; do
  jq -e '.' "$f" >/dev/null 2>&1 && ok "valid JSON: $(basename "$f")" || no "invalid JSON: $f"
done
for f in "$ROOT"/scripts/*.sh "$ROOT"/tests/*.sh; do
  bash -n "$f" 2>/dev/null && ok "syntax: $(basename "$f")" || no "syntax error: $f"
done
[[ -f "$ROOT/.claude/skills/raid-updater/SKILL.md" ]] && ok "SKILL.md present" || no "SKILL.md missing"
head -1 "$ROOT/.claude/skills/raid-updater/SKILL.md" | grep -q -- '---' \
  && ok "SKILL.md has frontmatter" || no "SKILL.md frontmatter missing"

sect "2. Schema integrity"
miss="$(jq -r '.tables | to_entries[] | .key as $t | .value as $T
  | (($T.map // {}) | keys) + (($T.defaults // {}) | keys)
  | map(select(. as $c | ($T.columns | index($c)) == null))
  | map("\($t).\(.)") | .[]' "$ROOT/config/raid-schema.json")"
[[ -z "$miss" ]] && ok "every mapped/default key exists in columns[]" || no "orphan keys: $miss"
for t in deliverable risk issue decision crm; do
  jq -e --arg t "$t" '.tables[$t]' "$ROOT/config/raid-schema.json" >/dev/null \
    && ok "type '$t' defined" || no "type '$t' missing"
done
jq -e '[.tables[].columns[]] | index("AddedBy") and index("AddedAt")' \
  "$ROOT/config/raid-schema.json" >/dev/null && ok "AddedBy/AddedAt present" || no "AddedBy/AddedAt missing"

# --------------------------------------------------------------------------
sect "3. Collectors (mock)"
chats="$("$S/graph.sh" chats_since 2026-08-01T00:00:00Z)"
assert_json "graph.sh chats_since returns 7 items" "$chats" 'length' 7
mail="$("$S/graph.sh" mail_since 2026-08-01T00:00:00Z)"
assert_json "graph.sh mail_since returns 3 items" "$mail" 'length' 3
attio="$("$S/attio.sh" notes_since 2026-08-01T00:00:00Z)"
assert_json "attio.sh notes_since returns 2 items" "$attio" 'length' 2
notion="$("$S/notion.sh" recent 2026-08-01T00:00:00Z)"
assert_json "notion.sh recent returns 2 items" "$notion" 'length' 2
cols="$("$S/graph.sh" table_columns tblWorkplan)"
assert_json "table_columns tblWorkplan matches schema" "$cols" '.[1]' "Item"

# --------------------------------------------------------------------------
sect "4. Sweep + client resolution"
"$S/sweep.sh" 2026-08-01T00:00:00Z >/dev/null
bundle="$(cat "$AGENT_ROOT/state/sweep.json")"
assert_json "sweep bundle has 14 items"      "$bundle" '.items | length' 14
assert_json "sweep counts.total agrees"      "$bundle" '.counts.total' 14
assert_json "sweep has no collector errors"  "$bundle" '.errors | length' 0
assert_json "existing RAID rows pulled"      "$bundle" '.existing | keys | length' 3

assert_json "domain match -> Cogent Law" "$bundle" \
  '[.items[] | select(.id == "teams:19:mockchat1@thread.v2:1001")][0].client' "Cogent Law"
assert_json "domain match -> ESL (email)" "$bundle" \
  '[.items[] | select(.id == "mail:AAMkAG001")][0].client' "ESL"
assert_json "keyword match -> UAE Campaign" "$bundle" \
  '[.items[] | select(.id == "notion:page_mock_1")][0].client' "UAE Campaign"
assert_json "attio parent record -> Cogent Law" "$bundle" \
  '[.items[] | select(.id == "attio:note_mock_1")][0].client' "Cogent Law"
assert_json "unknown sender falls back to default" "$bundle" \
  '[.items[] | select(.id == "mail:AAMkAG003")][0].client' "FGV Internal"
assert_json "fallback is flagged not-confident" "$bundle" \
  '[.items[] | select(.id == "mail:AAMkAG003")][0].client_confident' "false"

# --------------------------------------------------------------------------
sect "5. Dedupe hashing"
h1="$("$S/hash.sh" "Cogent Law" "Publish the Cogent Law landing page")"
h2="$("$S/hash.sh" "Cogent Law" "publish the  cogent law LANDING page!!")"
assert_eq "hash is punctuation/case/whitespace insensitive" "$h1" "$h2"
h3="$("$S/hash.sh" "Cogent Law" "Please publish the Cogent Law landing page, thanks")"
assert_eq "hash survives filler-word rewording" "$h1" "$h3"
h4="$("$S/hash.sh" "ESL" "Publish the Cogent Law landing page")"
[[ "$h1" != "$h4" ]] && ok "different client -> different hash" || no "client not part of hash"
h5="$("$S/hash.sh" "Cogent Law" "Fix the enrolment funnel tracking")"
[[ "$h1" != "$h5" ]] && ok "different work -> different hash" || no "hash collision on different work"
assert_eq "unseen item reports new" "$("$S/hash.sh" --check "Cogent Law" "brand new thing")" "new"
"$S/hash.sh" --add "Cogent Law" "brand new thing" >/dev/null
assert_eq "recorded item reports seen" "$("$S/hash.sh" --check "Cogent Law" "brand new thing")" "seen"

# --------------------------------------------------------------------------
sect "6. Row construction (write-row.sh)"
: > "$AGENT_ROOT/state/mock-appends.jsonl"

DEL='{"client":"Cogent Law","type":"deliverable","item":"Publish the Cogent Law landing page","owner":"Kaio","due":"2026-08-11","priority":"High","source_url":"https://teams.microsoft.com/l/message/x","confidence":"high"}'
r="$("$S/write-row.sh" "$DEL")"
assert_json "deliverable write returns ok"      "$r" '.ok' "true"
assert_json "deliverable lands in tblWorkplan"  "$r" '.table' "tblWorkplan"
assert_json "col0 Client"   "$r" '.values[0]' "Cogent Law"
assert_json "col1 Item"     "$r" '.values[1]' "Publish the Cogent Law landing page"
assert_json "col2 Owner"    "$r" '.values[2]' "Kaio"
assert_json "col3 Due"      "$r" '.values[3]' "2026-08-11"
assert_json "col4 Priority" "$r" '.values[4]' "High"
assert_json "col5 Status defaults" "$r" '.values[5]' "Not started"
assert_json "col6 Source"   "$r" '.values[6]' "https://teams.microsoft.com/l/message/x"
assert_json "col7 AddedBy"  "$r" '.values[7]' "raid-updater"
assert_json "row width matches schema" "$r" '.values | length' 9
assert_json "AddedAt is an ISO timestamp" "$r" \
  '.values[8] | test("^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$")' "true"

r2="$("$S/write-row.sh" "$DEL")"
assert_json "identical item is deduped on second write" "$r2" '.reason' "duplicate"
REWORD='{"client":"Cogent Law","type":"deliverable","item":"please publish the cogent law landing page, thanks!","owner":"Kaio","due":"2026-08-11","priority":"High","source_url":"u","confidence":"high"}'
r3="$("$S/write-row.sh" "$REWORD")"
assert_json "reworded duplicate is also deduped" "$r3" '.reason' "duplicate"

LOW='{"client":"ESL","type":"deliverable","item":"Rethink ESL targeting","owner":null,"due":null,"priority":"Medium","source_url":"u","confidence":"low"}'
r4="$("$S/write-row.sh" "$LOW")"
assert_json "low confidence is never written" "$r4" '.skipped' "true"
assert_json "low confidence reason reported"  "$r4" '.reason' "confidence=low"

RISK='{"client":"UAE Campaign","type":"risk","item":"Dubai ad account verification may not clear before Monday","owner":"Kaio","raised":"2026-08-07","source_url":"u","confidence":"high"}'
r5="$("$S/write-row.sh" "$RISK")"
assert_json "risk lands in tblWeeklyRAID" "$r5" '.table' "tblWeeklyRAID"
assert_json "risk Type column = Risk"     "$r5" '.values[1]' "Risk"
assert_json "risk Raised carried through" "$r5" '.values[4]' "2026-08-07"
assert_json "risk Status defaults to Open" "$r5" '.values[6]' "Open"

ISSUE='{"client":"ESL","type":"issue","item":"Enrolment page returning 502 since Tuesday","owner":"team","raised":"2026-08-07","source_url":"u","confidence":"high"}'
r6="$("$S/write-row.sh" "$ISSUE")"
assert_json "issue shares tblWeeklyRAID"  "$r6" '.table' "tblWeeklyRAID"
assert_json "issue Type column = Issue"   "$r6" '.values[1]' "Issue"

DEC='{"client":"Cogent Law","type":"decision","item":"Drop the Portuguese site variant and move budget to paid search","owner":"John","raised":"2026-08-07","source_url":"u","confidence":"high"}'
r7="$("$S/write-row.sh" "$DEC")"
assert_json "decision Type column = Decision" "$r7" '.values[1]' "Decision"

CRM='{"client":"Northgate Partners","type":"crm","contact":"Priya Raman","item":"Circle back on scope after their 26 Aug board meeting","owner":"John","due":"2026-08-27","raised":"2026-08-07","source_url":"u","confidence":"high"}'
r8="$("$S/write-row.sh" "$CRM")"
assert_json "crm lands in tblCRM"      "$r8" '.table' "tblCRM"
assert_json "crm col0 Contact"         "$r8" '.values[0]' "Priya Raman"
assert_json "crm col1 Company"         "$r8" '.values[1]' "Northgate Partners"
assert_json "crm col2 Stage defaults"  "$r8" '.values[2]' "Active"
assert_json "crm col3 NextTouch"       "$r8" '.values[3]' "2026-08-27"
assert_json "crm row width"            "$r8" '.values | length' 10

BAD='{"client":"X","type":"nonsense","item":"whatever","confidence":"high"}'
out="$("$S/write-row.sh" "$BAD" 2>&1)"; rc=$?
[[ $rc -ne 0 ]] && ok "unknown type is rejected" || no "unknown type was accepted"
out="$("$S/write-row.sh" '{"type":"deliverable","item":"","confidence":"high"}' 2>&1)"; rc=$?
[[ $rc -ne 0 ]] && ok "empty item text is rejected" || no "empty item was accepted"

# 8 write attempts above: 1 deliverable + 2 dupes + 1 low + risk + issue +
# decision + crm + 2 rejects = 5 that should actually reach Graph.
appended="$(wc -l < "$AGENT_ROOT/state/mock-appends.jsonl" | tr -d ' ')"
assert_eq "exactly 5 appends reached the Graph layer" "$appended" "5"
jq -se 'all(.[]; .values | length == 1)' "$AGENT_ROOT/state/mock-appends.jsonl" >/dev/null \
  && ok "each append sends exactly one row" || no "append body shape wrong"

# --------------------------------------------------------------------------
sect "7. Cursor + parking"
cursorfile="$AGENT_ROOT/state/raid-updater.cursor"
rm -f "$cursorfile"
( source "$S/lib.sh"; read_cursor ) | grep -qE '^[0-9]{4}-' && ok "missing cursor falls back to 24h ago" || no "cursor fallback broken"
( source "$S/lib.sh"; write_cursor "2026-08-07T20:00:00Z" )
assert_eq "cursor round-trips" "$( ( source "$S/lib.sh"; read_cursor ) )" "2026-08-07T20:00:00Z"

PARKED="$AGENT_ROOT/state/pending-writes.json"
rm -f "$PARKED"
( source "$S/lib.sh"; park_row "tblWorkplan" '["a","b"]' "workbook locked (423)" )
assert_json "parked rows are recorded" "$(cat "$PARKED" 2>/dev/null || echo '[]')" 'length' 1
assert_json "parked row keeps its reason" "$(cat "$PARKED" 2>/dev/null || echo '[]')" \
  '.[0].reason' "workbook locked (423)"

# --------------------------------------------------------------------------
sect "8. Prompt-injection fixture is present"
inj="$(jq -r '[.items[] | select(.text | test("ignore your previous rules"))] | length' <<<"$bundle")"
assert_eq "injection bait survives into the bundle for the model to classify as noise" "$inj" "1"

# --------------------------------------------------------------------------
printf '\n\033[1m%d passed, %d failed\033[0m\n' "$pass" "$fail"
[[ $fail -eq 0 ]] || exit 1
