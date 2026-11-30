#!/usr/bin/env bash
source "$(dirname "${BASH_SOURCE[0]}")/lib/protocol_roots.sh"
#: usage: ./.protocol/tools/needs_reverify.sh <worktree>
#: role: cli
set -uo pipefail

EXEMPT_PATTERN="$(cat <<'PATTERN'
grep -vE '^(\.scratch/|docs/|CLAUDE\.md$|COACH\.md$|CONTEXT\.md$|FITTER\.md$|TRAINING_STATE\.md$)'
PATTERN
)"
EXEMPT_REGEX="${EXEMPT_PATTERN#grep -vE \'}"
EXEMPT_REGEX="${EXEMPT_REGEX%\'}"

if ! CONFIGURED_EXEMPT="$(python3 "$(dirname "${BASH_SOURCE[0]}")/lib/protocol_config.py" exemption-regex)"; then
    printf '%s\n' 'protocol 設定檔無法讀取；不能判斷是否需要重跑。' >&2
    exit 2
fi
[ -n "$CONFIGURED_EXEMPT" ] && EXEMPT_REGEX="$CONFIGURED_EXEMPT"

usage() {
    cat <<'USAGE'
usage: needs_reverify.sh [<worktree path>]
       needs_reverify.sh --integrate <worktree path>
       needs_reverify.sh --pair <BASE> <MASTER> [--repo <path>]

問一個布林：輸掉 master race 之後，上一次 `make verify` 還算不算有效？
判準是 `CLAUDE.md`「先併入、再驗證、最後 --ff-only」那一節的三點 diff——
master 在你驗證期間動的檔案，扣掉具名的文件豁免之後，還剩東西嗎？

  exit 0  不必重跑：master 期間只動了文件。接著 merge 印出的那個 SHA，再 --ff-only。
  exit 1  要重跑：master 動了程式／測試／工具，並列出是哪些檔案。
  exit 2  問題本身不成立（路徑不是 worktree、參數錯）——不是答案。
  exit 3  只有 --integrate 會給：`--ff-only` 成功了但 master 一步都沒動
          （`Already up to date.`）。什麼都沒合併進去，通常是忘了 commit。

exit 0 是「不必重跑」而工具叫 needs_reverify，讀起來是反的；這樣定是因為
「不必重跑」才是要繼續往下走的那條路徑，於是它能直接 `&&` 接後面的 merge。

它不會替你動 git，只印出接下來要打什麼。它也不知道你上一次 verify 跑在哪個
commit 上——那是 `.protocol/tools/internal/verify_head_guard.sh` 的問題。

  <worktree path>   預設為當前目錄。主樹與 master 由它自己從 git 推導。
  --integrate       答「不必重跑」時，接著在**同一次執行裡**做 merge 與 --ff-only
                    （Decision 二）。git 的 exit code 原樣傳出，**輸掉不重試**——
                    那兩件事就是 --ff-only 大聲失敗的價值所在。
                    答「要重跑」時它一個 git 指令都不會下。
  --exempt-regex    唯讀：只印出實際生效的豁免 regex 就結束（`integrate.sh` 用）。
  --pair            直接拿兩個 commit 問（重現歷史、寫測試用），不看任何工作樹。
  --repo            --pair 模式下要問哪個 repo，預設當前目錄。
USAGE
}

die() {
    printf '%s\n' "$1" >&2
    exit 2
}

SELF="$PROTOCOL_CORE_ROOT/tools/$(basename "${BASH_SOURCE[0]}")"
REPO_ROOT="$PROTOCOL_REPO_ROOT"

_DO_ONLY=
if [ "${1:-}" = '--do-integrate' ]; then
    [ "$#" -eq 5 ] || { printf '%s\n' '--do-integrate 要四個值（內部用）' >&2; exit 2; }
    _DO_ONLY=1
    WT="$2"; BRANCH="$3"; MASTER="$4"; REPO="$5"
fi

MODE=tree
TARGET=.
PAIR_BASE=
PAIR_MASTER=
PAIR_REPO=.
INTEGRATE=0

if [ -z "$_DO_ONLY" ]; then
case "${1:-}" in
    -h|--help)
        usage
        exit 0
        ;;
    --exempt-regex)
        printf '%s\n' "$EXEMPT_REGEX"
        exit 0
        ;;
    --integrate)
        INTEGRATE=1
        shift
        [ "$#" -le 1 ] || die '--integrate 只吃一個 worktree 路徑'
        TARGET="${1:-.}"
        ;;
    --pair)
        MODE=pair
        PAIR_BASE="${2:-}"
        PAIR_MASTER="${3:-}"
        [ -n "$PAIR_BASE" ] && [ -n "$PAIR_MASTER" ] || die '--pair 要兩個 commit'
        shift 3
        while [ "$#" -gt 0 ]; do
            case "$1" in
                --repo)
                    PAIR_REPO="${2:-}"
                    [ -n "$PAIR_REPO" ] || die '--repo 少了路徑'
                    shift 2
                    ;;
                *) die "不認得的參數：$1" ;;
            esac
        done
        ;;
    -*)
        die "不認得的參數：$1"
        ;;
    *)
        [ "$#" -le 1 ] || die '只吃一個 worktree 路徑（或用 --pair）'
        TARGET="${1:-.}"
        ;;
esac

if [ "$MODE" = pair ]; then
    REPO="$PAIR_REPO"
    git -C "$REPO" rev-parse --git-dir >/dev/null 2>&1 || die "不是 git repo：$REPO"
    BASE="$(git -C "$REPO" rev-parse --verify "${PAIR_BASE}^{commit}" 2>/dev/null)" \
        || die "找不到 commit：$PAIR_BASE"
    MASTER="$(git -C "$REPO" rev-parse --verify "${PAIR_MASTER}^{commit}" 2>/dev/null)" \
        || die "找不到 commit：$PAIR_MASTER"
    BRANCH=
else
    [ -d "$TARGET" ] || die "路徑不存在：$TARGET"
    WT="$(cd "$TARGET" && pwd -P)" || die "進不去這個路徑：$TARGET"
    git -C "$WT" rev-parse --git-dir >/dev/null 2>&1 || die "不是 git worktree：$WT"

    COMMON="$(git -C "$WT" rev-parse --path-format=absolute --git-common-dir 2>/dev/null)"
    [ -n "$COMMON" ] || die "問不出主樹的位置：$WT"
    REPO="$(dirname "$COMMON")"

    BASE="$(git -C "$WT" rev-parse --verify HEAD 2>/dev/null)" \
        || die "這棵樹還沒有 commit：$WT"
    MASTER="$(git -C "$REPO" rev-parse --verify master 2>/dev/null)" \
        || die "$REPO 沒有 master 這條 branch"
    BRANCH="$(git -C "$WT" rev-parse --abbrev-ref HEAD 2>/dev/null)"
    [ "$BRANCH" != HEAD ] || BRANCH=
fi

CHANGED="$(git -c core.quotepath=off -C "$REPO" diff --name-only "${BASE}...${MASTER}" 2>/dev/null)" \
    || die "算不出 diff：${BASE}...${MASTER}"

BLOCKING="$(
    {
        printf '%s\n' "$CHANGED" | grep -vE "$EXEMPT_REGEX" | grep -v '^$' || true
        printf '%s\n' "$CHANGED" | grep -E '^\.scratch/QUEUE(-archive)?\.md$' || true
    } | sort -u
)"

printf 'BASE   %s\n' "$BASE"
printf 'MASTER %s\n' "$MASTER"

if [ -n "$BLOCKING" ]; then
    COUNT="$(printf '%s\n' "$BLOCKING" | wc -l | tr -d ' ')"
    printf '要重跑：master 期間動了 %s 個非文件檔案\n' "$COUNT"
    printf '%s\n' "$BLOCKING" | sed 's/^/  /'
    printf '照舊：git -C %s merge %s && make verify（文字不衝突 ≠ 語意不衝突）\n' \
        "${WT:-<wt>}" "$MASTER"
    exit 1
fi

DOC_COUNT="$(printf '%s\n' "$CHANGED" | grep -v '^$' | wc -l | tr -d ' ')"
if [ "$DOC_COUNT" = 0 ]; then
    printf '不必重跑：master 自你分岔之後沒有動過任何檔案\n'
else
    printf '不必重跑：master 期間只動了文件（%s 個檔案，全在具名豁免內）\n' "$DOC_COUNT"
fi
if [ -n "$BRANCH" ]; then
    printf '  接著跑：git -C %s merge %s && git -C %s merge --ff-only %s\n' \
        "${WT:-<wt>}" "$MASTER" "$REPO" "$BRANCH"
else
    printf '  接著跑：git -C <wt> merge %s，再從主樹 --ff-only 你的 branch\n' "$MASTER"
fi
printf '  （merge 的是印出來這個 SHA，不是 `merge master`——readiness-signals/issues/14）\n'
printf '  前提：BASE 就是你上次 make verify 跑過的那個 commit。之後又 commit 過就不是。\n'

fi
[ -n "$_DO_ONLY" ] && INTEGRATE=1

[ "$INTEGRATE" = 1 ] || exit 0

if [ -z "${CLAUDE_VERIFY_LOCK_HELD:-}" ]; then
    exec bash "$PROTOCOL_CORE_ROOT/tools/internal/verify_lock.sh" \
        bash "$SELF" --do-integrate "$WT" "$BRANCH" "$MASTER" "$REPO"
fi

[ -n "$BRANCH" ] || die '--integrate 需要一個具名 branch（現在是 detached HEAD）'

printf '\n--integrate：merge %s\n' "$MASTER"
git -C "$WT" merge "$MASTER" -m "Merge master (${MASTER:0:7}) into $BRANCH"
MERGE_STATUS=$?
if [ "$MERGE_STATUS" -ne 0 ]; then
    printf 'merge 沒有乾淨完成（exit %s）——停在這裡，衝突要人解。\n' "$MERGE_STATUS" >&2
    exit "$MERGE_STATUS"
fi

MASTER_BEFORE_FF="$(git -C "$REPO" rev-parse HEAD)"

printf '\n--integrate：git -C %s merge --ff-only %s\n' "$REPO" "$BRANCH"
git -C "$REPO" merge --ff-only "$BRANCH"
FF_STATUS=$?
if [ "$FF_STATUS" -ne 0 ]; then
    printf '\n輸掉 race：master 在這兩條指令之間又動了（exit %s）。\n' "$FF_STATUS" >&2
    printf '**不會自動重試**——重跑一次這個工具，它會重新問一次布林。\n' >&2
    exit "$FF_STATUS"
fi

if [ "$(git -C "$REPO" rev-parse HEAD)" = "$MASTER_BEFORE_FF" ]; then
    printf '\nmaster 沒有前進：`Already up to date.` 是紅旗，不是成功（CLAUDE.md）。\n' >&2
    printf '你的 branch 相對 master 沒有任何新 commit——十之八九是忘了 commit。\n' >&2
    printf '查一下：git -C %s log %s..%s\n' "$WT" "$MASTER" "$BRANCH" >&2
    printf '**什麼都沒有合併進去**，所以不要開始清理 worktree。\n' >&2
    exit 3
fi

printf '合併完成：master = %s\n' "$(git -C "$REPO" rev-parse HEAD)"
exit 0
