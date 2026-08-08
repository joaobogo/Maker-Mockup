#!/usr/bin/env bash
# Raw Microsoft Graph fallback for headless runs.
#
# The normal path uses the Microsoft 365 connector inside a Claude session and
# needs none of this. Use this script only where that connector is unavailable
# (a bare cron box), which costs you an Azure app registration — see README
# "Wiring the RAID".
#
# Auth: export GRAPH_TOKEN (a bearer token with Mail.ReadWrite and, for the
# workbook commands, Files.ReadWrite). Deliberately NOT Mail.Send.
#
# Usage:
#   ./scripts/graph.sh token_check
#   ./scripts/graph.sh thread_with <email> [limit]
#   ./scripts/graph.sh ensure_folder <folder-name>
#   ./scripts/graph.sh create_draft <folder-id> <to-email> <subject> <body>
#   ./scripts/graph.sh reply_draft <message-id>
#   ./scripts/graph.sh table_rows <drive-id> <item-id> <table>
#   ./scripts/graph.sh update_cell <drive-id> <item-id> <sheet> <cell> <value>

set -euo pipefail

GRAPH="https://graph.microsoft.com/v1.0"
CMD="${1:-}"
shift || true

# Belt and braces: this bot must never be the thing that sends mail.
case "$CMD" in
  send|send_mail|sendMail|forward|reply_send|send_draft)
    echo "REFUSED: this bot drafts only. Sending is out of scope by design." >&2
    exit 64
    ;;
esac

need_token() {
  if [[ -z "${GRAPH_TOKEN:-}" ]]; then
    echo "GRAPH_TOKEN is not set. See README 'Wiring the RAID'." >&2
    exit 1
  fi
}

api() {
  local method="$1" path="$2" body="${3:-}"
  local args=(-sS -X "$method" -H "Authorization: Bearer $GRAPH_TOKEN")
  if [[ -n "$body" ]]; then
    args+=(-H "Content-Type: application/json" -d "$body")
  fi
  curl "${args[@]}" "$GRAPH$path"
}

urlencode() { python3 -c 'import sys,urllib.parse; print(urllib.parse.quote(sys.argv[1], safe=""))' "$1"; }

case "$CMD" in
  token_check)
    need_token
    api GET "/me?\$select=displayName,mail" | jq -r '.displayName // .error.message'
    ;;

  thread_with)
    need_token
    EMAIL="${1:?email required}"
    LIMIT="${2:-10}"
    # Both directions: anything they sent us, anything we sent them.
    FILTER="from/emailAddress/address eq '$EMAIL' or toRecipients/any(r: r/emailAddress/address eq '$EMAIL')"
    api GET "/me/messages?\$filter=$(urlencode "$FILTER")&\$top=$LIMIT&\$orderby=receivedDateTime desc&\$select=id,conversationId,subject,from,toRecipients,receivedDateTime,sentDateTime,bodyPreview,isDraft" \
      | jq '{count: (.value | length), messages: [.value[] | {id, conversationId, subject, from: .from.emailAddress.address, received: .receivedDateTime, preview: .bodyPreview, isDraft}]}'
    ;;

  ensure_folder)
    need_token
    NAME="${1:?folder name required}"
    EXISTING="$(api GET "/me/mailFolders/drafts/childFolders?\$filter=displayName eq '$NAME'" | jq -r '.value[0].id // empty')"
    if [[ -n "$EXISTING" ]]; then
      echo "$EXISTING"
    else
      api POST "/me/mailFolders/drafts/childFolders" "$(jq -n --arg n "$NAME" '{displayName:$n}')" \
        | jq -r '.id // .error.message'
    fi
    ;;

  create_draft)
    need_token
    FOLDER_ID="${1:?folder id required}"
    TO="${2:?recipient required}"
    SUBJECT="${3:?subject required}"
    BODY="${4:?body required}"
    PAYLOAD="$(jq -n --arg s "$SUBJECT" --arg b "$BODY" --arg t "$TO" \
      '{subject:$s, body:{contentType:"Text", content:$b}, toRecipients:[{emailAddress:{address:$t}}]}')"
    api POST "/me/mailFolders/$FOLDER_ID/messages" "$PAYLOAD" \
      | jq '{id, webLink, error: .error.message}'
    ;;

  reply_draft)
    need_token
    MSG_ID="${1:?message id required}"
    # createReply builds the draft in-thread; it does not send.
    api POST "/me/messages/$MSG_ID/createReply" "" | jq '{id, webLink, error: .error.message}'
    ;;

  table_rows)
    need_token
    DRIVE="${1:?drive id required}"; ITEM="${2:?item id required}"; TABLE="${3:-tblCRM}"
    api GET "/drives/$DRIVE/items/$ITEM/workbook/tables/$TABLE/rows" \
      | jq '{count: (.value | length), rows: [.value[].values[0]], error: .error.message}'
    ;;

  update_cell)
    need_token
    DRIVE="${1:?drive id required}"; ITEM="${2:?item id required}"
    SHEET="${3:?sheet required}"; CELL="${4:?cell required}"; VALUE="${5:?value required}"
    PAYLOAD="$(jq -n --arg v "$VALUE" '{values: [[$v]]}')"
    api PATCH "/drives/$DRIVE/items/$ITEM/workbook/worksheets/$SHEET/range(address='$CELL')" "$PAYLOAD" \
      | jq '{address, error: .error.message}'
    ;;

  *)
    echo "unknown command: ${CMD:-<none>}" >&2
    sed -n '2,20p' "$0" >&2
    exit 2
    ;;
esac
