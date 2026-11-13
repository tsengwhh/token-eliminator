#!/usr/bin/env bash
source "$(dirname "${BASH_SOURCE[0]}")/lib/protocol_roots.sh"
#: usage: ./tools/telegram_watch.sh
#: role: cli
# Block until the user sends a message from Telegram, print it, and exit.
#
# Run as a *background* task, alongside inbox_watch.sh. The exit is the
# notification: the harness wakes the session and the message text is in the task
# output. Same shape as the inbox watcher -- only the event source differs.
#
# What this is NOT: a way to start a session. Nothing here can revive a closed
# session; something must already be running for the poll to exist. Telegram
# holds undelivered updates for about 24h, so a message sent while nothing is
# armed is picked up the next time one is -- late, not lost.
#
# The allowlist is a hard-coded comparison, not a configurable filter, and the
# script refuses to run without it. A bot username is discoverable by anyone, so
# without this check the channel is an open remote control on a machine that runs
# with bypassPermissions. That is also why a rejected sender is logged rather than
# silently dropped: an attempt is something the user should be able to find.
set -uo pipefail
cd "$PROTOCOL_REPO_ROOT" || exit 0

# Overridable so a test never writes into the real diagnostic log. Forging a
# REFUSE line there is the same failure `rule_hit.py` guards against: evidence
# that nothing can tell apart from the real thing (session-workflow/issues/16).
LOG="${CLAUDE_TELEGRAM_LOG:-/tmp/claude-telegram-watch.log}"
PY=.venv/bin/python
[ -x "$PY" ] || PY=python3
OFFSET_FILE="${XDG_RUNTIME_DIR:-/tmp}/claude-telegram-offset"
LOCK="${XDG_RUNTIME_DIR:-/tmp}/claude-telegram-watch.lock"
# The long poll's response, out of a command substitution on purpose -- see the
# lock section below. Per-pid so two trees running tests cannot share one.
BODY_FILE="${XDG_RUNTIME_DIR:-/tmp}/claude-telegram-body.$$"
# `issues/249`: after handing a message over, a time-boxed follower (`--follow`)
# keeps the channel alive until the session re-arms. It shares the lock and the
# offset file with the normal mode; the pid file is how the normal mode finds it.
FOLLOW_PID_FILE="${XDG_RUNTIME_DIR:-/tmp}/claude-telegram-follow.pid"
PENDING="${XDG_RUNTIME_DIR:-/tmp}/claude-telegram-pending"
FOLLOW=0
# Only remove the pid file when it still names this follower: a follower that was
# asked to yield may die after its successor has already written its own.
_cleanup() {
    rm -f "$BODY_FILE" "$BODY_FILE.hold"
    if [ "$FOLLOW" = 1 ] && [ "$(cat "$FOLLOW_PID_FILE" 2>/dev/null)" = "$(awk '{print $5}' "/proc/$$/stat" 2>/dev/null)" ]; then
        rm -f "$FOLLOW_PID_FILE"
    fi
}
trap _cleanup EXIT

# One line in `.scratch/rule-hits.log` when this script actually refuses to
# start. `$LOG` is unowned scratch in /tmp: it is wiped by reboots and by
# whoever cleans /tmp, so "has a REFUSE ever happened" had no answer at all
# (session-workflow/issues/19). Failure here is swallowed by rule_hit.py itself;
# an observer must never be able to stop the channel from arming.
_rule_hit() { "$PY" "$PROTOCOL_CORE_ROOT/tools/lib/rule_hit.py" telegram_watch.sh "$1" 2>/dev/null || true; }

# Read-only query mode (`session-workflow/issues/29`), answered before the
# credential check on purpose: "is a poller armed" is a question the stop gate
# asks, and it must not depend on the asker being able to run one.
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

# One poller per bot, enforced. Telegram answers 409 Conflict when two
# getUpdates calls overlap, and the first version treated any response without a
# `result` array as "no messages" -- so two pollers span each other with 409s
# forever while the log stays empty and the messages pile up unread. Measured
# 2026-08-07: four real messages sat undelivered while a watcher looked healthy.
# A silent no-op that resembles healthy waiting is the failure mode this repo
# keeps finding; here it was in my own script, one hour after writing the rule.
#
# The lock must not outlive this shell (session-workflow/issues/19, which is
# issues/10 in the file issues/10 exempted). `flock` releases on the death of the
# *open file description*, not of the process you had in mind, so any child that
# inherits fd 8 keeps the lock after this shell is killed -- and the re-arm in
# that window reads REFUSE and exits, leaving the only channel the user has while
# away from the machine silent and looking mounted.
#
# Two halves, both taken from issues/10 rather than re-invented:
#   1. the long poll does not inherit fd 8 (`8<&-` at the call, below);
#   2. a lock held only by something that is not a live poller is taken over.
# Nothing is ever written into the lock file: `exec 8>` truncates *before* the
# lock is contended, so a process that loses the race would blank the winner's
# content anyway.

# True for this process and anything it forked. Every `$(...)` inherits fd 8 and
# a subshell's cmdline is this very script, so without this the scan detects
# itself and reads as "a live poller holds it". Walking the parent chain is the
# check that cannot be fooled: our forks always have `$$` above them.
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

# pids holding the lock, compared against the path the kernel reports rather than
# the one composed above: `XDG_RUNTIME_DIR` ends in a slash on this machine, and
# the resulting `//` matched nothing while looking correct -- issues/10 lost an
# afternoon to exactly that, in the dangerous direction (a live watcher read as
# an orphan). Only fd 8 is examined; the lock is always taken on fd 8 by
# construction and an orphaned child inherited that same number.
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

# Like `_live_poller_holds`, but a `--follow` holder does not count: it is the
# stand-in for a session that is no longer listening, so it is not "the session
# has a watcher armed" (issues/255). `_claim_lock` keeps the broader question --
# a follower holding the lock is not an orphan.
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

# 0 = we hold the lock, 1 = a live poller holds it.
_claim_lock() {
    exec 8>"$LOCK"
    LOCK_REAL="$(readlink -f "$LOCK" 2>/dev/null || true)"
    [ -n "$LOCK_REAL" ] || LOCK_REAL="$LOCK"
    flock -n 8 && return 0
    _live_poller_holds 8<&- && return 1
    # Taken, but by nobody we can name: that is a race with a poller still
    # starting up, not an orphan. Only ever take over a holder we can positively
    # identify -- issues/10 had three watchers land on one slot by taking over here.
    [ -z "$(_lock_holders 8<&-)" ] && return 1
    # An orphan. Replace the inode: `flock` keys on the inode, so the orphan keeps
    # a lock on a file nobody can reach. A second lock serialises this, or two
    # simultaneous starts each create an inode and both believe they won. Nothing
    # is killed -- the orphan is a `curl` that dies on its own timeout, and killing
    # the wrong poller is worse than leaving one behind (issues/10 Decision).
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

# `--armed`: exit 0 when a live poller holds the lock, 1 when none does.
#
# `stop_gate.sh` used to answer this with `pgrep -if tools/telegram_watch.sh`,
# which in this harness matches the wrapper process running the pgrep itself --
# asking the question made the answer yes (issues/29). Here the candidates come
# from *who holds fd 8 on the lock*, and the asker holds no lock, so it cannot be
# in the set. The narrowing step is the lock, not a string.
#
# It never takes, truncates or releases the lock: `LOCK_REAL` is resolved with
# `readlink -f` and nothing opens fd 8. `_is_own_process` still excludes our own
# forks, which is what keeps `$( ... )` from detecting itself (issues/10, /19).
if [ "$ARMED_QUERY" = 1 ]; then
    LOCK_REAL="$(readlink -f "$LOCK" 2>/dev/null || true)"
    [ -n "$LOCK_REAL" ] || LOCK_REAL="$LOCK"
    if _session_poller_holds; then
        _describe_holders
        exit 0
    fi
    exit 1
fi

# Start the follower for the gap between this watcher's exit and the session's
# re-arm. `8<&-` and /dev/null on all three streams: the follower must not inherit
# the lock (issues/19) or the task output, and `timeout` is what bounds its life.
# `setsid` makes the pid also the process group, which is what yielding signals.
_start_follower() {
    CLAUDE_TELEGRAM_FOLLOW_PARENT=$$ setsid timeout "${CLAUDE_TELEGRAM_FOLLOW_MAX:-21600}" bash "$PROTOCOL_CORE_ROOT/tools/telegram_watch.sh" --follow \
        </dev/null >/dev/null 2>&1 8<&- &
    local fpid=$! i=0
    # `issues/257`: write beside it, then rename -- a reader never sees it empty.
    printf '%s\n' "$fpid" > "$FOLLOW_PID_FILE.$$" && mv -f "$FOLLOW_PID_FILE.$$" "$FOLLOW_PID_FILE"
    # `issues/256`: until `setsid` runs, the follower is still in *our* process
    # group, and whoever reaps this finished task by group (a test's killpg, a
    # harness) takes it down with us. Do not exit before it has left; bounded.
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

# 0 when a follower was found and told to stop. Only a pid whose command line is
# a `telegram_watch.sh --follow` is signalled: a stale pid file may name anything.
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

# Acknowledge pending messages to the active consumer, if any.
_follow_answer() {
    local qs="$PROTOCOL_CORE_ROOT/tools/internal/quota_state.py" resets="" msg
    msg="session 沒有在聽（watcher 沒有重掛）。訊息已收下，session 重掛 watcher 時會交給它。"
    if "$PY" -c 'import sys; sys.path.insert(0, sys.argv[1] + "/lib"); from session_role import decider_loop_running; sys.exit(0 if decider_loop_running() else 1)' "$(dirname "$(readlink -f "$PROTOCOL_CORE_ROOT/tools/telegram_watch.sh")")" 8<&-; then
        msg="訊息已收下，交給 headless 裁決 turn 處理。"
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

# Everything before the long poll, for the follower: wait for the delivering
# watcher to be gone, give the session a grace period to re-arm, then take over.
_follow_start() {
    local parent="${CLAUDE_TELEGRAM_FOLLOW_PARENT:-}" i=0 deadline
    awk '{print $5}' "/proc/$$/stat" > "$FOLLOW_PID_FILE.$$" && mv -f "$FOLLOW_PID_FILE.$$" "$FOLLOW_PID_FILE"
    # The delivering watcher still holds the lock for a moment after it forks us;
    # without this wait the first check reads it as "a poller is armed".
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
    # The follower's curl lasts at most 70s; retry the claim until it is gone.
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

# `issues/246`: a session woken while the usage limit is out fails every API call
# and never re-arms this watcher, so the message would sit unread. If
# `quota_state.py` says "limited": answer once with the reset time, then keep
# polling (so later messages are collected, not answered) until `resets_at` plus a
# grace, capped by a hard maximum. Anything wrong with the check -- missing
# script, non-zero exit, unparsable output -- returns at once: a broken check must
# not hold the user's message. The hold is a live loop in THIS shell, so the lock
# is kept; every child gets `8<&-` for the same reason as the long poll.
# Prints any messages collected during the hold; the caller appends them.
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

# Hand `$RESULT` to the session and exit: the one delivery path, shared by a fresh
# message and by the messages a follower kept (issues/249). The follower is started
# last, right before the exit, so it is a child of nothing that holds the lock.
_deliver() {
    # To a file, not `$(...)`: a command substitution forks a subshell that
    # inherits fd 8 for the whole hold and would outlive a killed poller (issues/19).
    _quota_hold > "$BODY_FILE.hold"
    MORE="$(cat "$BODY_FILE.hold" 2>/dev/null || true)"
    [ -n "$(printf '%s' "$MORE" | tr -d '[:space:]')" ] && RESULT="$RESULT"$'\n'"$MORE"
    _start_follower
    # The reminder is here rather than in a document because this is the
    # moment it is needed. 2026-08-08: the user asked from their phone and the
    # answer was written into the VSCode panel, where someone who is out
    # cannot read it -- the channel was connected and still useless.
    printf '[telegram]\n%s\n\n(回覆請用 ./.protocol/tools/notify.sh "..."，問題從哪個管道進來就回哪個管道)\n' "$RESULT"
    exit 0
}

# Messages a follower kept while nobody was listening go out first. The follower
# was told to stop before we took the lock, so nothing is appending to the file.
if [ "$FOLLOW" = 0 ] && [ -s "$PENDING" ]; then
    RESULT="$(cat "$PENDING")"
    : > "$PENDING"
    _deliver
fi

while true; do
    OFFSET="$(cat "$OFFSET_FILE" 2>/dev/null || echo 0)"
    # timeout=50 is Telegram's long poll: the request hangs server-side until a
    # message arrives or 50s pass. Idle cost is one open connection, no CPU.
    #
    # `8<&-` keeps the lock out of the long poll (issues/19). It has to go here,
    # on a call whose output lands in a file, because `BODY="$(cmd 8<&-)"` would
    # not have been enough: bash forks the command substitution's subshell
    # *before* applying any redirection inside it, so that subshell inherits fd 8
    # and blocks for the full 70s holding the lock. It was visible in /proc all
    # along -- the orphan chain in the ticket is three deep, not one.
    # Wrapping the assignment (`{ BODY=$(...); } 8<&-`) is worse than useless: it
    # would close fd 8 in *this* shell and drop the lock outright.
    : > "$BODY_FILE"
    timeout 70 curl -s "https://api.telegram.org/bot${TOKEN}/getUpdates" \
        --data-urlencode "offset=${OFFSET}" \
        --data-urlencode "timeout=50" \
        -o "$BODY_FILE" 8<&- 2>/dev/null || true
    BODY="$(cat "$BODY_FILE" 2>/dev/null || true)"
    if [ -z "$BODY" ]; then
        # A follower lives for hours; a failing curl must not become a hot loop.
        [ "$FOLLOW" = 1 ] && sleep 1 8<&-
        continue
    fi

    RESULT="$(printf '%s' "$BODY" | "$PY" "$PROTOCOL_CORE_ROOT/tools/internal/telegram_parse.py" "$ALLOWED" "$OFFSET_FILE" "$LOG" "$TOKEN")"
    STATUS=$?
    if [ "$STATUS" = 3 ]; then
        # API error already logged. Backing off instead of spinning: a tight loop
        # against an erroring endpoint is how the 409 stalemate sustained itself.
        # `8<&-` for the same reason as the long poll: five seconds is short, but
        # it is five seconds in which a killed poller cannot be replaced.
        sleep 5 8<&-
        continue
    fi
    if [ -n "$RESULT" ]; then
        if [ "$FOLLOW" = 1 ]; then
            # Nobody is listening: keep the message, say so once, wake nothing.
            printf '%s\n' "$RESULT" >> "$PENDING"
            _follow_answer
            continue
        fi
        _deliver
    fi
done
