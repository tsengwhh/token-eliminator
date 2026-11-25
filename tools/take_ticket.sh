#!/usr/bin/env bash
source "$(dirname "${BASH_SOURCE[0]}")/lib/protocol_roots.sh"
#: usage: ./.protocol/tools/take_ticket.sh <票檔>
#: role: cli
# Serialize interactive ownership transfer with driver dispatch (issues/558).
set -euo pipefail

die() { printf '%s\n' "$*" >&2; exit 2; }
[ "$#" -eq 1 ] || die 'usage: take_ticket.sh <票檔>'
COMMON="$(git -C "$PROTOCOL_REPO_ROOT" rev-parse --path-format=absolute --git-common-dir)" || die '找不到主樹'
REPO="$(dirname "$COMMON")"
export PROTOCOL_REPO_ROOT="$REPO"
case "$1" in
    /*) TICKET_ABS="$1" ;;
    *) TICKET_ABS="$REPO/$1" ;;
esac
TICKET="$(realpath -e --relative-to="$REPO" -- "$TICKET_ABS")" || die '找不到票檔'
case "$TICKET" in ../*|..) die '票檔必須在主樹內' ;; esac
TICKET_NUM="$(printf '%s' "$TICKET" | sed -nE 's@.*/issues/([0-9]+)-[^/]+\.md$@\1@p')"
[ -n "$TICKET_NUM" ] || die '票路徑必須包含 /issues/<數字>-<名稱>.md'
[ "$(git -C "$REPO" symbolic-ref --short HEAD)" = master ] || die '主樹必須在 master'

check_ticket() {
    HEADER="$(git -C "$REPO" show "master:$TICKET")" || die 'master 上沒有已提交的票'
    STATUS="$(printf '%s\n' "$HEADER" | sed -n '1s/^Status:[[:space:]]*//p')"
    OWNER="$(printf '%s\n' "$HEADER" | sed -n '2s/^Owner:[[:space:]]*//p')"
    STAGE="$(printf '%s\n' "$HEADER" | sed -n '3s/^Stage:[[:space:]]*//p')"
    if [ "$STATUS" != ready-for-agent ] || [ "$STAGE" != implement ] ||
       { [ "$OWNER" != push ] && [ "$OWNER" != decider ]; }; then
        die "不能領票：Status: $STATUS / Owner: $OWNER / Stage: $STAGE"
    fi
    [ -z "$(git -C "$REPO" status --porcelain -- "$TICKET")" ] || die '主樹裡這張票有未提交的改動'
}
check_ticket
source "$PROTOCOL_CORE_ROOT/tools/lib/repo_lock_scope.sh"
STATE_DIR="${CLAUDE_PUSH_STATE_DIR:-${XDG_RUNTIME_DIR:-/tmp}/claude-push-one-$(repo_scope_id "$REPO")}"
SLUG="$(printf '%s' "$TICKET-implement" | tr '/.' '--')"
mkdir -p "$STATE_DIR"
(
    flock -x 8
    # Another taker may have committed while we waited.
    check_ticket
    LOCK="$STATE_DIR/$SLUG.lock"
    if [ -e "$LOCK" ]; then
        exec 9<"$LOCK"
        if ! flock -n -x 9; then
            printf '%s\n' '這張票有棒在飛' >&2
            exit 3
        fi
    fi
    if [ "$OWNER" = push ]; then
        PY="$REPO/.venv/bin/python"
        [ -x "$PY" ] || PY=python3
        "$PY" - "$REPO/$TICKET" <<'PY'
from pathlib import Path
import sys
path = Path(sys.argv[1])
text = path.read_text()
path.write_text(text.replace('Owner: push\n', 'Owner: decider\n', 1))
PY
        MESSAGE="$(mktemp)"
        trap 'rm -f "$MESSAGE"' EXIT
        printf 'docs(issues/%s): take for interactive fast lane\n' "$TICKET_NUM" > "$MESSAGE"
        git -C "$REPO" commit -F "$MESSAGE" -- "$TICKET"
    fi
) 8>"$STATE_DIR/$SLUG.take"

WT_NAME="fix-$TICKET_NUM"
if [ -e "$REPO/.worktrees/$WT_NAME" ]; then
    printf '沿用既有 worktree：%s\n' "$REPO/.worktrees/$WT_NAME"
else
    "$PROTOCOL_CORE_ROOT/tools/new_worktree.sh" "$WT_NAME" --branch
fi
# issues/563: remember this session so the board can show its model. Never fatal.
python3 "$PROTOCOL_CORE_ROOT/tools/lib/fastlane_session.py" record "$REPO/.worktrees/$WT_NAME" ||
    printf '警告：fastlane_session record 失敗，看板不會顯示模型\n' >&2
# Persistent start survives worktree cleanup; recording must never block taking.
python3 - "$PROTOCOL_CORE_ROOT/tools/lib" "$REPO" "$REPO/.worktrees/$WT_NAME" "$TICKET_NUM" <<'PYTAKE' ||
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from record_fastlane import record_take
try:
    record_take(Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4])
except (OSError, ValueError) as exc:
    print(f'警告：fastlane-take 記錄失敗：{exc}', file=sys.stderr)
    raise SystemExit(1)
PYTAKE
    printf '警告：fastlane-take 記錄失敗，不影響領票\n' >&2
"$PROTOCOL_CORE_ROOT/tools/subagent_brief.sh" "$TICKET"
