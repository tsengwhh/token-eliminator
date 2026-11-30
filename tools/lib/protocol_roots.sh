#!/usr/bin/env bash
#: role: lib
PROTOCOL_CORE_ROOT="$(cd -P "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd -P)"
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

protocol_companion_root() {
    if [ -f "$PROTOCOL_CORE_ROOT/.protocol-core" ]; then
        printf '%s\n' "$PROTOCOL_CORE_ROOT"
    else
        printf '%s\n' "$1"
    fi
}
