#!/usr/bin/env bash
#: usage: ./.protocol/tools/trunk_verify.sh [--once | --watch [--interval N] [--for SECONDS]]
#: role: cli
set -uo pipefail
TOOLS_DIR="$(cd -P "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
exec python3 -u -S "$TOOLS_DIR/lib/trunk_verify.py" "$TOOLS_DIR/trunk_verify.sh" "$@"
