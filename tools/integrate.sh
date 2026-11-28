#!/usr/bin/env bash
source "$(dirname "${BASH_SOURCE[0]}")/lib/protocol_roots.sh"
#: role: cli
# tools/integrate.sh -- automate the two hand-typed halves of CLAUDE.md's
# integration sequence (`session-workflow/issues/120`).
#
#   tools/integrate.sh <worktree path | run id>
#   tools/integrate.sh --prune [--dry-run] [--yes]
#
# The middle third (merge master into the worktree, decide whether a rerun of
# `make verify` is owed, `--ff-only` into master) is `needs_reverify.sh
# --integrate` -- this script calls it rather than re-deriving the same
# boolean a second time (`issues/120`, design point 1: "這個 repo 對第二份
# 會分岔的拷貝付過太多次"). What this script adds is the front half
# (`make verify`, only run when `needs_reverify.sh` actually says a rerun is
# owed) and the back half (`git worktree remove` and `git branch -d`, neither
# with any escape hatch -- git's own refusal to remove a dirty or unmerged
# worktree/branch is the safety net, per CLAUDE.md).
#
# Every step that has an exit code gets its own, distinct one (listed in
# `usage()` below) rather than folding five different failures into one
# `exit 1` -- that is the shape CLAUDE.md calls out as hiding which step
# broke.
#
# No `cd` anywhere in this file: every git call is `git -C <absolute path>`,
# and `make verify` runs via `make -C <absolute path> verify` for the same
# reason CLAUDE.md gives (`session-workflow/issues/21`/`35`: a
# `merge --ff-only` typed from inside the worktree merged the branch into
# itself and reported "Already up to date" -- the second way that message
# happens, and it reads identically to "you forgot to commit").
set -uo pipefail

# Where *this script* lives -- used only to find its sibling tools
# (`needs_reverify.sh`, `board.py`), never to guess which repo to operate on.
TOOLS_DIR="$PROTOCOL_CORE_ROOT/tools"
source "$PROTOCOL_CORE_ROOT/tools/lib/pytest_par.sh"
# These calls run the worktree's own tools on the worktree: pin their root to it.
NEEDS_REVERIFY="$TOOLS_DIR/needs_reverify.sh"
PY="$PROTOCOL_REPO_ROOT/.venv/bin/python"
[ -x "$PY" ] || PY=python3

# The repo whose `.worktrees/` this run operates on: the one containing the
# current directory, exactly like `new_worktree.sh` resolves its own repo.
# Deliberately *not* `$TOOLS_DIR/..` -- a consumer can vendor this script
# without also being the repo it stands in (`session-workflow/issues/94`'s
# whole point), and pinning to the script's own install location would make
# `--prune` silently scan the wrong tree for that consumer. It also has to
# stay this way to be tested at all: a test cannot exercise "does --prune
# leave the real repo's 22 worktrees alone" against the very worktrees it is
# trying not to touch.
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

# ============================================================================
# main mode: integrate one worktree
# ============================================================================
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

    # Runs `needs_reverify.sh --integrate`, prints its output, and leaves the
    # result in $ATTEMPT_OUT / $ATTEMPT_RC. Two module-level variables rather
    # than a return value: bash functions cannot return a string and an exit
    # code at once, and both are needed by every caller below.
    local ATTEMPT_OUT ATTEMPT_RC
    attempt_integrate() {  # attempt_integrate <label for the printed header>
        printf '\n== needs_reverify.sh --integrate（%s）==\n' "$1"
        ATTEMPT_OUT="$(bash "$NEEDS_REVERIFY" --integrate "$WT" 2>&1)"
        ATTEMPT_RC=$?
        printf '%s\n' "$ATTEMPT_OUT"
    }

    # Anything that is not "0 (done)" or "1 with 要重跑 (needs the manual
    # round)" ends the script here. Classified by the distinctive sentence
    # `needs_reverify.sh` itself prints for each case, not by raw exit code --
    # a git merge conflict and a lost `--ff-only` race can both come back as
    # plain "1", so the number alone cannot tell them apart.
    classify_and_exit() {  # classify_and_exit <exit code> <captured output>
        if [ "$1" -eq 3 ]; then
            printf '\n什麼都沒有合併進去（Already up to date）——不清理，十之八九是忘了 commit：%s\n' \
                "$WT" >&2
            exit 15
        fi
        # Only reachable here on the *second* attempt (the first one's own
        # 要重跑 is intercepted before this function is ever called) -- so this
        # means master moved again, with more non-document files, during the
        # `make verify` we just ran. Same bucket as a lost `--ff-only`: master
        # would not hold still long enough to integrate against.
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
            printf '\nmerge 衝突，人要解，衝突狀態原樣留著：%s\n' "$WT" >&2
            exit 11
        fi
        printf '\n未預期的結果（exit %s），上面是完整輸出，人工核對。\n' "$1" >&2
        exit 1
    }

    attempt_integrate '第一次'
    if [ "$ATTEMPT_RC" -eq 0 ]; then
        : # master already advanced; fall through to cleanup below
    elif [ "$ATTEMPT_RC" -eq 1 ] && grep -q '要重跑' <<<"$ATTEMPT_OUT"; then
        # The manual half of CLAUDE.md's sequence: merge, then verify, only
        # because `needs_reverify.sh` just said the existing verify no longer
        # covers what master carries.
        local MASTER_SHA
        MASTER_SHA="$(git -C "$REPO" rev-parse --verify master 2>/dev/null)" \
            || die "問不出 master：$REPO"
        printf '\n== git -C %s merge %s ==\n' "$WT" "${MASTER_SHA:0:7}"
        if ! git -C "$WT" merge "$MASTER_SHA" -m "Merge master (${MASTER_SHA:0:7}) into $BRANCH"; then
            printf '\nmerge 衝突，人要解，衝突狀態原樣留著：%s\n' "$WT" >&2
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

    # --- cleanup: the back half, and neither step carries an escape hatch ---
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

# ============================================================================
# --post-merge mode (issues/223): the optimistic path
# ============================================================================
# No verify lock on the critical path: the full suite runs afterwards, once,
# in `trunk_verify.sh` against master. That is also why a lost `--ff-only` race
# is retried here (merge master in again, rerun the optional command) -- the
# pre-merge path refuses to retry only because a retry means rerunning the whole
# suite, and this path has none on its critical path.
POST_MERGE_RETRIES=3

# issues/243: a merge conflict confined to `.scratch/QUEUE.md` table rows is a
# table lookup, not a judgment. Returns 0 only when the conflict was resolved
# AND committed; any other outcome returns 1 with the conflict left untouched.
resolve_queue_only_conflict() {  # resolve_queue_only_conflict <worktree>
    local WT="$1" UNMERGED
    local WT_CORE="$(protocol_companion_root "$WT")"
    UNMERGED="$(git -C "$WT" diff --name-only --diff-filter=U)"
    [ "$UNMERGED" = '.scratch/QUEUE.md' ] || return 1
    python3 "$TOOLS_DIR/internal/queue_merge.py" "$WT/.scratch/QUEUE.md" "$WT" || return 1
    [ -f "$WT_CORE/tools/check_queue.py" ] || return 1
    PROTOCOL_REPO_ROOT="$WT" python3 "$WT_CORE/tools/check_queue.py" --rows-only || return 1
    git -C "$WT" add .scratch/QUEUE.md || return 1
    git -C "$WT" commit --no-edit || return 1
    printf 'QUEUE.md 列衝突已自動解\n'
}

# related_flake_confirmed <pytest-output>: 1-20 `FAILED` nodes that pass 3 solo
# reruns are a flake (`issues/506`); logged to integrate-flakes.tsv, never to
# trunk's flakes.tsv. Anything else returns 1.
related_flake_confirmed() {
    local out="$1" node attempt scope state stamp
    local -a nodes
    mapfile -t nodes < <(awk '/^FAILED / { name = substr($0, 8); sub(/ - .*/, "", name); print name }' "$out")
    [ "${#nodes[@]}" -ge 1 ] && [ "${#nodes[@]}" -le 20 ] || return 1
    for attempt in 1 2 3; do
        printf '\n== 相關測試單跑確認 %s/3（%s 條）==\n' "$attempt" "${#nodes[@]}"
        ( cd "$WT" && timeout 600 env -u PYTEST_ADDOPTS "$RPY" -m pytest -q -p no:xdist "${nodes[@]}" ) 7>&- 9>&- || return 1
    done
    printf '相關測試 flake：%s 條，單跑 3 次皆綠，照常整合\n' "${#nodes[@]}"
    printf '  %s\n' "${nodes[@]}"
    scope="$(bash -c 'source "$1/lib/repo_lock_scope.sh"; repo_scope_id "$2"' _ "$TOOLS_DIR" "$REPO")"
    state="${XDG_STATE_HOME:-$HOME/.local/state}/claude-trunk-verify-$scope"
    mkdir -p "$state"
    stamp="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    for node in "${nodes[@]}"; do
        printf '%s\t%s\t%s\n' "$stamp" "$(git -C "$WT" rev-parse HEAD)" "$node" >> "$state/integrate-flakes.tsv"
    done
}

post_merge_one() {  # post_merge_one <worktree> [-- <test command...>]
    local arg="$1"; shift
    local -a TEST_CMD=()
    if [ "${1:-}" = '--' ]; then shift; TEST_CMD=("$@"); fi
    local WT COMMON REPO BRANCH DIRTY WT_CORE
    WT="$(resolve_worktree "$arg")"
    WT_CORE="$(protocol_companion_root "$WT")"
    COMMON="$(git -C "$WT" rev-parse --path-format=absolute --git-common-dir 2>/dev/null)" \
        || die "問不出主樹的位置：$WT"
    REPO="$(dirname "$COMMON")"
    BRANCH="$(git -C "$WT" rev-parse --abbrev-ref HEAD 2>/dev/null)"
    [ -n "$BRANCH" ] && [ "$BRANCH" != HEAD ] \
        || die "這棵樹是 detached HEAD，沒有具名 branch 可以 --ff-only：$WT"

    DIRTY="$(git -C "$WT" status --porcelain)"
    if [ -n "$DIRTY" ]; then
        printf '工作區沒 commit 乾淨，先處理再跑這支工具：\n%s\n' "$DIRTY" >&2
        exit 10
    fi

    # `issues/417`: queue first, then yield; retain the exclusive queue lock
    # through all retries and the master update. Timeout preserves the old race
    # path. Waiting in a child lets SIGTERM interrupt the bounded flock wait.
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

    # `issues/413`: hold `yield.lock` shared for the whole function (every race
    # retry included) so `trunk_verify.sh` waits instead of contending for CPU.
    # Several integrations may hold it at once. Bounded wait; on timeout run
    # anyway. fd 7 is closed for children, the lock stays with this process.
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

    local attempt=0 MASTER_SHA BEFORE AFTER TESTED_MASTER='' SKIP_TESTS=0
    while true; do
        MASTER_SHA="$(git -C "$REPO" rev-parse --verify master 2>/dev/null)" \
            || die "問不出 master：$REPO"
        printf '\n== git -C %s merge %s ==\n' "$WT" "${MASTER_SHA:0:7}"
        if ! git -C "$WT" merge "$MASTER_SHA" -m "Merge master (${MASTER_SHA:0:7}) into $BRANCH"; then
            if ! resolve_queue_only_conflict "$WT"; then
                printf '\nmerge 衝突，人要解，衝突狀態原樣留著：%s\n' "$WT" >&2
                exit 11
            fi
        fi
        # `issues/285`: on a retry, if master only gained exempt (docs/ticket)
        # files since the master the last round's tests passed against, those
        # results still stand. The regex is `needs_reverify.sh`'s own; any
        # non-exempt path, or no answer from it, means rerun as before.
        SKIP_TESTS=0
        if [ -n "$TESTED_MASTER" ] && [ "$TESTED_MASTER" != "$MASTER_SHA" ]; then
            local EXEMPT_RE CHANGED
            if EXEMPT_RE="$(bash "$TOOLS_DIR/needs_reverify.sh" --exempt-regex)" && [ -n "$EXEMPT_RE" ] \
                    && CHANGED="$(git -c core.quotepath=off -C "$REPO" diff --name-only "$TESTED_MASTER" "$MASTER_SHA")" \
                    && [ -n "$CHANGED" ] \
                    && ! grep -qvE "$EXEMPT_RE" <<< "$CHANGED"; then
                SKIP_TESTS=1
                printf '\nmaster 只多了文件類改動（%s 個檔），沿用上一輪的測試結果（%s）\n' \
                    "$(grep -c '' <<< "$CHANGED")" "${TESTED_MASTER:0:7}"
            fi
        fi
        # `issues/250`: a branch that touches `.scratch/` must leave ticket
        # headers and QUEUE.md agreeing -- a hand-edited line 1 once put an
        # inconsistent ticket on master and turned the trunk verifier red.
        # `--rows-only` for the same reason as `issues/243`: the handoff being
        # merged is by definition not on master yet. Never `--fix` here: which
        # side is right is a judgment. Skipped when the consumer has no
        # check_queue.py, and for branches that did not touch `.scratch/`.
        if git -c core.quotepath=off -C "$WT" diff --name-only "$MASTER_SHA...HEAD" | grep -q '^\.scratch/'; then
            if [ -f "$WT_CORE/tools/check_queue.py" ]; then
                printf '\n== check_queue.py --rows-only（在 %s）==\n' "$WT"
                if ! PROTOCOL_REPO_ROOT="$WT" python3 "$WT_CORE/tools/check_queue.py" --rows-only; then
                    printf '\n票頭與 QUEUE.md 不一致：merge commit 留著，master 沒動，不自動 --fix。\n' >&2
                    exit 16
                fi
            else
                printf '\n（%s 沒有 .protocol/tools/check_queue.py，略過票頭與 QUEUE.md 的一致性檢查）\n' "$WT"
            fi
        fi
        # `issues/237`: consumer-configured seconds-level static checks
        # (`premerge_fast_checks` in `.protocol.json`, default none). Read from
        # the merged worktree so the check list is the one master carries, and
        # rerun on every retry. Same exit as a failing covering command.
        local FAST_CHECKS='' CHECK
        if [ -f "$WT_CORE/tools/lib/protocol_config.py" ]; then
            FAST_CHECKS="$(PROTOCOL_REPO_ROOT="$WT" python3 "$WT_CORE/tools/lib/protocol_config.py" get premerge_fast_checks)" \
                || die "protocol 設定檔無法讀取（premerge_fast_checks）。"
        fi
        while IFS= read -r CHECK; do
            [ -n "$CHECK" ] || continue
            printf '\n== premerge_fast_checks：%s（在 %s）==\n' "$CHECK" "$WT"
            if ! ( cd "$WT" && bash -c "$CHECK" ); then
                printf '\npremerge_fast_checks 紅：%s\nmerge commit 留著，master 沒動。\n' "$CHECK" >&2
                exit 12
            fi
        done <<< "$FAST_CHECKS"
        # `issues/628`: repo-local static guards entry (skipped in consumer
        # repos without `tests/run_static_guards.py`; never deferred by
        # PUSH_TEST_FILE_LIMIT).
        if [ "$SKIP_TESTS" -eq 0 ] && [ -f "$WT/tests/run_static_guards.py" ]; then
            printf '\n== tests/run_static_guards.py（在 %s）==\n' "$WT"
            if ! ( cd "$WT" && python3 tests/run_static_guards.py ) 7>&- 9>&-; then
                printf '\n靜態守衛紅：tests/run_static_guards.py\nmerge commit 留著，master 沒動。\n' >&2
                exit 12
            fi
        fi
        if [ "$SKIP_TESTS" -eq 0 ] && [ "${#TEST_CMD[@]}" -gt 0 ]; then
            printf '\n== %s（在 %s）==\n' "${TEST_CMD[*]}" "$WT"
            if ! ( cd "$WT" && "${TEST_CMD[@]}" ) 7>&- 9>&-; then
                printf '\n測試指令紅：merge commit 留著，master 沒動。\n' >&2
                exit 12
            fi
        fi
        # `issues/278`: tests that mention a changed module, plus the inventory
        # tests for an added file, on top of the covering command -- five trunk
        # reds in one day were all "a test outside the leg's own list". Only
        # when the worktree has `tests/` and a python that can import pytest;
        # `premerge_related_tests` false in `.protocol.json` skips it. The cost
        # is printed; oversized PUSH lists are deferred in full to trunk.
        # The worktree's `.venv` first, then the main tree's: legs' worktrees
        # carry no `.venv` symlink, and system python3 lacks xdist, so without
        # the second step every leg ran its related tests serially (281:
        # 41 files, 4-6 min a round, four rounds).
        local RPY=python3 CAND
        for CAND in "$WT/.venv/bin/python" "$REPO/.venv/bin/python" python3; do
            [ -x "$CAND" ] && { RPY="$CAND"; break; }
        done
        if [ "$SKIP_TESTS" -eq 1 ]; then
            :
        elif [ -f "$WT_CORE/tools/lib/related_tests.py" ] && [ -d "$WT/tests" ] \
                && "$RPY" -c 'import pytest' >/dev/null 2>&1; then
            local RELATED REL_FILES=() REL T
            if ! ( cd "$WT" && PROTOCOL_REPO_ROOT="$WT" python3 "$WT_CORE/tools/lib/related_tests.py" --enabled ); then  # mount-literal
                printf '\n（premerge_related_tests 設為 false，略過相關測試）\n'
            else
                if ! RELATED="$(PROTOCOL_REPO_ROOT="$WT" python3 "$WT_CORE/tools/lib/related_tests.py" --ranked "$MASTER_SHA" HEAD 2>/dev/null)"; then
                    RELATED="$(PROTOCOL_REPO_ROOT="$WT" python3 "$WT_CORE/tools/lib/related_tests.py" "$MASTER_SHA" HEAD)" \
                        || die "related_tests.py 失敗：$WT"
                fi
                while IFS= read -r REL; do
                    [ -n "$REL" ] || continue
                    for T in "${TEST_CMD[@]}"; do
                        case "$T" in "$REL"|*/"${REL##*/}"|"${REL##*/}") continue 2 ;; esac
                    done
                    REL_FILES+=("$REL")
                done <<< "$RELATED"
                if [ "${#REL_FILES[@]}" -gt 0 ]; then
                    local REL_LIMIT
                    REL_LIMIT="$(python3 - "$TOOLS_DIR" "${REL_FILES[@]}" <<'PYEOF'
import os
import sys
sys.path.insert(0, sys.argv[1] + '/hooks')
try:
    import push_suite_guard
except ModuleNotFoundError as exc:
    if exc.name != 'push_suite_guard':
        raise
    push_suite_guard = None
suite_too_large = getattr(push_suite_guard, 'suite_too_large', None)
if suite_too_large is None:
    print('舊協定沒有 suite_too_large，未套用自動相關測試上限，沿用原行為。', file=sys.stderr)
else:
    reason = suite_too_large(sys.argv[2:], os.environ)
    if reason:
        print(getattr(push_suite_guard, 'PUSH_TEST_FILE_LIMIT', 30))
PYEOF
)" || die '自動相關測試上限判斷失敗，停止整合。'
                    local RUN_FILES=("${REL_FILES[@]}")
                    local DEFERRED_FILES=()
                    if [ -n "$REL_LIMIT" ]; then
                        RUN_FILES=("${REL_FILES[@]:0:$REL_LIMIT}")
                        DEFERRED_FILES=("${REL_FILES[@]:$REL_LIMIT}")
                        printf '\n自動相關測試超過上限（共 %s 個檔，上限 %s）：先跑前 %s 個高優先檔，其餘 %s 個延後交給 trunk_verify.sh\n' \
                            "${#REL_FILES[@]}" "$REL_LIMIT" "${#RUN_FILES[@]}" "${#DEFERRED_FILES[@]}"
                        printf '延後：%s\n' "${DEFERRED_FILES[@]}"
                    fi
                    if [ "${#RUN_FILES[@]}" -gt 0 ]; then
                        printf '\n== 相關測試（%s 個檔，issues/278）（在 %s）==\n' "${#RUN_FILES[@]}" "$WT"
                        local T0=$SECONDS
                        # Parallel like `make verify-steps` (`issues/194`): a module many
                        # tests mention (`push_one` -> 41 files, 531 tests) ran 247-357 s
                        # serially and every lost race paid it again. Worker count is
                        # `pytest_par` (`issues/514`), not the Makefile's 6: legs and
                        # the trunk verifier share the machine.
                        local -a XDIST=()
                        local PAR_RAW
                        if "$RPY" -c 'import xdist' >/dev/null 2>&1; then
                            PAR_RAW="$(PROTOCOL_REPO_ROOT="$WT" pytest_par "$RPY" "$WT_CORE")" \
                                || die 'protocol 設定檔無法讀取（push_pytest_addopts）。'
                            read -r -a XDIST <<< "$PAR_RAW"
                        fi
                        local REL_OUT REL_RC
                        REL_OUT="$(mktemp)"
                        ( cd "$WT" && "$RPY" -m pytest -q "${XDIST[@]}" "${RUN_FILES[@]}" ) 7>&- 9>&- 2>&1 | tee "$REL_OUT"
                        REL_RC="${PIPESTATUS[0]}"
                        if [ "$REL_RC" -ne 0 ]; then
                            # `issues/506`: a load flake costs one node, not the file --
                            # rerun the failed nodes alone 3 times, as trunk_verify.sh does.
                            if ! related_flake_confirmed "$REL_OUT"; then
                                rm -f "$REL_OUT"
                                printf '\n相關測試紅：merge commit 留著，master 沒動。\n' >&2
                                exit 12
                            fi
                        fi
                        rm -f "$REL_OUT"
                        printf '相關測試：%s 個檔，%s 秒\n' "${#RUN_FILES[@]}" "$(( SECONDS - T0 ))"
                    fi
                else
                    printf '\n（沒有需要加跑的相關測試）\n'
                fi
            fi
        else
            printf '\n（%s 沒有 .protocol/tools/lib/related_tests.py、tests/ 或 .venv，略過相關測試）\n' "$WT"
        fi
        [ "$SKIP_TESTS" -eq 1 ] || TESTED_MASTER="$MASTER_SHA"
        BEFORE="$(git -C "$REPO" rev-parse master)"
        printf '\n== git -C %s merge --ff-only %s ==\n' "$REPO" "$BRANCH"
        if git -C "$REPO" merge --ff-only "$BRANCH"; then
            AFTER="$(git -C "$REPO" rev-parse master)"
            if [ "$AFTER" = "$BEFORE" ]; then
                printf '\n什麼都沒有合併進去（Already up to date）——不清理，十之八九是忘了 commit：%s\n' \
                    "$WT" >&2
                exit 15
            fi
            break
        fi
        if [ "$BEFORE" = "$MASTER_SHA" ]; then
            printf '\n--ff-only 失敗，但 master 沒有動過——不是 race，人工核對（主樹是否有未提交的改動？）。\n' >&2
            exit 13
        fi
        attempt=$(( attempt + 1 ))
        if [ "$attempt" -gt "$POST_MERGE_RETRIES" ]; then
            printf '\n--ff-only 連輸 %s 次 race，放棄。\n' "$attempt" >&2
            exit 13
        fi
        printf '\nmaster 在期間前進了，重試（第 %s 次）。\n' "$attempt"
    done

    printf '\n== git -C %s worktree remove %s ==\n' "$REPO" "$WT"
    if ! git -C "$REPO" worktree remove "$WT"; then
        printf '\nworktree remove 被 git 拒絕——它自己的檢查就是安全網，這支工具不加旗標繞過。\n' >&2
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

    # Say (never start) whether anyone is verifying master after this merge.
    local lock
    lock="${XDG_RUNTIME_DIR:-/tmp}/claude-trunk-verify-$(bash -c \
        'source "$1/lib/repo_lock_scope.sh"; repo_scope_id "$2"' _ "$TOOLS_DIR" "$REPO")/trunk.lock"
    # `issues/229`: consumers saw this line while a verifier *was* running, and
    # could not tell why. Name the lock that was asked and what it answered, so
    # a false report explains itself instead of teaching people to ignore it.
    if [ ! -e "$lock" ]; then
        printf '沒有驗證者在跑（%s 不存在）：./.protocol/tools/trunk_verify.sh --watch\n' "$lock"
    elif ( exec 8<"$lock" && flock -n 8 ); then
        printf '沒有驗證者在跑（%s 沒有人持有）：./.protocol/tools/trunk_verify.sh --watch\n' "$lock"
    fi
}

# ============================================================================
# --prune mode
# ============================================================================

# Every push run's lock still standing, one run id per line. A worktree's
# branch name *is* its run id by convention (`issues/120` design point 3), so
# membership in this set answers "is a PUSH leg still inside this tree" for
# free -- reusing `board.py`'s own lock probe (`roster._holders`, which walks
# `/proc/[0-9]*/fd` rather than shelling out to `fuser`) instead of writing a
# second one. Hand-opened worktrees (no `push-` run behind them) are simply
# never a member, which is the correct answer for them: nothing holds a lock
# for a tree nothing but a human ever opened.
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
    LOCKED="$(locked_run_ids)"

    # `process_entry` runs once per worktree row, triggered by the *next*
    # "worktree " line starting (or by the loop ending, for the last row) --
    # not by a blank-line separator. A blank-line trigger looked simpler, but
    # `listing="$(cmd; printf '\n')"` cannot carry a trailing blank line
    # through: command substitution strips *all* trailing newlines from
    # captured output, no matter how many are appended, which silently
    # dropped the very last worktree in `git worktree list --porcelain`
    # (found by testing against a fixture with exactly two worktrees, where
    # the second -- and only the second -- never printed).
    process_entry() {  # process_entry <path> <branch, empty if detached>
        local path="$1" branch="$2"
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
        elif [ "$dry_run" -eq 1 ]; then
            printf '會刪：%s（branch %s，已併入 master，無鎖）\n' "$path" "$branch"
        else
            local err
            err="$(mktemp)"
            if git -C "$repo" worktree remove "$path" 2>"$err"; then
                if git -C "$repo" branch -d "$branch" >/dev/null 2>&1; then
                    printf '刪了：%s（branch %s）\n' "$path" "$branch"
                else
                    printf 'worktree 清掉了，但 branch -d 被拒絕，手動核對：%s\n' "$branch"
                fi
            else
                printf 'worktree remove 被拒絕，不動：%s\n' "$path"
                cat "$err" >&2
            fi
            rm -f "$err"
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

# ============================================================================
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
