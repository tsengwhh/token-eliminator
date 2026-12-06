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

清理 .worktrees/ 下的 push-*／dl-* 工作樹（git 拒絕的保留）。
在飛 PUSH 與有行程 cwd 的 dl 樹保留。已併分支用 -d；未併 dl-*／push/*
過 SWEEP_BRANCH_RETENTION_DAYS（預設 7）天且未被未結票點名，記 SHA 後用 -D。
--dry-run 只列候選與保留原因。
USAGE
        exit 0 ;;
    '') : ;;
    *) die "不認得的參數：$1" ;;
esac

REPO="$(repo_root)"
WT_DIR="$REPO/.worktrees"
RETENTION="${SWEEP_BRANCH_RETENTION_DAYS:-7}"
[[ "$RETENTION" =~ ^[0-9]+$ ]] && [ "$RETENTION" -gt 0 ] || die '保留期必須是正整數天。'
CUTOFF=$(( $(date +%s) - RETENTION * 86400 ))
STATE_DIR="$("$PY" - "$TOOLS_DIR" <<'PYEOF'
import sys
sys.path.insert(0, sys.argv[1] + '/lib')
from board_model import push_state_dir
print(push_state_dir())
PYEOF
)" || die '無法讀取 state 目錄。'

live_cwd() {
    "$PY" - "$1" <<'PYEOF'
import os
import sys
from pathlib import Path
root = Path(sys.argv[1]).resolve()
for entry in Path('/proc').iterdir():
    if not entry.name.isdigit():
        continue
    try:
        cwd = Path(os.readlink(entry / 'cwd'))
    except (FileNotFoundError, PermissionError):
        continue
    if cwd == root or root in cwd.parents:
        raise SystemExit(0)
raise SystemExit(1)
PYEOF
}

ticket_reference() {
    "$PY" - "$REPO" "$1" <<'PYEOF'
import subprocess
import sys
from pathlib import Path
repo, branch = sys.argv[1:]
result = subprocess.run(['git', '-C', repo, 'grep', '-lzF', '--', branch,
                         '.scratch/*/issues/*.md'], capture_output=True)
if result.returncode not in (0, 1):
    raise SystemExit(2)
for name in result.stdout.decode().split('\0'):
    if not name:
        continue
    lines = (Path(repo) / name).read_text().splitlines()
    status = lines[0].removeprefix('Status:').strip() if lines else ''
    if status not in ('resolved', 'wontfix'):
        print(name)
        break
PYEOF
}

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

managed_branch() {
    case "$1" in
        push/*|push-*|dl-*) return 0 ;;
        *) return 1 ;;
    esac
}

process_entry() {  # process_entry <path> <branch, empty if detached>
    local path="$1" branch="$2"
    case "$path" in
        "$WT_DIR"/*) : ;;
        *) return 0 ;;
    esac
    local name
    name="$(basename "$path")"
    case "$name" in
        push-*|dl-*) : ;;
        *) return 0 ;;
    esac
    if [ -z "$branch" ]; then
        printf 'detached，不動：%s\n' "$path"
        return 0
    fi
    managed_branch "$branch" || return 0
    if grep -qxF "$name" <<<"$LOCKED"; then
        printf '鎖被持有，不動：%s（run %s）\n' "$path" "$name"
        return 0
    fi
    if [[ "$name" == dl-* ]] && live_cwd "$path"; then
        printf '行程 cwd 在樹內，不動：%s\n' "$path"
        return 0
    fi
    if [ "$DRY_RUN" -eq 1 ]; then
        local lease_out lease_rc=0
        lease_out="$("$PY" -S "$TOOLS_DIR/lib/worktree_lease.py" check --repo "$REPO" --name "$name" 2>&1)" || lease_rc=$?
        case "$lease_rc" in
            0)
                printf '會嘗試清：%s（branch %s）\n' "$path" "$branch"
                ;;
            10)
                printf '租約被持有，不動：%s（%s）\n' "$path" "$lease_out"
                ;;
            11)
                printf '租約不可讀，保守保留：%s（%s）\n' "$path" "$lease_out"
                ;;
            *)
                printf '租約檢查失敗，保守保留：%s（exit %d：%s）\n' "$path" "$lease_rc" "$lease_out"
                ;;
        esac
        return 0
    fi
    local size err guard_rc=0 lease_msg
    size="$(du -sb "$path" 2>/dev/null | cut -f1)"
    err="$(mktemp)"
    "$PY" -S "$TOOLS_DIR/lib/worktree_lease.py" guard-remove --repo "$REPO" --name "$name" -- git -C "$REPO" worktree remove "$path" 2>"$err" || guard_rc=$?
    case "$guard_rc" in
        0)
            REMOVED_TREES=$((REMOVED_TREES + 1))
            FREED_BYTES=$((FREED_BYTES + ${size:-0}))
            printf '清了：%s\n' "$path"
            ;;
        10)
            lease_msg="$(tr '\n' ' ' <"$err")"
            printf '租約被持有，不動：%s（%s）\n' "$path" "${lease_msg% }"
            ;;
        11)
            lease_msg="$(tr '\n' ' ' <"$err")"
            printf '租約不可讀，保守保留：%s（%s）\n' "$path" "${lease_msg% }"
            ;;
        *)
            REJECTED+=("worktree remove 被拒絕：$path -- $(tr '\n' ' ' <"$err")")
            ;;
    esac
    rm -f "$err"
}

path='' branch=''
while IFS= read -r line; do
    case "$line" in
        'worktree '*)
            [ -n "$path" ] && process_entry "$path" "$branch"
            path="${line#worktree }"; branch=''
            ;;
        'branch '*)
            branch="${line#branch refs/heads/}"
            ;;
    esac
done < <(git -C "$REPO" worktree list --porcelain)
[ -n "$path" ] && process_entry "$path" "$branch"

process_orphan_branch() {  # process_orphan_branch <branch>
    local branch="$1"
    local lease_name="${branch##*/}"
    if grep -qxF "$lease_name" <<<"$LOCKED"; then
        printf '鎖被持有，不動：%s（run %s）\n' "$branch" "$lease_name"
        return 0
    fi
    local lease_out lease_rc=0
    lease_out="$("$PY" -S "$TOOLS_DIR/lib/worktree_lease.py" check --repo "$REPO" --name "$lease_name" 2>&1)" || lease_rc=$?
    case "$lease_rc" in
        0) : ;;
        10)
            printf '租約被持有，不動：%s（%s）\n' "$branch" "$lease_out"
            return 0
            ;;
        11)
            printf '租約不可讀，保守保留：%s（%s）\n' "$branch" "$lease_out"
            return 0
            ;;
        *)
            printf '租約檢查失敗，保守保留：%s（exit %d：%s）\n' "$branch" "$lease_rc" "$lease_out"
            return 0
            ;;
    esac
    local reference sha stamp err
    if ! reference="$(ticket_reference "$branch")"; then
        REJECTED+=("未結票查詢失敗，保留：$branch")
        return 0
    fi
    if [ -n "$reference" ]; then
        printf '保留：%s（被 %s 點名）\n' "$branch" "$reference"
        return 0
    fi
    if git -C "$REPO" merge-base --is-ancestor "$branch" HEAD; then
        if [ "$DRY_RUN" -eq 1 ]; then
            printf '會嘗試清：%s（無 worktree）\n' "$branch"
            return 0
        fi
        err="$(mktemp)"
        if git -C "$REPO" branch -d "$branch" >/dev/null 2>"$err"; then
            REMOVED_BRANCHES=$((REMOVED_BRANCHES + 1))
            printf '清了 branch：%s\n' "$branch"
        else
            REJECTED+=("branch -d 被拒絕：$branch -- $(tr '\n' ' ' <"$err")")
        fi
    else
        case "$branch" in
            dl-*|push/*) : ;;
            *) REJECTED+=("branch -d 被拒絕：$branch -- 未併回，保留") ; return 0 ;;
        esac
        sha="$(git -C "$REPO" rev-parse "$branch")" || return 1
        stamp="$(git -C "$REPO" show -s --format=%ct "$sha")" || return 1
        if [ "$stamp" -ge "$CUTOFF" ]; then
            printf '保留：%s（未滿 %s 天）\n' "$branch" "$RETENTION"
            return 0
        fi
        if [ "$DRY_RUN" -eq 1 ]; then
            printf '會刪 branch（-D）：%s %s，原因：未併回、超過 %s 天且無未結票點名\n' "$branch" "$sha" "$RETENTION"
            return 0
        fi
        if ! mkdir -p "$STATE_DIR" || ! printf '%s %s %s\n' "$(date -u +%FT%TZ)" "$branch" "$sha" >> "$STATE_DIR/swept_branches.log"; then
            REJECTED+=("SHA 記錄失敗，保留：$branch")
            return 0
        fi
        err="$(mktemp)"
        if git -C "$REPO" branch -D "$branch" >/dev/null 2>"$err"; then
            REMOVED_BRANCHES=$((REMOVED_BRANCHES + 1))
            printf '清了過期 branch：%s %s\n' "$branch" "$sha"
        else
            REJECTED+=("branch -D 被拒絕：$branch -- $(tr '\n' ' ' <"$err")")
        fi
    fi
    rm -f "$err"
}

ATTACHED_BRANCHES="$(git -C "$REPO" worktree list --porcelain | sed -n 's/^branch refs\/heads\///p')"
while IFS= read -r orphan; do
    [ -n "$orphan" ] || continue
    managed_branch "$orphan" || continue
    if grep -qxF "$orphan" <<<"$ATTACHED_BRANCHES"; then
        continue
    fi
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
