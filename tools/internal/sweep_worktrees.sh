#!/usr/bin/env bash
source "$(dirname "${BASH_SOURCE[0]}")/../lib/protocol_roots.sh"
#: role: internal
# tools/internal/sweep_worktrees.sh -- sweep .worktrees/ for trees and branches git
# itself already says are safe to remove, so a leg that never reached
# `integrate.sh` (killed, review-bounced, chain-capped) doesn't sit there
# until a human notices (`session-workflow/issues/206`: 14 trees / 126M,
# and the trigger both times was the user pointing it out).
#
# Safety is git's, not a check written here: `git worktree remove` (no
# escape hatch) refuses a dirty tree, and `git branch -d` (never -D) refuses
# an unmerged branch. There is deliberately no merge-base gate like
# `integrate.sh --prune` runs before it will even attempt a removal --
# that gate is *why* these accumulated. A leg that was killed or bounced
# never merges, so it is by definition never an ancestor of master, and
# `--prune` skipped it forever even once its tree had been clean for days.
# Here there is no such gate: a clean-but-unmerged tree's checkout is freed
# (disk only -- the branch still holds every commit), and only the branch
# itself, which still needs a human to judge, is left standing.
#
# One gate that *is* kept, and it is not optional: a worktree whose PUSH run
# is still holding its stage lock is left alone, whether or not its tree
# happens to be clean at this instant. `.claude/settings.json`'s Stop hook
# has no matcher, so `stop_gate.sh` -- and this script through it -- runs at
# the end of *every* session's turn, including a live PUSH leg's own. Without
# this, a leg's own tree going momentarily clean between two commits would
# have its own Stop hook delete the very directory it is running in. This
# reuses the exact lock probe `integrate.sh --prune` already has
# (`board_model.push_runs()`'s `in_flight`), not a second, divergent one.
set -uo pipefail

TOOLS_DIR="$PROTOCOL_CORE_ROOT/tools"
PY="$PROTOCOL_REPO_ROOT/.venv/bin/python"
[ -x "$PY" ] || PY=python3

die() { printf '%s\n' "$1" >&2; exit 2; }

# Resolved the same way `integrate.sh`'s `target_repo_root()` is: via
# `--git-common-dir`, not `cd "$(dirname ...)/.."`. This script's own tools/
# directory can be a worktree's *copy* of the tree (every worktree carries
# its own `tools/internal/sweep_worktrees.sh`), while `.worktrees/` itself only ever
# exists once, at the main tree's path -- `--git-common-dir` finds that path
# regardless of which checkout invoked this script.
repo_root() {
    local common
    common="$(git rev-parse --path-format=absolute --git-common-dir 2>/dev/null)" \
        || die "目前所在目錄不是 git repo。"
    dirname "$common"
}

locked_run_ids() {
    "$PY" - "$TOOLS_DIR" <<'PYEOF'
import sys
sys.path.insert(0, sys.argv[1] + '/internal')
sys.path.insert(0, sys.argv[1] + '/lib')
sys.path.insert(0, sys.argv[1])
import board_model
for run in (board_model.push_runs() or []):
    if run.in_flight and run.run_id:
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

LOCKED="$(locked_run_ids)"

REMOVED_TREES=0
REMOVED_BRANCHES=0
FREED_BYTES=0
REJECTED=()

# One call per row from `git worktree list --porcelain`, triggered the same
# way `integrate.sh --prune` triggers it: by the *next* "worktree " line
# starting, or by the loop ending for the last row -- not a blank-line
# separator (`integrate.sh`'s own comment on this: command substitution
# strips every trailing newline, so a blank-line trigger silently drops
# whichever worktree happens to be last in the listing).
process_entry() {  # process_entry <path> <branch, empty if detached>
    local path="$1" branch="$2"
    case "$path" in
        "$WT_DIR"/*) : ;;
        *) return 0 ;;
    esac
    # sweep 的定義域是 PUSH 棒的產物: a worktree whose dirname isn't `push-*`
    # is never touched, listed, or printed -- it's another session's tree,
    # and clearing it is that session's call, not this script's
    # (`session-workflow/issues/212`: this gate's absence swept clean trees
    # the decider had open -- `int-205`, `fix-208`..`fix-211` -- once each).
    case "$(basename "$path")" in
        push-*) : ;;
        *) return 0 ;;
    esac
    if [ -z "$branch" ]; then
        printf 'detached，不動：%s\n' "$path"
        return 0
    fi
    # Matched against the worktree's directory name, not the branch: by
    # convention (`integrate.sh`'s own comment: "worktree 名字與 run id 是同一個
    # 字串") the path *is* the run id, but the branch is not always -- a leg
    # created with `push/<ticket-slug>/<run-id>` as its branch (this ticket's
    # own worktree, for one) would never match a bare run id by exact string
    # comparison, which is silently the same failure this whole gate exists
    # to prevent. Measured against the real repo while writing this: three
    # live legs' branches did not equal their run ids, and matching on branch
    # would have offered all three up for removal.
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
        # `branch -d` is not attempted here: the worktree still has this
        # branch checked out, so it would only fail for that same reason
        # under a different message, and reporting the one real cause once
        # is clearer than reporting the same refusal twice.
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

# A leg that was killed, review-bounced, or chain-capped before its worktree
# was ever removed leaves an orphan here: `git worktree list --porcelain` has
# no row for it once the tree is gone, so the loop above never gets a chance
# to try its branch (`session-workflow/issues/206`'s review bounce: 14 trees
# but 16 branches -- the 2 extra were exactly this, and silently, since the
# loop's `exit 0` never mentioned them). Only `refs/heads/push*` is walked --
# never `master`, `__master_sync`, or anything without that prefix.
process_orphan_branch() {  # process_orphan_branch <branch>
    local branch="$1"
    # Run id is the branch's last '/'-separated segment, not the whole branch
    # -- same reason as the worktree lock check above: a descriptive branch
    # like `push/<ticket-slug>/<run-id>` never equals a bare run id.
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
    # Filtered here in bash, not via `for-each-ref`'s own glob: git's ref
    # pattern matching treats `*` like fnmatch(FNM_PATHNAME) -- it does not
    # cross `/` -- so `refs/heads/push*` would silently miss every
    # `push/<ticket-slug>/<run-id>` branch, which is most of them. A `case`
    # glob has no such restriction.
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
