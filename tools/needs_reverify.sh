#!/usr/bin/env bash
source "$(dirname "${BASH_SOURCE[0]}")/lib/protocol_roots.sh"
#: usage: ./.protocol/tools/needs_reverify.sh <worktree>
#: role: cli
# Answer one boolean: does losing the master race actually cost you a rerun of
# `make verify`?
#
# `session-workflow/issues/62`. The rule has lived in `CLAUDE.md` since
# 2026-08-09 and it is a procedure you hand-copy, carrying three traps that each
# cost a ticket to learn:
#
#   1. three dots, not two (`issues/38`) -- two dots blames the branch for its own
#      commits, so the rule answered "rerun" for every code change ever made and
#      never once managed to say "no rerun" before the dots were fixed;
#   2. `$MASTER` pinned to a SHA, and the follow-up merge using that same SHA
#      (`readiness-signals/issues/14`) -- otherwise master is read twice and can
#      move in between, and `--ff-only` still succeeds while its loud failure has
#      quietly stopped meaning anything;
#   3. the exemption list is named, not prefixed (`issues/37`) -- `README.md`
#      looks like the other root `.md` files but three tests read its contents.
#
# Why it is worth a tool: on 2026-08-10 nearly every commit landing on master is
# `.scratch/` or `docs/`, so the answer is almost always "no rerun needed", and
# every needless rerun is 4m09s. `CLAUDE.md` also says, of itself, that rules are
# the weakest form of enforcement.
#
# Bash rather than Python, deliberately: it replaces a bash snippet, so the
# exemption pattern below can be compared *verbatim* with the one in `CLAUDE.md`
# (`tests/test_needs_reverify.py`) instead of parsed into a list and compared
# semantically. There is no domain logic here to justify anything larger.
#
# What it deliberately does NOT do:
#   - it never runs git for effect. It answers and prints what to type next. A
#     tool that merged for you would behave unpredictably exactly when you lost
#     the race, and `--ff-only`'s loud failure is the thing worth protecting.
#   - it does not judge whether a given change "affects me". `CLAUDE.md`: "這不是
#     判斷，是布林值——一旦允許判斷，第一次判斷錯會是靜默的".
#   - it does not check that your last `make verify` actually ran on the
#     worktree's current HEAD. It cannot know that; `tools/internal/verify_head_guard.sh`
#     is what answers that question, and guessing here would block legitimate
#     runs (the `issues/52` ruling).
set -uo pipefail

# The exemption list, verbatim from `CLAUDE.md`. Adding an entry is a fresh
# ruling, not a maintenance edit: the drift is silent in the dangerous direction
# (one extra exemption means a rerun that was needed and did not happen).
# `tests/` and `tools/` are deliberately absent -- a test change changes what
# `make verify` decides, which is precisely the case that needs a rerun. So is
# `README.md`, which three tests read.
EXEMPT_PATTERN="$(cat <<'PATTERN'
grep -vE '^(\.scratch/|docs/|CLAUDE\.md$|COACH\.md$|CONTEXT\.md$|FITTER\.md$|TRAINING_STATE\.md$)'
PATTERN
)"
EXEMPT_REGEX="${EXEMPT_PATTERN#grep -vE \'}"
EXEMPT_REGEX="${EXEMPT_REGEX%\'}"

# `issues/95`: a present broken config is not the same thing as no config. This
# consumer's answer is an exit code, so make the error non-zero instead of
# turning it into the default silently.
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

# `--do-integrate` is this script re-entering itself under the verify lock
# (`issues/77`). It carries the four values the git half needs, so the boolean is
# **not** recomputed -- recomputing it would read master a second time, and
# reading master twice is exactly the bug `readiness-signals/issues/14` pinned
# down. Not a public flag: `--help` does not list it and nothing else calls it.
_DO_ONLY=
if [ "${1:-}" = '--do-integrate' ]; then
    [ "$#" -eq 5 ] || { printf '%s\n' '--do-integrate 要四個值（內部用）' >&2; exit 2; }
    _DO_ONLY=1
    WT="$2"; BRANCH="$3"; MASTER="$4"; REPO="$5"
fi

# --- parse ------------------------------------------------------------------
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
        # Read-only: the regex this script actually applies (configured one, or
        # the built-in), so `integrate.sh` does not keep a second list (issues/285).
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

# --- resolve the two commits ------------------------------------------------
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
    # Absolute, because the commands printed below are meant to be copied and
    # `CLAUDE.md` requires `git -C <absolute path>` for exactly this sequence
    # (`session-workflow/issues/21` and `issues/35`: one round ran
    # `merge --ff-only <branch>` from inside the worktree, so the branch merged
    # itself and reported `Already up to date.` -- the second way that message is
    # produced). A tool that prints `git -C .` hands you that failure.
    WT="$(cd "$TARGET" && pwd -P)" || die "進不去這個路徑：$TARGET"
    git -C "$WT" rev-parse --git-dir >/dev/null 2>&1 || die "不是 git worktree：$WT"

    # The main tree is the one holding the shared object store, which is where
    # master lives -- and using it means this works from either tree.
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

# --- the boolean ------------------------------------------------------------
# Three dots. `git diff A...B` is `git diff $(git merge-base A B) B` -- only
# master's side. Two dots compares the endpoints, which hands back every file the
# branch itself touched. Changing this to `..` turns
# `test_three_dots_not_two_dots` red, and that test is the whole value here.
CHANGED="$(git -c core.quotepath=off -C "$REPO" diff --name-only "${BASE}...${MASTER}" 2>/dev/null)" \
    || die "算不出 diff：${BASE}...${MASTER}"

# `.scratch/` remains exempt except for the files whose contents are read by a
# test. POSIX ERE cannot express a general negative exact-name exception, so
# add those named exceptions back after applying the shared prefix list.
# `QUEUE.md` joined `QUEUE-archive.md` here in `session-workflow/issues/197`:
# `tests/test_cross_session_decisions_split.py` reads it, so a change to it can
# invalidate an already-passed `make verify` the same way `QUEUE-archive.md`'s
# reader can.
BLOCKING="$(
    {
        printf '%s\n' "$CHANGED" | grep -vE "$EXEMPT_REGEX" | grep -v '^$' || true
        printf '%s\n' "$CHANGED" | grep -E '^\.scratch/QUEUE(-archive)?\.md$' || true
    } | sort -u
)"

# --- report -----------------------------------------------------------------
printf 'BASE   %s\n' "$BASE"
printf 'MASTER %s\n' "$MASTER"

if [ -n "$BLOCKING" ]; then
    COUNT="$(printf '%s\n' "$BLOCKING" | wc -l | tr -d ' ')"
    printf '要重跑：master 期間動了 %s 個非文件檔案\n' "$COUNT"
    printf '%s\n' "$BLOCKING" | sed 's/^/  /'
    printf '照舊：git -C %s merge %s && make verify（文字不衝突 ≠ 語意不衝突）\n' \
        "${WT:-<wt>}" "$MASTER"
    # `--integrate` deliberately changes nothing here: the boolean is still the
    # boolean, and this flag only removes the typing between the answer and the
    # merge -- never the verification.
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
# The one way this answer misleads, printed where the answer is read rather than
# in --help. It measures master's side only; if BASE is not the commit your last
# `make verify` actually ran on -- because you committed something after it --
# then "no rerun" is answering a question you did not ask, and it fails silently.
# Hit while using this tool on its own branch.
printf '  前提：BASE 就是你上次 make verify 跑過的那個 commit。之後又 commit 過就不是。\n'

fi
[ -n "$_DO_ONLY" ] && INTEGRATE=1

[ "$INTEGRATE" = 1 ] || exit 0

# The merge and the `--ff-only` run holding the verify lock, so the next session
# starts its verify on a master nobody is about to move (`issues/77`). The whole
# point of that ticket is that a lock around verify alone puts the rerun chain
# straight back: A releases, B starts verifying, *then* A merges.
#
# Re-entering this script is how the lock gets held across both git commands --
# `verify_lock.sh` holds it for one command, and that command is "the rest of
# this file". The alternative was a second copy of the waiting logic here, and a
# second implementation of a lock is how two tools start disagreeing about who
# holds it.
if [ -z "${CLAUDE_VERIFY_LOCK_HELD:-}" ]; then
    exec bash "$PROTOCOL_CORE_ROOT/tools/internal/verify_lock.sh" \
        bash "$SELF" --do-integrate "$WT" "$BRANCH" "$MASTER" "$REPO"
fi

# --- `--integrate`: do the two commands, in one run --------------------------
#
# Decision 二 (decider, 2026-08-10 22:20) withdrew "the tool must not merge".
# Measured during this ticket's own integration: seven `--ff-only` attempts lost,
# and the window they were lost in was the 30-60s between a human reading the
# answer and typing the next command. A tool that only answers leaves that window
# where it was.
#
# Two things are kept from the original ruling, and they are what made it right:
#
#   * git's exit code passes through untouched -- no pipeline, no `&&` chain that
#     could substitute another command's status. `--ff-only`'s loud failure is the
#     entire safety property here.
#   * it does not retry. Losing means printing and exiting non-zero, so a human
#     decides. A tool that retried until it won would spin against a fast-moving
#     master, which is the other half of the load loop `issues/61` measured.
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

# `--ff-only` exits 0 for `Already up to date.` too, and that is not a success:
# `CLAUDE.md` calls it a red flag, because it means the branch carries no commit
# master lacks -- usually work that was never committed. Before this check the
# tool printed `合併完成` directly underneath git's own warning, which answers
# the reader's real question ("did my work land?") with a yes. The upstream
# boolean cannot catch it: it asks what *master* did, and master did nothing.
#
# Comparing master's HEAD is the whole test. There is no false positive to trade
# off -- master stays put exactly when nothing was integrated.
if [ "$(git -C "$REPO" rev-parse HEAD)" = "$MASTER_BEFORE_FF" ]; then
    printf '\nmaster 沒有前進：`Already up to date.` 是紅旗，不是成功（CLAUDE.md）。\n' >&2
    printf '你的 branch 相對 master 沒有任何新 commit——十之八九是忘了 commit。\n' >&2
    printf '查一下：git -C %s log %s..%s\n' "$WT" "$MASTER" "$BRANCH" >&2
    printf '**什麼都沒有合併進去**，所以不要開始清理 worktree。\n' >&2
    exit 3
fi

printf '合併完成：master = %s\n' "$(git -C "$REPO" rev-parse HEAD)"
exit 0
