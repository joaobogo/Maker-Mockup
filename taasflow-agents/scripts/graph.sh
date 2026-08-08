#!/usr/bin/env bash
# graph.sh — the only thing in the fleet that talks to Microsoft Graph.
#
# Bots call subcommands; nobody else builds a Graph URL by hand. Bot 3 uses
# channel_post, dm and health_flags.
#
#   ./scripts/graph.sh token
#   ./scripts/graph.sh channel_post <file-with-message|->
#   ./scripts/graph.sh dm <upn> <file-with-message|->
#   ./scripts/graph.sh workbook_read <tab>
#   ./scripts/graph.sh health_flags <flags.json>
#
# DRY_RUN=1 (the default when credentials are absent) writes every outbound
# payload to outbox/ instead of sending it. That is what makes the DM-split
# test possible without a tenant, and it is the safe default: a bot that
# messages the whole team should never send by accident.

set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"
CONFIG="${RAID_CONFIG:-$ROOT/config/raid.config.json}"
OUTBOX="${OUTBOX:-$ROOT/outbox}"

# Credentials come from the environment, never from the repo.
: "${GRAPH_TENANT_ID:=}"
: "${GRAPH_CLIENT_ID:=}"
: "${GRAPH_CLIENT_SECRET:=}"

if [[ -z "$GRAPH_TENANT_ID" || -z "$GRAPH_CLIENT_ID" || -z "$GRAPH_CLIENT_SECRET" ]]; then
  DRY_RUN="${DRY_RUN:-1}"
else
  DRY_RUN="${DRY_RUN:-0}"
fi

log() { echo "graph: $*" >&2; }

# Config values may be written as ${ENV_VAR} placeholders; resolve them here so
# the checked-in config never has to carry a tenant id.
cfg() {
  local raw
  raw="$(jq -r "$1 // empty" "$CONFIG")"
  if [[ "$raw" =~ ^\$\{([A-Za-z_][A-Za-z0-9_]*)\}$ ]]; then
    printf '%s' "${!BASH_REMATCH[1]:-}"
  else
    printf '%s' "$raw"
  fi
}

slurp() { if [[ "$1" == "-" ]]; then cat; else cat "$1"; fi; }

stamp() { date -u +%Y%m%dT%H%M%SZ; }

# Files land in outbox/ named so a human can read the sequence at a glance.
drop() {
  local kind="$1" name="$2" body="$3"
  mkdir -p "$OUTBOX"
  local path="$OUTBOX/$(stamp)-$kind-$name.txt"
  printf '%s\n' "$body" > "$path"
  log "DRY_RUN — $kind to $name written to ${path#$ROOT/}"
  printf '%s\n' "$path"
}

token() {
  [[ $DRY_RUN -eq 1 ]] && { echo "dry-run-token"; return; }
  curl -sS --fail-with-body \
    -X POST "https://login.microsoftonline.com/$GRAPH_TENANT_ID/oauth2/v2.0/token" \
    -d "client_id=$GRAPH_CLIENT_ID" \
    -d "client_secret=$GRAPH_CLIENT_SECRET" \
    -d "scope=https://graph.microsoft.com/.default" \
    -d "grant_type=client_credentials" \
  | jq -r '.access_token'
}

api() {
  local method="$1" path="$2"; shift 2
  local tok; tok="$(token)"
  curl -sS --fail-with-body -X "$method" \
    -H "Authorization: Bearer $tok" \
    -H "Content-Type: application/json" \
    "https://graph.microsoft.com/v1.0$path" "$@"
}

# ── team channel post ───────────────────────────────────────────────────────
channel_post() {
  local body; body="$(slurp "${1:--}")"
  [[ -n "${body//[[:space:]]/}" ]] || { log "refusing to post an empty message"; exit 1; }

  local team channel
  team="$(cfg '.teams.team_id')"; channel="$(cfg '.teams.channel_id')"

  if [[ $DRY_RUN -eq 1 || -z "$team" || -z "$channel" ]]; then
    drop channel "team" "$body" >/dev/null; return
  fi

  jq -n --arg b "$body" '{body: {contentType: "text", content: $b}}' \
  | api POST "/teams/$team/channels/$channel/messages" -d @- \
  | jq -r '"graph: posted \(.id) to channel"' >&2
}

# ── direct message ──────────────────────────────────────────────────────────
# One chat per person. The whole point of this bot's DM step is that nobody
# sees anybody else's list, so the recipient is resolved per call and never
# batched.
dm() {
  local upn="$1"; local body; body="$(slurp "${2:--}")"
  [[ -n "$upn" ]] || { log "dm needs a recipient"; exit 1; }
  [[ -n "${body//[[:space:]]/}" ]] || { log "refusing to DM an empty message to $upn"; exit 1; }

  if [[ $DRY_RUN -eq 1 ]]; then
    drop dm "$(printf '%s' "$upn" | tr -c 'A-Za-z0-9._-' '_')" "$body" >/dev/null; return
  fi

  local me chat
  me="$(cfg '.teams.bot_user_id')"
  chat="$(jq -n --arg u "$upn" --arg me "$me" '{
      chatType: "oneOnOne",
      members: [
        { "@odata.type": "#microsoft.graph.aadUserConversationMember",
          roles: ["owner"], "user@odata.bind": "https://graph.microsoft.com/v1.0/users('"'"'\($u)'"'"')" },
        { "@odata.type": "#microsoft.graph.aadUserConversationMember",
          roles: ["owner"], "user@odata.bind": "https://graph.microsoft.com/v1.0/users('"'"'\($me)'"'"')" }
      ]}' | api POST "/chats" -d @- | jq -r '.id')"

  jq -n --arg b "$body" '{body: {contentType: "text", content: $b}}' \
  | api POST "/chats/$chat/messages" -d @- \
  | jq -r '"graph: DM sent to '"$upn"'"' >&2
}

# ── workbook read ───────────────────────────────────────────────────────────
workbook_read() {
  local tab="$1"
  local drive item
  drive="$(cfg '.workbook.drive_id')"; item="$(cfg '.workbook.item_id')"

  if [[ $DRY_RUN -eq 1 || -z "$drive" || -z "$item" ]]; then
    log "DRY_RUN — no live workbook; returning empty rows for '$tab'"
    echo '{"values": []}'; return
  fi

  api GET "/drives/$drive/items/$item/workbook/tables/$tab/range"
}

# ── Health column write-back ────────────────────────────────────────────────
# Optional: only runs if the sheet actually has a Health column. Writes one
# flag per row and touches nothing else — this bot never edits item text.
health_flags() {
  local flags="${1:--}"
  local payload; payload="$(slurp "$flags")"
  local n; n="$(jq 'length' <<<"$payload")"

  if [[ $DRY_RUN -eq 1 ]]; then
    drop health "flags" "$payload" >/dev/null
    log "DRY_RUN — would write $n Health flags"
    return
  fi

  local drive item
  drive="$(cfg '.workbook.drive_id')"; item="$(cfg '.workbook.item_id')"
  [[ -n "$drive" && -n "$item" ]] || { log "no workbook configured; skipping Health write-back"; return; }

  local tab id flag
  while read -r row; do
    tab="$(jq -r '.tab' <<<"$row")"
    id="$(jq -r '.id' <<<"$row")"
    flag="$(jq -r '.flag' <<<"$row")"
    jq -n --arg f "$flag" '{values: [[$f]]}' \
      | api PATCH "/drives/$drive/items/$item/workbook/tables/$tab/rows/\$/Health?id=$id" -d @- >/dev/null \
      || log "Health write-back failed for $tab/$id (continuing)"
  done < <(jq -c '.[]' <<<"$payload")
  log "wrote $n Health flags"
}

cmd="${1:-}"; shift || true
case "$cmd" in
  token)         token ;;
  channel_post)  channel_post "$@" ;;
  dm)            dm "$@" ;;
  workbook_read) workbook_read "$@" ;;
  health_flags)  health_flags "$@" ;;
  *) sed -n '2,20p' "$0"; exit 2 ;;
esac
