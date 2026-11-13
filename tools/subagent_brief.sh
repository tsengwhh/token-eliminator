#!/usr/bin/env bash
source "$(dirname "${BASH_SOURCE[0]}")/lib/protocol_roots.sh"
#: role: cli
# tools/subagent_brief.sh -- print the fixed prompt for a spec-complete
# ticket's fast-lane subagent. `session-workflow/issues/211`.
#
# `CLAUDE.md`〈規格完整的票走快車道〉：一張已有 Decision、「明確不要做的」、
# 突變驗收的票直接派 subagent，不派 PUSH 棒。2026-09-07 那三張票的提示是
# 手寫的（`docs/agents/2026-09-07-fast-lane.md`），每次都在補漏——這支工具
# 把那份清單焊進來，一次寫死。
#
#   tools/subagent_brief.sh <票檔> [--worktree <名>]
#
# 提示詞印到 stdout、派工類型提示印到 stderr；不建樹（那是 `new_worktree.sh` 的事）、不派任何 agent。
# `--worktree` 省略時預設 `fix-<票號>`（票號取自路徑裡 `/issues/<N>-`）。
set -uo pipefail

TOOLS_DIR="$PROTOCOL_CORE_ROOT/tools"
REPO="$PROTOCOL_REPO_ROOT"

usage() {
    cat <<'USAGE'
usage: subagent_brief.sh <票檔> [--worktree <名>]

印出派 fast-lane subagent 的固定提示（英文，給 subagent 讀）。
只印，不建樹、不派 agent。

  <票檔>          .scratch/.../issues/NN-*.md，相對或絕對路徑都可以。
  --worktree <名>  worktree 的名字（不是路徑）。省略時預設 fix-<票號>。
USAGE
}

die() { printf '%s\n' "$1" >&2; exit 2; }

TICKET_ARG=''
WT_NAME=''
while [ $# -gt 0 ]; do
    case "$1" in
        -h|--help) usage; exit 0 ;;
        --worktree)
            [ -n "${2:-}" ] || die "--worktree 要給一個名字"
            WT_NAME="$2"
            shift 2
            ;;
        -*) die "不認得的參數：$1" ;;
        *)
            [ -z "$TICKET_ARG" ] || die "只吃一個票檔（已經有 '$TICKET_ARG'，又收到 '$1'）"
            TICKET_ARG="$1"
            shift
            ;;
    esac
done
[ -n "$TICKET_ARG" ] || { usage >&2; exit 2; }

case "$TICKET_ARG" in
    /*) TICKET_ABS="$TICKET_ARG" ;;
    *) TICKET_ABS="$REPO/$TICKET_ARG" ;;
esac
[ -f "$TICKET_ABS" ] || die "找不到票檔：$TICKET_ABS"

# Ticket number, the same regex `board.py`'s `_ticket_number` uses
# (`/issues/(\d+)-`) -- kept in sync by eye since this is a one-line pattern,
# not worth a shared module for.
TICKET_NUM="$(printf '%s' "$TICKET_ABS" | grep -oE '/issues/[0-9]+-' | grep -oE '[0-9]+')"
[ -n "$TICKET_NUM" ] || die "票路徑裡找不到 /issues/<數字>-：$TICKET_ABS"

[ -n "$WT_NAME" ] || WT_NAME="fix-$TICKET_NUM"
case "$WT_NAME" in
    */*|.|..) die "worktree 名字不可以含 '/'，也不可以是 '.' 或 '..'：'$WT_NAME'" ;;
esac

STAGE="$(grep -m1 '^Stage:' "$TICKET_ABS" | sed 's/^Stage:[[:space:]]*//')"
[ -n "$STAGE" ] || STAGE='(unknown)'

WT="$REPO/.worktrees/$WT_NAME"

printf '%s\n' 'dispatch with: subagent_type=build-to-spec' >&2

cat <<EOF
Ticket: $TICKET_ABS
Stage: $STAGE

You are a subagent working the fast lane for this ticket. Its spec is
already complete (Decision, "explicitly do not do", and mutation-based
acceptance criteria are all in the ticket) -- your job is to implement it,
not to design it.

Worktree: $WT
  Create it if it does not exist yet: git -C $REPO worktree add $WT <branch>
  A clean worktree can be swept by \`sweep_worktrees.sh\` between turns. If
  yours is gone or was dirtied by something else, reattach with:
    git worktree add $WT <branch>
  and keep going -- do not assume the tree you started in still exists.

Python: $WT/.venv/bin/python (falls back to plain python3 if that exact path
  does not exist yet -- the worktree above may not be built when you read this)
  Use it for anything Python -- it is the worktree's own \`.venv\`, symlinked
  back to the main tree's.

Rules for this leg:
  - Only run the test file(s) that cover the code you are changing. Do not
    run the full suite. DO NOT run make verify -- the full suite runs after
    merge, in the background, via .protocol/tools/trunk_verify.sh
    (.protocol/docs/agents/integration.md).
  - Do reverse mutations with ./.protocol/tools/mutate.sh, not by hand and not with
    \`git checkout --\` to restore -- mutate.sh diffs byte-for-byte against a
    backup instead of touching version control.
  - When you commit: use \`git commit -F <file>\` for the message (never
    \`-m\` if it contains backticks or parentheses -- shell substitution eats
    them silently), and include a Co-Authored-By trailer.
  - Append your evidence under a \`## Resolution\` heading in the ticket file.
    Do not touch the ticket's header (lines 1-3: Status/Owner/Stage) --
    routing those is the caller's job, not yours.
  - Never pipe a command whose exit code you need to check (\`cmd | tail\`
    reports \`tail\`'s exit code, which is always 0, so a real failure reads
    as success). Redirect to a file and check \$? instead, or use
    \${PIPESTATUS[0]}.
  - If you add a new script under tools/: add its \`tools/<name>\` line to
    MANIFEST (sorted), and set the executable bit IN THE INDEX with
    \`git update-index --add --chmod=+x tools/<name>\` -- this repo has
    core.fileMode=false, so a plain chmod changes nothing and three tests
    go red at integration (2026-09-08: three new tools, all three missed it).

$TICKET_ABS
EOF
