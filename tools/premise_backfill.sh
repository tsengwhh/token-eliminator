#!/usr/bin/env bash
source "$(dirname "${BASH_SOURCE[0]}")/lib/protocol_roots.sh"
#: usage: ./.protocol/tools/premise_backfill.sh <理由> <票檔...>
#: role: cli

set -uo pipefail
HERE="$PROTOCOL_REPO_ROOT"

die() { printf '%s\n' "$*" >&2; exit 1; }

[ $# -ge 2 ] || die "用法：$0 <理由> <票檔...>"
REASON="$1"; shift
[ -n "$REASON" ] || die "理由不能是空字串——空理由就是 --allow-unmerged-branch 那個病"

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
