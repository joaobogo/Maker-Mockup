#!/usr/bin/env bash
# One-shot readiness check. Run this before the first real cron tick.
#   ./scripts/preflight.sh
# Exit 0 = ready. Exit 1 = something listed below must be fixed first.

source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
need_bin curl jq sha256sum flock

fail=0
ok()   { printf '  \033[32m✓\033[0m %s\n' "$*"; }
bad()  { printf '  \033[31m✗\033[0m %s\n' "$*"; fail=1; }
warn() { printf '  \033[33m!\033[0m %s\n' "$*"; }

echo "taasflow-agents preflight  ($(now_iso))"
echo
echo "Environment"
for v in TENANT_ID CLIENT_ID CLIENT_SECRET JOHN_ID; do
  [[ -n "${!v:-}" ]] && ok "$v set" || bad "$v missing (.env)"
done
for v in ATTIO_API_KEY NOTION_TOKEN; do
  [[ -n "${!v:-}" ]] && ok "$v set" || warn "$v missing — that source will return []"
done
[[ -n "${JOHN_DM_CHAT_ID:-}" ]] && ok "JOHN_DM_CHAT_ID set" \
  || warn "JOHN_DM_CHAT_ID unset — will look for a Teams chat titled '${DM_CHAT_TOPIC:-RAID Updater}'"

echo
echo "Config"
jq -e '.' "$CONFIG_DIR/raid-schema.json" >/dev/null 2>&1 && ok "raid-schema.json parses" || bad "raid-schema.json is not valid JSON"
jq -e '.' "$CONFIG_DIR/clients.json"     >/dev/null 2>&1 && ok "clients.json parses"     || bad "clients.json is not valid JSON"

# Every mapped field must point at a real column, or rows land in wrong columns.
bad_map="$(jq -r '.tables | to_entries[] | .key as $t | .value
  | (.map // {}) | keys[] as $c | select((.[$c]) != null) | ""' "$CONFIG_DIR/raid-schema.json" 2>/dev/null)"
miss="$(jq -r '.tables | to_entries[] | .key as $t | .value as $T
  | (($T.map // {}) | keys) + (($T.defaults // {}) | keys)
  | map(select(. as $c | ($T.columns | index($c)) == null))
  | map("\($t): mapped column \(.) is not in columns[]") | .[]' "$CONFIG_DIR/raid-schema.json")"
if [[ -n "$miss" ]]; then while IFS= read -r l; do bad "$l"; done <<<"$miss"; else ok "schema map/defaults reference real columns"; fi

echo
echo "State"
[[ -d "$STATE_DIR" ]] && ok "state/ exists" || bad "state/ missing"
[[ -w "$STATE_DIR" ]] && ok "state/ writable" || bad "state/ not writable"
[[ -f "$SEEN_FILE" ]] && ok "seen.hashes present ($(wc -l < "$SEEN_FILE" | tr -d ' ') hashes)" \
  || warn "seen.hashes absent — first run will treat everything as new"
ok "cursor = $(read_cursor)"

echo
echo "Connectivity"
if [[ "$MOCK_MODE" == "1" ]]; then
  warn "MOCK_MODE=1 — skipping live API checks"
else
  # Every live check runs in a subshell: these helpers `die` on missing config,
  # and preflight's whole job is to report all the problems, not stop at the first.
  if ( graph_token >/dev/null 2>&1 ); then ok "Graph token acquired"
  else bad "Graph token failed — check tenant/client/secret and admin consent"; fi

  chk="$("$AGENT_ROOT/scripts/graph.sh" check 2>/dev/null || echo '{}')"
  if [[ "$(jq -r '.ok // false' <<<"$chk")" == "true" ]]; then
    ok "workbook + all tables reachable, columns match schema"
  elif [[ "$(jq -r 'has("problems")' <<<"$chk" 2>/dev/null)" == "true" ]]; then
    while IFS= read -r p; do [[ -n "$p" ]] && bad "$p"; done < <(jq -r '.problems[]? // empty' <<<"$chk")
  else
    bad "workbook unreachable — check WORKBOOK_DRIVE_PATH / workbook_path ($( (workbook_base) 2>/dev/null || echo 'unresolvable: JOHN_ID unset'))"
  fi
  a="$("$AGENT_ROOT/scripts/attio.sh" check 2>/dev/null || echo '{}')"
  [[ "$(jq -r '.ok // false' <<<"$a")" == "true" ]] && ok "Attio auth ok" || warn "Attio check failed: $(jq -r '.detail // "?"' <<<"$a")"
  n="$("$AGENT_ROOT/scripts/notion.sh" check 2>/dev/null || echo '{}')"
  [[ "$(jq -r '.ok // false' <<<"$n")" == "true" ]] && ok "Notion auth ok" || warn "Notion check failed: $(jq -r '.detail // "?"' <<<"$n")"
fi

echo
echo "Runner"
command -v claude >/dev/null 2>&1 && ok "claude CLI: $(claude --version 2>/dev/null | head -1)" \
  || bad "claude CLI missing — npm install -g @anthropic-ai/claude-code"
[[ -f "$AGENT_ROOT/.claude/skills/raid-updater/SKILL.md" ]] && ok "SKILL.md present" || bad "SKILL.md missing"

echo
if (( fail )); then echo "NOT READY — fix the ✗ items above."; exit 1; fi
echo "READY. Next: DRY_RUN=1 ./scripts/run.sh raid-updater"
