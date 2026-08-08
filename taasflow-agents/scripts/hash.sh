#!/usr/bin/env bash
# hash.sh <client> <item text>       -> print the dedupe hash
# hash.sh --check <client> <item>    -> print "seen" or "new"
# hash.sh --add   <client> <item>    -> record it as seen
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
need_bin sha256sum

case "${1:-}" in
  --check) h="$(item_hash "${2:?client}" "${3:?item}")"; seen_has "$h" && echo "seen" || echo "new" ;;
  --add)   h="$(item_hash "${2:?client}" "${3:?item}")"; seen_add "$h"; echo "$h" ;;
  *)       item_hash "${1:?usage: hash.sh <client> <item>}" "${2:?usage: hash.sh <client> <item>}" ;;
esac
