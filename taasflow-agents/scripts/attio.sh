#!/usr/bin/env bash
# Attio activity logging for headless runs.
#
# The normal path uses the Attio connector inside a Claude session. This script
# is the fallback for a bare cron box. Auth: export ATTIO_API_KEY.
#
# Usage:
#   ./scripts/attio.sh whoami
#   ./scripts/attio.sh find_person <email>
#   ./scripts/attio.sh log_activity <email> <title> <content>

set -euo pipefail

API="https://api.attio.com/v2"
CMD="${1:-}"
shift || true

need_key() {
  if [[ -z "${ATTIO_API_KEY:-}" ]]; then
    echo "ATTIO_API_KEY is not set. See README 'Wiring Attio'." >&2
    exit 1
  fi
}

api() {
  local method="$1" path="$2" body="${3:-}"
  local args=(-sS -X "$method" -H "Authorization: Bearer $ATTIO_API_KEY")
  if [[ -n "$body" ]]; then
    args+=(-H "Content-Type: application/json" -d "$body")
  fi
  curl "${args[@]}" "$API$path"
}

find_person_id() {
  local email="$1"
  local payload
  payload="$(jq -n --arg e "$email" \
    '{filter: {email_addresses: {email_address: {"$eq": $e}}}, limit: 1}')"
  api POST "/objects/people/records/query" "$payload" | jq -r '.data[0].id.record_id // empty'
}

case "$CMD" in
  whoami)
    need_key
    api GET "/self" | jq '{workspace: .data.workspace_name, actor: .data.actor.type, error: .error}'
    ;;

  find_person)
    need_key
    EMAIL="${1:?email required}"
    ID="$(find_person_id "$EMAIL")"
    if [[ -z "$ID" ]]; then
      echo "not_found" >&2
      exit 3
    fi
    echo "$ID"
    ;;

  log_activity)
    need_key
    EMAIL="${1:?email required}"
    TITLE="${2:?title required}"
    CONTENT="${3:?content required}"

    ID="$(find_person_id "$EMAIL")"
    if [[ -z "$ID" ]]; then
      # Deliberately not creating the person: this bot logs activity, it does
      # not seed the CRM. A missing record is reported, not papered over.
      echo "no Attio record for $EMAIL — skipped logging" >&2
      exit 3
    fi

    PAYLOAD="$(jq -n --arg id "$ID" --arg t "$TITLE" --arg c "$CONTENT" \
      '{data: {parent_object: "people", parent_record_id: $id, title: $t,
               format: "plaintext", content: $c}}')"
    api POST "/notes" "$PAYLOAD" | jq '{note_id: .data.id.note_id, error: .error}'
    ;;

  *)
    echo "unknown command: ${CMD:-<none>}" >&2
    sed -n '2,12p' "$0" >&2
    exit 2
    ;;
esac
