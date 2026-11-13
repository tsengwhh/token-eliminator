#!/usr/bin/env bash
#: role: internal
# Run a command and refuse to call it a verification if HEAD moved underneath it.
#
# `session-workflow/issues/52`. `CLAUDE.md` states the invariant as a boolean --
# "report the commit you verified, and confirm HEAD was the same before and
# after" -- and on 2026-08-09 three different implementers broke it three
# different ways in one day. Every one of them caught it themselves and wrote it
# into their own ticket, which is the documentation working; what was missing was
# anything that executed it.
#
# It lives here, wrapping `make verify`, rather than in the stop gate: the gate
# does not know whether verify was run, or which run it would be judging.
# `make verify` is the only thing that knows when it started and when it stopped,
# and the judgement belongs where the information is.
#
# What it deliberately does NOT check (`issues/52`'s ruling): whether the tree
# was committed *before* the run. From here a dirty worktree looks the same
# whether it is "not committed yet" or "committed and then edited", and guessing
# wrong blocks a legitimate run. This answers only its own question.
set -uo pipefail

if [ "$#" -eq 0 ]; then
    printf 'usage: verify_head_guard.sh <command> [args...]\n' >&2
    exit 2
fi

BEFORE="$(git rev-parse HEAD 2>/dev/null || true)"

"$@"
STATUS=$?

AFTER="$(git rev-parse HEAD 2>/dev/null || true)"

# Not in a git repo at either end: nothing to compare, and refusing here would
# break `make verify` for anyone using this outside a checkout.
if [ -z "$BEFORE" ] || [ -z "$AFTER" ]; then
    exit "$STATUS"
fi

if [ "$BEFORE" != "$AFTER" ]; then
    printf '\n驗證期間 HEAD 動了：%s -> %s\n' "${BEFORE:0:7}" "${AFTER:0:7}" >&2
    printf '這次驗證**不覆蓋**任何 commit——它跑在一棵中途改變的樹上。\n' >&2
    printf '正確順序是：先 commit，再 git merge master，再 make verify，最後 --ff-only。\n' >&2
    printf '（session-workflow/issues/52）\n' >&2
    exit 1
fi

exit "$STATUS"
