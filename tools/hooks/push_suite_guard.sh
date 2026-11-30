#!/usr/bin/env bash
source "$(dirname "${BASH_SOURCE[0]}")/../lib/protocol_roots.sh"
#: role: hook
set -uo pipefail
cd "$PROTOCOL_REPO_ROOT" || exit 0

[ -n "${CLAUDE_PUSH_RUN:-}" ] || exit 0

PAYLOAD=''
if [ ! -t 0 ]; then
    IFS= read -r -d '' -t 2 PAYLOAD || true
fi
[ -n "$PAYLOAD" ] || exit 0

case "$PAYLOAD" in
    *pytest*) ;;
    *make*) ;;
    *integrate*) ;;
    *until*) ;;
    *while*) ;;
    *pgrep*) ;;
    *pkill*) ;;
    *) exit 0 ;;
esac

command -v python3 >/dev/null 2>&1 || exit 0
printf '%s' "$PAYLOAD" | timeout 5 python3 "$PROTOCOL_CORE_ROOT/tools/hooks/push_suite_guard.py" 2>/dev/null || exit 0
exit 0
