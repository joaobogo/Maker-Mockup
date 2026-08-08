#!/usr/bin/env bash
# run-tests.sh — the build instructions' test plan, executable.
#
#   ./tests/run-tests.sh
#
# Everything runs against fixtures/workbook.seeded.json with "now" pinned to
# 2026-08-10, and everything runs in DRY_RUN, so this never touches Graph and
# never needs credentials. Tests 1, 2 and 4 are automated here. Test 3 (tone
# check with the team) is a human step and is reported as such.

set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"

export RAID_NOW=2026-08-10
export DRY_RUN=1

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
export OUTBOX="$WORK/outbox"
STATE="$WORK/state.json"
AUDIT="$WORK/audit.json"

PASS=0; FAIL=0

ok()   { printf '  \033[32m✓\033[0m %s\n' "$1"; PASS=$((PASS+1)); }
bad()  { printf '  \033[31m✗\033[0m %s\n' "$1"; printf '      %s\n' "${2:-}"; FAIL=$((FAIL+1)); }
note() { printf '  \033[33m•\033[0m %s\n' "$1"; }

check() { # check <description> <actual> <expected>
  if [[ "$2" == "$3" ]]; then ok "$1"; else bad "$1" "expected '$3', got '$2'"; fi
}

has_finding() { # has_finding <code> <id>
  jq -e --arg c "$1" --arg i "$2" \
    'any(.findings[]; .code == $c and .id == $i)' "$AUDIT" >/dev/null
}

audit() { "$ROOT/scripts/raid-audit.sh" --fixture --out "$AUDIT" --state "$STATE" 2>/dev/null; }

# ═══════════════════════════════════════════════════════════════════════════
echo
echo "Test 1 — seeded defects surface and rank sensibly"
echo "─────────────────────────────────────────────────"
rm -f "$STATE"
audit || { echo "  audit failed to run"; exit 1; }

# The four defects the test plan names: 2 unowned, 1 stale risk, 1 past-due open.
check "2 unowned items found"        "$(jq '.counts.unowned' "$AUDIT")"     "2"
has_finding UNOWNED R-002 && ok "R-002 flagged unowned" || bad "R-002 flagged unowned"
has_finding UNOWNED I-001 && ok "I-001 flagged unowned" || bad "I-001 flagged unowned"

check "1 stale risk found"           "$(jq '.counts.stale_risks' "$AUDIT")" "1"
has_finding STALE R-002 && ok "R-002 flagged stale (21d)" || bad "R-002 flagged stale"

has_finding OVERDUE R-003 && ok "R-003 flagged past-due while open" || bad "R-003 flagged past-due"

# The remaining checks should also be live, or the audit is half-blind.
has_finding CONTRADICTION A-004 && ok "A-004 done-here/open-there caught"  || bad "A-004 contradiction caught"
has_finding CRM_OVERDUE   C-001 && ok "C-001 CRM NextTouch in the past"    || bad "C-001 CRM overdue caught"
has_finding DUPLICATE     A-011 && ok "A-011/A-013 duplicate pair caught"  || bad "A-011 duplicate caught"

# Ranking: consequence, not count. A client-facing overdue risk must outrank
# a missing date on an internal chore.
top="$(jq -r '.findings[0] | "\(.code):\(.id)"' "$AUDIT")"
check "highest-ranked finding is the client-facing overdue risk" "$top" "OVERDUE:R-003"

worst_undated="$(jq '[.findings[] | select(.code=="UNDATED") | .severity_hint] | max' "$AUDIT")"
best_unowned="$(jq '[.findings[] | select(.code=="UNOWNED") | .severity_hint] | min' "$AUDIT")"
if (( best_unowned > worst_undated )); then
  ok "every unowned item ranks above every missing date"
else
  bad "unowned ranks above undated" "unowned min=$best_unowned, undated max=$worst_undated"
fi

# The not-duplicates escape hatch must actually suppress.
if jq -e 'any(.findings[]; .code == "DUPLICATE" and (.id == "A-020" or .id == "A-021"))' "$AUDIT" >/dev/null; then
  bad "config not_duplicates suppresses the A-020/A-021 pair" "pair was still flagged"
else
  ok "config not_duplicates suppresses the A-020/A-021 pair"
fi

# ═══════════════════════════════════════════════════════════════════════════
echo
echo "Test 2 — DM split: nobody receives somebody else's list"
echo "──────────────────────────────────────────────────────"
rm -rf "$OUTBOX"; mkdir -p "$OUTBOX"

# A stand-in for the model's output, so the dispatch path is tested on its
# own. Whether the model writes good prose is test 3's problem; whether the
# router can leak one person's items to another is testable without it.
cat > "$WORK/response.json" <<'JSON'
{
  "channel_post": "RAID HEALTH — week of 2026-08-10\nScore: 91/100",
  "dms": [
    { "owner": "Fabiana", "message": "D-001 Vega Foods logo files — 7d past due\nA-011 Norte Atacado reprint quote — needs a date" },
    { "owner": "Kaio",    "message": "R-003 Norte Atacado renewal — 13d past due\nC-001 Praia Sul Surf — NextTouch slipped" },
    { "owner": "John",    "message": "Unassigned pile:\nR-002 DTF film single supplier — suggest: John\nI-001 Vega 4471 wrong Pantone — suggest: Fabiana" },
    { "owner": "unassigned", "message": "this must never be sent" },
    { "owner": "Mallory",    "message": "this must never be sent either" }
  ]
}
JSON

cp "$WORK/response.json" "$ROOT/out/raid-review-2026-08-10.json"
SKIP_MODEL=1 AUDIT_OUT="$AUDIT" "$ROOT/scripts/run.sh" raid-review >/dev/null 2>&1

dm_body() { cat "$OUTBOX"/*-dm-"$1"*.txt 2>/dev/null; }

if grep -q "R-003" <<<"$(dm_body Fabiana)"; then
  bad "Fabiana does not receive Kaio's items" "R-003 leaked into Fabiana's DM"
else
  ok "Fabiana does not receive Kaio's items"
fi

if grep -q "D-001" <<<"$(dm_body Kaio)"; then
  bad "Kaio does not receive Fabiana's items" "D-001 leaked into Kaio's DM"
else
  ok "Kaio does not receive Fabiana's items"
fi

check "one DM file per real owner" "$(ls "$OUTBOX"/*-dm-*.txt 2>/dev/null | wc -l | tr -d ' ')" "3"

if ls "$OUTBOX"/*-dm-unassigned*.txt >/dev/null 2>&1; then
  bad "no DM addressed to 'unassigned'" "an unassigned DM was dispatched"
else
  ok "no DM addressed to 'unassigned'"
fi

if ls "$OUTBOX"/*-dm-Mallory*.txt >/dev/null 2>&1; then
  bad "unknown owners are refused" "Mallory received a DM"
else
  ok "unknown owners are refused"
fi

if grep -q "Unassigned pile" <<<"$(dm_body John)"; then
  ok "the lead's DM carries the unassigned pile"
else
  bad "the lead's DM carries the unassigned pile"
fi

if ls "$OUTBOX"/*-channel-team.txt >/dev/null 2>&1; then
  ok "team report posted to the channel"
else
  bad "team report posted to the channel"
fi

# ═══════════════════════════════════════════════════════════════════════════
echo
echo "Test 3 — tone check"
echo "───────────────────"
note "Human step: run one week's DMs past the team. If it reads like HR,"
note "soften the phrasing line in skills/raid-review/SKILL.md (step 3)."
# What can be checked mechanically is that the skill still forbids scolding.
if grep -qi "zero scolding tone" "$ROOT/skills/raid-review/SKILL.md"; then
  ok "skill still carries the no-scolding instruction"
else
  bad "skill still carries the no-scolding instruction" "the phrasing line went missing"
fi

# ═══════════════════════════════════════════════════════════════════════════
echo
echo "Test 4 — determinism: the score is stable when nothing changes"
echo "─────────────────────────────────────────────────────────────"
rm -f "$STATE"
audit; a="$(jq -S 'del(.generated_at)' "$AUDIT")"; score_a="$(jq '.score' "$AUDIT")"
audit; b="$(jq -S 'del(.generated_at)' "$AUDIT")"; score_b="$(jq '.score' "$AUDIT")"
audit; c="$(jq -S 'del(.generated_at)' "$AUDIT")"; score_c="$(jq '.score' "$AUDIT")"

check "score identical across three runs" "$score_a/$score_b/$score_c" "91/91/91"

if [[ "$a" == "$b" && "$b" == "$c" ]]; then
  ok "entire audit is byte-identical across runs"
else
  bad "entire audit is byte-identical across runs" "$(diff <(echo "$a") <(echo "$b") | head -5)"
fi

# Staleness must survive the state file, not reset every week. Re-running with
# a fresh state file must not change the answer, because LastModified and
# AddedAt still carry the signal.
rm -f "$STATE"; audit; fresh="$(jq '.counts.stale' "$AUDIT")"
check "staleness survives a lost state file" "$fresh" "2"

# And a row that genuinely moved must reset its idle clock.
moved="$WORK/moved.json"
jq '(.tabs.Risks[] | select(.Id=="R-002") | .Status) = "In Progress"
    | (.tabs.Risks[] | select(.Id=="R-002") | .LastModified) = ""' \
   "$ROOT/fixtures/workbook.seeded.json" > "$moved"
rm -f "$STATE"
"$ROOT/scripts/raid-audit.sh" --workbook "$moved" --out "$AUDIT" --state "$STATE" 2>/dev/null
first_idle="$(jq '[.findings[] | select(.id=="R-002" and .code=="STALE")] | length' "$AUDIT")"
check "a row with no LastModified falls back to AddedAt" "$first_idle" "1"

# ═══════════════════════════════════════════════════════════════════════════
echo
echo "Beyond the plan — an empty export must not read as a clean bill of health"
echo "────────────────────────────────────────────────────────────────────────"
empty="$WORK/empty.json"
echo '{"source":"empty","tabs":{"Risks":[],"Issues":[]}}' > "$empty"
if "$ROOT/scripts/raid-audit.sh" --workbook "$empty" --out "$WORK/e.json" --state "$WORK/es.json" 2>/dev/null; then
  bad "a zero-row workbook fails loudly" "it produced an audit (score 100) instead of erroring"
else
  ok "a zero-row workbook fails loudly instead of scoring 100"
fi

if MIN_ROWS=0 "$ROOT/scripts/raid-audit.sh" --workbook "$empty" --out "$WORK/e.json" --state "$WORK/es.json" 2>/dev/null; then
  ok "MIN_ROWS=0 allows a genuinely empty RAID through"
else
  bad "MIN_ROWS=0 allows a genuinely empty RAID through"
fi

# ═══════════════════════════════════════════════════════════════════════════
echo
echo "─────────────────────────────────────────────────"
printf '%d passed, %d failed\n\n' "$PASS" "$FAIL"
[[ $FAIL -eq 0 ]]
