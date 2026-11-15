#!/usr/bin/env bash
source "$(dirname "${BASH_SOURCE[0]}")/lib/protocol_roots.sh"
#: usage: ./.protocol/tools/prune_push_sessions.sh [--apply] [--older-than N]
#: role: cli
# List (or, with --apply, delete) spent PUSH-leg transcripts. The logic is in
# prune_push_sessions.py; this is the name you type. Same split as
# close_ticket.sh: `test_the_wrapper_runs_the_module` pins that these two
# cannot drift apart.
set -uo pipefail
cd "$PROTOCOL_REPO_ROOT" || exit 1

PY=.venv/bin/python
[ -x "$PY" ] || PY=python3

exec "$PY" "$PROTOCOL_CORE_ROOT/tools/internal/prune_push_sessions.py" "$@"
