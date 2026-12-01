#!/usr/bin/env bash
source "$(dirname "${BASH_SOURCE[0]}")/lib/protocol_roots.sh"
#: usage: ./.protocol/tools/telegram_watch.sh
#: role: cli
set -uo pipefail
cd "$PROTOCOL_REPO_ROOT" || exit 0

LOG="${CLAUDE_TELEGRAM_LOG:-/tmp/claude-telegram-watch.log}"
PY=.venv/bin/python
[ -x "$PY" ] || PY=python3
OFFSET_FILE="${XDG_RUNTIME_DIR:-/tmp}/claude-telegram-offset"
LOCK="$("$PY" "$PROTOCOL_CORE_ROOT/tools/lib/services_registry.py" --repo "$PROTOCOL_REPO_ROOT" --lock telegram)"
BODY_FILE="${XDG_RUNTIME_DIR:-/tmp}/claude-telegram-body.$$"
FOLLOW_PID_FILE="${XDG_RUNTIME_DIR:-/tmp}/claude-telegram-follow.pid"
PENDING="${XDG_RUNTIME_DIR:-/tmp}/claude-telegram-pending"
FOLLOW=0
_cleanup() {
    rm -f "$BODY_FILE" "$BODY_FILE.hold"
    if [ "$FOLLOW" = 1 ] && [ "$(cat "$FOLLOW_PID_FILE" 2>/dev/null)" = "$(awk '{print $5}' "/proc/$$/stat" 2>/dev/null)" ]; then
        rm -f "$FOLLOW_PID_FILE"
    fi
}
trap _cleanup EXIT

_rule_hit() { "$PY" "$PROTOCOL_CORE_ROOT/tools/lib/rule_hit.py" telegram_watch.sh "$1" 2>/dev/null || true; }

ARMED_QUERY=0
[ "${1:-}" = '--armed' ] && ARMED_QUERY=1
[ "${1:-}" = '--follow' ] && FOLLOW=1

TOKEN="$(grep -m1 "^TELEGRAM_BOT_TOKEN=" .env.notify 2>/dev/null | cut -d= -f2-)"
ALLOWED="$(grep -m1 "^TELEGRAM_CHAT_ID=" .env.notify 2>/dev/null | cut -d= -f2-)"
if [ "$ARMED_QUERY" = 0 ] && { [ -z "$TOKEN" ] || [ -z "$ALLOWED" ]; }; then
    printf '%s REFUSE: TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID missing\n' "$(date -Is)" >> "$LOG"
    echo "telegram_watch: .env.notify 缺 TELEGRAM_BOT_TOKEN 或 TELEGRAM_CHAT_ID，拒絕啟動" >&2
    _rule_hit missing-credentials
    exit 1
fi


_is_own_process() {
    local pid="$1" hop=0 ppid
    while [ "$hop" -lt 8 ]; do
        [ "$pid" = "$$" ] && return 0
        [ "$pid" -le 1 ] 2>/dev/null && return 1
        ppid="$(awk '{print $4}' "/proc/$pid/stat" 2>/dev/null)" || return 1
        [ -n "$ppid" ] || return 1
        pid="$ppid"
        hop=$((hop + 1))
    done
    return 1
}

_lock_holders() {
    local fd pid link
    for fd in /proc/[0-9]*/fd/8; do
        link="$(readlink "$fd" 2>/dev/null)" || continue
        [ "$link" = "$LOCK_REAL" ] || continue
        pid="${fd#/proc/}"
        pid="${pid%%/*}"
        _is_own_process "$pid" && continue
        printf '%s\n' "$pid"
    done | sort -u
}

_describe_holders() {
    local pid
    for pid in $(_lock_holders); do
        [ -r "/proc/$pid/cmdline" ] || continue
        printf '%s %s\n' "$pid" \
            "$(tr '\0' ' ' < "/proc/$pid/cmdline" 2>/dev/null | cut -c1-40)"
    done
}

_live_poller_holds() {
    local pid
    for pid in $(_lock_holders); do
        [ -r "/proc/$pid/cmdline" ] || continue
        if tr '\0' ' ' < "/proc/$pid/cmdline" 2>/dev/null | grep -q 'telegram_watch.sh'; then
            return 0
        fi
    done
    return 1
}

_session_poller_holds() {
    local pid
    for pid in $(_lock_holders); do
        [ -r "/proc/$pid/cmdline" ] || continue
        tr '\0' ' ' < "/proc/$pid/cmdline" 2>/dev/null | grep -q 'telegram_watch.sh' || continue
        tr '\0' ' ' < "/proc/$pid/cmdline" 2>/dev/null | grep -q -- '--follow' && continue
        return 0
    done
    return 1
}

_claim_lock() {
    exec 8>"$LOCK"
    LOCK_REAL="$(readlink -f "$LOCK" 2>/dev/null || true)"
    [ -n "$LOCK_REAL" ] || LOCK_REAL="$LOCK"
    flock -n 8 && return 0
    _live_poller_holds 8<&- && return 1
    [ -z "$(_lock_holders 8<&-)" ] && return 1
    exec 7>"$LOCK.takeover"
    if flock -w 5 7; then
        if ! _live_poller_holds 8<&-; then
            printf '%s TAKEOVER: lock left behind by a dead poller (orphan pids: %s)\n' \
                "$(date -Is)" "$(_lock_holders 8<&- | tr '\n' ' ')" >> "$LOG"
            echo "telegram_watch: 接管一個已死輪詢留下的鎖" >&2
            _rule_hit orphan-takeover
            rm -f "$LOCK"
        fi
    fi
    exec 8>"$LOCK"
    flock -u 7 2>/dev/null || true
    exec 7>&-
    flock -n 8
}

if [ "$ARMED_QUERY" = 1 ]; then
    LOCK_REAL="$(readlink -f "$LOCK" 2>/dev/null || true)"
    [ -n "$LOCK_REAL" ] || LOCK_REAL="$LOCK"
    if _session_poller_holds; then
        _describe_holders
        exit 0
    fi
    exit 1
fi

_start_follower() {
    CLAUDE_TELEGRAM_FOLLOW_PARENT=$$ setsid timeout "${CLAUDE_TELEGRAM_FOLLOW_MAX:-21600}" bash "$PROTOCOL_CORE_ROOT/tools/telegram_watch.sh" --follow \
        </dev/null >/dev/null 2>&1 8<&- &
    local fpid=$! i=0
    printf '%s\n' "$fpid" > "$FOLLOW_PID_FILE.$$" && mv -f "$FOLLOW_PID_FILE.$$" "$FOLLOW_PID_FILE"
    while [ "$i" -lt 40 ] && [ -r "/proc/$fpid/stat" ] \
        && [ "$(sed 's/.*) //' "/proc/$fpid/stat" 2>/dev/null | cut -d' ' -f3)" != "$fpid" ]; do
        sleep 0.05 8<&-
        i=$((i + 1))
    done
}

_pid_alive() {
    [ -r "/proc/$1/stat" ] || return 1
    [ "$(sed 's/.*) //' "/proc/$1/stat" 2>/dev/null | cut -c1)" != Z ]
}

_yield_follower() {
    local pid cmd
    pid="$(cat "$FOLLOW_PID_FILE" 2>/dev/null)" || return 1
    case "$pid" in ''|*[!0-9]*) return 1 ;; esac
    _pid_alive "$pid" || return 1
    cmd="$(tr '\0' ' ' < "/proc/$pid/cmdline" 2>/dev/null)"
    case "$cmd" in *telegram_watch.sh*--follow*) ;; *) return 1 ;; esac
    kill -TERM -- "-$pid" 2>/dev/null || kill -TERM "$pid" 2>/dev/null || true
    printf '%s FOLLOW-YIELD: stopped follower %s\n' "$(date -Is)" "$pid" >> "$LOG"
    return 0
}

_follow_answer() {
    local qs="$PROTOCOL_CORE_ROOT/tools/internal/quota_state.py" resets="" msg
    msg="session 沒有在聽（watcher 沒有重掛）。訊息已收下，session 重掛 watcher 時會交給它。"
    if "$PY" -c 'import sys; sys.path.insert(0, sys.argv[1] + "/lib"); from session_role import remote_chat_running; sys.exit(0 if remote_chat_running() else 1)' "$(dirname "$(readlink -f "$PROTOCOL_CORE_ROOT/tools/telegram_watch.sh")")" 8<&-; then
        msg="訊息已收下，交給遠端對話處理。"
    elif [ -f "$qs" ]; then
        resets="$("$PY" "$qs" --json 2>/dev/null 8<&- | "$PY" -c '
import json, sys
d = json.load(sys.stdin)
if d.get("limited") and d.get("resets_at") is not None:
    print(int(float(d["resets_at"])))
' 2>/dev/null 8<&-)" || resets=""
    fi
    [ -n "$resets" ] && msg="$msg 額度 $(date -d "@$resets" +%H:%M) 重置。"
    timeout 30 bash "$PROTOCOL_CORE_ROOT/tools/notify.sh" "$msg" 8<&- >/dev/null 2>&1 || true
}

_follow_start() {
    local parent="${CLAUDE_TELEGRAM_FOLLOW_PARENT:-}" i=0 deadline
    awk '{print $5}' "/proc/$$/stat" > "$FOLLOW_PID_FILE.$$" && mv -f "$FOLLOW_PID_FILE.$$" "$FOLLOW_PID_FILE"
    while [ -n "$parent" ] && _pid_alive "$parent" && [ "$i" -lt 40 ]; do
        sleep 0.25
        i=$((i + 1))
    done
    LOCK_REAL="$(readlink -f "$LOCK" 2>/dev/null || true)"
    [ -n "$LOCK_REAL" ] || LOCK_REAL="$LOCK"
    deadline=$(($(date +%s) + ${CLAUDE_TELEGRAM_FOLLOW_GRACE:-180}))
    while [ "$(date +%s)" -lt "$deadline" ]; do
        _session_poller_holds && exit 0
        sleep 1
    done
    _claim_lock || exit 0
}

claimed=0
if [ "$FOLLOW" = 1 ]; then
    _follow_start
    claimed=1
elif _yield_follower; then
    yield_end=$(($(date +%s) + ${CLAUDE_TELEGRAM_FOLLOW_YIELD:-80}))
    while :; do
        _claim_lock && { claimed=1; break; }
        [ "$(date +%s)" -lt "$yield_end" ] || break
        sleep 1
    done
elif _claim_lock; then
    claimed=1
fi

if [ "$claimed" = 0 ]; then
    printf '%s REFUSE: another poller holds the lock (%s)\n' \
        "$(date -Is)" "$(_describe_holders 8<&- | tr '\n' ' ')" >> "$LOG"
    echo "telegram_watch: 已經有一個輪詢在跑（同一個 bot 只能有一個），這次不啟動" >&2
    _rule_hit refuse-second-poller
    exit 1
fi

_quota_hold() {
    local qs="$PROTOCOL_CORE_ROOT/tools/internal/quota_state.py" json fields limited resets source now wake rem t
    local grace="${CLAUDE_TELEGRAM_QUOTA_GRACE:-60}" maxhold="${CLAUDE_TELEGRAM_QUOTA_MAX_HOLD:-21600}"
    [ -f "$qs" ] || return 0
    json="$("$PY" "$qs" --json 2>/dev/null 8<&-)" || return 0
    fields="$(printf '%s' "$json" | "$PY" -c '
import json, sys
d = json.load(sys.stdin)
if d.get("limited") and d.get("resets_at") is not None:
    print(int(float(d["resets_at"])), d.get("source") or "?")
' 2>/dev/null 8<&-)" || return 0
    [ -n "$fields" ] || return 0
    read -r resets source <<< "$fields"
    now="$(date +%s)"
    wake=$((resets + grace))
    [ "$wake" -gt $((now + maxhold)) ] && wake=$((now + maxhold))
    [ "$wake" -gt "$now" ] || return 0
    printf '%s QUOTA-HOLD: until %s (source %s)\n' "$(date -Is)" "$(date -d "@$wake" -Is)" "$source" >> "$LOG"
    timeout 30 bash "$PROTOCOL_CORE_ROOT/tools/notify.sh" "額度不足，重置時間 $(date -d "@$resets" +%H:%M)（$source）。訊息已收下，重置後交給 session。" 8<&- >/dev/null 2>&1 || true
    while [ "$(date +%s)" -lt "$wake" ]; do
        rem=$((wake - $(date +%s)))
        [ "$rem" -gt 0 ] || break
        t=$rem; [ "$t" -gt 50 ] && t=50
        : > "$BODY_FILE"
        timeout $((t + 5)) curl -s "https://api.telegram.org/bot${TOKEN}/getUpdates" \
            --data-urlencode "offset=$(cat "$OFFSET_FILE" 2>/dev/null || echo 0)" \
            --data-urlencode "timeout=${t}" \
            -o "$BODY_FILE" 8<&- 2>/dev/null || true
        BODY="$(cat "$BODY_FILE" 2>/dev/null || true)"
        if [ -n "$BODY" ]; then
            printf '%s' "$BODY" | "$PY" "$PROTOCOL_CORE_ROOT/tools/internal/telegram_parse.py" "$ALLOWED" "$OFFSET_FILE" "$LOG" "$TOKEN" 8<&-
            printf '\n'
        else
            sleep 1 8<&-
        fi
    done
}

_deliver() {
    _quota_hold > "$BODY_FILE.hold"
    MORE="$(cat "$BODY_FILE.hold" 2>/dev/null || true)"
    [ -n "$(printf '%s' "$MORE" | tr -d '[:space:]')" ] && RESULT="$RESULT"$'\n'"$MORE"
    _start_follower
    printf '[telegram]\n%s\n\n(回覆請用 ./.protocol/tools/notify.sh "..."，問題從哪個管道進來就回哪個管道)\n' "$RESULT"
    exit 0
}

if [ "$FOLLOW" = 0 ] && [ -s "$PENDING" ]; then
    RESULT="$(cat "$PENDING")"
    : > "$PENDING"
    _deliver
fi

while true; do
    OFFSET="$(cat "$OFFSET_FILE" 2>/dev/null || echo 0)"
    : > "$BODY_FILE"
    timeout 70 curl -s "https://api.telegram.org/bot${TOKEN}/getUpdates" \
        --data-urlencode "offset=${OFFSET}" \
        --data-urlencode "timeout=50" \
        -o "$BODY_FILE" 8<&- 2>/dev/null || true
    BODY="$(cat "$BODY_FILE" 2>/dev/null || true)"
    if [ -z "$BODY" ]; then
        [ "$FOLLOW" = 1 ] && sleep 1 8<&-
        continue
    fi

    RESULT="$(printf '%s' "$BODY" | "$PY" "$PROTOCOL_CORE_ROOT/tools/internal/telegram_parse.py" "$ALLOWED" "$OFFSET_FILE" "$LOG" "$TOKEN")"
    STATUS=$?
    if [ "$STATUS" = 3 ]; then
        sleep 5 8<&-
        continue
    fi
    if [ -n "$RESULT" ]; then
        if [ "$FOLLOW" = 1 ]; then
            printf '%s\n' "$RESULT" >> "$PENDING"
            _follow_answer
            continue
        fi
        _deliver
    fi
done
