#!/usr/bin/env bash
source "$(dirname "${BASH_SOURCE[0]}")/lib/protocol_roots.sh"
#: usage: ./.protocol/tools/premise_backfill.sh <理由> <票檔...>
#: role: cli
# Batch amnesty for tickets that predate the premise-checked gate
# (`session-workflow/issues/196`): give each one a `## 前提查證` section in one
# commit, instead of paying `push_one.sh --premise-unchecked`'s exit-5-then-
# retry once per ticket (`session-workflow/issues/200`).
#
# A ticket that already carries `## 前提查證` is left untouched -- idempotent,
# the same rule `push_one.sh`'s own gate relies on. The section is written and
# committed here, not left uncommitted in the shared tree: `push_one.sh`'s
# gate reads the committed ticket, and a leg's worktree branches off `master`
# before it ever sees an uncommitted change.
#
# **This does not judge whether the premise actually holds** -- same
# distinction `close_ticket.py`'s `--branch-dropped` draws between "did you
# check" and "what did you find". It only writes down that someone gave a
# reason for skipping the check, verbatim, where the next reader can find it.

set -uo pipefail
HERE="$PROTOCOL_REPO_ROOT"

die() { printf '%s\n' "$*" >&2; exit 1; }

[ $# -ge 2 ] || die "用法：$0 <理由> <票檔...>"
REASON="$1"; shift
[ -n "$REASON" ] || die "理由不能是空字串——空理由就是 --allow-unmerged-branch 那個病"

# Normalise and validate every ticket path up front, before writing anything --
# a typo in the third of five tickets must not leave the first two mutated on
# disk with no commit to show for it.
TICKETS=()
for t in "$@"; do
    ticket="$t"
    case "$ticket" in
        "$HERE"/*) ticket="${ticket#"$HERE"/}" ;;
    esac
    [ -f "$HERE/$ticket" ] || die "找不到票檔：$ticket"
    TICKETS+=("$ticket")
done

CHANGED=()
for ticket in "${TICKETS[@]}"; do
    if grep -qE '^## 前提查證' "$HERE/$ticket"; then
        printf '已經有了，跳過：%s\n' "$ticket"
        continue
    fi
    printf '\n## 前提查證（%s，backfill）\n\n%s\n' "$(date -Is)" "$REASON" \
        >> "$HERE/$ticket"
    CHANGED+=("$ticket")
done

if [ "${#CHANGED[@]}" -eq 0 ]; then
    printf '沒有票需要處理。\n'
    exit 0
fi

git -C "$HERE" add -- "${CHANGED[@]}" || die "git add 失敗"
git -C "$HERE" commit -q -m "docs: batch-backfill 前提查證 (session-workflow/issues/200)" ||
    die "git commit 失敗"
printf '已處理並 commit：%s\n' "${CHANGED[*]}"
