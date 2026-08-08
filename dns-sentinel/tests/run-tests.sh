#!/usr/bin/env bash
#
# Offline test harness. No network, no webhooks, no API spend.
# Fixtures stand in for the DoH resolvers; alerts go to a file instead of Teams/Slack.
#
#   tests/run-tests.sh
#
set -uo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CHECK="$ROOT/scripts/dns-check.sh"
ACCEPT="$ROOT/scripts/dns-accept.sh"

TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
FAKE="$TMP/fake"; mkdir -p "$FAKE"
export STATE="$TMP/state"
export DNS_SENTINEL_FAKE_DIR="$FAKE"
export DNS_SENTINEL_NO_ENV=1
export DOMAINS_FILE="$TMP/domains.txt"
export ZONE_AUDIT_FILE="$TMP/zone-audit.txt"
echo "example.com" >"$DOMAINS_FILE"
: >"$ZONE_AUDIT_FILE"

PASS=0; FAIL=0
ok()   { printf '  \033[32mPASS\033[0m %s\n' "$1"; PASS=$((PASS+1)); }
bad()  { printf '  \033[31mFAIL\033[0m %s\n     %s\n' "$1" "${2:-}"; FAIL=$((FAIL+1)); }
check(){ [ "$2" = "$3" ] && ok "$1" || bad "$1" "expected [$3] got [$2]"; }

# fx <name> <type> <typenum> <data...>   — write a DoH-shaped fixture
fx() {
  local name="$1" type="$2" num="$3"; shift 3
  local answers="[]"
  if [ $# -gt 0 ]; then
    answers=$(printf '%s\n' "$@" | jq -R --argjson t "$num" --arg n "$name" \
      '{name: ($n + "."), type: $t, TTL: 300, data: .}' | jq -sc '.')
  fi
  jq -n --argjson a "$answers" '{Status: 0, Answer: $a}' >"$FAKE/$name.$type.json"
}
fx_missing()  { rm -f "$FAKE/$1.$2.json" "$FAKE/$1.$2.secondary.json"; }
# write only the secondary resolver's answer, leaving the primary's untouched
fx_second() {
  local n="$1" t="$2" keep=""
  [ -f "$FAKE/$n.$t.json" ] && keep=$(cat "$FAKE/$n.$t.json")
  fx "$@"
  mv "$FAKE/$n.$t.json" "$FAKE/$n.$t.secondary.json"
  [ -n "$keep" ] && printf '%s\n' "$keep" >"$FAKE/$n.$t.json"
  return 0
}

# run the sentinel, capture alerts; echoes "SEV|domain|message" lines
run() {
  export DNS_SENTINEL_ALERT_SINK="$TMP/alerts.txt"
  : >"$DNS_SENTINEL_ALERT_SINK"
  "$CHECK" --quiet >"$TMP/out.log" 2>"$TMP/err.log"
  cat "$DNS_SENTINEL_ALERT_SINK"
}
alert_count() { run | grep -c . ; }

healthy() {
  fx example.com MX  15 "0 example-com.mail.protection.outlook.com."
  fx example.com NS   2 "ns1.godaddy.com." "ns2.godaddy.com."
  fx example.com TXT 16 '"v=spf1 include:spf.protection.outlook.com -all"'
  fx example.com A    1 "203.0.113.10"
  rm -f "$FAKE"/*.secondary.json
}

echo "DNS Sentinel — offline tests"
echo

# ---------------------------------------------------------------- 1. seeding
healthy
n=$(alert_count)
check "first run seeds baselines silently" "$n" "0"
check "  baseline written" "$([ -f "$STATE/example.com.MX.json" ] && echo yes)" "yes"

# ------------------------------------------------------------- 2. steady state
n=$(alert_count)
check "unchanged DNS produces no alerts" "$n" "0"

# ------------------------------------------------------- 3. the Aug 6 scenario
fx example.com MX 15                       # MX records vanish
out=$(run)
check "MX gone fires exactly one alert" "$(printf '%s\n' "$out" | grep -c .)" "1"
check "  severity is CRITICAL" "$(printf '%s' "$out" | cut -d'|' -f1)" "CRITICAL"
printf '%s' "$out" | grep -q "MX RECORDS GONE" \
  && ok "  message says MX RECORDS GONE" || bad "  message says MX RECORDS GONE" "$out"
printf '%s' "$out" | grep -q "mail.protection.outlook.com, priority 0" \
  && ok "  message carries the M365 fix line" || bad "  message carries the M365 fix line" "$out"
printf '%s' "$out" | grep -q "Was: \[" \
  && ok "  message carries the previous value" || bad "  message carries the previous value" "$out"

# ------------------------------------------------- 4. no repeat-paging on drift
n=$(alert_count)
check "same drift on the next run does not re-page" "$n" "0"
check "  baseline preserved until accepted" \
  "$(jq -r '.[0]' "$STATE/example.com.MX.json" | cut -c1-1)" "0"
check "  drift recorded" "$([ -f "$STATE/example.com.MX.json.drift" ] && echo yes)" "yes"

# ----------------------------------------------------------- 5. recovery notice
healthy
out=$(run)
check "restoring MX sends a recovery notice" "$(printf '%s' "$out" | cut -d'|' -f1)" "INFO"
check "  drift file cleared" "$([ -f "$STATE/example.com.MX.json.drift" ] && echo yes || echo no)" "no"

# ------------------------------------------------------- 6. nameserver takeover
fx example.com NS 2 "ns1.attacker-dns.net." "ns2.attacker-dns.net."
out=$(run)
check "NS change is CRITICAL" "$(printf '%s' "$out" | cut -d'|' -f1)" "CRITICAL"
printf '%s' "$out" | grep -qi "hijack" \
  && ok "  message names the hijack runbook" || bad "  message names the hijack runbook" "$out"

# ------------------------------------------------------------- 7. accept script
"$ACCEPT" example.com NS >/dev/null
check "dns-accept promotes the drift" \
  "$(jq -r '.[0]' "$STATE/example.com.NS.json")" "ns1.attacker-dns.net."
n=$(alert_count)
check "  accepted change is silent afterwards" "$n" "0"
fx example.com NS 2 "ns1.godaddy.com." "ns2.godaddy.com."
run >/dev/null; "$ACCEPT" --all >/dev/null   # back to a clean baseline

# -------------------------------------------------------------- 8. SPF / TXT
fx example.com TXT 16 '"v=spf1 -all"'
out=$(run)
check "SPF/TXT change alerts HIGH" "$(printf '%s' "$out" | cut -d'|' -f1)" "HIGH"
printf '%s' "$out" | grep -qi "spam" \
  && ok "  message explains the SPF consequence" || bad "  message explains the SPF consequence" "$out"
"$ACCEPT" --all >/dev/null

# --------------------------------------------- 9. resolver failure ≠ empty zone
healthy
run >/dev/null; "$ACCEPT" --all >/dev/null 2>&1   # settle to a quiet baseline
fx_missing example.com MX                  # both resolvers unreachable
n=$(alert_count)
check "resolver failure never pages 'MX gone'" "$n" "0"
grep -q "lookup failed" "$TMP/err.log" \
  && ok "  failure is logged as a warning" || bad "  failure is logged as a warning" "$(cat "$TMP/err.log")"

# ------------------------------------------ 10. mid-propagation disagreement
healthy
fx example.com A 1 "198.51.100.7"                     # primary says changed
fx_second example.com A 1 "203.0.113.10"              # secondary still says old
n=$(alert_count)
check "resolver disagreement holds the alert" "$n" "0"
fx_second example.com A 1 "198.51.100.7"              # secondary catches up
out=$(run)
check "  alert fires once both resolvers agree" "$(printf '%s\n' "$out" | grep -c .)" "1"

# ---------------------------------------------- 11. payload safety (TXT quotes)
healthy
"$ACCEPT" --all >/dev/null 2>&1
fx example.com TXT 16 '"v=spf1 \"weird\" include:x.com -all"' '"has|pipe and $dollar"'
out=$(run)
payload=$(jq -n --arg t "$(printf '%s' "$out" | cut -d'|' -f3-)" '{text: $t}')
printf '%s' "$payload" | jq -e . >/dev/null \
  && ok "quotes in TXT records still produce valid JSON payloads" \
  || bad "quotes in TXT records still produce valid JSON payloads" "$payload"

# ----------------------------------------------------------- 12. zone audit
echo "example.com" >"$ZONE_AUDIT_FILE"
rm -rf "$STATE"
healthy
fx example.com AAAA 28 "2001:db8::1"
fx example.com SOA   6 "ns1.godaddy.com. dns.jomax.net. 2024010101 28800 7200 604800 600"
fx example.com CAA 257 "0 issue \"letsencrypt.org\""
for sub in www mail autodiscover _dmarc; do
  fx "$sub.example.com" A     1 "203.0.113.10"
  fx "$sub.example.com" CNAME 5
  fx "$sub.example.com" TXT  16
done
fx _dmarc.example.com TXT 16 '"v=DMARC1; p=quarantine; rua=mailto:dmarc@example.com"'
run >/dev/null
check "zone audit seeds the wider record set" \
  "$([ -f "$STATE/example.com.CAA.json" ] && [ -f "$STATE/_dmarc.example.com.TXT.json" ] && echo yes)" "yes"
fx _dmarc.example.com TXT 16 '"v=DMARC1; p=none"'
out=$(run)
check "  a DMARC edit on an audited domain alerts" "$(printf '%s' "$out" | cut -d'|' -f2)" "_dmarc.example.com"

echo
printf '%d passed, %d failed\n' "$PASS" "$FAIL"
[ "$FAIL" -eq 0 ] || exit 1
