#!/usr/bin/env bash
source "$(dirname "${BASH_SOURCE[0]}")/../lib/protocol_roots.sh"
#: role: hook
set -uo pipefail
[ "${SESSION_ROLE:-}" = remote ] || exit 0

PAYLOAD=''
if [ ! -t 0 ]; then
    IFS= read -r -d '' -t 2 PAYLOAD || true
fi
[ -n "$PAYLOAD" ] || exit 0
command -v python3 >/dev/null 2>&1 || exit 0
printf '%s' "$PAYLOAD" | timeout 5 python3 "$PROTOCOL_CORE_ROOT/tools/hooks/remote_guard.py" 2>/dev/null || exit 0
exit 0
