#!/usr/bin/env bash
#: role: internal
set -uo pipefail

if [ "$#" -eq 0 ]; then
    printf 'usage: verify_head_guard.sh <command> [args...]\n' >&2
    exit 2
fi

BEFORE="$(git rev-parse HEAD 2>/dev/null || true)"

"$@"
STATUS=$?

AFTER="$(git rev-parse HEAD 2>/dev/null || true)"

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
