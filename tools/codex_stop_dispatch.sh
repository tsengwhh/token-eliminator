#!/usr/bin/env bash
#: role: hook
# Keep the normal Codex Stop gate for resident sessions, but route one-shot
# PUSH sessions to their stage gate.
set -uo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
[ -z "${DECIDER_TURN_PROBE:-}" ] || : > "$DECIDER_TURN_PROBE" || true
if [ -n "${CLAUDE_PUSH_TICKET:-}" ]; then
    exec bash "$REPO/tools/push_stop_gate.sh"
fi
exec bash "$REPO/tools/stop_gate.sh"
