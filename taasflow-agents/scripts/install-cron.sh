#!/usr/bin/env bash
# install-cron.sh — schedule the weekday 07:30 BRT run.
# 10:30 UTC = 07:30 BRT (Brazil has had no DST since 2019).
# Uses cron if present, otherwise prints the systemd timer to install.
. "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/lib/common.sh"

LINE="30 10 * * 1-5 cd $AGENT_ROOT && ./scripts/brief-now.sh >> $AGENT_ROOT/logs/cron.log 2>&1"
MARK="# taasflow:command-center"

if command -v crontab >/dev/null 2>&1; then
  tmp="$(mktemp)"
  crontab -l 2>/dev/null | grep -v "$MARK" | grep -v 'taasflow-agents' >"$tmp" || true
  printf '%s\n%s\n' "$MARK" "$LINE" >>"$tmp"
  crontab "$tmp"; rm -f "$tmp"
  log "installed:"; crontab -l | grep -A1 "$MARK" >&2
  log "note: cron runs with a bare environment — .env is loaded by the scripts, but"
  log "      make sure PATH reaches curl/jq/python3 (add PATH= at the top of crontab if not)."
else
  warn "no crontab on this host — install the systemd timer instead:"
  cat <<EOF

  sudo cp $AGENT_ROOT/deploy/taasflow-brief.service /etc/systemd/system/
  sudo cp $AGENT_ROOT/deploy/taasflow-brief.timer   /etc/systemd/system/
  sudo sed -i 's#@AGENT_ROOT@#$AGENT_ROOT#; s#@USER@#$(id -un)#' /etc/systemd/system/taasflow-brief.*
  sudo systemctl daemon-reload
  sudo systemctl enable --now taasflow-brief.timer
  systemctl list-timers taasflow-brief.timer

EOF
fi
