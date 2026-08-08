# shellcheck shell=bash
# Shared helpers for the TaaSFlow agent fleet.
# Source this from every script:  . "$(dirname "$0")/lib/common.sh"

set -euo pipefail

AGENT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
export AGENT_ROOT

STATE_DIR="${TAASFLOW_STATE_DIR:-$HOME/.taasflow}"
export STATE_DIR
mkdir -p "$STATE_DIR"
chmod 700 "$STATE_DIR" 2>/dev/null || true

# BRT has had no DST since 2019, but resolve through the tz database anyway so
# this keeps working if that ever changes.
BRT_TZ="${BRT_TZ:-America/Sao_Paulo}"
export BRT_TZ

log()  { printf '[%s] %s\n' "$(date -u +%H:%M:%S)" "$*" >&2; }
warn() { printf '[%s] WARN: %s\n' "$(date -u +%H:%M:%S)" "$*" >&2; }
die()  { printf '[%s] ERROR: %s\n' "$(date -u +%H:%M:%S)" "$*" >&2; exit 1; }

need() { command -v "$1" >/dev/null 2>&1 || die "missing dependency: $1"; }
need curl
need jq

# ---------------------------------------------------------------------------
# env
# ---------------------------------------------------------------------------
load_env() {
  local f="${TAASFLOW_ENV_FILE:-$AGENT_ROOT/.env}"
  if [ -f "$f" ]; then
    set -a
    # shellcheck disable=SC1090
    . "$f"
    set +a
  fi
}
load_env

require_env() {
  local missing=()
  local v
  for v in "$@"; do
    [ -n "${!v:-}" ] || missing+=("$v")
  done
  if [ ${#missing[@]} -gt 0 ]; then
    die "missing required env: ${missing[*]} (set them in $AGENT_ROOT/.env — see .env.example)"
  fi
}

# ---------------------------------------------------------------------------
# time
# ---------------------------------------------------------------------------
# resolve_time <phrase> -> ISO8601 UTC (e.g. 2026-08-08T21:00:00Z)
# Accepts the phrases used in the build brief plus anything `date -d` groks.
resolve_time() {
  local phrase="${1:-}" spec
  case "$phrase" in
    ""|now)                       spec="now" ;;
    "yesterday 18:00 BRT")        spec="yesterday 18:00" ;;
    "today")                      spec="today 00:00" ;;
    "today 00:00 BRT")            spec="today 00:00" ;;
    *BRT)                         spec="${phrase% BRT}" ;;
    *)                            spec="$phrase" ;;
  esac
  # Interpret the wall-clock spec in BRT, print as UTC.
  TZ="$BRT_TZ" date -d "$spec" -u +%Y-%m-%dT%H:%M:%SZ \
    || die "cannot parse time: $phrase"
}

# resolve_day <phrase> -> YYYY-MM-DD in BRT
resolve_day() {
  local phrase="${1:-today}"
  case "$phrase" in
    today|"")   TZ="$BRT_TZ" date +%F ;;
    tomorrow)   TZ="$BRT_TZ" date -d tomorrow +%F ;;
    yesterday)  TZ="$BRT_TZ" date -d yesterday +%F ;;
    *)          TZ="$BRT_TZ" date -d "$phrase" +%F ;;
  esac
}

now_utc() { date -u +%Y-%m-%dT%H:%M:%SZ; }
now_brt() { TZ="$BRT_TZ" date +'%Y-%m-%d %H:%M %Z'; }
epoch_of() { date -d "$1" +%s; }

# ---------------------------------------------------------------------------
# http
# ---------------------------------------------------------------------------
# api_get <url> [header...] -> body on stdout; non-2xx is fatal unless SOFT_HTTP=1
http_json() {
  local method="$1" url="$2"; shift 2
  local body="" hdrs=() resp code
  if [ "${1:-}" = "--data" ]; then body="$2"; shift 2; fi
  while [ $# -gt 0 ]; do hdrs+=(-H "$1"); shift; done

  local args=(-sS --max-time "${HTTP_TIMEOUT:-45}" -w $'\n%{http_code}' -X "$method" "$url")
  [ ${#hdrs[@]} -gt 0 ] && args+=("${hdrs[@]}")
  if [ -n "$body" ]; then
    args+=(-H 'Content-Type: application/json' --data-binary "$body")
  fi

  resp="$(curl "${args[@]}")" || { warn "curl failed: $method $url"; return 1; }
  code="${resp##*$'\n'}"
  body="${resp%$'\n'*}"
  if [ "$code" -lt 200 ] || [ "$code" -ge 300 ]; then
    warn "HTTP $code from $url :: $(printf '%s' "$body" | head -c 400)"
    return 1
  fi
  printf '%s' "$body"
}

# retry <n> <cmd...>
retry() {
  local n="$1"; shift
  local i=1 delay=2
  while true; do
    if "$@"; then return 0; fi
    if [ "$i" -ge "$n" ]; then return 1; fi
    sleep "$delay"; delay=$((delay * 2)); i=$((i + 1))
  done
}

# ---------------------------------------------------------------------------
# json helpers
# ---------------------------------------------------------------------------
# ok_source <name> <json-array> -> {"ok":true,"count":N,"items":[...]}
ok_source() {
  jq -n --arg name "$1" --argjson items "${2:-[]}" \
    '{ok:true, source:$name, count:($items|length), items:$items}'
}
err_source() {
  jq -n --arg name "$1" --arg err "$2" \
    '{ok:false, source:$name, count:0, error:$err, items:[]}'
}

# strip HTML down to readable text (Teams/Outlook bodies)
html_to_text() {
  python3 -c '
import html,re,sys
t=sys.stdin.read()
t=re.sub(r"(?is)<(script|style).*?</\1>"," ",t)
t=re.sub(r"(?i)<br\s*/?>","\n",t)
t=re.sub(r"(?i)</p>","\n",t)
t=re.sub(r"(?s)<[^>]+>"," ",t)
t=html.unescape(t)
t=re.sub(r"[ \t\xa0]+"," ",t)
t=re.sub(r"\n\s*\n+","\n",t)
sys.stdout.write(t.strip())
'
}
