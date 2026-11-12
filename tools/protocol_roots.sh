#!/usr/bin/env bash
#: role: lib
# Keep protocol code pinned to its physical version; consumer data may live elsewhere.
PROTOCOL_CORE_ROOT="$(cd -P "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
PROTOCOL_REPO_ROOT="${PROTOCOL_REPO_ROOT:-$PROTOCOL_CORE_ROOT}"
export PROTOCOL_CORE_ROOT PROTOCOL_REPO_ROOT
