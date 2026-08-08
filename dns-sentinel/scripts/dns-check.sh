#!/usr/bin/env bash
#
# Bot 6 — DNS / Domain Sentinel
#
# Every run: for each domain, compare live DNS against a stored baseline and
# alert Teams + Slack on any drift. Also checks TLS cert expiry and (weekly)
# registrar expiry. Deterministic, no API spend, no model in the loop.
#
# Usage:
#   dns-check.sh                 normal run (what cron calls)
#   dns-check.sh --dry-run       do everything, print alerts instead of posting
#   dns-check.sh --test          fire one test alert to both channels and exit
#   dns-check.sh --quiet         only log alerts and errors
#
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT" || exit 1

# shellcheck disable=SC1091
[ -f .env ] && [ -z "${DNS_SENTINEL_NO_ENV:-}" ] && { set -a; . ./.env; set +a; }

DOMAINS_FILE="${DOMAINS_FILE:-config/domains.txt}"
ZONE_AUDIT_FILE="${ZONE_AUDIT_FILE:-config/zone-audit.txt}"
STATE="${STATE:-state/dns}"
COOLDOWN_DIR="$STATE/.cooldown"

TLS_WARN_DAYS="${TLS_WARN_DAYS:-14}"
DOMAIN_WARN_DAYS="${DOMAIN_WARN_DAYS:-30}"
COOLDOWN_HOURS="${COOLDOWN_HOURS:-24}"
RDAP_DAY="${RDAP_DAY:-1}"
CURL_TIMEOUT="${CURL_TIMEOUT:-8}"

# Records tracked for every domain, and the wider set for zone-audit domains.
TYPES="${TYPES:-MX NS TXT A}"
AUDIT_TYPES="${AUDIT_TYPES:-MX NS TXT A AAAA SOA CAA}"
AUDIT_SUBDOMAINS="${AUDIT_SUBDOMAINS:-www mail autodiscover _dmarc}"
AUDIT_SUB_TYPES="${AUDIT_SUB_TYPES:-A CNAME TXT}"

DRY_RUN=0
QUIET=0
ALERTS=0
ERRORS=0

mkdir -p "$STATE" "$COOLDOWN_DIR" logs

# --------------------------------------------------------------------------
# logging
# --------------------------------------------------------------------------
now()  { date -u +%Y-%m-%dT%H:%M:%SZ; }
log()  { [ "$QUIET" = 1 ] && return 0; printf '%s  %s\n' "$(now)" "$*"; }
warn() { printf '%s  WARN %s\n' "$(now)" "$*" >&2; ERRORS=$((ERRORS + 1)); }

# --------------------------------------------------------------------------
# notification
# --------------------------------------------------------------------------

# post_teams <text>
# Classic O365 connectors take {"text": ...}. Power Automate "Workflows"
# webhooks (logic.azure.com / powerplatform.com) need an Adaptive Card.
post_teams() {
  [ -n "${TEAMS_WEBHOOK:-}" ] || return 0
  local body
  case "$TEAMS_WEBHOOK" in
    *logic.azure.com*|*powerplatform.com*|*azure-api.net*)
      body=$(jq -n --arg t "$1" '{
        type: "message",
        attachments: [{
          contentType: "application/vnd.microsoft.card.adaptive",
          content: {
            type: "AdaptiveCard",
            "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
            version: "1.4",
            body: [{ type: "TextBlock", text: $t, wrap: true }]
          }
        }]
      }') ;;
    *)
      body=$(jq -n --arg t "$1" '{text: $t}') ;;
  esac
  curl -sS --max-time "$CURL_TIMEOUT" -X POST "$TEAMS_WEBHOOK" \
       -H 'Content-Type: application/json' -d "$body" >/dev/null \
    || warn "Teams post failed"
}

# post_slack <text>
post_slack() {
  [ -n "${SLACK_TOKEN:-}" ] && [ -n "${SLACK_ALERT_CH:-}" ] || return 0
  local body resp
  body=$(jq -n --arg c "$SLACK_ALERT_CH" --arg t "$1" '{channel: $c, text: $t}')
  resp=$(curl -sS --max-time "$CURL_TIMEOUT" -X POST \
         https://slack.com/api/chat.postMessage \
         -H "Authorization: Bearer $SLACK_TOKEN" \
         -H 'Content-Type: application/json; charset=utf-8' -d "$body")
  [ "$(printf '%s' "$resp" | jq -r '.ok // false' 2>/dev/null)" = "true" ] \
    || warn "Slack post failed: $(printf '%s' "$resp" | head -c 200)"
}

# alert <domain> <severity> <message>
alert() {
  local d="$1" sev="$2" msg="$3" txt
  ALERTS=$((ALERTS + 1))
  case "$sev" in
    CRITICAL) txt="🚨 DNS SENTINEL — CRITICAL — $d: $msg" ;;
    HIGH)     txt="🔴 DNS SENTINEL — $d: $msg" ;;
    WARN)     txt="⚠️ DNS SENTINEL — $d: $msg" ;;
    *)        txt="✅ DNS SENTINEL — $d: $msg" ;;
  esac

  # test hook: capture instead of posting
  if [ -n "${DNS_SENTINEL_ALERT_SINK:-}" ]; then
    printf '%s|%s|%s\n' "$sev" "$d" "$msg" >>"$DNS_SENTINEL_ALERT_SINK"
    return 0
  fi
  if [ "$DRY_RUN" = 1 ]; then
    printf '%s  [DRY-RUN ALERT] %s\n' "$(now)" "$txt"
    return 0
  fi
  printf '%s  ALERT %s\n' "$(now)" "$txt"
  post_teams "$txt"
  post_slack "$txt"
}

# cooldown_ok <key> <hours> — true at most once per <hours> for that key.
# Used for expiry warnings, which have no baseline to suppress them and would
# otherwise fire on every 30-minute run.
cooldown_ok() {
  local key f age_limit
  key=$(printf '%s' "$1" | tr -c 'A-Za-z0-9._-' '_')
  f="$COOLDOWN_DIR/$key"
  age_limit=$(( ${2:-$COOLDOWN_HOURS} * 3600 ))
  if [ -f "$f" ]; then
    local mtime; mtime=$(stat -c %Y "$f" 2>/dev/null || echo 0)
    [ $(( $(date +%s) - mtime )) -lt "$age_limit" ] && return 1
  fi
  : >"$f"
  return 0
}

# --------------------------------------------------------------------------
# resolution
# --------------------------------------------------------------------------
type_num() {
  case "$1" in
    A) echo 1 ;; NS) echo 2 ;; CNAME) echo 5 ;; SOA) echo 6 ;;
    MX) echo 15 ;; TXT) echo 16 ;; AAAA) echo 28 ;; SRV) echo 33 ;;
    CAA) echo 257 ;; *) echo 0 ;;
  esac
}

# doh_raw <resolver-key> <name> <type> — raw DoH JSON on stdout, non-zero on failure
doh_raw() {
  local who="$1" name="$2" type="$3"

  # test hook: serve fixtures instead of the network
  if [ -n "${DNS_SENTINEL_FAKE_DIR:-}" ]; then
    local f="$DNS_SENTINEL_FAKE_DIR/$name.$type.json"
    [ "$who" = secondary ] && [ -f "$DNS_SENTINEL_FAKE_DIR/$name.$type.secondary.json" ] \
      && f="$DNS_SENTINEL_FAKE_DIR/$name.$type.secondary.json"
    [ -f "$f" ] || return 1
    cat "$f"
    return 0
  fi

  local url
  if [ "$who" = secondary ]; then
    url="https://cloudflare-dns.com/dns-query"
  else
    url="https://dns.google/resolve"
  fi
  # stderr suppressed: the caller logs a clean WARN line for any failure
  curl -sS --max-time "$CURL_TIMEOUT" -H 'accept: application/dns-json' \
       --get --data-urlencode "name=$name" --data-urlencode "type=$type" "$url" 2>/dev/null
}

# resolve <resolver-key> <name> <type>
# Prints a sorted JSON array of record data. Returns non-zero if the lookup
# itself failed — which is NOT the same as "no records", and must never be
# treated as one. A network blip must not page "email is down".
resolve() {
  local raw status
  raw=$(doh_raw "$1" "$2" "$3") || return 1
  [ -n "$raw" ] || return 1
  status=$(printf '%s' "$raw" | jq -r '.Status // "x"' 2>/dev/null) || return 1
  # 0 = NOERROR, 3 = NXDOMAIN (a legitimately empty answer)
  [ "$status" = 0 ] || [ "$status" = 3 ] || return 1
  printf '%s' "$raw" | jq -Sc --argjson t "$(type_num "$3")" \
    '[.Answer[]? | select(.type == $t) | .data] | sort' 2>/dev/null
}

# --------------------------------------------------------------------------
# drift detection
# --------------------------------------------------------------------------

# fix_line <domain> <type> <current> <baseline> — the actionable half of the alert
fix_line() {
  local d="$1" t="$2" cur="$3" base="$4" dashed
  dashed=$(printf '%s' "$d" | tr '.' '-')
  case "$t" in
    MX)
      if [ "$cur" = "[]" ]; then
        printf 'MX RECORDS GONE. Email is down. Fix: registrar → DNS → add MX. For M365: %s.mail.protection.outlook.com, priority 0. Was: %s' \
          "$dashed" "$base"
      else
        printf 'MX changed. Was %s → now %s. If unplanned, restore at the registrar now; mail retries mean most messages land once fixed.' "$base" "$cur"
      fi ;;
    NS)
      printf 'NAMESERVERS CHANGED. Was %s → now %s. If nobody on the team did this, treat as possible domain hijack: call registrar support and lock the account.' "$base" "$cur" ;;
    TXT)
      printf 'TXT changed (SPF/DMARC/verification live here). Was %s → now %s. Wrong SPF silently sends your mail to spam — check who edited the zone.' "$base" "$cur" ;;
    *)
      printf '%s changed. Was %s → now %s' "$t" "$base" "$cur" ;;
  esac
}

severity_for() {
  case "$1" in
    NS) echo CRITICAL ;;
    MX) [ "$2" = "[]" ] && echo CRITICAL || echo HIGH ;;
    TXT) echo HIGH ;;
    *) echo WARN ;;
  esac
}

# check_record <label> <query-name> <type>
# <label> is what shows in the alert (apex domain or "www.example.com").
check_record() {
  local label="$1" name="$2" t="$3"
  local cur base_f drift_f base confirm

  cur=$(resolve primary "$name" "$t")
  if [ $? -ne 0 ] || [ -z "$cur" ]; then
    warn "$label $t: lookup failed (resolver error) — skipping, not treating as empty"
    return 0
  fi

  base_f="$STATE/$name.$t.json"
  drift_f="$base_f.drift"

  if [ ! -f "$base_f" ]; then
    printf '%s\n' "$cur" >"$base_f"
    log "  seeded $label $t = $cur"
    return 0
  fi

  base=$(cat "$base_f")

  if [ "$cur" = "$base" ]; then
    if [ -f "$drift_f" ]; then
      rm -f "$drift_f"
      alert "$label" INFO "$t is back to the known-good baseline: $base"
    fi
    return 0
  fi

  # Drift. Confirm against a second, independent resolver before paging —
  # kills false positives from mid-propagation and single-resolver hiccups.
  confirm=$(resolve secondary "$name" "$t")
  if [ $? -ne 0 ] || [ -z "$confirm" ]; then
    warn "$label $t: drift seen but second resolver unreachable — holding"
    return 0
  fi
  if [ "$confirm" != "$cur" ]; then
    log "  $label $t: resolvers disagree (mid-propagation?) — holding"
    return 0
  fi

  # Alert once per distinct drift state, not once per run.
  if [ -f "$drift_f" ] && [ "$(cat "$drift_f")" = "$cur" ]; then
    log "  $label $t: drift already reported, awaiting accept"
    return 0
  fi

  printf '%s\n' "$cur" >"$drift_f"   # baseline stays until a human accepts
  alert "$label" "$(severity_for "$t" "$cur")" "$(fix_line "$label" "$t" "$cur" "$base")"
}

# --------------------------------------------------------------------------
# TLS + registrar expiry
# --------------------------------------------------------------------------
check_tls() {
  local d="$1" exp days
  [ -n "${DNS_SENTINEL_FAKE_DIR:-}" ] && return 0
  exp=$(echo | timeout 10 openssl s_client -servername "$d" -connect "$d:443" 2>/dev/null \
        | openssl x509 -noout -enddate 2>/dev/null | cut -d= -f2)
  [ -n "$exp" ] || return 0   # no TLS on 443 is not an error
  days=$(( ( $(date -d "$exp" +%s 2>/dev/null || echo 0) - $(date +%s) ) / 86400 ))
  # unparseable date -> absurd number; never page on a parsing bug
  { [ "$days" -gt 10000 ] || [ "$days" -lt -3650 ]; } && return 0
  if [ "$days" -lt 0 ]; then
    cooldown_ok "tls-$d" && alert "$d" CRITICAL "TLS CERT EXPIRED $(( -days )) days ago — the site is throwing browser warnings right now. Check the host's cert manager."
  elif [ "$days" -lt "$TLS_WARN_DAYS" ]; then
    cooldown_ok "tls-$d" && alert "$d" WARN "TLS cert expires in $days days ($exp). Usually auto-renew failed — check the host's cert manager."
  fi
}

check_registrar() {
  local d="$1" rdexp rdays
  [ -n "${DNS_SENTINEL_FAKE_DIR:-}" ] && return 0
  [ "$(date +%u)" = "$RDAP_DAY" ] || return 0
  cooldown_ok "rdap-$d" 20 || return 0     # at most one RDAP call per domain per day
  rdexp=$(curl -sS --max-time "$CURL_TIMEOUT" "https://rdap.org/domain/$d" 2>/dev/null \
          | jq -r '.events[]? | select(.eventAction=="expiration") | .eventDate' 2>/dev/null | head -1)
  [ -n "$rdexp" ] && [ "$rdexp" != null ] || { log "  $d: RDAP expiry unavailable"; return 0; }
  rdays=$(( ( $(date -d "$rdexp" +%s 2>/dev/null || echo 0) - $(date +%s) ) / 86400 ))
  { [ "$rdays" -gt 10000 ] || [ "$rdays" -lt -3650 ]; } && return 0
  if [ "$rdays" -lt 0 ]; then
    alert "$d" CRITICAL "DOMAIN REGISTRATION EXPIRED $(( -rdays )) days ago. Renew at the registrar immediately — it can still be inside the redemption window."
  elif [ "$rdays" -lt "$DOMAIN_WARN_DAYS" ]; then
    alert "$d" WARN "domain registration expires in $rdays days ($rdexp). Confirm auto-renew + card on file. Client domain? Invoice now, not on day 29."
  fi
}

# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------
read_list() {
  [ -f "$1" ] || return 0
  sed -e 's/#.*//' -e 's/[[:space:]]//g' "$1" | grep -v '^$'
}

case "${1:-}" in
  --dry-run) DRY_RUN=1 ;;
  --quiet)   QUIET=1 ;;
  --test)
    alert "sentinel-selftest" INFO "test alert — if you can read this, both channels are wired correctly ($(now))"
    exit 0 ;;
  "") ;;
  *) echo "usage: $0 [--dry-run|--quiet|--test]" >&2; exit 2 ;;
esac

command -v jq >/dev/null || { echo "jq is required" >&2; exit 3; }

DOMAINS=$(read_list "$DOMAINS_FILE")
[ -n "$DOMAINS" ] || { echo "no domains in $DOMAINS_FILE" >&2; exit 3; }
AUDIT=$(read_list "$ZONE_AUDIT_FILE")

log "run start — $(printf '%s\n' "$DOMAINS" | wc -l | tr -d ' ') domains$([ "$DRY_RUN" = 1 ] && echo ' (dry-run)')"

for d in $DOMAINS; do
  log "$d"
  types="$TYPES"
  printf '%s\n' "$AUDIT" | grep -qx "$d" && types="$AUDIT_TYPES"
  for t in $types; do
    check_record "$d" "$d" "$t"
  done

  # zone-audit domains: also watch the subdomains that break mail and logins
  if printf '%s\n' "$AUDIT" | grep -qx "$d"; then
    for sub in $AUDIT_SUBDOMAINS; do
      for t in $AUDIT_SUB_TYPES; do
        check_record "$sub.$d" "$sub.$d" "$t"
      done
    done
  fi

  check_tls "$d"
  check_registrar "$d"
done

log "run done — $ALERTS alert(s), $ERRORS warning(s)"
[ "$ERRORS" -gt 0 ] && exit 1
exit 0
