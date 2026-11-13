#!/usr/bin/env bash
source "$(dirname "${BASH_SOURCE[0]}")/../lib/protocol_roots.sh"
#: role: hook
# PreToolUse/Bash hook: drop the commands that cannot contain a kill, cheaply.
#
# This wrapper exists for one measured reason (`session-workflow/issues/06`):
# PreToolUse on Bash fires on *every* bash command, and on this machine
# `python3 -c 'import json,shlex,os,re'` costs ~28 ms while this filter costs
# ~2.3 ms. The harness's own `if: "Bash(kill *)"` would cost nothing at all, but
# it is a *prefix* match -- `echo x && kill 45030` would sail past it, and a
# guard that mostly works is worse than none, because people come to rely on it.
#
# Everything here fails open, and it stays that way: a broken guard must not stop
# the agent from running commands. The evidence that it ran is the log written by
# kill_guard.py; this wrapper is silent by design when there is nothing to check.
set -uo pipefail
cd "$PROTOCOL_REPO_ROOT" || exit 0

# Bounded read: a hook that blocks on stdin blocks every single Bash call.
# `read -d ''` is a builtin, so the common path forks nothing at all -- the
# `$(timeout 2 cat)` version this replaced cost two extra processes on every
# single Bash command, and this hook's whole justification is that it is cheap.
PAYLOAD=''
if [ ! -t 0 ]; then
    IFS= read -r -d '' -t 2 PAYLOAD || true
fi
[ -n "$PAYLOAD" ] || exit 0

# Substring, not a word match: over-triggering costs 28 ms and under-triggering
# costs a session. It is also what carries `pkill`/`killall` through -- a word
# match would drop `pkill -f claude` here, before the rule that denies it
# (`issues/21`) ever runs, and this file would be switching off a guard it looks
# like it is only speeding up. `pgrep -f` on its own has no `kill` in it and is
# dropped, which is correct: looking is allowed, only feeding a kill is not.
# `app.db` joins the filter for `two-clients/issues/06`: the guard now also
# refuses writes to the production database, and this early exit would have
# dropped every one of those commands before the rule ever ran -- green in the
# unit tests, absent in production. Substring again, and the cost argument still
# holds: commands naming `app.db` are rare, so the 28 ms is rare too.
#
# `session-workflow/issues/137`: `app.db` is *this* repo's name, hard-coded in a
# file every consumer runs unmodified. A consumer whose `.protocol.json` sets
# `protected_paths` to something else had every one of its protected writes
# dropped right here, before `kill_guard.py` (which does read the override)
# ever started -- green in the unit tests (which feed `.py`), absent in
# production (which runs this file). Same fix `pipeline_guard.sh` already
# applies for its own word list (`issues/94`): a repo with a config file skips
# the name filter entirely and pays the ~28 ms, rather than teaching this
# filter to read JSON -- a second parser in the one place that exists to avoid
# spawning one. This repo has no `.protocol.json`, so its fast path is unchanged.
if [ ! -f .protocol.json ]; then
case "$PAYLOAD" in
    *kill*) ;;
    *app.db*) ;;
    *) exit 0 ;;
esac
fi

# python3, not .venv/bin/python: the guard imports nothing outside the standard
# library, and a worktree without the .venv symlink would otherwise disable it
# silently -- the exact failure this hook is meant to make impossible.
command -v python3 >/dev/null 2>&1 || exit 0
printf '%s' "$PAYLOAD" | timeout 5 python3 "$PROTOCOL_CORE_ROOT/tools/hooks/kill_guard.py" 2>/dev/null || exit 0
exit 0
