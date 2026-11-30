#!/usr/bin/env bash
source "$(dirname "${BASH_SOURCE[0]}")/../lib/protocol_roots.sh"
#: role: hook
set -uo pipefail
REPO="$(cd "$PROTOCOL_REPO_ROOT" 2>/dev/null && pwd -P)" || exit 0
[ -n "$REPO" ] || exit 0

if [ -z "${CLAUDE_PUSH_TICKET:-}" ]; then
    exit 0
fi

if [ ! -t 0 ]; then
    IFS= read -r -d '' -t 2 _PAYLOAD || true
fi

source "$PROTOCOL_CORE_ROOT/tools/lib/main_tree_guard.sh"

PY_BIN="$REPO/.venv/bin/python"
[ -x "$PY_BIN" ] || PY_BIN=python3

FILE_PATH=''
if [ -n "${_PAYLOAD:-}" ]; then
    FILE_PATH="$("$PY_BIN" -c '
import json, sys
try:
    data = json.loads(sys.argv[1])
except Exception:
    sys.exit(0)
fp = data.get("tool_input", {}).get("file_path", "")
if isinstance(fp, str):
    sys.stdout.write(fp)
' "$_PAYLOAD" 2>/dev/null || true)"
fi

if REASON="$(main_tree_guard_reason "$REPO" "$FILE_PATH")"; then
    "$PY_BIN" -c '
import json, sys
print(json.dumps({
    "hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": sys.argv[1],
    }
}, ensure_ascii=False))
' "$REASON"
    exit 0
fi
exit 0
