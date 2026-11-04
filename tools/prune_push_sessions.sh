#!/usr/bin/env bash
#: usage: ./tools/prune_push_sessions.sh [--apply] [--older-than N]
#: role: cli
# List (or, with --apply, delete) spent PUSH-leg transcripts. The logic is in
# prune_push_sessions.py; this is the name you type. Same split as
# close_ticket.sh: `test_the_wrapper_runs_the_module` pins that these two
# cannot drift apart.
set -uo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.." || exit 1

PY=.venv/bin/python
[ -x "$PY" ] || PY=python3

exec "$PY" tools/prune_push_sessions.py "$@"
