#!/usr/bin/env bash
source "$(dirname "${BASH_SOURCE[0]}")/lib/protocol_roots.sh"
#: usage: ./.protocol/tools/new_worktree.sh fix-<票號> --branch
#: role: cli
set -uo pipefail

WORKTREES_DIR_NAME='.worktrees'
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

STATUS_LINES=()
MISSING_HARD=0

link_one() {  # link_one <source under REPO> <destination under WT> <what breaks>
    local rel="$1" dest="$2" consequence="$3"
    local src="$REPO/$rel"
    if [ ! -e "$src" ]; then
        if [ ! -d "$REPO/$(dirname "$rel")" ]; then
            STATUS_LINES+=("  · $rel   這個 repo 沒有 $(dirname "$rel")/，不適用")
            return
        fi
        STATUS_LINES+=("  ✗ $rel   主樹沒有這個東西 —— $consequence")
        MISSING_HARD=1
        return
    fi
    if [ -e "$WT/$dest" ] || [ -L "$WT/$dest" ]; then
        STATUS_LINES+=("  ✗ $dest   這棵樹裡已經有這個路徑了（沒有覆蓋它）—— $consequence")
        MISSING_HARD=1
        return
    fi
    mkdir -p "$(dirname "$WT/$dest")"
    if ln -sT "$src" "$WT/$dest" 2>/dev/null; then
        STATUS_LINES+=("  ✓ $dest -> $src")
    else
        STATUS_LINES+=("  ✗ $dest   symlink 建不起來 —— $consequence")
        MISSING_HARD=1
    fi
}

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

if [ -f "$REPO/.env" ]; then
    if cp "$REPO/.env" "$WT/.env" 2>/dev/null; then
        STATUS_LINES+=("  ✓ .env（$(wc -l < "$WT/.env" | tr -d ' ') 行，複製的不是 symlink）")
    else
        STATUS_LINES+=('  ✗ .env   複製失敗')
        MISSING_HARD=1
    fi
else
    STATUS_LINES+=('  ⚠ .env   主樹沒有 .env
      這棵樹的設定值會走預設，golden 會走不同路徑。
      主樹十個 golden 場景曾有七個因此紅了一整天而沒有人看到（CLAUDE.md）。')
fi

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

printf '\n%s\n' '下一步（.protocol/docs/agents/integration.md，一律絕對路徑）：'
printf '%s\n' "  git -C $WT commit ..."
printf '%s\n' "  $PROTOCOL_CORE_ROOT/tools/integrate.sh --post-merge $WT -- <覆蓋測試指令>"

[ "$MISSING_HARD" -eq 0 ] || exit 1
