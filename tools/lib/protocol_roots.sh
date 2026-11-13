#!/usr/bin/env bash
#: role: lib
# Keep protocol code pinned to its physical version; consumer data may live elsewhere.
PROTOCOL_CORE_ROOT="$(cd -P "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd -P)"
# Export the repo root only when the caller already did: an unset value lets each Python
# tool derive it the way protocol_roots.py does, instead of inheriting this script's guess.
_roots_exported="${PROTOCOL_REPO_ROOT+x}"
if [ -z "${PROTOCOL_REPO_ROOT:-}" ] && [ -f "$PROTOCOL_CORE_ROOT/.protocol-core" ]; then
    PROTOCOL_REPO_ROOT="$(git -C "$PWD" rev-parse --show-toplevel 2>/dev/null)" || {
        echo '不在任何 git repo 裡，協定不知道要服務哪個 repo' >&2
        exit 2
    }
else
    PROTOCOL_REPO_ROOT="${PROTOCOL_REPO_ROOT:-$PROTOCOL_CORE_ROOT}"
fi
export PROTOCOL_CORE_ROOT
[ -z "$_roots_exported" ] || export PROTOCOL_REPO_ROOT
unset _roots_exported

# Mounted code uses pinned companions; source checkouts use the supplied tree.
protocol_companion_root() {
    if [ -f "$PROTOCOL_CORE_ROOT/.protocol-core" ]; then
        printf '%s\n' "$PROTOCOL_CORE_ROOT"
    else
        printf '%s\n' "$1"
    fi
}
