#!/usr/bin/env bash
source "$(dirname "${BASH_SOURCE[0]}")/../lib/protocol_roots.sh"
#: role: hook
# PreToolUse/Bash hook: drop the commands that cannot contain the shape, cheaply.
#
# Second entry on this hook point rather than a second rule inside
# `kill_guard.sh` (`session-workflow/issues/80`): that file's docstring is a
# complete argument about `app.db`, and mixing an unrelated predicate into it would
# make the argument read as covering something it does not.
#
# Same cost argument as its neighbour: PreToolUse on Bash fires on *every* command,
# `python3 -c 'pass'` costs ~28 ms on this machine and this filter ~2 ms. Both
# conditions below have to hold before Python starts, and the words come from
# `pipeline_guard.PREFILTER_WORDS`, which a test asserts appear here -- an early
# exit that drops what the rule was written for is green in the unit tests and
# absent in production (`two-clients/issues/06`).
#
# Everything fails open: a broken guard must not stop the agent from running
# commands.
set -uo pipefail
cd "$PROTOCOL_REPO_ROOT" || exit 0

# Bounded read: a hook that blocks on stdin blocks every single Bash call.
PAYLOAD=''
if [ ! -t 0 ]; then
    IFS= read -r -d '' -t 2 PAYLOAD || true
fi
[ -n "$PAYLOAD" ] || exit 0

# No pipe, nothing to eat an exit code. This drops the overwhelming majority.
case "$PAYLOAD" in
    *'|'*) ;;
    *) exit 0 ;;
esac

# And one of the named commands has to be in there. Substring, not a word match:
# over-triggering costs 28 ms, under-triggering costs the guard. The judgement of
# *position* -- `rg pytest tools/ | head` is an argument, not a command -- belongs
# to the Python side, which is why this filter is allowed to be this crude.
# `issues/94`: the words below are `pipeline_guard.PREFILTER_WORDS`, and a
# consumer overrides that list. Rather than teach this filter to read JSON --
# a second parser, and a python3 spawn in the very place that exists to avoid
# one -- a repo that has a config file skips the filter entirely and pays the
# ~28 ms. Under-triggering costs the guard; over-triggering costs milliseconds,
# and this repo (no config file) takes the fast path unchanged.
if [ ! -f .protocol.json ]; then
case "$PAYLOAD" in
    *verify*) ;;
    *test-backend*) ;;
    *merge*) ;;
    *pytest*) ;;
    *npm*) ;;
    *needs_reverify*) ;;
    *close_ticket*) ;;
    *push_one*) ;;
    *) exit 0 ;;
esac
fi

# python3, not .venv/bin/python: the guard imports nothing outside the standard
# library, and a worktree without the .venv symlink would otherwise disable it
# silently -- the exact failure this hook is meant to make impossible.
command -v python3 >/dev/null 2>&1 || exit 0
printf '%s' "$PAYLOAD" | timeout 5 python3 "$PROTOCOL_CORE_ROOT/tools/hooks/pipeline_guard.py" 2>/dev/null || exit 0
exit 0
