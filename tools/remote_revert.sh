#!/usr/bin/env bash
source "$(dirname "${BASH_SOURCE[0]}")/lib/protocol_roots.sh"
#: usage: ./.protocol/tools/remote_revert.sh <sha>
#: role: cli
# Emergency remote revert tool for trunk-red recovery (`session-workflow/issues/613`).
#
# Only operates when trunk is red (`claude-trunk-verify-<scope>/red` exists and
# has a non-empty first line), and only reverts a single non-merge commit in
# `verified..master` inside a disposable worktree, landing via
# `integrate.sh --post-merge`. Never edits code, never resolves conflicts,
# never guesses `-m` for merge commits, never touches `verified`.
set -uo pipefail

usage() {
    cat <<'USAGE'
usage: ./.protocol/tools/remote_revert.sh <sha>

trunk 紅燈專用遠端緊急 revert：只在 trunk 紅燈時，針對 verified..master 區間內的
單一非 merge commit，在獨立 worktree 做純 git revert --no-edit 並經 integrate.sh --post-merge 落地。

exit codes:
  0  revert 成功並已由 integrate.sh --post-merge 落地到 master
  2  用法錯誤或 <sha> 無法解析為 commit
  3  trunk 目前不是紅燈（綠燈期間禁止緊急 revert，一律開票）
  4  <sha> 不在 verified..master 區間內（或缺少 verified／master）
  5  <sha> 是 merge commit 或無父節點（不猜 -m，請人工處理）
  6  建立暫存 worktree 或 git revert --no-edit 衝突／失敗（已清理暫存樹與分支）
  7  integrate.sh --post-merge 失敗（worktree 依 integrate.sh 規則保留供查驗）
USAGE
}

case "${1:-}" in
    -h|--help)
        usage
        exit 0
        ;;
esac

if [ $# -ne 1 ] || [ -z "$1" ]; then
    usage >&2
    exit 2
fi

case "$1" in
    -*)
        printf '不認得的選項：%s\n\n' "$1" >&2
        usage >&2
        exit 2
        ;;
esac

SHA="$1"

COMMON="$(git rev-parse --path-format=absolute --git-common-dir 2>/dev/null)" || {
    printf '這裡不是 git repo（git rev-parse 失敗）\n' >&2
    exit 2
}
[ -n "$COMMON" ] || {
    printf '這裡不是 git repo\n' >&2
    exit 2
}
REPO="$(cd "$(dirname "$COMMON")" && pwd -P)"

FULL_SHA="$(git -C "$REPO" rev-parse --verify --quiet "${SHA}^{commit}" 2>/dev/null)" || {
    printf '找不到 commit：%s\n' "$SHA" >&2
    exit 2
}

source "$PROTOCOL_CORE_ROOT/tools/lib/repo_lock_scope.sh"
SCOPE="$(repo_scope_id "$REPO")"
RED_FILE="${XDG_STATE_HOME:-$HOME/.local/state}/claude-trunk-verify-${SCOPE}/red"

trunk_is_red() {
    [ -f "$RED_FILE" ] && [ -n "$(head -n 1 "$RED_FILE" 2>/dev/null | tr -d '[:space:]')" ]
}

if ! trunk_is_red; then
    printf 'trunk 目前不是紅燈（%s 不存在或首行為空）；綠燈期間禁止走緊急 revert，請改開票\n' "$RED_FILE" >&2
    exit 3
fi

if ! git -C "$REPO" rev-parse --verify --quiet refs/heads/verified >/dev/null 2>&1 \
   || ! git -C "$REPO" rev-parse --verify --quiet refs/heads/master >/dev/null 2>&1; then
    printf '缺少 refs/heads/verified 或 refs/heads/master，無法驗證 verified..master 區間\n' >&2
    exit 4
fi

if ! git -C "$REPO" merge-base --is-ancestor "$FULL_SHA" master 2>/dev/null; then
    printf '%s 不在 master 上，拒絕 revert\n' "$FULL_SHA" >&2
    exit 4
fi

is_verified_or_ancestor() {
    git -C "$REPO" merge-base --is-ancestor "$FULL_SHA" verified 2>/dev/null
}

if is_verified_or_ancestor; then
    printf '%s 在 verified 或其祖先中，拒絕 revert\n' "$FULL_SHA" >&2
    exit 4
fi

PARENTS_LINE="$(git -C "$REPO" rev-list --parents -n 1 "$FULL_SHA" 2>/dev/null)"
read -r -a PARENTS_ARR <<< "$PARENTS_LINE"
is_single_parent() {
    [ "${#PARENTS_ARR[@]}" -eq 2 ]
}

if ! is_single_parent; then
    printf '%s 不是單親 commit（parents=%s），請人工處理，不猜 -m\n' \
        "$FULL_SHA" "$(( ${#PARENTS_ARR[@]} - 1 ))" >&2
    exit 5
fi

SHORT7="${FULL_SHA:0:7}"
EPOCH="$(date +%s)"
WT_NAME="remote-revert-${SHORT7}-${EPOCH}"
BRANCH="$WT_NAME"
WT="$REPO/.worktrees/$WT_NAME"
WORKTREE_BIN="${REMOTE_REVERT_WORKTREE_BIN:-$PROTOCOL_CORE_ROOT/tools/new_worktree.sh}"
INTEGRATE_BIN="${REMOTE_REVERT_INTEGRATE_BIN:-$PROTOCOL_CORE_ROOT/tools/integrate.sh}"

cleanup_temp_worktree() {
    git -C "$REPO" worktree remove --force "$WT" 2>/dev/null || true
    git -C "$REPO" branch -D "$BRANCH" 2>/dev/null || true
}

if ! ( cd "$REPO" && PROTOCOL_REPO_ROOT="$REPO" CLAUDE_PUSH_TICKET="remote-revert-$SHORT7" "$WORKTREE_BIN" "$WT_NAME" --branch ); then
    printf '建立暫存 worktree 失敗：%s\n' "$WT" >&2
    [ -e "$WT" ] && cleanup_temp_worktree
    exit 6
fi

if ! git -C "$WT" revert --no-edit "$FULL_SHA"; then
    CONFLICTS="$(git -C "$WT" diff --name-only --diff-filter=U 2>/dev/null || true)"
    git -C "$WT" revert --abort 2>/dev/null || true
    if [ -n "$CONFLICTS" ]; then
        printf 'revert 衝突檔案：\n%s\n' "$CONFLICTS" >&2
    fi
    cleanup_temp_worktree
    exit 6
fi

if ! "$INTEGRATE_BIN" --post-merge "$WT"; then
    printf 'integrate.sh --post-merge 失敗，worktree 保留於 %s 供查驗\n' "$WT" >&2
    exit 7
fi

NEW_MASTER="$(git -C "$REPO" rev-parse master)"
printf 'revert 已落地 master：%s\n' "$NEW_MASTER"
exit 0
