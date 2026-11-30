#!/usr/bin/env bash
source "$(dirname "${BASH_SOURCE[0]}")/../lib/protocol_roots.sh"
#: role: hook
set -uo pipefail
cd "$PROTOCOL_REPO_ROOT" || exit 0
PY=.venv/bin/python
[ -x "$PY" ] || PY=python3

PAYLOAD="$( { [ -t 0 ] || timeout 5 cat; } 2>/dev/null || true)"
SOURCE="$(printf '%s' "$PAYLOAD" | "$PY" -c \
    'import json,sys; print((json.load(sys.stdin) or {}).get("source",""))' 2>/dev/null)"

ME="$("$PY" -c '
import sys
sys.path.insert(0, __import__("os").environ["PROTOCOL_CORE_ROOT"] + "/tools/lib")
from session_role import panel_name
print(panel_name() or "")
' 2>/dev/null)"

printf '%s source=%s me=%s\n' "$(date -Is)" "${SOURCE:-?}" "${ME:-<unnamed>}" \
    >> /tmp/claude-session-start-hook.log 2>/dev/null || true

{
    echo "== 本 repo 的跨 session 協定（開場提示，由 SessionStart hook 注入）=="
    CLAIM_MSG="$("$PY" "$PROTOCOL_CORE_ROOT/tools/lib/session_role.py" --claim-decider 2>&1)"
    if [ -n "$CLAIM_MSG" ]; then
        printf '%s\n' "$CLAIM_MSG"
    fi
    ROLE_FACTS="$("$PY" -c '
import sys
sys.path.insert(0, __import__("os").environ["PROTOCOL_CORE_ROOT"] + "/tools/lib")
from session_role import resolve_role
decision = resolve_role(sys.argv[1] or None)
print(decision.role)
print(decision.source)
print(decision.describe())
' "$ME" 2>/dev/null)"
    ROLE="$(printf '%s\n' "$ROLE_FACTS" | sed -n 1p)"
    ROLE_SOURCE="$(printf '%s\n' "$ROLE_FACTS" | sed -n 2p)"
    ROLE_LINE="$(printf '%s\n' "$ROLE_FACTS" | sed -n 3p)"
    echo "你是：${ME:-<尚未命名>}（面板名字，給人看的，不是地址）"
    echo "角色：${ROLE_LINE:-implementer（依據：預設）}"
    if [ "$ROLE" = 'decider' ]; then
        if ! DOMAIN_NOTE="$(python3 "$PROTOCOL_CORE_ROOT/tools/lib/protocol_config.py" get domain_doc_note 2>/dev/null)"; then
            echo 'protocol 設定檔無法讀取；本次開場提示改用內建安全預設值。'
            DOMAIN_NOTE=
        fi
        echo "${DOMAIN_NOTE:-decider 是工作流角色，不是領域角色。要出功率訓練的處方時才讀 COACH.md（它自己會說何時必須讀）。}"
        MINE="$("$PY" "$PROTOCOL_CORE_ROOT/tools/internal/inbox_scan.py" decider 2>/dev/null)"
        if [ -n "$MINE" ]; then
            echo "指名給 decider 的票："
            printf '%s\n' "$MINE"
        else
            echo "目前沒有指名給 decider 的票。"
        fi
    fi
    "$PROTOCOL_CORE_ROOT/tools/auto_reinstall.sh" 2>&1
    DRIFT_MSG="$("$PY" "$PROTOCOL_CORE_ROOT/tools/internal/rulebook_drift.py" 2>/dev/null)"
    DRIFT_STATUS=$?
    if [ "$DRIFT_STATUS" -eq 1 ]; then
        echo "規則書與工具用法不一致："
        printf '%s\n' "$DRIFT_MSG"
    fi
    if [ -z "${CLAUDE_PUSH_TICKET:-}" ] && ! git show-ref --verify --quiet refs/heads/verified; then
        echo "trunk 驗證未啟用（沒有 verified）：先備好驗證環境，再跑 ./.protocol/tools/trunk_verify.sh --once 與 ./.protocol/tools/services.sh start"
    fi
    SVC_STATE=""
    if [ -z "${CLAUDE_PUSH_TICKET:-}" ] && [ -x "$PROTOCOL_CORE_ROOT/tools/services.sh" ]; then
        SVC_STATE="$("$PY" -c '
import sys
sys.path.insert(0, __import__("os").environ["PROTOCOL_CORE_ROOT"] + "/tools/lib")
from session_role import decider_loop_running
print("running" if decider_loop_running() else "stopped")
' 2>/dev/null || true)"
    fi
    if [ "$SVC_STATE" = "stopped" ]; then
        echo "常駐服務沒在跑（decider_loop 不在）：跑 ./.protocol/tools/services.sh start（已在跑的會跳過）"
    fi
    if [ -z "${CLAUDE_PUSH_TICKET:-}" ]; then
        BOARD_URL="$("$PY" -c '
import json, os, sys
sys.path.insert(0, os.environ["PROTOCOL_CORE_ROOT"] + "/tools/lib")
from repo_scope import repo_scope_id
state = os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")
record = json.load(open(f"{state}/claude-services-{repo_scope_id(sys.argv[1])}/board.json"))
try:
    os.kill(int(record["pid"]), 0)
except PermissionError:
    pass
print(record["url"])
' "$PROTOCOL_REPO_ROOT" 2>/dev/null || true)"
        [ -z "$BOARD_URL" ] || echo "看板：$BOARD_URL"
    fi
    echo "現在在跑哪些 session（以及各自角色的依據）：./.protocol/tools/roster.py"
    echo "上工入口：.scratch/QUEUE.md 的「冷啟動接手」段（不需要讀對話紀錄）。"
    echo "收尾規則：兩段路由，而做完最後一筆改動的人不自己關票。"
    echo "  做完最後一筆改動 → Status: needs-review / Owner: decider（P4 之後只剩這一個位址）；"
    echo "  審過通過        → Status: needs-close  / Owner: decider（2026-08-09 起，關票一律由裁決端做）。"
    echo "  但 Resolution 有「只列不裁」那一節時改寫 needs-triage / Owner: decider。"
    STALE="$($PY "$PROTOCOL_CORE_ROOT/tools/push_driver.py" --list 2>/dev/null || true)"
    if [ -n "$STALE" ]; then
        echo "PUSH 擱著且尚未路由的票（只列出，不在 SessionStart 啟動）："
        printf '%s\n' "$STALE"
    else
        echo "PUSH 擱著且尚未路由的票：0（SessionStart 只掃描，不啟動）"
    fi
    UNCLAIMED="$($PY "$PROTOCOL_CORE_ROOT/tools/push_driver.py" --list-unclaimed 2>/dev/null || true)"
    if [ -n "$UNCLAIMED" ]; then
        echo "PUSH 已路由但沒有人派下一棒（只列出，不在 SessionStart 啟動）："
        printf '%s\n' "$UNCLAIMED"
    else
        echo "PUSH 已路由但沒有人派下一棒：0"
    fi
} > /tmp/claude-session-brief.$$ 2>/dev/null

"$PY" - "/tmp/claude-session-brief.$$" <<'PYEOF' 2>/dev/null || true
import json, os, sys
path = sys.argv[1]
try:
    with open(path, encoding='utf-8') as handle:
        text = handle.read()
    os.unlink(path)
except OSError:
    sys.exit(0)
print(json.dumps({
    'hookSpecificOutput': {
        'hookEventName': 'SessionStart',
        'additionalContext': text,
    }
}, ensure_ascii=False))
PYEOF
exit 0
