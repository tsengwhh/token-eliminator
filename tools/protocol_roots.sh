#!/usr/bin/env bash
#: role: lib
# Keep protocol code pinned to its physical version; consumer data may live elsewhere.
PROTOCOL_CORE_ROOT="$(cd -P "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
# Export the repo root only when the caller already did: an unset value lets each Python
# tool derive it the way protocol_roots.py does, instead of inheriting this script's guess.
_roots_exported="${PROTOCOL_REPO_ROOT+x}"
PROTOCOL_REPO_ROOT="${PROTOCOL_REPO_ROOT:-$PROTOCOL_CORE_ROOT}"
export PROTOCOL_CORE_ROOT
[ -z "$_roots_exported" ] || export PROTOCOL_REPO_ROOT
unset _roots_exported
