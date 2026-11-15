#!/usr/bin/env bash
source "$(dirname "${BASH_SOURCE[0]}")/lib/protocol_roots.sh"
#: usage: ./.protocol/tools/land.sh <worktree> [--claims <檔>] [--snapshot <檔>]
#: role: cli
# tools/land.sh -- 文件類改動從 worktree 落地到 master（`session-workflow/issues/493`）。
#
# 不變式：(i) 一次只有一個在落地；(ii) 只含文件類路徑；(iii) 改到的票都在
# --claims 內；(iv) --snapshot 記下的票頭落地當下仍然一樣；(v) 新票的
# `Red:`／`Origin:` 在 master 上沒有重複。任一條不成立就中止，不改 master；
# 失敗時一律保留 worktree 與分支，不還原、不 --force。
#
# exit 0 落地  2 用法  3 主樹 ff 失敗（可重試）  4 rebase 衝突
#      5 路徑不在白名單  6 改到未認領的票  7 票頭已被改  8 `Red:`／`Origin:` 重複
#      9 check_queue 失敗  10 worktree 不乾淨／不是具名 branch
#
# 不跑測試：與直接在主樹 commit 相同，由 trunk_verify.sh 合併後驗。
# `LAND_CHECK_QUEUE`：覆寫 check_queue 的指令（測試用的 fixture 沒有 QUEUE.md）。
set -uo pipefail

TOOLS_DIR="$PROTOCOL_CORE_ROOT/tools"
die() { printf '%s\n' "$1" >&2; exit "${2:-2}"; }

[ $# -ge 1 ] || die "用法：$0 <worktree> [--claims <檔>] [--snapshot <檔>]"
case "$1" in -h|--help) sed -n 2,3p "$0" | sed 's/^#: usage: //'; exit 0 ;; esac
WT="$1"; shift
CLAIMS=''; SNAPSHOT=''
while [ $# -gt 0 ]; do
    case "$1" in
        --claims) CLAIMS="${2:-}"; shift 2 ;;
        --snapshot) SNAPSHOT="${2:-}"; shift 2 ;;
        *) die "不認得的參數：$1" ;;
    esac
done
for f in "$CLAIMS" "$SNAPSHOT"; do
    [ -z "$f" ] || [ -f "$f" ] || die "找不到檔案：$f"
done

WT="$(git -C "$WT" rev-parse --show-toplevel 2>/dev/null)" || die "不是 git worktree：$WT"
COMMON="$(git -C "$WT" rev-parse --path-format=absolute --git-common-dir 2>/dev/null)" \
    || die "問不出主樹的位置：$WT"
REPO="$(dirname "$COMMON")"
BRANCH="$(git -C "$WT" rev-parse --abbrev-ref HEAD 2>/dev/null)"
if [ -z "$BRANCH" ] || [ "$BRANCH" = HEAD ]; then
    die "detached HEAD，沒有具名 branch 可以落地：$WT" 10
fi
[ "$WT" != "$REPO" ] || die "要傳 worktree，不是主樹：$WT"
if [ -n "$(git -C "$WT" status --porcelain)" ]; then
    git -C "$WT" status --porcelain >&2
    die "工作區沒 commit 乾淨，先處理再落地" 10
fi

# (i) 和 integrate.sh 同一把鎖，等到輪到為止。
QLOCK="$(bash -c 'source "$1/lib/repo_lock_scope.sh"; integration_queue_lock "$2"' _ "$TOOLS_DIR" "$REPO")"
mkdir -p "$(dirname "$QLOCK")" && exec 9>"$QLOCK" || die "取不到整合佇列鎖：$QLOCK"
flock -x -w "${LAND_QUEUE_WAIT:-1800}" 9 || die "排隊逾時" 3

TRUNK="$(git -C "$REPO" rev-parse --abbrev-ref HEAD)"

# (iv) 票頭快照：master 上那張票前 3 行的 sha1 要跟呼叫端記的一樣。
if [ -n "$SNAPSHOT" ]; then
    while IFS=$'\t' read -r path sum; do
        [ -n "$path" ] || continue
        now="$(git -C "$REPO" show "$TRUNK:$path" 2>/dev/null | head -n 3 | sha1sum | cut -d' ' -f1)"
        [ "$now" = "$sum" ] || die "票頭已被改，這次結果丟棄：$path" 7
    done < "$SNAPSHOT"
fi

CHANGED="$(git -C "$WT" diff --name-status --no-renames "$TRUNK"...HEAD)"
[ -n "$CHANGED" ] || die "沒有東西可以落地：$BRANCH 相對 $TRUNK 沒有改動" 2

# (ii) 路徑白名單
BAD=''
while IFS=$'\t' read -r st path; do
    case "$path" in
        .scratch/QUEUE.md) BAD+="$path"$'\n' ;;
        .scratch/*|docs/*|CLAUDE.md|.claude/skills/*|.agents/skills/*) ;;
        *) BAD+="$path"$'\n' ;;
    esac
done <<< "$CHANGED"
[ -z "$BAD" ] || { printf '%s' "$BAD" >&2; die "有不在白名單的路徑，請改走 integrate.sh" 5; }

# (iii) 認領範圍、(v) 新票唯一鍵
while IFS=$'\t' read -r st path; do
    case "$path" in .scratch/*/issues/*.md) ;; *) continue ;; esac
    if [ "$st" != A ]; then
        if [ -z "$CLAIMS" ] || ! grep -qxF "$path" "$CLAIMS"; then
            die "改到不在 --claims 的票：$path" 6
        fi
        continue
    fi
    for key in Red Origin; do
        val="$(git -C "$WT" show "HEAD:$path" | head -n 15 | sed -n "s/^$key: *//p" | head -n 1)"
        [ -n "$val" ] || continue
        while IFS= read -r hit; do
            other="${hit#"$TRUNK":}"; other="${other%%:*}"
            [ "$other" != "$path" ] || continue
            head -n 15 < <(git -C "$REPO" show "$TRUNK:$other") | grep -Eq '^Status: *(resolved|wontfix)' && continue
            die "master 上已有同 $key 的未結票：$other" 8
        done < <(git -C "$REPO" grep -n -E "^$key: $(printf '%s' "$val" | sed 's/[][\\.*^$+?(){}|]/\\&/g')\$" "$TRUNK" -- '.scratch/*/issues/*.md' | awk -F: -v t="$TRUNK" '$3<=15 {print t":"$2":"$3}')
    done
done <<< "$CHANGED"

# 衝突 → abort 並列出衝突檔
if ! git -C "$WT" rebase "$TRUNK" >/dev/null 2>&1; then
    git -C "$WT" diff --name-only --diff-filter=U >&2
    git -C "$WT" rebase --abort >/dev/null 2>&1
    die "rebase 衝突，已 abort；worktree 保留：$WT" 4
fi

CHECK="${LAND_CHECK_QUEUE:-}"
if [ -n "$CHECK" ]; then
    (cd "$WT" && bash -c "$CHECK") >&2 || die "check_queue 失敗" 9
else
    PY="$REPO/.venv/bin/python"; [ -x "$PY" ] || PY=python3
    PROTOCOL_REPO_ROOT="$WT" "$PY" "$TOOLS_DIR/check_queue.py" >&2 || die "check_queue 失敗" 9
fi

git -C "$REPO" merge --ff-only "$BRANCH" >/dev/null 2>&1 \
    || die "主樹 ff 失敗（主樹相關檔案有未提交改動？），可重試；worktree 保留" 3
git -C "$REPO" worktree remove "$WT" || die "已落地，但 worktree 移不掉：$WT" 0
git -C "$REPO" branch -d "$BRANCH" >/dev/null || die "已落地，但 branch 刪不掉：$BRANCH" 0
printf '已落地：%s -> %s\n' "$BRANCH" "$TRUNK"
