#!/usr/bin/env bash
source "$(dirname "${BASH_SOURCE[0]}")/lib/protocol_roots.sh"
#: usage: ./.protocol/tools/services.sh [--all] start|stop|status [<service>...]
#: role: cli
# Detached, bounded services; locks say whether a service is running, while
# pid + start ticks say whether we are allowed to signal it (issues/297).
set -euo pipefail
COMMON="$(git -C "$PROTOCOL_REPO_ROOT" rev-parse --path-format=absolute --git-common-dir)"
REPO="$(cd -P "$(dirname "$COMMON")" && pwd -P)"
# Detached services must survive cleanup of the linked worktree that invoked us.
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
    # Discover before any local lock or start preflight: each repo owns its control.
    TARGETS="$(python3 "$TOOLS/internal/protocol_core.py" consumers --include "$REPO")"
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
RUNTIME="${XDG_RUNTIME_DIR:-/tmp}"
DURATION="${SERVICES_FOR:-86400}"
LOOP_LOCK="$RUNTIME/claude-decider-loop-$SCOPE/loop.lock"
REMOTE_LOCK="$RUNTIME/claude-remote-chat-$SCOPE/loop.lock"
if ! [[ "$DURATION" =~ ^[0-9]+$ ]] || [ "$DURATION" -le 0 ]; then
    echo 'SERVICES_FOR 必須是正整數秒數。' >&2; exit 2
fi
PY="$PROTOCOL_REPO_ROOT/.venv/bin/python"
[ -x "$PY" ] || PY=python3
PD_LOCK="$("$PY" -c 'import sys; sys.path.insert(0, sys.argv[1]); import push_driver; print(push_driver.watcher_lock_path())' "$TOOLS")"
# Named services only: the fixed order wins over argument order, duplicates collapse.
SELECTED=()
for NAME in "${ALL_SERVICES[@]}"; do
    if [ "$#" -eq 0 ]; then SELECTED+=("$NAME"); continue; fi
    case " $* " in *" $NAME "*) SELECTED+=("$NAME") ;; esac
done
mkdir -p "$STATE"
# Serialise concurrent starts/stops; children must not inherit this descriptor.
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
    if [ -n "$LOCK" ] && [ -e "$LOCK" ] && ! flock -n "$LOCK" true 2>/dev/null; then
        return 0
    fi
    owned
}
# The dashboard URL service $1 printed after its latest start marker (empty when none yet).
board_url() {
    awk '/^== services\.sh start /{url=""; next} /^dashboard: /{url=$2} END{print url}' "$STATE/$1.log" 2>/dev/null || true
}
# Services whose start/status lines carry the URL they printed.
prints_url() {
    case "$1" in board_serve|board_hub) return 0 ;; *) return 1 ;; esac
}
# Check the entire repo even when only one service was selected.
if [ "$ACTION" = start ]; then
    if ! "$PY" -c '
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
# `start` is the only way back, so it withdraws the standing stop marker first.
[ "$ACTION" != start ] || [ "$#" -gt 0 ] || rm -f "$STATE/stopped"
RESULT=0
for NAME in "${SELECTED[@]}"; do
    LOCK='' ENABLED=1
    case "$NAME" in
        push_driver) LOCK="$PD_LOCK"; CMD=("$PY" "$TOOLS/push_driver.py" --watch --for "$DURATION") ;;
        trunk_verify)
            LOCK="$RUNTIME/claude-trunk-verify-$SCOPE/trunk.lock"
            CMD=("$TOOLS/trunk_verify.sh" --watch --for "$DURATION")
            git rev-parse -q --verify refs/heads/verified >/dev/null || ENABLED=0 ;;
        board_serve)
            LOCK="$RUNTIME/claude-board-serve-$SCOPE.lock"
            # Each repo gets a fixed 10-port block (8800-9799) derived from its scope; if it is busy,
            # board_serve itself probes upward through the block (PORT_ATTEMPTS = 10).
            CMD=(flock -n "$LOCK" "$PY" "$TOOLS/board_serve.py" --port "$BOARD_PORT" --state-dir "$STATE" --for "$DURATION") ;;
        board_hub)
            # One per machine, not per repo: the lock has no scope and the port is fixed (issues/649).
            LOCK="$RUNTIME/claude-board-hub.lock"
            CMD=(flock -n "$LOCK" "$PY" "$TOOLS/board_hub.py" --port 8765 --for "$DURATION") ;;
        telegram)
            LOCK="$RUNTIME/claude-telegram-watch.lock"
            CMD=("$TOOLS/telegram_watch.sh" --follow)
            [ -f "$REPO/.env.notify" ] || ENABLED=0 ;;
        remote_chat)
            LOCK="$REMOTE_LOCK"
            CMD=("$PY" "$TOOLS/remote_chat.py" --watch --for "$DURATION")
            [ -f "$REPO/.env.notify" ] || ENABLED=0 ;;
        import_issues)
            CMD=("$PY" "$TOOLS/import_issues.py" --watch --for "$DURATION")
            if [ ! -f "$TOOLS/import_issues.py" ] || ! command -v gh >/dev/null 2>&1 || ! gh auth status >/dev/null 2>&1; then ENABLED=0; fi ;;
        decider_loop)
            LOCK="$LOOP_LOCK"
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
            # A marker per start lets `status` skip lines left by an earlier run.
            echo "== services.sh start $(date -Is) ==" >> "$STATE/$NAME.log"
            # timeout also bounds Telegram, whose own CLI has no --for flag.
            setsid timeout --signal=TERM --kill-after=5 "$DURATION" "${CMD[@]}" \
                </dev/null >>"$STATE/$NAME.log" 2>&1 9>&- &
            PID=$!
            TICKS="$(start_ticks "$PID")" || { echo "$NAME 啟動失敗"; RESULT=1; continue; }
            printf '%s\t%s\n' "$PID" "$TICKS" > "$STATE/$NAME.pid"
            # Let a lock-owning service acquire its lock before another start.
            for ((i=0; i<100; i++)); do
                running && break
                start_ticks "$PID" >/dev/null || break
                sleep .02
            done
            URL=''
            if prints_url "$NAME"; then
                # The URL appears only after the service binds a port; wait up to 3 s for it.
                for ((i=0; i<60; i++)); do
                    URL="$(board_url "$NAME")"
                    [ -z "$URL" ] || break
                    start_ticks "$PID" >/dev/null || break
                    sleep .05
                done
            fi
            echo "$NAME 已啟動 pid=$PID${URL:+ $URL}"
            if prints_url "$NAME" && [ -z "$URL" ]; then
                echo "  網址還沒出來：./.protocol/tools/services.sh status $NAME"
            fi ;;
        status)
            LAST="$(awk '/^== services\.sh start /{last=""; next} {last=$0} END{print last}' "$STATE/$NAME.log" 2>/dev/null || true)"
            [ -n "$LAST" ] || ! grep -q '^== services\.sh start ' "$STATE/$NAME.log" 2>/dev/null || LAST='（這次啟動後還沒有輸出）'
            PID='-'; owned || PID='-'
            if [ "$ENABLED" = 0 ]; then LABEL=停用
            elif owned; then LABEL=活著
            elif running; then LABEL='活著（不是 services.sh 起的）'; PID='-'
            else LABEL=沒在跑; RESULT=1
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
# An undeclared session that claimed the lease before decider_loop ran gives it
# back now, not at its next Stop (issues/341 invariant; the same call stop_gate.sh makes).
if [ "$ACTION" = start ] && [ -f "$TOOLS/lib/session_role.py" ] && { [ "$#" -eq 0 ] || case " $* " in *" decider_loop "*) true ;; *) false ;; esac; }; then
    # The pid file already counts as running; the lock is what session_role probes,
    # and asking before the loop holds it would claim the lease instead (5s bound).
    for ((i=0; i<250; i++)); do
        [ -e "$LOOP_LOCK" ] && ! flock -n "$LOOP_LOCK" true 2>/dev/null && break
        sleep .02
    done
    "$PY" "$TOOLS/lib/session_role.py" --claim-decider 9>&- || true
fi
# `stop` stays stopped until the next `start`; watcher_standdown.py --is-down reads this.
[ "$ACTION" != stop ] || [ "$#" -gt 0 ] || date -Is > "$STATE/stopped"
exit "$RESULT"
