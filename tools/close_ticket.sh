#!/usr/bin/env bash
source "$(dirname "${BASH_SOURCE[0]}")/lib/protocol_roots.sh"
#: usage: ./.protocol/tools/close_ticket.sh <票檔>
#: role: cli
# Close one ticket. The logic is in close_ticket.py; this is the name you type.
#
# `session-workflow/issues/71` specified this entry point, and it stays a shell
# file for the same reason the rest of tools/ does: every other thing a session is
# told to run is `./tools/<name>.sh`, and an entry point that does not answer to
# the name in the ticket is a paper cut on every use.
#
# The work is text editing plus reusing `check_queue.py`'s header parser, which is
# Python work -- so the split is deliberate rather than a wrapper for its own sake.
# `test_the_wrapper_runs_the_module` pins that these two cannot drift apart.
set -uo pipefail
cd "$PROTOCOL_REPO_ROOT" || exit 1

PY=.venv/bin/python
[ -x "$PY" ] || PY=python3

exec "$PY" "$PROTOCOL_CORE_ROOT/tools/lib/close_ticket.py" "$@"
