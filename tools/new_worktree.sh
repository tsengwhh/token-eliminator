#!/usr/bin/env bash
source "$(dirname "${BASH_SOURCE[0]}")/lib/protocol_roots.sh"
#: usage: ./.protocol/tools/new_worktree.sh fix-<票號> --branch
#: role: cli
# Open a worktree that can actually run `make verify`, in one command.
#
# `session-workflow/issues/70`. The three steps after `git worktree add` are
# hand-typed on every ticket -- 28 ticket files mention them -- and the cost of
# forgetting one is already paid and named in `CLAUDE.md`:
# `tests/golden/planner_prescription/` was pinned in a tree with no `.env`, so
# **seven of the main tree's ten scenarios were red for a whole day and nobody
# saw it**, because every session runs `make verify` inside its own worktree.
#
# So this is not "save three lines". It is turning a manual step that has already
# failed once into one that cannot be half-done silently.
#
# Two modes, because both are in daily use: `--branch` for doing work, `--detach`
# for reviewing a ticket at a pinned SHA.
#
# What it deliberately does NOT do:
#   - it never merges, never runs `make verify`, never commits. It prints what to
#     type next. Folding verification into tree creation turns a step you can
#     repeat into one you cannot.
#   - it has no `--remove`. Cleanup already has a flow whose safety net is git's
#     own refusal (`git worktree remove` without `--force`), and one command that
#     both creates and destroys puts the safety net next to the same trigger.
#   - it never passes `--force` to git, anywhere.
#   - it never installs a second `.venv` or `node_modules` (hundreds of MB), and
#     it does not touch `.worktreeinclude` -- widening what gets copied into a
#     worktree is a permissions decision and belongs to the user.
set -uo pipefail

WORKTREES_DIR_NAME='.worktrees'
#: The main tree stays on master, and git's hard limit is that one branch can be
#: checked out by one worktree. On 2026-07-31 somebody checked master out into a
#: worktree and *every other session lost the ability to integrate*
#: (`fatal: 'master' is already used by worktree at ...`). Rejected by name here,
#: before anything is created, so the message names the reason rather than
#: leaving git to explain it after a directory exists.
FORBIDDEN_BRANCH='master'

usage() {
    cat <<'USAGE'
usage: new_worktree.sh <name> --branch [<branch>]
       new_worktree.sh <name> --detach <SHA>

開一棵能真的跑 `make verify` 的 worktree：建樹 + 兩個 symlink + `.env`，一個指令。
樹建在 <repo>/.worktrees/<name>。

  --branch [<branch>]   做事用。新 branch，預設名字就是 <name>。不接受 master。
  --detach <SHA>        審票用。釘在那個 SHA，不簽出任何 branch。SHA 不可省略。

它只建樹：不 merge、不跑 verify、不 commit、沒有 --remove、不用 --force。
收尾會印出照 .protocol/docs/agents/integration.md 該打的下一條指令（一律絕對路徑）。
USAGE
}

die() { printf '%s\n' "$*" >&2; exit 2; }

NAME=''
MODE=''
BRANCH=''
COMMITISH=''
FROM_VERIFIED=0

while [ $# -gt 0 ]; do
    case "$1" in
        -h|--help) usage; exit 0 ;;
        --branch)
            [ -n "$MODE" ] && die "--branch 與 --detach 只能選一個（給了兩個）"
            MODE='branch'
            # An optional value: `--branch` alone means "branch named <name>".
            # A following token that starts with `-` is the next flag, not a name.
            case "${2:-}" in
                ''|-*) : ;;
                *) BRANCH="$2"; shift ;;
            esac
            ;;
        --from-verified) FROM_VERIFIED=1 ;;
        --detach)
            [ -n "$MODE" ] && die "--branch 與 --detach 只能選一個（給了兩個）"
            MODE='detach'
            case "${2:-}" in
                ''|-*)
                    die "--detach 要給一個 SHA。審票的樹必須釘在一個沒有人能移動的 commit 上
（CLAUDE.md「驗證要在一條沒人能移動的 ref 上做」）——省略它就等於驗一個會動的目標。" ;;
                *) COMMITISH="$2"; shift ;;
            esac
            ;;
        -*) die "不認得的選項：$1

$(usage)" ;;
        *)
            [ -n "$NAME" ] && die "只能給一個名字（已經有 '$NAME'，又收到 '$1'）"
            NAME="$1"
            ;;
    esac
    shift
done

[ -n "$NAME" ] || { usage >&2; exit 2; }
[ "$FROM_VERIFIED" -eq 1 ] && [ -z "$MODE" ] && MODE='branch'
[ "$FROM_VERIFIED" -eq 1 ] && [ "$MODE" = 'detach' ] && die "--from-verified 只用在開新 branch，--detach 已經釘了一個 SHA。"
[ -n "$MODE" ] || die "要指定 --branch 或 --detach。

$(usage)"

case "$NAME" in
    */*|.|..) die "名字不可以含 '/'，也不可以是 '.' 或 '..'：'$NAME'" ;;
esac

# The main tree, resolved from wherever this was run -- including from inside
# another worktree. `--git-common-dir` answers with the main tree's `.git`, which
# is the only thing that is shared; `--show-toplevel` would answer with the
# worktree you happen to be standing in, and then `.venv` would be a symlink to a
# symlink that dies with that tree.
COMMON="$(git rev-parse --path-format=absolute --git-common-dir 2>/dev/null)" \
    || die "這裡不是 git repo（`git rev-parse` 失敗）"
[ -n "$COMMON" ] || die "這裡不是 git repo"
REPO="$(cd "$(dirname "$COMMON")" && pwd -P)"
WT="$REPO/$WORKTREES_DIR_NAME/$NAME"

[ -e "$WT" ] && die "已經有東西在 $WT 了。要重開先自己 \`git -C $REPO worktree remove $WT\`
（不要加 --force：git 的檢查就是安全網）。"

if [ "$MODE" = 'branch' ]; then
    [ -n "$BRANCH" ] || BRANCH="$NAME"
    if [ "$BRANCH" = "$FORBIDDEN_BRANCH" ]; then
        die "不建 '$FORBIDDEN_BRANCH' 的 worktree。

git 的硬限制是同一個 branch 只能被一個 worktree 簽出，而主樹永遠停在
'$FORBIDDEN_BRANCH'。一旦它被簽走，**其他每一個 session 都無法整合**
（\`fatal: '$FORBIDDEN_BRANCH' is already used by worktree at ...\`，2026-07-31 實際發生）。
要做事就用自己的 branch 名；要驗一個既有的 commit 就用 --detach <SHA>。"
    fi
    # Reuse ticket attribution before creating either a branch or a directory.
    if [ -z "${CLAUDE_PUSH_TICKET:-}" ]; then
        TOOLS="$PROTOCOL_CORE_ROOT/tools"
        PY="$PROTOCOL_REPO_ROOT/.venv/bin/python"
        [ -x "$PY" ] || PY=python3
        if "$PY" -c 'import sys; sys.path.insert(0, sys.argv[1] + "/lib"); from unmerged_work import branch_slug, fix_branch_number; sys.exit(0 if branch_slug(sys.argv[2]) is not None or fix_branch_number(sys.argv[2]) is not None else 1)' "$TOOLS" "$BRANCH"; then
            :
        else
            source "$TOOLS/lib/repo_lock_scope.sh"
            SCOPE="$(repo_scope_id "$REPO")"
            STATE="${XDG_STATE_HOME:-$HOME/.local/state}/claude-services-$SCOPE"
            if [ -e "$STATE/stopped" ]; then
                echo "服務停著所以允許臨時分支 $BRANCH；services.sh start 之前要先併回或丟棄" >&2
            else
                die '服務在跑時，分支要對應一張票：用 fix-<票號>（快車道）；或先 ./.protocol/tools/services.sh stop'
            fi
        fi
    fi
    # Any branch already checked out somewhere hits the same git limit. Caught
    # here so the message says which tree holds it, before a directory exists.
    HOLDER="$(git -C "$REPO" worktree list --porcelain 2>/dev/null \
        | awk -v b="refs/heads/$BRANCH" '
            /^worktree /  { path = substr($0, 10) }
            /^branch /    { if (substr($0, 8) == b) { print path; exit } }')"
    [ -n "$HOLDER" ] && die "branch '$BRANCH' 已經被這棵樹簽出了：$HOLDER

同一個 branch 只能被一個 worktree 簽出。換一個名字，或去那棵樹做。"
fi

if [ "$MODE" = 'detach' ]; then
    RESOLVED="$(git -C "$REPO" rev-parse --verify --quiet "${COMMITISH}^{commit}" 2>/dev/null)" \
        || die "'$COMMITISH' 在這個 repo 裡不是一個 commit。"
fi

mkdir -p "$REPO/$WORKTREES_DIR_NAME" || die "建不出 $REPO/$WORKTREES_DIR_NAME"

if [ "$MODE" = 'branch' ]; then
    # `--from-verified` (issues/223): start from the last commit that passed the
    # full suite instead of a master that may be briefly red. A missing ref is
    # not a failure -- say so and start from HEAD as before.
    START=()
    if [ "$FROM_VERIFIED" -eq 1 ]; then
        if git -C "$REPO" rev-parse -q --verify refs/heads/verified >/dev/null; then
            START=(refs/heads/verified)
        else
            printf '%s\n' "沒有 refs/heads/verified——退回原本的起點（HEAD）。"
        fi
    fi
    git -C "$REPO" worktree add -b "$BRANCH" "$WT" "${START[@]}" || exit $?
else
    git -C "$REPO" worktree add --detach "$WT" "$RESOLVED" || exit $?
fi

# --- the three things `make verify` needs, each reporting for itself -----------
#
# Reported one line each rather than as one "ok". A half-done tree is the failure
# this tool exists to prevent, and "it printed ok" is exactly how the `.env` case
# went unnoticed for a day.

STATUS_LINES=()
MISSING_HARD=0

link_one() {  # link_one <source under REPO> <destination under WT> <what breaks>
    local rel="$1" dest="$2" consequence="$3"
    local src="$REPO/$rel"
    if [ ! -e "$src" ]; then
        # `issues/248` (same rule as `trunk_verify.sh` `ensure_links`, issues/235):
        # only a gap when the repo has the place it would live. No `frontend/`
        # at all means `frontend/node_modules` is not this repo's dependency.
        # `.venv`'s parent is the root: always counts.
        if [ ! -d "$REPO/$(dirname "$rel")" ]; then
            STATUS_LINES+=("  · $rel   這個 repo 沒有 $(dirname "$rel")/，不適用")
            return
        fi
        STATUS_LINES+=("  ✗ $rel   主樹沒有這個東西 —— $consequence")
        MISSING_HARD=1
        return
    fi
    # Refuse rather than write *into* it. `ln -s a b` where `b` is a directory
    # silently creates `b/a` and exits 0, so the tree would end up with
    # `.venv/.venv` and this function would report ✓ -- a half-built tree that
    # says it is fine, which is the exact failure this tool exists to prevent.
    if [ -e "$WT/$dest" ] || [ -L "$WT/$dest" ]; then
        STATUS_LINES+=("  ✗ $dest   這棵樹裡已經有這個路徑了（沒有覆蓋它）—— $consequence")
        MISSING_HARD=1
        return
    fi
    mkdir -p "$(dirname "$WT/$dest")"
    # `-T`: treat the destination as a plain file, never as a directory to write
    # into. The `-e` check above already covers it; both are here because the
    # dangerous outcome is silent.
    if ln -sT "$src" "$WT/$dest" 2>/dev/null; then
        STATUS_LINES+=("  ✓ $dest -> $src")
    else
        STATUS_LINES+=("  ✗ $dest   symlink 建不起來 —— $consequence")
        MISSING_HARD=1
    fi
}

# A mounted consumer needs the same core in every worktree, independently of
# consumer dependency links. Tracked entries (including this repo's -> .) are
# already checked out by git and must never be replaced.
if [ -e "$REPO/.protocol" ] && [ -L "$REPO/.protocol" ] &&
   ! git -C "$REPO" ls-files --error-unmatch .protocol >/dev/null 2>&1; then
    PROTOCOL_TARGET="$(readlink -f "$REPO/.protocol")"
    if ln -sT "$PROTOCOL_TARGET" "$WT/.protocol"; then
        STATUS_LINES+=("  ✓ .protocol -> $PROTOCOL_TARGET")
    else
        STATUS_LINES+=('  ✗ .protocol   symlink 建不起來')
        MISSING_HARD=1
    fi
fi

# `issues/94`: which paths a tree has to borrow from the main tree is the most
# repo-specific thing in this file -- the Godot install needed `.venv` and
# `.godot`. The pair below is the default and this repo runs it; a consumer sets
# `worktree_links` in `.protocol.json` and replaces the whole list, because a
# merge of two lists would silently keep an upstream link that means nothing
# there and report it as a missing hard dependency.
CONFIGURED_LINKS=
if [ -f "$PROTOCOL_CORE_ROOT/tools/lib/protocol_config.py" ]; then
    if ! CONFIGURED_LINKS="$(python3 "$PROTOCOL_CORE_ROOT/tools/lib/protocol_config.py" get worktree_links)"; then
        die 'protocol 設定檔無法讀取；不能安全建立 worktree。'
    fi
fi
if [ -n "$CONFIGURED_LINKS" ]; then
    while IFS=$'\t' read -r link_path link_consequence; do
        [ -n "$link_path" ] || continue
        link_one "$link_path" "$link_path" "$link_consequence"
    done <<< "$CONFIGURED_LINKS"
else
    link_one '.venv' '.venv' \
        'make verify 第一步就會死在 `.venv/bin/python: not found`（Makefile 用相對路徑）'
    link_one 'frontend/node_modules' 'frontend/node_modules' \
        '前端那一半跑不起來，於是 make verify 只有後端有效'
fi

# `.env` is a copy, not a symlink: it is configuration this tree reads, and a
# symlink would make an edit here an edit to the main tree's.
if [ -f "$REPO/.env" ]; then
    if cp "$REPO/.env" "$WT/.env" 2>/dev/null; then
        STATUS_LINES+=("  ✓ .env（$(wc -l < "$WT/.env" | tr -d ' ') 行，複製的不是 symlink）")
    else
        STATUS_LINES+=('  ✗ .env   複製失敗')
        MISSING_HARD=1
    fi
else
    # Not a failure: a repo with no `.env` is a legal state. But it is said here,
    # loudly, at tree-creation time. `make verify` prints the same fact -- three
    # minutes later, which is what made it a whole day of red goldens.
    STATUS_LINES+=('  ⚠ .env   主樹沒有 .env
      這棵樹的設定值會走預設，golden 會走不同路徑。
      主樹十個 golden 場景曾有七個因此紅了一整天而沒有人看到（CLAUDE.md）。')
fi

# `issues/605` (gh#9): Codex 0.172.0 only creates a project layer and inherits
# the main repo's `.codex/hooks.json` when the worktree itself has a local
# `.codex/` directory. An empty directory suffices; never copy `hooks.json`.
if [ -d "$WT/.codex" ]; then
    STATUS_LINES+=('  ✓ .codex/（已存在，保留原內容）')
elif [ -e "$WT/.codex" ] || [ -L "$WT/.codex" ]; then
    STATUS_LINES+=('  ✗ .codex/   這棵樹裡已經有非目錄的 .codex（沒有覆蓋它）—— Codex 在缺本地 .codex/ 目錄的 worktree 不會載入主樹 hooks')
    MISSING_HARD=1
elif mkdir -p "$WT/.codex" 2>/dev/null; then
    STATUS_LINES+=('  ✓ .codex/（空目錄，讓 Codex 探索主樹 hooks）')
else
    STATUS_LINES+=('  ✗ .codex/   建立目錄失敗 —— Codex 在缺本地 .codex/ 目錄的 worktree 不會載入主樹 hooks')
    MISSING_HARD=1
fi

if [ "$MODE" = 'branch' ]; then
    HEAD_DESC="branch $BRANCH"
else
    HEAD_DESC="detached at $RESOLVED"
fi
MASTER_SHA="$(git -C "$REPO" rev-parse "$FORBIDDEN_BRANCH" 2>/dev/null || echo '<master-SHA>')"

printf '\n%s\n' "worktree  $WT"
printf '%s\n' "HEAD      $HEAD_DESC"
printf '%s\n' 'make verify 需要的三樣：'
for line in "${STATUS_LINES[@]}"; do printf '%s\n' "$line"; done

# Absolute paths are not formatting. `CLAUDE.md` requires `git -C <absolute
# path>` for this whole sequence, because standing in the wrong tree makes
# `git merge --ff-only` merge a branch into itself and report `Already up to
# date.` -- indistinguishable from the "you forgot to commit" red flag.
printf '\n%s\n' '下一步（.protocol/docs/agents/integration.md，一律絕對路徑）：'
printf '%s\n' "  git -C $WT commit ..."
printf '%s\n' "  $PROTOCOL_CORE_ROOT/tools/integrate.sh --post-merge $WT -- <覆蓋測試指令>"

[ "$MISSING_HARD" -eq 0 ] || exit 1
