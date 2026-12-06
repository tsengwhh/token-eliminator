#!/usr/bin/env bash
source "$(dirname "${BASH_SOURCE[0]}")/lib/protocol_roots.sh"
#: role: cli
set -uo pipefail

TOOLS_DIR="$PROTOCOL_CORE_ROOT/tools"
source "$PROTOCOL_CORE_ROOT/tools/lib/pytest_par.sh"
NEEDS_REVERIFY="$TOOLS_DIR/needs_reverify.sh"
PY="$PROTOCOL_REPO_ROOT/.venv/bin/python"
[ -x "$PY" ] || PY=python3

target_repo_root() {
    local common
    common="$(git rev-parse --path-format=absolute --git-common-dir 2>/dev/null)" \
        || die "目前所在目錄不是 git repo——這支工具用 cwd 判斷要操作哪個 repo。"
    dirname "$common"
}

usage() {
    cat <<'USAGE'
usage: integrate.sh <worktree path | run id>
       integrate.sh --prune [--dry-run] [--yes]
       integrate.sh --post-merge <worktree> [-- <測試指令...>]   （樂觀路徑，issues/223）

一行做完 舊路徑（.protocol/docs/agents/integration.md〈舊路徑〉）的中後兩段：merge master、（需要時）make verify、
--ff-only、worktree remove、branch -d。中段是 needs_reverify.sh --integrate，
不是第二份實作。

  <worktree path>   .worktrees/ 底下那棵樹的路徑（相對或絕對都可以）。
  <run id>          PUSH 那一棒的 run id（例如 push-20260817T221104-3584427）；
                    worktree 名字與 run id 是同一個字串，查表就找得到
                    （<repo>/.worktrees/<run id>）。

exit 碼（五個失敗各自一個，不摺成 1）：
  0   全部完成：master 已前進，worktree 與 branch 都清掉了。
  10  工作區沒 commit 乾淨——先處理，這支工具不會替你決定要不要丟。
  11  merge 衝突——人要解，衝突狀態原樣留著。
  12  make verify 紅——merge commit 留著，改完重跑這支工具。
  13  --ff-only 輸掉 race，或第二次檢查又要重跑——master 在你驗證期間又動了，
      這是 CLAUDE.md 要的「大聲失敗」，不會自動重試。
  14  worktree remove 或 branch -d 被 git 拒絕——git 自己的檢查是安全網，
      這支工具不會加任何旗標去繞過它。
  15  --ff-only 成功但 master 沒有前進（Already up to date）——十之八九是
      忘了 commit，什麼都沒合併，不清理。
  16  （--post-merge）branch 動到 .scratch/，而 check_queue.py --rows-only 說票頭與
      QUEUE.md 不一致（issues/250）——不 ff、不清理、不自動 --fix，哪一邊對是判斷。
  2   用法錯誤（參數、路徑解析不出來）。

--prune：掃 .worktrees/ 底下每一棵樹，三個條件都成立才刪一棵——
branch 已經是 master 的祖先、沒有 PUSH 在飛的鎖握著它、
git worktree remove／branch -d 本身肯做。三個都是布林，缺一不刪。

  預設（不加任何旗標）只印出會刪什麼，不動任何東西——這是刻意的預設值：
  一棵陳舊 worktree 被誤刪無法挽回，而 --prune 的呼叫者往往是順手清理，
  不是正在盯著輸出核對每一行。要真的刪，加 --yes。
  --dry-run 是這個預設值的明講版本，接受它只是避免打錯字被當成未知選項。
USAGE
}

die() { printf '%s\n' "$1" >&2; exit 2; }

resolve_worktree() {  # resolve_worktree <arg> -- prints an absolute path, or dies
    local arg="$1" candidate
    if [ -d "$arg" ]; then
        candidate="$(cd "$arg" && pwd -P)" || die "進不去這個路徑：$arg"
    else
        candidate="$(target_repo_root)/.worktrees/$arg"
        [ -d "$candidate" ] || die "找不到 worktree：'$arg' 不是路徑，也不是 .worktrees/$arg"
    fi
    git -C "$candidate" rev-parse --git-dir >/dev/null 2>&1 \
        || die "不是 git worktree：$candidate"
    printf '%s\n' "$candidate"
}

report_merge_conflict() {
    local wt="$1" mode="${2:-post-merge}" conflicts recent
    conflicts="$(git -C "$wt" diff --name-only --diff-filter=U 2>/dev/null)"
    recent="$(git -C "$wt" log --oneline -n 5 HEAD..MERGE_HEAD 2>/dev/null)"
    printf '\nmerge 衝突，衝突狀態原樣留著：%s\n' "$wt" >&2
    if [ -n "$conflicts" ]; then
        printf '衝突檔：\n%s\n' "$conflicts" >&2
    fi
    if [ -n "$recent" ]; then
        printf 'master 最近併入的 commit：\n%s\n' "$recent" >&2
    fi
    if [ "$mode" = legacy ]; then
        printf '指引：解衝突並 commit 後重新跑 make verify，再重跑 integrate.sh（或 git merge --abort）。\n' >&2
    else
        printf '指引：解衝突、commit 並重跑覆蓋測試後重跑 integrate.sh --post-merge（最多 2 次；語意不明則 git merge --abort 交 needs-triage）。\n' >&2
    fi
}

integrate_one() {
    local arg="$1"
    local WT REPO COMMON BRANCH DIRTY
    WT="$(resolve_worktree "$arg")"
    COMMON="$(git -C "$WT" rev-parse --path-format=absolute --git-common-dir 2>/dev/null)" \
        || die "問不出主樹的位置：$WT"
    REPO="$(dirname "$COMMON")"
    BRANCH="$(git -C "$WT" rev-parse --abbrev-ref HEAD 2>/dev/null)"
    [ -n "$BRANCH" ] && [ "$BRANCH" != HEAD ] \
        || die "這棵樹是 detached HEAD，沒有具名 branch 可以 --ff-only：$WT"

    DIRTY="$(git -C "$WT" status --porcelain)"
    if [ -n "$DIRTY" ]; then
        printf '工作區沒 commit 乾淨，先處理再跑這支工具（CLAUDE.md：不確定要不要丟的東西，\n' >&2
        printf '這支工具不會替你決定）：\n%s\n' "$DIRTY" >&2
        exit 10
    fi

    local ATTEMPT_OUT ATTEMPT_RC
    attempt_integrate() {  # attempt_integrate <label for the printed header>
        printf '\n== needs_reverify.sh --integrate（%s）==\n' "$1"
        ATTEMPT_OUT="$(bash "$NEEDS_REVERIFY" --integrate "$WT" 2>&1)"
        ATTEMPT_RC=$?
        printf '%s\n' "$ATTEMPT_OUT"
    }

    classify_and_exit() {  # classify_and_exit <exit code> <captured output>
        if [ "$1" -eq 3 ]; then
            printf '\n什麼都沒有合併進去（Already up to date）——不清理，十之八九是忘了 commit：%s\n' \
                "$WT" >&2
            exit 15
        fi
        if grep -q '要重跑' <<<"$2"; then
            printf '\nmaster 在你跑 make verify 期間又動了非文件檔案——第二次還是要重跑，\n' >&2
            printf '不會自動重試，重跑一次這支工具。\n' >&2
            exit 13
        fi
        if grep -q '輸掉 race' <<<"$2"; then
            printf '\n輸掉 race：不會自動重試，重跑一次這支工具。\n' >&2
            exit 13
        fi
        if grep -q 'merge 沒有乾淨完成' <<<"$2"; then
            report_merge_conflict "$WT" "legacy"
            exit 11
        fi
        printf '\n未預期的結果（exit %s），上面是完整輸出，人工核對。\n' "$1" >&2
        exit 1
    }

    attempt_integrate '第一次'
    if [ "$ATTEMPT_RC" -eq 0 ]; then
        : # master already advanced; fall through to cleanup below
    elif [ "$ATTEMPT_RC" -eq 1 ] && grep -q '要重跑' <<<"$ATTEMPT_OUT"; then
        local MASTER_SHA
        MASTER_SHA="$(git -C "$REPO" rev-parse --verify master 2>/dev/null)" \
            || die "問不出 master：$REPO"
        printf '\n== git -C %s merge %s ==\n' "$WT" "${MASTER_SHA:0:7}"
        if ! git -C "$WT" merge "$MASTER_SHA" -m "Merge master (${MASTER_SHA:0:7}) into $BRANCH"; then
            report_merge_conflict "$WT" legacy
            exit 11
        fi
        printf '\n== make -C %s verify ==\n' "$WT"
        if ! make -C "$WT" verify; then
            printf '\nmake verify 紅：merge commit 留著，改完重跑這支工具。\n' >&2
            exit 12
        fi
        attempt_integrate '第二次，verify 已過'
        [ "$ATTEMPT_RC" -eq 0 ] || classify_and_exit "$ATTEMPT_RC" "$ATTEMPT_OUT"
    else
        classify_and_exit "$ATTEMPT_RC" "$ATTEMPT_OUT"
    fi

    printf '\n== git -C %s worktree remove %s ==\n' "$REPO" "$WT"
    if ! git -C "$REPO" worktree remove "$WT"; then
        printf '\nworktree remove 被 git 拒絕——它自己的檢查就是安全網，這支工具不加旗標繞過。\n' >&2
        printf '八成是還有東西沒 commit 乾淨，或有別的行程還在裡面：%s\n' "$WT" >&2
        exit 14
    fi
    printf '\n== git -C %s branch -d %s ==\n' "$REPO" "$BRANCH"
    if ! git -C "$REPO" branch -d "$BRANCH"; then
        printf '\nbranch -d 被 git 拒絕——worktree 已經清掉，只剩這條 branch，手動核對：%s\n' \
            "$BRANCH" >&2
        exit 14
    fi

    printf '\n完成：master = %s，%s 與 branch %s 都清掉了。\n' \
        "$(git -C "$REPO" rev-parse master)" "$WT" "$BRANCH"
}

post_merge_one() {  # post_merge_one <worktree> [-- <test command...>]
    local arg="$1"; shift
    local -a TEST_CMD=()
    if [ "${1:-}" = '--' ]; then shift; TEST_CMD=("$@"); fi
    local WT COMMON REPO BRANCH WT_CORE
    WT="$(resolve_worktree "$arg")"
    WT_CORE="$(protocol_companion_root "$WT")"
    COMMON="$(git -C "$WT" rev-parse --path-format=absolute --git-common-dir 2>/dev/null)" \
        || die "問不出主樹的位置：$WT"
    REPO="$(dirname "$COMMON")"
    BRANCH="$(git -C "$WT" rev-parse --abbrev-ref HEAD 2>/dev/null)"
    python3 -S "$TOOLS_DIR/lib/integrate_ops.py" --preflight "$WT" "$BRANCH" || exit $?

    local QLOCK QWAIT="${INTEGRATE_QUEUE_WAIT:-1800}" QSTART=$SECONDS QPID
    QLOCK="$(bash -c 'source "$1/lib/repo_lock_scope.sh"; integration_queue_lock "$2"' _ "$TOOLS_DIR" "$REPO")"
    if mkdir -p "$(dirname "$QLOCK")" 2>/dev/null && exec 9>"$QLOCK"; then
        flock -x -w "$QWAIT" 9 &
        QPID=$!
        trap 'kill "$QPID" 2>/dev/null; wait "$QPID" 2>/dev/null; exit 143' TERM
        if wait "$QPID"; then
            [ $((SECONDS - QSTART)) -gt 1 ] \
                && printf '排隊等前面的整合：%s 秒\n' "$((SECONDS - QSTART))" >&2
        else
            printf '排隊逾時（%s 秒），照舊競爭\n' "$((SECONDS - QSTART))" >&2
        fi
        trap - TERM
    fi

    local YLOCK YWAIT="${INTEGRATE_YIELD_WAIT:-300}" YSTART=$SECONDS
    YLOCK="$(bash -c 'source "$1/lib/repo_lock_scope.sh"; integration_yield_lock "$2"' _ "$TOOLS_DIR" "$REPO")"
    if mkdir -p "$(dirname "$YLOCK")" 2>/dev/null && exec 7>"$YLOCK"; then
        if flock -s -w "$YWAIT" 7; then
            [ $((SECONDS - YSTART)) -gt 1 ] \
                && printf '等 trunk 驗證跑完：%s 秒\n' "$((SECONDS - YSTART))" >&2
        else
            printf '等 trunk 驗證逾時（%s 秒），照跑\n' "$((SECONDS - YSTART))" >&2
        fi
    fi

    python3 -S "$TOOLS_DIR/lib/integrate_ops.py" "$PROTOCOL_CORE_ROOT" "$WT_CORE" "$WT" "$REPO" "$BRANCH" "${TEST_CMD[@]}"
    return $?
}


locked_run_ids() {
    "$PY" -S - "$TOOLS_DIR" <<'PYEOF'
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

prune() {
    local dry_run=1
    while [ $# -gt 0 ]; do
        case "$1" in
            --dry-run) dry_run=1; shift ;;
            --yes) dry_run=0; shift ;;
            *) die "--prune 不認得的參數：$1" ;;
        esac
    done

    local repo wt_dir
    repo="$(target_repo_root)"
    wt_dir="$repo/.worktrees"
    if [ ! -d "$wt_dir" ]; then
        printf '沒有 %s，沒有東西可以清。\n' "$wt_dir"
        return 0
    fi

    local LOCKED
    if ! LOCKED="$(locked_run_ids)"; then
        printf '棒的狀態目錄讀不到，保守視為有棒在飛，不動任何 worktree。\n' >&2
        return 0
    fi

    process_entry() {  # process_entry <path> <branch, empty if detached>
        local path="$1" branch="$2" name
        case "$path" in
            "$wt_dir"/*) : ;;
            *) return 0 ;;
        esac
        if [ -z "$branch" ]; then
            printf 'detached，不動：%s\n' "$path"
        elif ! git -C "$repo" merge-base --is-ancestor "$branch" master; then
            printf '未併入 master，不動：%s（branch %s）\n' "$path" "$branch"
        elif grep -qxF "$branch" <<<"$LOCKED"; then
            printf '已併入，但鎖被持有，不動：%s（run %s）\n' "$path" "$branch"
        else
            name="$(basename "$path")"
            if [ "$dry_run" -eq 1 ]; then
                local lease_out lease_rc
                lease_out="$("$PY" -S "$TOOLS_DIR/lib/worktree_lease.py" check --repo "$repo" --name "$name" 2>&1)"
                lease_rc=$?
                lease_out="${lease_out//$'\n'/ }"
                if [ "$lease_rc" -eq 0 ]; then
                    printf '會刪：%s（branch %s，已併入 master，無鎖）\n' "$path" "$branch"
                elif [ "$lease_rc" -eq 10 ]; then
                    printf '生存期租約被持有，不動：%s（%s）\n' "$path" "$lease_out"
                elif [ "$lease_rc" -eq 11 ]; then
                    printf '生存期租約不可讀，保守不動：%s（%s）\n' "$path" "$lease_out"
                else
                    printf '生存期租約檢查失敗（exit %s），保守不動：%s（%s）\n' "$lease_rc" "$path" "$lease_out" >&2
                fi
            else
                local err guard_rc reason
                err="$(mktemp)"
                "$PY" -S "$TOOLS_DIR/lib/worktree_lease.py" guard-remove --repo "$repo" --name "$name" -- git -C "$repo" worktree remove "$path" 2>"$err"
                guard_rc=$?
                if [ "$guard_rc" -eq 0 ]; then
                    if git -C "$repo" branch -d "$branch" >/dev/null 2>&1; then
                        printf '刪了：%s（branch %s）\n' "$path" "$branch"
                    else
                        printf 'worktree 清掉了，但 branch -d 被拒絕，手動核對：%s\n' "$branch"
                    fi
                elif [ "$guard_rc" -eq 10 ]; then
                    reason="$(cat "$err")"
                    reason="${reason//$'\n'/ }"
                    printf '生存期租約被持有，不動：%s（%s）\n' "$path" "$reason"
                elif [ "$guard_rc" -eq 11 ]; then
                    reason="$(cat "$err")"
                    reason="${reason//$'\n'/ }"
                    printf '生存期租約不可讀，保守不動：%s（%s）\n' "$path" "$reason"
                else
                    printf 'worktree remove 被拒絕，不動：%s\n' "$path"
                    cat "$err" >&2
                fi
                rm -f "$err"
            fi
        fi
    }

    local path='' branch=''
    while IFS= read -r line; do
        case "$line" in
            'worktree '*)
                [ -n "$path" ] && process_entry "$path" "$branch"
                path="${line#worktree }"; branch=''
                ;;
            'branch '*) branch="${line#branch refs/heads/}" ;;
        esac
    done < <(git -C "$repo" worktree list --porcelain)
    [ -n "$path" ] && process_entry "$path" "$branch"

    if [ "$dry_run" -eq 1 ]; then
        printf '\n以上是預覽（預設值），要真的刪加 --yes。\n'
    fi
}

case "${1:-}" in
    -h|--help) usage; exit 0 ;;
    --prune)
        shift
        prune "$@"
        ;;
    --post-merge)
        shift
        [ "$#" -ge 1 ] || die "--post-merge 要給一個 worktree 路徑或 run id"
        post_merge_one "$@"
        ;;
    '')
        usage >&2
        exit 2
        ;;
    -*)
        die "不認得的參數：$1"
        ;;
    *)
        [ "$#" -eq 1 ] || die "只吃一個 worktree 路徑或 run id"
        integrate_one "$1"
        ;;
esac
