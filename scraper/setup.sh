#!/usr/bin/env bash
# One-command setup: venv, deps, browser, starter recipes file.
set -euo pipefail
cd "$(dirname "$0")"

PY=${PYTHON:-python3}
echo "→ virtualenv (.venv)"
[ -d .venv ] || "$PY" -m venv .venv
./.venv/bin/pip install --quiet --upgrade pip
echo "→ dependencies"
./.venv/bin/pip install --quiet -e .

if [ "${SKIP_BROWSER:-}" != "1" ]; then
  echo "→ chromium (skip with SKIP_BROWSER=1)"
  ./.venv/bin/pip install --quiet playwright
  ./.venv/bin/playwright install chromium || \
    echo "  ! chromium install failed — set SCRAPE_BROWSER_PATH to an existing Chrome binary"
fi

[ -f recipes.yml ] && echo "→ recipes.yml already there, leaving it alone" \
                   || ./.venv/bin/scrape init >/dev/null && echo "→ wrote recipes.yml"

./.venv/bin/scrape doctor || true
cat <<'MSG'

Ready. Activate with:   source .venv/bin/activate
Then:                   scrape run --dry-run
MSG
