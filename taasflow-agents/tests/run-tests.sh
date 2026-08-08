#!/usr/bin/env bash
# run-tests.sh — offline suite. No credentials, no network, no model calls.
# Covers: syntax, time math, prompt build, cap enforcement, corrective retry,
# the truncation backstop, and the busy-day path from the brief's test plan.
cd "$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export TAASFLOW_ENV_FILE=/dev/null
export TAASFLOW_STATE_DIR="$(mktemp -d)"
trap 'rm -rf "$TAASFLOW_STATE_DIR"' EXIT

pass=0; fail=0
ok()   { printf '  \033[32m✓\033[0m %s\n' "$*"; pass=$((pass+1)); }
no()   { printf '  \033[31m✗\033[0m %s\n' "$*"; fail=$((fail+1)); }
check(){ if eval "$2" >/dev/null 2>&1; then ok "$1"; else no "$1"; fi; }

echo; echo "syntax"
for f in scripts/*.sh scripts/lib/*.sh tests/*.sh; do
  check "bash -n $f" "bash -n '$f'"
done
for f in lib/*.py tests/*.py; do
  check "py $f" "python3 -m py_compile '$f'"
done
check "clients.json valid"  "jq -e . config/clients.json"
check "people.json valid"   "jq -e . config/people.json"
check "SKILL.md has front matter" "head -1 skills/command-center/SKILL.md | grep -q '^---$'"

echo; echo "time math"
. scripts/lib/common.sh
set +e +o pipefail   # common.sh enables them; assertions here expect failures
check "resolve_time yesterday 18:00 BRT" '[[ "$(resolve_time "yesterday 18:00 BRT")" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$ ]]'
check "resolve_day today"                '[[ "$(resolve_day today)" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]]'
check "window is in the past"            '[ "$(epoch_of "$(resolve_time "yesterday 18:00 BRT")")" -lt "$(date +%s)" ]'
check "html_to_text strips tags"         '[ "$(printf "<p>a<br>b</p>" | html_to_text | tr "\n" " ")" = "a b" ]'

echo; echo "fixtures + prompt"
mkdir -p tests/fixtures
check "fixture builds"       "python3 tests/make_fixture.py tests/fixtures/brief-input.json"
check "busy fixture builds"  "python3 tests/make_fixture.py tests/fixtures/busy-input.json --busy"
python3 lib/build_prompt.py tests/fixtures/brief-input.json >tests/fixtures/prompt.txt 2>/dev/null
check "prompt built"                 "[ -s tests/fixtures/prompt.txt ]"
check "prompt carries the RAID"      "grep -q plan_raid tests/fixtures/prompt.txt"
check "prompt pre-counts overdue"    "grep -q overdue_by_owner tests/fixtures/prompt.txt"
check "business-hours age computed"  "grep -q age_business_h tests/fixtures/prompt.txt"
check "internal sender flagged"      "grep -q '\"external\": false' tests/fixtures/prompt.txt"
python3 lib/build_prompt.py tests/fixtures/busy-input.json >tests/fixtures/busy-prompt.txt 2>/dev/null
check "busy prompt truncates sources" "grep -q 'showing' tests/fixtures/busy-prompt.txt"
check "busy prompt stays bounded"     "[ $(wc -c <tests/fixtures/busy-prompt.txt) -lt 200000 ]"

echo; echo "degraded input"
jq '.sources.raid = {ok:false,source:"raid",count:0,error:"unreadable",tables:{}}
    | .warnings = ["raid: workbook read returned 0 rows"]' \
   tests/fixtures/brief-input.json >tests/fixtures/no-raid.json
check "runs without the RAID" "python3 lib/build_prompt.py tests/fixtures/no-raid.json | grep -q 'workbook read returned 0 rows'"

echo; echo "format contract"
good=tests/fixtures/good.txt; bad=tests/fixtures/bad.txt
cat >"$good" <<'EOF'
HIGH PRIORITY
- ESL — approval missing, vehicle locks 12:00
YOU NEED TO DO
- Approve the ESL plan
TEAM
- Fabiana 2 — oldest: ESL acceptance, 28h
TODAY
- ESL review 10:00 — deck done, pricing open
WATCHING
— clear
EOF
cat >"$bad" <<'EOF'
Good morning John, hope you slept well.

HIGH PRIORITY
- one
- two
- three
- four
- five
- six
YOU NEED TO DO
- a
- b
- c
- d
TEAM
- Fabiana 2
TODAY
- x
WATCHING
- y
EOF
check "good brief validates"       "python3 lib/validate_brief.py $good"
check "bad brief rejected"         "! python3 lib/validate_brief.py $bad"
check "  caught the preamble"      "python3 lib/validate_brief.py $bad 2>&1 | grep -qi 'before the first section'"
check "  caught the HIGH cap"      "python3 lib/validate_brief.py $bad 2>&1 | grep -q 'HIGH PRIORITY: 6'"
check "  caught the pleasantry"    "python3 lib/validate_brief.py $bad 2>&1 | grep -qi pleasantry"
python3 lib/validate_brief.py "$bad" --fix >tests/fixtures/fixed.txt
check "--fix output validates"     "python3 lib/validate_brief.py tests/fixtures/fixed.txt"
python3 - <<'PY' && ok "word cap enforced on a wall of text" || no "word cap enforced on a wall of text"
import subprocess, sys
secs = ["HIGH PRIORITY", "YOU NEED TO DO", "TEAM", "TODAY", "WATCHING"]
blob = "\n".join(s + "\n" + "\n".join("- " + "word " * 30 for _ in range(5)) for s in secs)
out = subprocess.run([sys.executable, "lib/validate_brief.py", "--fix"], input=blob,
                     capture_output=True, text=True).stdout
sys.exit(0 if len(out.split()) <= 250 else 1)
PY
check "missing section rejected" "printf 'HIGH PRIORITY\n- a\n' | python3 lib/validate_brief.py /dev/stdin; [ \$? -ne 0 ]"

echo; echo "teams html"
check "headers bolded" "printf 'HIGH PRIORITY\n- a & b\n' | python3 lib/to_teams_html.py | grep -q '<b>HIGH PRIORITY</b>'"
check "html escaped"   "printf 'HIGH PRIORITY\n- a & <b>\n' | python3 lib/to_teams_html.py | grep -q 'a &amp; &lt;b&gt;'"

echo; echo "end to end (mock model, no delivery)"
port=8731
run_e2e() { # run_e2e <mode> <input>
  python3 tests/mock_api.py "$port" "$1" & local pid=$!
  for _ in $(seq 30); do (echo >/dev/tcp/127.0.0.1/$port) 2>/dev/null && break; sleep 0.1; done
  ANTHROPIC_BASE_URL="http://127.0.0.1:$port" ANTHROPIC_API_KEY=test RUNNER=api \
    BRIEF_MODEL=claude-opus-5 ./scripts/run.sh command-center --stdout --input "$2" 2>tests/fixtures/e2e.err
  local rc=$?; kill $pid 2>/dev/null; wait $pid 2>/dev/null; return $rc
}
run_e2e good tests/fixtures/brief-input.json >tests/fixtures/e2e-good.txt
check "conformant model output ships"  "python3 lib/validate_brief.py tests/fixtures/e2e-good.txt"
check "  no retry was needed"          "! grep -q 'corrective retry' tests/fixtures/e2e.err"
check "  archived to logs/"            "ls logs/brief-*.txt"

run_e2e bad-then-good tests/fixtures/brief-input.json >tests/fixtures/e2e-retry.txt
check "bad first draft triggers retry" "grep -q 'corrective retry' tests/fixtures/e2e.err"
check "  retried output validates"     "python3 lib/validate_brief.py tests/fixtures/e2e-retry.txt"

run_e2e always-bad tests/fixtures/brief-input.json >tests/fixtures/e2e-forced.txt
check "unfixable draft still ships"    "[ -s tests/fixtures/e2e-forced.txt ]"
check "  truncation backstop applied"  "python3 lib/validate_brief.py tests/fixtures/e2e-forced.txt"
check "  no pleasantry survived"       "! grep -qi 'hope you slept' tests/fixtures/e2e-forced.txt"

run_e2e good tests/fixtures/busy-input.json >tests/fixtures/e2e-busy.txt
check "busy day stays within caps"     "python3 lib/validate_brief.py tests/fixtures/e2e-busy.txt"

echo
printf '%d passed, %d failed\n' "$pass" "$fail"
[ "$fail" -eq 0 ]
