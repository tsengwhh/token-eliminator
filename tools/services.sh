#!/usr/bin/env bash
source "$(dirname "${BASH_SOURCE[0]}")/lib/protocol_roots.sh"
#: usage: ./.protocol/tools/services.sh [--all] start|stop|status [<service>...]
#: role: cli
set -euo pipefail
COMMON="$(git -C "$PROTOCOL_REPO_ROOT" rev-parse --path-format=absolute --git-common-dir)"
REPO="$(cd -P "$(dirname "$COMMON")" && pwd -P)"
if [ ! -f "$PROTOCOL_CORE_ROOT/.protocol-core" ] && [ "$PROTOCOL_CORE_ROOT" != "$REPO" ]; then
    MAIN_SERVICES="$REPO/.protocol/tools/services.sh"
    if [ -f "$MAIN_SERVICES" ]; then
        echo "services.sh：改用主樹的程式（$REPO）" >&2
        exec "$MAIN_SERVICES" "$@"
    fi
    echo "services.sh：找不到主樹的程式（$MAIN_SERVICES），沿用目前這份" >&2
fi
MANAGE_ALL=0
if [ "${1:-}" = --all ]; then MANAGE_ALL=1; shift; fi
ACTION="${1:-}"
case "$ACTION" in start|stop|status) ;; *) echo '用法：./.protocol/tools/services.sh [--all] start|stop|status [<service>...]' >&2; exit 2 ;; esac
shift
GLOBAL_SERVICES=(telegram board_hub)
REPO_SERVICES=(push_driver trunk_verify board_serve remote_chat decider_loop import_issues)
ALL_SERVICES=(push_driver trunk_verify board_serve board_hub telegram remote_chat decider_loop import_issues)
for ARG in "$@"; do
    case " ${ALL_SERVICES[*]} " in *" $ARG "*) ;; *)
        echo "不認得的服務：$ARG；可用：${ALL_SERVICES[*]}" >&2; exit 2 ;;
    esac
done
if [ "$ACTION" != status ] && [ -n "${CLAUDE_PUSH_TICKET:-}" ]; then
    echo 'PUSH 棒不可以啟停常駐服務；請由裁決端執行。' >&2
    exit 2
fi
TOOLS="$PROTOCOL_CORE_ROOT/tools"
if [ "$MANAGE_ALL" = 1 ]; then
    TARGETS="$(python3 -S "$TOOLS/internal/protocol_core.py" consumers --include "$REPO")"
    RESULT=0
    FIRST=1
    while IFS= read -r TARGET; do
        [ -n "$TARGET" ] || continue
        TARGET_SERVICES=()
        ALLOWED=("${REPO_SERVICES[@]}")
        if [ "$FIRST" = 1 ]; then ALLOWED+=("${GLOBAL_SERVICES[@]}"); fi
        for NAME in "${ALL_SERVICES[@]}"; do
            case " ${ALLOWED[*]} " in *" $NAME "*) ;; *) continue ;; esac
            if [ "$#" -eq 0 ]; then TARGET_SERVICES+=("$NAME"); continue; fi
            case " $* " in *" $NAME "*) TARGET_SERVICES+=("$NAME") ;; esac
        done
        FIRST=0
        [ "${#TARGET_SERVICES[@]}" -gt 0 ] || continue
        echo "=== $TARGET ==="
        if (cd "$TARGET" || exit; unset PROTOCOL_REPO_ROOT; "$TARGET/.protocol/tools/services.sh" "$ACTION" "${TARGET_SERVICES[@]}"); then
            :
        else
            CODE=$?
            echo "services.sh：$TARGET $ACTION 失敗（exit=$CODE），繼續其餘 repo" >&2
            RESULT=1
        fi
    done <<< "$TARGETS"
    exit "$RESULT"
fi
cd "$REPO"
source "$TOOLS/lib/repo_lock_scope.sh"
SCOPE="$(repo_scope_id "$REPO")"
BOARD_PORT=$((8800 + (16#${SCOPE:0:8} % 100) * 10))
STATE="${XDG_STATE_HOME:-$HOME/.local/state}/claude-services-$SCOPE"
DURATION="${SERVICES_FOR:-86400}"
if ! [[ "$DURATION" =~ ^[0-9]+$ ]] || [ "$DURATION" -le 0 ]; then
    echo 'SERVICES_FOR 必須是正整數秒數。' >&2; exit 2
fi
PY="$PROTOCOL_REPO_ROOT/.venv/bin/python"
[ -x "$PY" ] || PY=python3
REGISTRY_REPO="$REPO"
REGISTRY_OK=1
declare -A SERVICE_LOCKS=() SERVICE_ENABLED=() SERVICE_ALIVE=()
if REGISTRY_TSV="$("${SERVICES_REGISTRY_BIN:-$PROTOCOL_CORE_ROOT/tools/lib/services_registry.py}" --repo "$REGISTRY_REPO" --tsv 2>/dev/null)"; then
    ROW_PATTERN=$'^([a-z_]+)\t([^\t]+)\t([01])\t([01-])$'
    while IFS= read -r ROW; do
        if ! [[ "$ROW" =~ $ROW_PATTERN ]]; then REGISTRY_OK=0; break; fi
        SERVICE="${BASH_REMATCH[1]}"
        case " push_driver trunk_verify board_serve board_hub telegram remote_chat decider_loop import_issues inbox_wait " in
            *" $SERVICE "*) ;; *) REGISTRY_OK=0; break ;;
        esac
        if [ -n "${SERVICE_ENABLED[$SERVICE]:-}" ]; then REGISTRY_OK=0; break; fi
        SERVICE_LOCKS[$SERVICE]="${BASH_REMATCH[2]}"
        SERVICE_ENABLED[$SERVICE]="${BASH_REMATCH[3]}"
        SERVICE_ALIVE[$SERVICE]="${BASH_REMATCH[4]}"
        if [ "$SERVICE" = import_issues ]; then
            [ "${SERVICE_LOCKS[$SERVICE]}" = - ] && [ "${SERVICE_ALIVE[$SERVICE]}" = - ] || REGISTRY_OK=0
        else
            [ "${SERVICE_LOCKS[$SERVICE]}" != - ] && [ "${SERVICE_ALIVE[$SERVICE]}" != - ] || REGISTRY_OK=0
        fi
    done <<< "$REGISTRY_TSV"
    [ "${#SERVICE_ENABLED[@]}" -eq 9 ] || REGISTRY_OK=0
else
    REGISTRY_OK=0
fi
if [ "$REGISTRY_OK" = 0 ]; then
    echo 'services registry 讀不到，無法管理背景服務' >&2
    exit 2
fi
LOOP_LOCK="${SERVICE_LOCKS[decider_loop]}"
SELECTED=()
for NAME in "${ALL_SERVICES[@]}"; do
    if [ "$#" -eq 0 ]; then SELECTED+=("$NAME"); continue; fi
    case " $* " in *" $NAME "*) SELECTED+=("$NAME") ;; esac
done
mkdir -p "$STATE"
exec 9>"$STATE/control.lock"
flock 9

start_ticks() {
    local stat rest
    stat="$(cat "/proc/$1/stat" 2>/dev/null)" || return 1
    rest="${stat##*) }"
    [ "${rest%% *}" != Z ] || return 1
    awk '{print $20}' <<< "$rest"
}
owned() {
    local actual
    PID='' TICKS=''
    [ -r "$STATE/$NAME.pid" ] || return 1
    IFS=$'\t' read -r PID TICKS < "$STATE/$NAME.pid" || return 1
    [[ "$PID" =~ ^[0-9]+$ && "$TICKS" =~ ^[0-9]+$ ]] || return 1
    [ "$PID" -gt 1 ] || return 1
    actual="$(start_ticks "$PID")" || return 1
    [ "$actual" = "$TICKS" ]
}
running() {
    if [ -n "$LOCK" ]; then
        [ -e "$LOCK" ] && ! flock -n "$LOCK" true 2>/dev/null
        return $?
    fi
    owned
}
board_url() {
    awk '/^== services\.sh start /{url=""; next} /^dashboard: /{url=$2} END{print url}' "$STATE/$1.log" 2>/dev/null || true
}
prints_url() {
    case "$1" in board_serve|board_hub) return 0 ;; *) return 1 ;; esac
}
if [ "$ACTION" = start ]; then
    if ! "$PY" -S -c '
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1] + "/lib")
from unmerged_work import newest_per_branch, unattributed_commits, unmerged_non_document_commits
pending = newest_per_branch(unattributed_commits(unmerged_non_document_commits(Path(sys.argv[2]))))
for commit in pending:
    print(f"無主分支 {commit.branch} worktree={commit.worktree}：先併回或丟棄", file=sys.stderr)
sys.exit(2 if pending else 0)
' "$TOOLS" "$REPO"; then
        exit 2
    fi
fi
[ "$ACTION" != start ] || [ "$#" -gt 0 ] || rm -f "$STATE/stopped"
RESULT=0
for NAME in "${SELECTED[@]}"; do
    LOCK="${SERVICE_LOCKS[$NAME]}" ENABLED="${SERVICE_ENABLED[$NAME]}"
    [ "$LOCK" != - ] || LOCK=''
    case "$NAME" in
        push_driver) CMD=("$PY" "$TOOLS/push_driver.py" --watch --for "$DURATION") ;;
        trunk_verify)
            CMD=("$TOOLS/trunk_verify.sh" --watch --for "$DURATION") ;;
        board_serve)
            CMD=(flock -n "$LOCK" "$PY" "$TOOLS/board_serve.py" --port "$BOARD_PORT" --state-dir "$STATE" --for "$DURATION") ;;
        board_hub)
            CMD=(flock -n "$LOCK" "$PY" "$TOOLS/board_hub.py" --port 8765 --for "$DURATION") ;;
        telegram)
            CMD=("$TOOLS/telegram_watch.sh" --follow) ;;
        remote_chat)
            CMD=("$PY" "$TOOLS/remote_chat.py" --watch --for "$DURATION") ;;
        import_issues)
            CMD=("$PY" "$TOOLS/import_issues.py" --watch --for "$DURATION")
            if ! gh auth status >/dev/null 2>&1; then ENABLED=0; fi ;;
        decider_loop)
            CMD=("$PY" "$TOOLS/decider_loop.py" --watch --for "$DURATION") ;;
    esac
    case "$ACTION" in
        start)
            if [ "$ENABLED" = 0 ]; then echo "$NAME 停用"; continue; fi
            if running; then
                URL=''
                ! prints_url "$NAME" || URL="$(board_url "$NAME")"
                echo "$NAME 已在跑${URL:+ $URL}"
                continue
            fi
            echo "== services.sh start $(date -Is) ==" >> "$STATE/$NAME.log"
            setsid timeout --signal=TERM --kill-after=5 "$DURATION" "${CMD[@]}" \
                </dev/null >>"$STATE/$NAME.log" 2>&1 9>&- &
            PID=$!
            TICKS="$(start_ticks "$PID")" || { echo "$NAME 啟動失敗"; RESULT=1; continue; }
            printf '%s\t%s\n' "$PID" "$TICKS" > "$STATE/$NAME.pid"
            for ((i=0; i<250; i++)); do
                running && break
                start_ticks "$PID" >/dev/null || break
                sleep .02
            done
            URL=''
            if prints_url "$NAME"; then
                for ((i=0; i<60; i++)); do
                    URL="$(board_url "$NAME")"
                    [ -z "$URL" ] || break
                    start_ticks "$PID" >/dev/null || break
                    sleep .05
                done
            fi
            if ! running && start_ticks "$PID" >/dev/null; then
                if [ "$NAME" = telegram ]; then
                    echo "$NAME 已啟動 pid=$PID（--follow 寬限期中，期滿自動拿鎖）"
                else
                    echo "$NAME 已啟動 pid=$PID（還沒拿到鎖）"
                fi
            else
                echo "$NAME 已啟動 pid=$PID${URL:+ $URL}"
            fi
            if prints_url "$NAME" && [ -z "$URL" ]; then
                echo "  網址還沒出來：./.protocol/tools/services.sh status $NAME"
            fi ;;
        status)
            LAST="$(awk '/^== services\.sh start /{last=""; next} {last=$0} END{print last}' "$STATE/$NAME.log" 2>/dev/null || true)"
            [ -n "$LAST" ] || ! grep -q '^== services\.sh start ' "$STATE/$NAME.log" 2>/dev/null || LAST='（這次啟動後還沒有輸出）'
            PID='-'; owned || PID='-'
            if [ "$ENABLED" = 0 ]; then LABEL=停用
            elif running; then
                if owned; then LABEL=活著
                else LABEL='活著（不是 services.sh 起的）'; PID='-'; fi
            elif owned; then
                if [ "$NAME" = telegram ]; then LABEL='等待拿鎖（--follow 寬限期）'
                else LABEL='等待拿鎖'; fi; RESULT=1
            else LABEL=沒在跑; PID='-'; RESULT=1
            fi
            URL=''
            if prints_url "$NAME"; then
                URL="$(board_url "$NAME")"
            fi
            echo "$NAME $LABEL pid=$PID${URL:+ $URL} log=$LAST" ;;
        stop)
            if owned; then
                STOP_PID="$PID"
                kill -TERM "$STOP_PID" 2>/dev/null || true
                STOP_DEADLINE=$((SECONDS + 15))
                for ((i=0; i<150; i++)); do
                    running || break
                    [ "$SECONDS" -lt "$STOP_DEADLINE" ] || break
                    sleep .1
                done
                if running; then
                    echo "$NAME 送了 SIGTERM 但 15 秒後仍在跑（lock 仍被握著）"
                    RESULT=1
                else
                    echo "$NAME 已送 SIGTERM pid=$STOP_PID"
                fi
            else
                echo "$NAME 不是 services.sh 起的，沒有動"
            fi ;;
    esac
done
if [ "$ACTION" = start ] && [ -f "$TOOLS/lib/session_role.py" ] && { [ "$#" -eq 0 ] || case " $* " in *" decider_loop "*) true ;; *) false ;; esac; }; then
    for ((i=0; i<250; i++)); do
        [ -e "$LOOP_LOCK" ] && ! flock -n "$LOOP_LOCK" true 2>/dev/null && break
        sleep .02
    done
    "$PY" -S "$TOOLS/lib/session_role.py" --claim-decider 9>&- || true
fi
[ "$ACTION" != stop ] || [ "$#" -gt 0 ] || date -Is > "$STATE/stopped"
exit "$RESULT"
