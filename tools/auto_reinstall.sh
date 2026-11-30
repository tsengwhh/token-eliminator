#!/usr/bin/env bash
source "$(dirname "${BASH_SOURCE[0]}")/lib/protocol_roots.sh"
#: role: cli
set -uo pipefail

HERE="$PROTOCOL_CORE_ROOT/tools"
REPO="$PROTOCOL_REPO_ROOT"

MSG="$("$HERE/needs_reinstall.sh" 2>/dev/null)"
STATUS=$?
[ "$STATUS" -eq 1 ] || exit 0

PY="$REPO/.venv/bin/python"
[ -x "$PY" ] || PY=python3

LOCK_TEXT="$("$PY" "$HERE/internal/protocol_core.py" lock-read "$REPO")"
LOCKED="$(printf '%s\n' "$LOCK_TEXT" | sed -n '1p')"
UPSTREAM_LINE="$(printf '%s\n' "$LOCK_TEXT" | sed -n '2p')"
UPSTREAM="${UPSTREAM_LINE#\# 上游：}"

INSTALL_ARGS=()
if VERIFIED="$(git -C "$UPSTREAM" rev-parse --verify refs/heads/verified 2>/dev/null)"; then
    if [ "$LOCKED" = "$VERIFIED" ] \
       || git -C "$UPSTREAM" merge-base --is-ancestor "$VERIFIED" "$LOCKED" 2>/dev/null; then
        exit 0
    fi
    INSTALL_ARGS=(--sha "$VERIFIED")
    SHORT="$(git -C "$UPSTREAM" rev-parse --short "$VERIFIED")"
else
    SHORT="$(git -C "$UPSTREAM" rev-parse --short HEAD)"
fi

BEFORE_STATUS="$(git -C "$REPO" status --porcelain 2>/dev/null)"
REASON=""
"$PY" - "$HERE" <<'PYEOF'
import sys
sys.path.insert(0, sys.argv[1] + '/internal')
sys.path.insert(0, sys.argv[1] + '/lib')
sys.path.insert(0, sys.argv[1])
import board_model
runs = board_model.push_runs()
if runs is None:
    raise SystemExit(2)
raise SystemExit(3 if any(run.in_flight for run in runs) else 0)
PYEOF
case $? in
    0) ;;
    3) REASON="有棒在飛，裝到一半會新舊工具混用" ;;
    *) REASON="棒的狀態目錄讀不到，不能確認沒有棒在飛" ;;
esac

if [ -n "$REASON" ]; then
    echo "協定落後上游："
    printf '%s\n' "$MSG"
    printf '沒有自動更新：%s\n' "$REASON"
    exit 0
fi


if ! OUT="$(PROTOCOL_INSTALL_TRIGGER=auto_reinstall "$UPSTREAM/install.sh" "$REPO" ${INSTALL_ARGS[@]+"${INSTALL_ARGS[@]}"} 2>&1)"; then
    printf '%s\n' "$OUT"
    printf 'install.sh 失敗，沒有 commit；主樹現在是什麼狀態就是什麼狀態，沒有還原。\n' >&2
    exit 1
fi

AFTER_STATUS="$(git -C "$REPO" status --porcelain)"
if [ -n "$AFTER_STATUS" ]; then
    if [ -z "$BEFORE_STATUS" ]; then
        git -C "$REPO" add -A
        git -C "$REPO" commit -q -m "chore: reinstall protocol $SHORT" || {
            echo "install.sh 成功但 commit 失敗" >&2
            exit 1
        }
    else
        printf '協定已更新，但遷移留下的變更沒有提交（主樹原本就有未提交的改動）：\n%s\n' "$AFTER_STATUS"
    fi
fi
GC_TOOL="$REPO/.protocol/tools/internal/protocol_core.py"
[ -f "$GC_TOOL" ] || GC_TOOL="$HERE/internal/protocol_core.py"
GC_OUT="$("$PY" "$GC_TOOL" gc)"
[ -z "$GC_OUT" ] || printf '%s\n' "$GC_OUT"
printf '已自動更新協定到 %s\n' "$SHORT"

NOTICES="$(printf '%s\n' "$OUT" | awk '
    /^$/ { in_paths = 0 }
    in_paths { print; next }
    /^目標端有、上游沒有：/ { print; next }
    /^目標端的 CLAUDE.md 含舊文件路徑/ { print; in_paths = 1; next }
    /目標端的 CLAUDE.md 沒有提到這套協定/ {
        print
        print "完整段落：手動跑一次 install.sh 看"
    }
')"
if [ -n "$NOTICES" ]; then
    printf 'install.sh 要你處理的事（自動更新時印出）：\n'
    printf '%s\n' "$NOTICES"
fi
