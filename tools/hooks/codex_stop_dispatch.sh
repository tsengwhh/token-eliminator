#!/usr/bin/env bash
source "$(dirname "${BASH_SOURCE[0]}")/../lib/protocol_roots.sh"
#: role: hook
set -uo pipefail
REPO="$PROTOCOL_REPO_ROOT"
[ -z "${DECIDER_TURN_PROBE:-}" ] || : > "$DECIDER_TURN_PROBE" || true
if [ -n "${CLAUDE_PUSH_TICKET:-}" ]; then
    exec bash "$PROTOCOL_CORE_ROOT/tools/hooks/push_stop_gate.sh"
fi
exec bash "$PROTOCOL_CORE_ROOT/tools/hooks/stop_gate.sh"
