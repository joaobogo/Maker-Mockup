#!/usr/bin/env bash
#
# What the sentinel currently believes, and what's waiting on a human.
#
set -uo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT" || exit 1
STATE="${STATE:-state/dns}"

shopt -s nullglob
baselines=("$STATE"/*.json)
drifts=("$STATE"/*.drift)

echo "DNS Sentinel — state in $STATE"
echo

if [ ${#drifts[@]} -gt 0 ]; then
  echo "PENDING DRIFT (${#drifts[@]}) — alerts repeat only if the drift itself changes:"
  for f in "${drifts[@]}"; do
    printf '  %s\n' "$(basename "$f" .json.drift)"
    printf '     was: %s\n' "$(cat "${f%.drift}" 2>/dev/null)"
    printf '     now: %s\n' "$(cat "$f")"
    printf '     accept with: scripts/dns-accept.sh %s\n' \
      "$(basename "$f" .json.drift | sed 's/\.\([A-Z]*\)$/ \1/')"
  done
  echo
else
  echo "no pending drift — everything matches baseline"
  echo
fi

echo "BASELINES (${#baselines[@]}):"
for f in "${baselines[@]}"; do
  printf '  %-46s %s\n' "$(basename "$f" .json)" "$(head -c 140 "$f")"
done

if [ -s logs/dns.log ]; then
  echo
  echo "last log lines:"
  tail -3 logs/dns.log
fi
exit 0
