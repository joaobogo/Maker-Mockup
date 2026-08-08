#!/usr/bin/env bash
# install-cron.sh — put Bot 3 on the Monday schedule (idempotent).
#
#   ./scripts/install-cron.sh          # install or update the entry
#   ./scripts/install-cron.sh --show   # print what is currently installed
#   ./scripts/install-cron.sh --remove # take it off the schedule
#
# 11:00 UTC = 08:00 BRT. Brazil dropped daylight saving in 2019, so this one
# offset holds all year — no seasonal fixup needed. Cron itself runs in the
# host's timezone, so the entry is written in UTC and the host is expected to
# be UTC. Check `date -u` before trusting the hour.

set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"
MARKER="# taasflow:bot3-raid-review"

LINE="0 11 * * 1 cd $ROOT && ./scripts/raid-audit.sh && ./scripts/run.sh raid-review >> $ROOT/state/cron.log 2>&1 $MARKER"

current() { crontab -l 2>/dev/null || true; }

case "${1:-install}" in
  --show)
    current | grep -F "$MARKER" || echo "(bot 3 is not scheduled)"
    ;;
  --remove)
    current | grep -vF "$MARKER" | crontab -
    echo "removed bot 3 from the schedule"
    ;;
  install|"")
    # Rewrite rather than append, so running this twice cannot double-book the
    # bot and DM everyone their list twice on a Monday morning.
    { current | grep -vF "$MARKER"; echo "$LINE"; } | crontab -
    echo "scheduled: Mondays 11:00 UTC (08:00 BRT)"
    echo "$LINE"
    echo
    echo "Credentials must reach cron's environment — it does not read your shell profile."
    echo "Put GRAPH_TENANT_ID / GRAPH_CLIENT_ID / GRAPH_CLIENT_SECRET in the crontab"
    echo "itself or in a file the entry sources. Without them the bot stays in DRY_RUN"
    echo "and writes to outbox/ instead of sending — safe, but silent."
    ;;
  *)
    echo "usage: install-cron.sh [--show|--remove]" >&2; exit 2 ;;
esac
