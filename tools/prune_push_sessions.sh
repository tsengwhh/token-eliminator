#!/usr/bin/env bash
source "$(dirname "${BASH_SOURCE[0]}")/lib/protocol_roots.sh"
#: usage: ./.protocol/tools/prune_push_sessions.sh [--apply] [--older-than N]
#: role: cli
set -uo pipefail
cd "$PROTOCOL_REPO_ROOT" || exit 1

PY=.venv/bin/python
[ -x "$PY" ] || PY=python3

exec "$PY" "$PROTOCOL_CORE_ROOT/tools/internal/prune_push_sessions.py" "$@"
