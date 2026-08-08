#!/usr/bin/env bash
#
# Accept a reported drift as the new known-good baseline.
#
#   dns-accept.sh taasflow.com MX     accept one record type
#   dns-accept.sh taasflow.com        accept every pending drift for a domain
#   dns-accept.sh --all               accept everything pending
#   dns-accept.sh --list              show what's pending (same as dns-status.sh)
#
set -uo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT" || exit 1
STATE="${STATE:-state/dns}"

accept_file() {                      # $1 = path to a .drift file
  local drift="$1" base="${1%.drift}"
  mv -f "$drift" "$base" || return 1
  echo "accepted  $(basename "$base" .json)"
}

shopt -s nullglob
pending=("$STATE"/*.drift)

if [ ${#pending[@]} -eq 0 ]; then
  echo "nothing pending — no drift files in $STATE"
  exit 0
fi

case "${1:-}" in
  --list|"")
    echo "pending drift:"
    for f in "${pending[@]}"; do
      n=$(basename "$f" .json.drift)
      echo "  $n"
      echo "      baseline: $(cat "${f%.drift}" 2>/dev/null)"
      echo "      current : $(cat "$f")"
    done
    [ -z "${1:-}" ] && echo && echo "run: $0 <domain> [TYPE]   |   $0 --all"
    exit 0 ;;
  --all)
    n=0
    for f in "${pending[@]}"; do accept_file "$f" && n=$((n + 1)); done
    echo "$n baseline(s) updated"
    exit 0 ;;
esac

domain="$1"
type="${2:-}"
n=0
if [ -n "$type" ]; then
  f="$STATE/$domain.$type.json.drift"
  [ -f "$f" ] || { echo "no pending drift for $domain $type" >&2; exit 1; }
  accept_file "$f" && n=1
else
  for f in "$STATE/$domain".*.json.drift; do accept_file "$f" && n=$((n + 1)); done
  [ "$n" -eq 0 ] && { echo "no pending drift for $domain" >&2; exit 1; }
fi
echo "$n baseline(s) updated"
