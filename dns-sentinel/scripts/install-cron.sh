#!/usr/bin/env bash
#
# Install (or refresh) the */30 cron entry. Idempotent.
#
set -uo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MARK="# dns-sentinel"
LINE="*/30 * * * * cd $ROOT && ./scripts/dns-check.sh --quiet >> logs/dns.log 2>&1 $MARK"

current=$(crontab -l 2>/dev/null | grep -v "$MARK")
printf '%s\n%s\n' "$current" "$LINE" | grep -v '^$' | crontab -
echo "installed:"
crontab -l | grep "$MARK"
echo
echo "logs: $ROOT/logs/dns.log     (rotate with logrotate or: truncate -s 0 logs/dns.log)"
