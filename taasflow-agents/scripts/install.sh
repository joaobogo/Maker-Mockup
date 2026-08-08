#!/usr/bin/env bash
# One-time VPS setup. Idempotent — safe to re-run.
#   ./scripts/install.sh            # deps + dirs + .env skeleton
#   ./scripts/install.sh --cron     # also install the crontab entry

set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

echo "== taasflow-agents install =="

if command -v apt-get >/dev/null 2>&1; then
  MISSING=()
  for b in curl jq; do command -v "$b" >/dev/null 2>&1 || MISSING+=("$b"); done
  if (( ${#MISSING[@]} )); then
    echo "-- installing: ${MISSING[*]}"
    sudo apt-get update -qq && sudo apt-get install -y "${MISSING[@]}"
  fi
fi
for b in curl jq sha256sum flock; do
  command -v "$b" >/dev/null 2>&1 || { echo "!! missing $b — install it and re-run"; exit 1; }
done
echo "-- deps ok"

if ! command -v claude >/dev/null 2>&1; then
  echo "-- installing claude code"
  npm install -g @anthropic-ai/claude-code
fi
echo "-- claude: $(claude --version 2>/dev/null | head -1)"

mkdir -p "$ROOT"/{state,logs}
touch "$ROOT/state/.gitkeep" "$ROOT/logs/.gitkeep"
chmod +x "$ROOT"/scripts/*.sh
echo "-- dirs + perms ok"

if [[ ! -f "$ROOT/.env" ]]; then
  cp "$ROOT/.env.example" "$ROOT/.env"
  chmod 600 "$ROOT/.env"
  echo "-- created .env from template — FILL IT IN before the first run"
else
  chmod 600 "$ROOT/.env"
  echo "-- .env already present"
fi

if [[ "${1:-}" == "--cron" ]]; then
  LINE="0 10,12,14,16,18,20 * * 1-5 cd $ROOT && ./scripts/run.sh raid-updater >> $ROOT/logs/cron.log 2>&1"
  if crontab -l 2>/dev/null | grep -qF "run.sh raid-updater"; then
    echo "-- cron entry already present, leaving it alone"
  else
    ( crontab -l 2>/dev/null; echo "$LINE" ) | crontab -
    echo "-- cron installed: $LINE"
  fi
fi

echo
echo "Next:"
echo "  1. edit $ROOT/.env"
echo "  2. ./scripts/preflight.sh"
echo "  3. MOCK_MODE=1 ./tests/run-tests.sh     # offline sanity check"
echo "  4. DRY_RUN=1 ./scripts/run.sh raid-updater"
echo "  5. ./scripts/install.sh --cron"
