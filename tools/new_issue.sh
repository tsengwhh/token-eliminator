#!/usr/bin/env bash
source "$(dirname "${BASH_SOURCE[0]}")/lib/protocol_roots.sh"
#: usage: ./.protocol/tools/new_issue.sh <feature> <slug> [decider|push]
#: role: cli
set -uo pipefail
cd "$PROTOCOL_REPO_ROOT" || exit 1

FEATURE="${1:-}"
SLUG="${2:-}"
OWNER="${3:-decider}"
PYTHON_BIN=.venv/bin/python
[ -x "$PYTHON_BIN" ] || PYTHON_BIN=python3
if [ -z "$FEATURE" ] || [ -z "$SLUG" ]; then
    OWNER_VALUES="$($PYTHON_BIN "$PROTOCOL_CORE_ROOT/tools/lib/session_role.py" --owner-values 2>/dev/null || true)"
    echo "usage: .protocol/tools/new_issue.sh <feature> <slug> [owner]" >&2
    echo "  e.g. .protocol/tools/new_issue.sh session-workflow the-gate-answers-itself" >&2
    echo "  owner: ${OWNER_VALUES:-decider push} (default: decider)" >&2
    exit 2
fi

if [ -f "$PROTOCOL_CORE_ROOT/MANIFEST" ] && [ ! -f .scratch/QUEUE.md ]; then
    echo "這是協定的 release clone（有 MANIFEST、沒有 .scratch/QUEUE.md），在這裡開的票永遠不會被拉回去。" >&2
    echo "要回報協定的問題，請在消費者 repo 說「回報上游GITHUB」，或跑 ./.protocol/tools/report_upstream.sh <草稿檔>。" >&2
    exit 2
fi

OWNER_VALUES="$($PYTHON_BIN "$PROTOCOL_CORE_ROOT/tools/lib/session_role.py" --owner-values 2>/dev/null)" || {
    echo "cannot read legal owners from .protocol/tools/lib/session_role.py" >&2
    exit 2
}

case " $OWNER_VALUES " in
    *" $OWNER "*) ;;
    *) echo "owner must be one of: $OWNER_VALUES, got: $OWNER" >&2; exit 2 ;;
esac
case "$OWNER" in
    decider) PROMOTE_TO='needs-triage' ;;
    *)       PROMOTE_TO='ready-for-agent' ;;
esac

STATUS='draft'
STAGE='open'

case "$FEATURE$SLUG" in
    */*|*..*) echo "feature/slug must not contain '/' or '..': $FEATURE $SLUG" >&2; exit 2 ;;
esac

NAME_RE='^[a-z0-9]+(-[a-z0-9]+)*$'
for NAME in "$FEATURE" "$SLUG"; do
    if ! printf '%s' "$NAME" | LC_ALL=C grep -qE "$NAME_RE"; then
        echo "feature/slug must match $NAME_RE (lowercase ASCII, digits, single '-'), e.g. my-feature: '$NAME'" >&2
        exit 2
    fi
done

DIR=".scratch/$FEATURE/issues"
mkdir -p "$DIR" || exit 1
ABS="$(cd "$DIR" && pwd -P)" || exit 1

STATE_DIR="${XDG_RUNTIME_DIR:-/tmp}"
STATE_DIR="${STATE_DIR%/}/claude-new-issue"
mkdir -p "$STATE_DIR" || exit 1
COMMON_GIT="$(git rev-parse --git-common-dir 2>/dev/null)" || COMMON_GIT=''
if [ -n "$COMMON_GIT" ] && [ -d "$COMMON_GIT" ]; then
    COMMON_GIT="$(cd "$COMMON_GIT" && pwd -P)"
    KEY="$(printf '%s\n%s' "$COMMON_GIT" "$FEATURE" | sha1sum | cut -c1-12)"
else
    KEY="$(printf '%s' "$ABS" | sha1sum | cut -c1-12)"
fi
LOCK="$STATE_DIR/$KEY.lock"

exec 9>"$LOCK" || exit 1
flock 9 || exit 1

MAX=0
for existing in "$DIR"/*.md; do
    [ -e "$existing" ] || continue          # no matches: the glob stays literal
    name="${existing##*/}"
    number="${name%%-*}"
    case "$number" in ''|*[!0-9]*) continue ;; esac
    number=$((10#$number))
    [ "$number" -gt "$MAX" ] && MAX="$number"
done

while IFS= read -r other; do
    [ -n "$other" ] || continue
    for existing in "$other/.scratch/$FEATURE/issues"/*.md; do
        [ -e "$existing" ] || continue
        name="${existing##*/}"
        number="${name%%-*}"
        case "$number" in ''|*[!0-9]*) continue ;; esac
        number=$((10#$number))
        [ "$number" -gt "$MAX" ] && MAX="$number"
    done
done <<EOF
$(git worktree list --porcelain 2>/dev/null | sed -n 's/^worktree //p')
EOF

while IFS= read -r path; do
    [ -n "$path" ] || continue
    name="${path##*/}"
    number="${name%%-*}"
    case "$number" in ''|*[!0-9]*) continue ;; esac
    number=$((10#$number))
    [ "$number" -gt "$MAX" ] && MAX="$number"
done <<EOF
$(git log --all --name-only --format='' -- "$DIR" 2>/dev/null | sort -u)
EOF

NEXT="$((MAX + 1))"
TICKET="$DIR/$(printf '%02d' "$NEXT")-$SLUG.md"

{
    echo "Status: $STATUS"
    echo "Owner: $OWNER"
    echo "Stage: $STAGE"
    echo 'Priority:'
    echo 'Touches:'
    echo 'Agent:'
    echo 'Level:'
    echo 'Template: v2'
    echo
    echo "# ${SLUG//-/ }"
    echo
    echo '## 問題'
    echo '<!-- 2–5 句白話：發生什麼、誰會撞到、不修的代價、做完要達到什麼；不寫檔名行號；Priority: 只寫等級＋短語，完整描述寫這裡 -->'
    echo
    echo '## 前提查證'
    echo '<!-- 親手查過的事實：檔名、行號、現在的行為與實際輸出 -->'
    echo
    echo '## Decision'
    echo '<!-- 裁掉每個設計選擇；最後一行寫 未裁事項：無 -->'
    echo
    echo '## 驗收條件'
    echo '<!-- 具體測試 nodeid 或可執行指令＋期望輸出，以及反向突變 -->'
    echo
    echo '## 明確不要做的'
    echo '<!-- 具名列出不要做的事；不接受單獨的「無」，要寫「無：<理由>」 -->'
    echo
    echo '## 冷讀'
    echo '<!-- L2／L3 必填，L1 可刪 -->'
    echo
} > "$TICKET" || exit 1
flock -u 9

echo "$TICKET"
echo "建好了，內容寫完再把 Status: draft 改成 $PROMOTE_TO（issues/39：draft 不會叫醒任何人）" >&2
