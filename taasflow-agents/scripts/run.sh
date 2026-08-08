#!/usr/bin/env bash
# Entry point for the nightly run and for the day-to-day subcommands.
#
#   ./scripts/run.sh raid-attio-sync          # the nightly reconcile
#   ./scripts/run.sh verify                   # preflight checks
#   ./scripts/run.sh digest                   # what needs your eyes
#   ./scripts/run.sh decide <pair-id> yes|no  # commits on the next run
#
# Extra flags pass straight through, e.g.
#   ./scripts/run.sh raid-attio-sync --live
#   ./scripts/run.sh raid-attio-sync --workbook /path/to/copy.xlsx --mock

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

PYTHON="${PYTHON:-python3}"
export PYTHONPATH="$ROOT:${PYTHONPATH:-}"

if [[ $# -eq 0 ]]; then
  set -- raid-attio-sync
fi

skill="$1"
shift || true

case "$skill" in
  raid-attio-sync|sync)
    exec "$PYTHON" -m raid_attio_sync sync "$@"
    ;;
  verify|digest|status|export|decide|decisions)
    exec "$PYTHON" -m raid_attio_sync "$skill" "$@"
    ;;
  *)
    echo "unknown skill or command: $skill" >&2
    echo "try: raid-attio-sync | verify | digest | status | export | decide | decisions" >&2
    exit 2
    ;;
esac
