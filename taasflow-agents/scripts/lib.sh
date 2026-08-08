#!/usr/bin/env bash
# Shared helpers for all taasflow-agents scripts.
# Source this, do not execute it.

set -uo pipefail

AGENT_ROOT="${AGENT_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
STATE_DIR="$AGENT_ROOT/state"
LOG_DIR="$AGENT_ROOT/logs"
CONFIG_DIR="$AGENT_ROOT/config"
MOCK_DIR="$AGENT_ROOT/scripts/mock"

mkdir -p "$STATE_DIR" "$LOG_DIR"

# Load .env if present. Values may contain '=' and spaces; quotes are stripped.
if [[ -f "$AGENT_ROOT/.env" ]]; then
  while IFS= read -r line || [[ -n "$line" ]]; do
    [[ "$line" =~ ^[[:space:]]*# ]] && continue
    [[ "$line" =~ ^[[:space:]]*$ ]] && continue
    key="${line%%=*}"
    val="${line#*=}"
    key="$(echo "$key" | tr -d '[:space:]')"
    val="${val%\"}"; val="${val#\"}"
    val="${val%\'}"; val="${val#\'}"
    [[ -z "$key" ]] && continue
    export "$key=$val"
  done < "$AGENT_ROOT/.env"
fi

# MOCK_MODE=1 makes every collector read fixtures instead of hitting the network.
MOCK_MODE="${MOCK_MODE:-0}"
# DRY_RUN=1 makes every write (append_row, dm, Attio/Notion writes) a no-op that
# echoes what it would have done.
DRY_RUN="${DRY_RUN:-0}"

log() { printf '[%s] %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*" >&2; }
die() { log "FATAL: $*"; exit 1; }

require() {
  local missing=()
  for v in "$@"; do
    [[ -z "${!v:-}" ]] && missing+=("$v")
  done
  if (( ${#missing[@]} )); then
    die "missing required env vars: ${missing[*]} (set them in $AGENT_ROOT/.env)"
  fi
}

need_bin() {
  for b in "$@"; do
    command -v "$b" >/dev/null 2>&1 || die "required binary not found: $b"
  done
}

now_iso()  { date -u +%Y-%m-%dT%H:%M:%SZ; }
ago_iso()  { date -u -d "${1:-24 hours} ago" +%Y-%m-%dT%H:%M:%SZ 2>/dev/null \
             || date -u -v-24H +%Y-%m-%dT%H:%M:%SZ; }

# urlencode a string for use inside a query parameter value.
urlenc() {
  jq -rn --arg s "$1" '$s|@uri'
}

# ---------------------------------------------------------------------------
# Microsoft Graph token, cached on disk until 5 minutes before expiry.
# ---------------------------------------------------------------------------
TOKEN_CACHE="$STATE_DIR/.graph-token.json"

graph_token() {
  if [[ "$MOCK_MODE" == "1" ]]; then echo "MOCK-TOKEN"; return 0; fi

  if [[ -f "$TOKEN_CACHE" ]]; then
    local exp now
    exp="$(jq -r '.expires_at // 0' "$TOKEN_CACHE" 2>/dev/null || echo 0)"
    now="$(date -u +%s)"
    if (( exp > now + 300 )); then
      jq -r '.access_token' "$TOKEN_CACHE"
      return 0
    fi
  fi

  require TENANT_ID CLIENT_ID CLIENT_SECRET
  local resp token expires_in
  resp="$(curl -sS --max-time 30 -X POST \
    "https://login.microsoftonline.com/$TENANT_ID/oauth2/v2.0/token" \
    --data-urlencode "client_id=$CLIENT_ID" \
    --data-urlencode "client_secret=$CLIENT_SECRET" \
    --data-urlencode "scope=https://graph.microsoft.com/.default" \
    --data-urlencode "grant_type=client_credentials")" || die "token request failed"

  token="$(jq -r '.access_token // empty' <<<"$resp")"
  [[ -z "$token" ]] && die "no access_token in response: $(jq -c '{error,error_description}' <<<"$resp")"
  expires_in="$(jq -r '.expires_in // 3600' <<<"$resp")"

  jq -n --arg t "$token" --argjson e "$(( $(date -u +%s) + expires_in ))" \
     '{access_token:$t, expires_at:$e}' > "$TOKEN_CACHE"
  chmod 600 "$TOKEN_CACHE"
  echo "$token"
}

# graph_get <absolute-or-relative-graph-url>
# Relative paths are resolved against https://graph.microsoft.com/v1.0
graph_get() {
  local url="$1"
  [[ "$url" == http* ]] || url="https://graph.microsoft.com/v1.0$url"
  curl -sS --max-time 60 -H "Authorization: Bearer $(graph_token)" \
       -H "Accept: application/json" "$url"
}

# graph_get_all <url> — follows @odata.nextLink, emits a single JSON array of
# all `value` entries. Capped by GRAPH_MAX_PAGES (default 5) so a runaway
# mailbox cannot spin the run forever.
graph_get_all() {
  local url="$1" pages=0 max="${GRAPH_MAX_PAGES:-5}" acc='[]' resp
  while [[ -n "$url" && $pages -lt $max ]]; do
    resp="$(graph_get "$url")"
    if ! jq -e '.value' >/dev/null 2>&1 <<<"$resp"; then
      log "graph_get_all: unexpected response for $url: $(head -c 400 <<<"$resp")"
      break
    fi
    acc="$(jq -c --argjson a "$acc" '$a + .value' <<<"$resp")"
    url="$(jq -r '."@odata.nextLink" // empty' <<<"$resp")"
    pages=$((pages+1))
  done
  echo "$acc"
}

# graph_post <path> <json-body> — prints body, sets GRAPH_HTTP_STATUS.
GRAPH_HTTP_STATUS=0
graph_post() {
  local path="$1" body="$2" out code
  out="$(curl -sS --max-time 60 -w '\n%{http_code}' -X POST \
    -H "Authorization: Bearer $(graph_token)" \
    -H "Content-Type: application/json" \
    "https://graph.microsoft.com/v1.0$path" -d "$body")"
  code="$(tail -n1 <<<"$out")"
  GRAPH_HTTP_STATUS="$code"
  sed '$d' <<<"$out"
}

# ---------------------------------------------------------------------------
# Workbook path resolution.
# Application-permission tokens have no /me, so /me/... is rewritten to the
# drive of $JOHN_ID. WORKBOOK_DRIVE_PATH in .env overrides config entirely.
# ---------------------------------------------------------------------------
workbook_base() {
  local p
  p="${WORKBOOK_DRIVE_PATH:-$(jq -r '.workbook_path' "$CONFIG_DIR/raid-schema.json")}"
  if [[ "$p" == /me/* ]]; then
    require JOHN_ID
    p="/users/$JOHN_ID/${p#/me/}"
  fi
  echo "$p"
}

# ---------------------------------------------------------------------------
# Cursor + dedupe state
# ---------------------------------------------------------------------------
CURSOR_FILE="$STATE_DIR/raid-updater.cursor"
SEEN_FILE="$STATE_DIR/seen.hashes"

read_cursor() {
  if [[ -s "$CURSOR_FILE" ]]; then
    tr -d '[:space:]' < "$CURSOR_FILE"
  else
    ago_iso "24 hours"
  fi
}

write_cursor() { printf '%s\n' "${1:-$(now_iso)}" > "$CURSOR_FILE"; }

# normalize text for hashing: lowercase, strip punctuation, collapse whitespace,
# drop filler words so a reworded duplicate still collides.
normalize_text() {
  tr '[:upper:]' '[:lower:]' \
    | sed 's/[^a-z0-9 ]/ /g' \
    | tr -s ' ' '\n' \
    | grep -vxE '(the|a|an|and|or|but|to|of|for|in|on|at|by|we|i|you|it|is|are|was|were|be|been|can|could|would|should|will|shall|do|does|did|please|thanks|hi|hey|hello|just|really|maybe|probably|also|that|this|our|your|their|my)' \
    | sort -u \
    | tr '\n' ' ' \
    | sed 's/^ *//; s/ *$//'
}

item_hash() {
  # $1 = client, $2 = item text
  printf '%s|%s' "$(printf '%s' "${1:-unknown}" | tr '[:upper:]' '[:lower:]')" \
                 "$(printf '%s' "$2" | normalize_text)" \
    | sha256sum | cut -c1-40
}

# Rows we could not write (locked workbook, transient Graph errors) are parked
# here rather than dropped; the next run reports them in the digest.
park_row() {
  local table="$1" values="$2" reason="$3"
  local f="$STATE_DIR/pending-writes.json"
  [[ -f "$f" ]] || echo '[]' > "$f"
  jq -c --arg t "$table" --argjson v "$values" --arg r "$reason" --arg at "$(now_iso)" \
    '. + [{table:$t, values:$v, reason:$r, parked_at:$at}]' "$f" > "$f.tmp" && mv "$f.tmp" "$f"
}

seen_has() { [[ -f "$SEEN_FILE" ]] && grep -qxF "$1" "$SEEN_FILE"; }
seen_add() { touch "$SEEN_FILE"; grep -qxF "$1" "$SEEN_FILE" 2>/dev/null || echo "$1" >> "$SEEN_FILE"; }
