#!/usr/bin/env bash
# brief-now.sh — pull + run in one shot. This is what cron calls, and what you
# call from your phone when you want the same brain on a live window.
#
#   scripts/brief-now.sh              pull, run, send
#   scripts/brief-now.sh --dry-run    pull, run, print
. "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/lib/common.sh"

"$AGENT_ROOT/scripts/brief-pull.sh"
exec "$AGENT_ROOT/scripts/run.sh" command-center "$@"
