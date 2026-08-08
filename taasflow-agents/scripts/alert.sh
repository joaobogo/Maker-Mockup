#!/usr/bin/env bash
# Failure alert. Tries a Teams DM; always writes to logs/alerts.log so a
# failure is never silent even when Graph itself is what broke.

source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

msg="${*:-unspecified failure}"
line="$(now_iso) ALERT $msg"
echo "$line" >> "$LOG_DIR/alerts.log"
echo "$line" >&2

if [[ -n "${ALERT_WEBHOOK:-}" ]]; then
  curl -sS --max-time 20 -X POST "$ALERT_WEBHOOK" \
    -H "Content-Type: application/json" \
    -d "$(jq -cn --arg t "⚠️ taasflow-agents: $msg" '{text:$t}')" >/dev/null 2>&1 || true
fi

"$(dirname "${BASH_SOURCE[0]}")/graph.sh" dm "⚠️ taasflow-agents: $msg" >/dev/null 2>&1 || true
