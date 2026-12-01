#!/usr/bin/env bash
source "$(dirname "${BASH_SOURCE[0]}")/../lib/protocol_roots.sh"
#: role: internal
set -uo pipefail

TOOLS_DIR="$PROTOCOL_CORE_ROOT/tools"
PY="$PROTOCOL_REPO_ROOT/.venv/bin/python"
[ -x "$PY" ] || PY=python3

die() { printf '%s\n' "$1" >&2; exit 2; }

repo_root() {
    local common
    common="$(git rev-parse --path-format=absolute --git-common-dir 2>/dev/null)" \
        || die "目前所在目錄不是 git repo。"
    dirname "$common"
}

locked_run_ids() {
    "$PY" - "$TOOLS_DIR" <<'PYEOF'
import sys
sys.path.insert(0, sys.argv[1] + '/lib')
import run_state
state = run_state.in_flight()
if not state.known:
    raise SystemExit(1)
for run in state.runs:
    if run.run_id:
        print(run.run_id)
PYEOF
}

DRY_RUN=0
case "${1:-}" in
    --dry-run) DRY_RUN=1 ;;
    -h|--help)
        cat <<'USAGE'
usage: sweep_worktrees.sh [--dry-run]

掃過 .worktrees/ 底下每一棵樹與它的 branch，對每一個嘗試
`git worktree remove`（沒有任何繞過旗標）與 `git branch -d`（不是 -D）。
兩個指令定義上都不會丟掉東西——樹髒了、branch 沒併回，git 自己會拒絕；
被拒絕的留著，並印出原因。PUSH 的鎖還握著的樹一律跳過，不嘗試。

不加旗標就是做（安全性建立在 git 的拒絕上，不需要預覽）。
--dry-run 只列會嘗試清什麼，不動任何東西。
USAGE
        exit 0 ;;
    '') : ;;
    *) die "不認得的參數：$1" ;;
esac

REPO="$(repo_root)"
WT_DIR="$REPO/.worktrees"
if [ ! -d "$WT_DIR" ]; then
    printf '沒有 %s，沒有東西可以清。\n' "$WT_DIR"
    exit 0
fi

LOCKED=""
"$PY" "$TOOLS_DIR/lib/run_state.py" --any >/dev/null 2>&1
ANY_RC=$?
if [ "$ANY_RC" -eq 1 ]; then
    LOCKED=""
elif [ "$ANY_RC" -eq 0 ]; then
    if ! LOCKED="$(locked_run_ids)"; then
        printf '棒的狀態目錄讀不到，保守視為有棒在飛，不動任何 worktree。\n' >&2
        exit 0
    fi
else
    printf '棒的狀態探針失敗，保守視為有棒在飛，不動任何 worktree。\n' >&2
    exit 0
fi

REMOVED_TREES=0
REMOVED_BRANCHES=0
FREED_BYTES=0
REJECTED=()

process_entry() {  # process_entry <path> <branch, empty if detached>
    local path="$1" branch="$2"
    case "$path" in
        "$WT_DIR"/*) : ;;
        *) return 0 ;;
    esac
    case "$(basename "$path")" in
        push-*) : ;;
        *) return 0 ;;
    esac
    if [ -z "$branch" ]; then
        printf 'detached，不動：%s\n' "$path"
        return 0
    fi
    if grep -qxF "$(basename "$path")" <<<"$LOCKED"; then
        printf '鎖被持有，不動：%s（run %s）\n' "$path" "$(basename "$path")"
        return 0
    fi
    if [ "$DRY_RUN" -eq 1 ]; then
        printf '會嘗試清：%s（branch %s）\n' "$path" "$branch"
        return 0
    fi
    local size err
    size="$(du -sb "$path" 2>/dev/null | cut -f1)"
    err="$(mktemp)"
    if git -C "$REPO" worktree remove "$path" 2>"$err"; then
        REMOVED_TREES=$((REMOVED_TREES + 1))
        FREED_BYTES=$((FREED_BYTES + ${size:-0}))
        printf '清了：%s\n' "$path"
        if git -C "$REPO" branch -d "$branch" >/dev/null 2>"$err"; then
            REMOVED_BRANCHES=$((REMOVED_BRANCHES + 1))
        else
            REJECTED+=("branch -d 被拒絕：$branch -- $(tr '\n' ' ' <"$err")")
        fi
    else
        REJECTED+=("worktree remove 被拒絕：$path -- $(tr '\n' ' ' <"$err")")
    fi
    rm -f "$err"
}

path='' branch=''
ATTACHED_BRANCHES=$'\n'
while IFS= read -r line; do
    case "$line" in
        'worktree '*)
            [ -n "$path" ] && process_entry "$path" "$branch"
            path="${line#worktree }"; branch=''
            ;;
        'branch '*)
            branch="${line#branch refs/heads/}"
            ATTACHED_BRANCHES+="$branch"$'\n'
            ;;
    esac
done < <(git -C "$REPO" worktree list --porcelain)
[ -n "$path" ] && process_entry "$path" "$branch"

process_orphan_branch() {  # process_orphan_branch <branch>
    local branch="$1"
    if grep -qxF "${branch##*/}" <<<"$LOCKED"; then
        printf '鎖被持有，不動：%s（run %s）\n' "$branch" "${branch##*/}"
        return 0
    fi
    if [ "$DRY_RUN" -eq 1 ]; then
        printf '會嘗試清：%s（無 worktree）\n' "$branch"
        return 0
    fi
    local err
    err="$(mktemp)"
    if git -C "$REPO" branch -d "$branch" >/dev/null 2>"$err"; then
        REMOVED_BRANCHES=$((REMOVED_BRANCHES + 1))
        printf '清了 branch：%s\n' "$branch"
    else
        REJECTED+=("branch -d 被拒絕：$branch -- $(tr '\n' ' ' <"$err")")
    fi
    rm -f "$err"
}

while IFS= read -r orphan; do
    [ -n "$orphan" ] || continue
    case "$orphan" in
        push/*|push-*) : ;;
        *) continue ;;
    esac
    case "$ATTACHED_BRANCHES" in
        *$'\n'"$orphan"$'\n'*) continue ;;
    esac
    process_orphan_branch "$orphan"
done < <(git -C "$REPO" for-each-ref --format='%(refname:short)' refs/heads)

if [ "$DRY_RUN" -eq 1 ]; then
    exit 0
fi

printf '\n清掉 %d 棵樹／%d 條 branch，釋出 %d 位元組。\n' \
    "$REMOVED_TREES" "$REMOVED_BRANCHES" "$FREED_BYTES"

if [ "${#REJECTED[@]}" -gt 0 ]; then
    printf '\ngit 拒絕的（留著，需要人裁）：\n'
    for line in "${REJECTED[@]}"; do
        printf '  %s\n' "$line"
    done
    exit 1
fi
exit 0
