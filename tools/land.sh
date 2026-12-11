#!/usr/bin/env bash
source "$(dirname "${BASH_SOURCE[0]}")/lib/protocol_roots.sh"
#: usage: ./.protocol/tools/land.sh <worktree> [--claims <檔>] [--snapshot <檔>]
#: role: cli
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

QLOCK="$(bash -c 'source "$1/lib/repo_lock_scope.sh"; integration_queue_lock "$2"' _ "$TOOLS_DIR" "$REPO")"
mkdir -p "$(dirname "$QLOCK")" && exec 9>"$QLOCK" || die "取不到整合佇列鎖：$QLOCK"
flock -x -w "${LAND_QUEUE_WAIT:-1800}" 9 || die "排隊逾時" 3

TRUNK="$(git -C "$REPO" rev-parse --abbrev-ref HEAD)"

if [ -n "$SNAPSHOT" ]; then
    while IFS=$'\t' read -r path sum; do
        [ -n "$path" ] || continue
        now="$(git -C "$REPO" show "$TRUNK:$path" 2>/dev/null | head -n 3 | sha1sum | cut -d' ' -f1)"
        [ "$now" = "$sum" ] || die "票頭已被改，這次結果丟棄：$path" 7
    done < "$SNAPSHOT"
fi

CHANGED="$(git -C "$WT" diff --name-status --no-renames "$TRUNK"...HEAD)"
[ -n "$CHANGED" ] || die "沒有東西可以落地：$BRANCH 相對 $TRUNK 沒有改動" 2

BAD=''
while IFS=$'\t' read -r st path; do
    case "$path" in
        .scratch/QUEUE.md) BAD+="$path"$'\n' ;;
        .scratch/*|docs/*|CLAUDE.md|.claude/skills/*|.agents/skills/*) ;;
        *) BAD+="$path"$'\n' ;;
    esac
done <<< "$CHANGED"
[ -z "$BAD" ] || { printf '%s' "$BAD" >&2; die "有不在白名單的路徑，請改走 integrate.sh" 5; }

while IFS=$'\t' read -r st path; do
    case "$path" in .scratch/*/issues/*.md) ;; *) continue ;; esac
    if [ "$st" != A ]; then
        if [ -z "$CLAIMS" ] || ! grep -qxF "$path" "$CLAIMS"; then
            die "改到不在 --claims 的票：$path" 6
        fi
        continue
    fi
    for key in Red Origin Blocker; do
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
    PROTOCOL_REPO_ROOT="$WT" "$PY" "$TOOLS_DIR/check_queue.py" --rows-only >&2 || die "check_queue 失敗" 9
    while IFS=$'\t' read -r st path; do
        case "$path" in .scratch/*/issues/*.md) ;; *) continue ;; esac
        [ "$st" != D ] || continue
        PROTOCOL_REPO_ROOT="$WT" "$PY" "$TOOLS_DIR/check_queue.py" --ticket "$path" >&2 || die "check_queue 失敗" 9
    done <<< "$CHANGED"
fi

git -C "$REPO" merge --ff-only "$BRANCH" >/dev/null 2>&1 \
    || die "主樹 ff 失敗（主樹相關檔案有未提交改動？），可重試；worktree 保留" 3
git -C "$REPO" worktree remove "$WT" || die "已落地，但 worktree 移不掉：$WT" 0
git -C "$REPO" branch -d "$BRANCH" >/dev/null || die "已落地，但 branch 刪不掉：$BRANCH" 0
printf '已落地：%s -> %s\n' "$BRANCH" "$TRUNK"
