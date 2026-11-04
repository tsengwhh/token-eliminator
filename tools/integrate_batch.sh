#!/usr/bin/env bash
#: role: cli
# tools/integrate_batch.sh -- merge N branches plus master into one tree,
# verify once, --ff-only the first branch in. `session-workflow/issues/211`.
#
# 2026-09-07 手做三次（`docs/agents/2026-09-07-fast-lane.md`），一次在有衝突的
# 樹上照樣跑了 `make verify`——結果不算數卻沒東西說。這支工具把「衝突就停，
# 不跑 verify」焊進流程，而不是留給人記得。
#
#   tools/integrate_batch.sh [--dry-run] <branch> [<branch>...]
#
# 步驟（票的 Decision 逐條）：
#   1. 每條 branch 都必須存在、且沒有被任何 worktree 檢出——否則 exit 2。
#   2. 開一棵樹（`.worktrees/int-<第一條 branch 去掉斜線>`）簽出第一條 branch，
#      補 `.venv` symlink（沿用 `new_worktree.sh` 的做法）。
#   3. 依序 merge 其餘 branch，再 merge master。任一步衝突 -> exit 3，樹留著，
#      不跑 verify。
#   4. `${INTEGRATE_VERIFY:-make verify}`，包在 `verify_lock.sh` 裡（跟 PUSH
#      棒排同一把鎖）。紅 -> exit 4，樹留著。
#   5. `git -C <repo> merge --ff-only <第一條 branch>`；輸掉 race -> exit 5，
#      樹留著，印 `needs_reverify.sh <樹>` 讓人決定。
#   6. 成功後 `worktree remove`（無 --force）、對每條 branch `branch -d`
#      （不是 -D），被拒絕的列出來，不影響其餘 exit code。
#
# 明確不做的（票的「明確不要做的」段）：
#   - 沒有跳過 verify 的旗標。合批的意義是「一次」，不是「零次」。
#   - 不碰任何票的 header，不關票——這支工具只搬 commit。
#   - 不動 push_one.sh / integrate.sh / sweep_worktrees.sh。
#   - 不新增狀態檔或 lock 檔；鎖就是既有的 verify_lock.sh。
#   - 不在 -D / --force 上做任何例外。
set -uo pipefail

TOOLS_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VERIFY_LOCK="$TOOLS_DIR/verify_lock.sh"

usage() {
    cat <<'USAGE'
usage: integrate_batch.sh [--dry-run] <branch> [<branch>...]

一棵樹、依序 merge 每條 branch、再 merge master、跑一次
${INTEGRATE_VERIFY:-make verify}、對第一條 branch --ff-only、清掉樹與每條 branch。

exit 碼：
  0   全部完成。
  2   用法錯誤，或某條 branch 不存在／已被別的 worktree 檢出。
  3   merge 衝突（branch 之間或併 master 時）——不跑 verify，樹留著人工解。
  4   verify 紅——樹留著，改完重跑這支工具（樹已經在，`cd` 進去重跑
      `make verify` 即可，不必整套重來）。
  5   --ff-only 輸掉 race（master 在驗證期間又動了）——樹留著，
      印出 needs_reverify.sh 那一行讓人決定要不要重跑 verify。

--dry-run：印出 1–6 會做什麼，不建樹、不動任何東西。
所有 git 呼叫一律 `git -C <絕對路徑>`。
USAGE
}

die() { printf '%s\n' "$1" >&2; exit 2; }

DRY_RUN=0
BRANCHES=()
for arg in "$@"; do
    case "$arg" in
        -h|--help) usage; exit 0 ;;
        --dry-run) DRY_RUN=1 ;;
        -*) die "不認得的參數：$arg" ;;
        *) BRANCHES+=("$arg") ;;
    esac
done
[ "${#BRANCHES[@]}" -ge 1 ] || { usage >&2; exit 2; }

# The repo containing the current directory -- same resolution `new_worktree.sh`
# and `integrate.sh` both use, so this works from the main tree or from inside
# another worktree.
COMMON="$(git rev-parse --path-format=absolute --git-common-dir 2>/dev/null)" \
    || die "目前所在目錄不是 git repo。"
REPO="$(cd "$(dirname "$COMMON")" && pwd -P)"

# --- step 1: every branch exists and is not checked out anywhere ------------
PORCELAIN="$(git -C "$REPO" worktree list --porcelain)"
branch_holder() {  # branch_holder <branch> -- prints the worktree path holding it, or nothing
    awk -v b="refs/heads/$1" '
        /^worktree /  { path = substr($0, 10) }
        /^branch /    { if (substr($0, 8) == b) { print path; exit } }
    ' <<<"$PORCELAIN"
}

BAD=()
for b in "${BRANCHES[@]}"; do
    if ! git -C "$REPO" rev-parse --verify --quiet "refs/heads/$b" >/dev/null; then
        BAD+=("$b：不存在")
        continue
    fi
    HOLDER="$(branch_holder "$b")"
    [ -n "$HOLDER" ] && BAD+=("$b：已經被 $HOLDER 檢出")
done
if [ "${#BAD[@]}" -gt 0 ]; then
    printf '不能開始：\n' >&2
    printf '  %s\n' "${BAD[@]}" >&2
    exit 2
fi

FIRST="${BRANCHES[0]}"
REST=("${BRANCHES[@]:1}")
WT_NAME="int-${FIRST//\//-}"
WT="$REPO/.worktrees/$WT_NAME"

if [ "$DRY_RUN" -eq 1 ]; then
    printf '會建樹：%s（簽出 %s）\n' "$WT" "$FIRST"
    for b in "${REST[@]}"; do printf '會 merge：%s\n' "$b"; done
    printf '會 merge master\n'
    printf '會跑：%s\n' "${INTEGRATE_VERIFY:-make verify}"
    printf '會 --ff-only 進 %s：%s\n' "$REPO" "$FIRST"
    printf '成功後會清掉：%s 與 branch %s\n' "$WT" "${BRANCHES[*]}"
    exit 0
fi

[ -e "$WT" ] && die "已經有東西在 $WT 了。先自己 \`git -C $REPO worktree remove $WT\`（不要加 --force）。"

# --- step 2: open the tree, wire .venv the same way new_worktree.sh does ----
mkdir -p "$REPO/.worktrees" || die "建不出 $REPO/.worktrees"
git -C "$REPO" worktree add "$WT" "$FIRST" || die "worktree add 失敗：$FIRST"

if [ -e "$REPO/.venv" ] && [ ! -e "$WT/.venv" ]; then
    ln -sT "$REPO/.venv" "$WT/.venv" 2>/dev/null || true
fi

cleanup_tree_only() {
    printf '樹留著，人工處理：%s\n' "$WT" >&2
}

# --- step 3: merge the rest, then master; any conflict stops before verify --
for b in "${REST[@]}"; do
    if ! git -C "$WT" merge --no-edit "refs/heads/$b" -m "Merge $b for batch integration"; then
        printf 'merge 衝突（%s）：\n' "$b" >&2
        git -C "$WT" diff --name-only --diff-filter=U | sed 's/^/  /' >&2
        cleanup_tree_only
        exit 3
    fi
done

MASTER_SHA="$(git -C "$REPO" rev-parse --verify master 2>/dev/null)" || die "$REPO 沒有 master"
if ! git -C "$WT" merge --no-edit "$MASTER_SHA" -m "Merge master ($MASTER_SHA) for batch integration"; then
    printf 'merge master 衝突：\n' >&2
    git -C "$WT" diff --name-only --diff-filter=U | sed 's/^/  /' >&2
    cleanup_tree_only
    exit 3
fi

# --- step 4: verify once, under the same lock a PUSH leg queues behind ------
VERIFY_CMD="${INTEGRATE_VERIFY:-make verify}"
printf '== %s（%s）==\n' "$VERIFY_CMD" "$WT"
if ! ( cd "$WT" && bash "$VERIFY_LOCK" bash -c "$VERIFY_CMD" ); then
    printf 'verify 紅：%s\n' "$VERIFY_CMD" >&2
    cleanup_tree_only
    exit 4
fi

# --- step 5: --ff-only the first branch into master -------------------------
if ! git -C "$REPO" merge --ff-only "$FIRST"; then
    printf '輸掉 race：master 在驗證期間又動了。\n' >&2
    printf '照 needs_reverify.sh 的判準決定要不要重跑 verify：\n' >&2
    printf '  %s %s\n' "$TOOLS_DIR/needs_reverify.sh" "$WT" >&2
    cleanup_tree_only
    exit 5
fi

# --- step 6: cleanup, no escape hatches --------------------------------------
if ! git -C "$REPO" worktree remove "$WT"; then
    printf 'worktree remove 被 git 拒絕，手動核對：%s\n' "$WT" >&2
fi
for b in "${BRANCHES[@]}"; do
    if ! git -C "$REPO" branch -d "$b" 2>/dev/null; then
        printf 'branch -d 被拒絕，手動核對：%s\n' "$b" >&2
    fi
done

printf '完成：master = %s\n' "$(git -C "$REPO" rev-parse master)"
