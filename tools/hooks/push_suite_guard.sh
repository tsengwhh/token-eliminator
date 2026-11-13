#!/usr/bin/env bash
source "$(dirname "${BASH_SOURCE[0]}")/../lib/protocol_roots.sh"
#: role: hook
# PreToolUse/Bash hook: refuse the whole suite in a PUSH leg (`issues/440`).
#
# Own entry rather than a rule inside `pipeline_guard.sh`: see the docstring of
# `push_suite_guard.py`. Same cost argument as its neighbour -- this fires on every
# Bash call, so cheap exits come before python3 is spawned. The words below
# (pytest, make, integrate) are asserted by a test to stay in this file
# (`two-clients/issues/06`). Everything fails open.
set -uo pipefail
cd "$PROTOCOL_REPO_ROOT" || exit 0

# Not a PUSH leg: nothing to judge.
[ -n "${CLAUDE_PUSH_RUN:-}" ] || exit 0

PAYLOAD=''
if [ ! -t 0 ]; then
    IFS= read -r -d '' -t 2 PAYLOAD || true
fi
[ -n "$PAYLOAD" ] || exit 0

# Substring prefilter; position is judged by the Python side.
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
