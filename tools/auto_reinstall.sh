#!/usr/bin/env bash
source "$(dirname "${BASH_SOURCE[0]}")/protocol_roots.sh"
#: role: cli
# 消費者端：協定落後上游、而且裝了也安全的時候，自己裝到最新。
#
# `session-workflow/issues/266`。`needs_reinstall.sh` 只回答「舊了沒」，
# `session_start_brief.sh` 只在開場提醒一次，下游 session 一開就是好幾小時，
# 上游之後的更新它看不到。這支工具補的是「安全的時候就去裝」那一步。
#
# 輸出契約：
#   - `needs_reinstall.sh` 不是 exit 1（最新、或答不出來，含協定 repo 自己）
#     → 什麼都不印、什麼都不做、exit 0。
#   - exit 1 且三個條件全過（主樹乾淨、沒有在飛的棒、棒的狀態目錄讀得到）
#     → 跑上游 `install.sh`，成功就 commit，印「已自動更新協定到 <短 SHA>」及要人處理的提示。
#   - 任一條件不過 → 印「協定落後上游」、那一行指令、再加一行哪個條件沒過；不裝。
#   - `install.sh` 失敗 → 印它的輸出，不 commit，exit 非 0；不還原任何東西。
#
# 不做：不改 install.sh／needs_reinstall.sh 的行為、不 --force、不 stash、
# 不 push、不跑 make verify（那是 trunk_verify.sh --watch 的事）。
set -uo pipefail

HERE="$PROTOCOL_CORE_ROOT/tools"
REPO="$PROTOCOL_REPO_ROOT"

MSG="$("$HERE/needs_reinstall.sh" 2>/dev/null)"
STATUS=$?
[ "$STATUS" -eq 1 ] || exit 0

PY="$REPO/.venv/bin/python"
[ -x "$PY" ] || PY=python3

REASON=""
if [ -n "$(git -C "$REPO" status --porcelain 2>/dev/null)" ]; then
    REASON="主樹有未提交的改動，install.sh 會拒絕、也不該把它們混進協定 commit"
else
    "$PY" - "$REPO" <<'PYEOF'
import sys
sys.path.insert(0, sys.argv[1] + '/tools')
import board
runs = board.push_runs()
if runs is None:
    raise SystemExit(2)
raise SystemExit(3 if any(run.in_flight for run in runs) else 0)
PYEOF
    case $? in
        0) ;;
        3) REASON="有棒在飛，裝到一半會新舊工具混用" ;;
        *) REASON="棒的狀態目錄讀不到，不能確認沒有棒在飛" ;;
    esac
fi

if [ -n "$REASON" ]; then
    echo "協定落後上游："
    printf '%s\n' "$MSG"
    printf '沒有自動更新：%s\n' "$REASON"
    exit 0
fi

UPSTREAM_LINE="$(sed -n '2p' "$HERE/.protocol-version")"
UPSTREAM="${UPSTREAM_LINE#\# 上游：}"
SHORT="$(git -C "$UPSTREAM" rev-parse --short HEAD)"

if ! OUT="$("$UPSTREAM/install.sh" "$REPO" 2>&1)"; then
    printf '%s\n' "$OUT"
    printf 'install.sh 失敗，沒有 commit；主樹現在是什麼狀態就是什麼狀態，沒有還原。\n' >&2
    exit 1
fi

git -C "$REPO" add -A
git -C "$REPO" commit -q -m "chore: reinstall protocol $SHORT" || {
    echo "install.sh 成功但 commit 失敗" >&2
    exit 1
}
printf '已自動更新協定到 %s\n' "$SHORT"

# 成功路徑只轉印要人處理的提示；一般同步輸出仍保持安靜。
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
