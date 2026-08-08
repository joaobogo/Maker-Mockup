#!/usr/bin/env bash
# Install the nightly schedule: 02:00 UTC = 23:00 BRT.
# Idempotent — re-running replaces the existing entry rather than stacking it.

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MARKER="# raid-attio-sync (bot 5)"
LOG_DIR="${RAID_LOG_DIR:-$ROOT/logs}"
mkdir -p "$LOG_DIR"

LINE="0 2 * * *  cd $ROOT && ./scripts/sync-pull.sh && ./scripts/run.sh raid-attio-sync >> $LOG_DIR/nightly.log 2>&1  $MARKER"

current="$(crontab -l 2>/dev/null || true)"
cleaned="$(printf '%s\n' "$current" | grep -v -F "$MARKER" || true)"
printf '%s\n%s\n' "$cleaned" "$LINE" | sed '/^$/d' | crontab -

echo "installed:"
echo "  $LINE"
echo
echo "Logs: $LOG_DIR/nightly.log"
echo "Remove with: crontab -l | grep -v '$MARKER' | crontab -"
