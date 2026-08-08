#!/usr/bin/env bash
# Refresh the agent repo before a scheduled run, and take a dated backup of the
# workbook. Never fails the run on a network hiccup -- a stale checkout still
# syncs correctly, and a skipped backup is reported rather than fatal.

set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

log() { printf '[sync-pull] %s\n' "$*"; }

# --- repo ------------------------------------------------------------------
if [[ -d .git ]]; then
  branch="$(git rev-parse --abbrev-ref HEAD 2>/dev/null || echo '')"
  if [[ -n "$(git status --porcelain 2>/dev/null)" ]]; then
    log "working tree dirty — skipping pull"
  elif [[ -n "$branch" ]]; then
    for attempt in 1 2 3 4; do
      if git pull --ff-only origin "$branch" >/dev/null 2>&1; then
        log "pulled origin/$branch"
        break
      fi
      if [[ $attempt -eq 4 ]]; then
        log "pull failed after 4 attempts — continuing with the current checkout"
      else
        sleep $((2 ** attempt))
      fi
    done
  fi
fi

# --- workbook backup -------------------------------------------------------
workbook="$("${PYTHON:-python3}" - <<'PY' 2>/dev/null || true
import sys
sys.path.insert(0, ".")
from raid_attio_sync.config import Config
print(Config.load().workbook_path)
PY
)"

if [[ -n "${workbook:-}" && -f "$workbook" ]]; then
  backup_dir="${RAID_BACKUP_DIR:-$ROOT/backups}"
  mkdir -p "$backup_dir"
  stamp="$(date -u +%Y%m%dT%H%M%SZ)"
  cp -p "$workbook" "$backup_dir/$(basename "${workbook%.*}").$stamp.xlsx"
  log "backed up workbook -> $backup_dir"
  # keep the last 14
  ls -1t "$backup_dir"/*.xlsx 2>/dev/null | tail -n +15 | xargs -r rm -f
else
  log "workbook not found (${workbook:-unset}) — no backup taken"
fi

exit 0
