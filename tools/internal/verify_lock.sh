#!/usr/bin/env bash
source "$(dirname "${BASH_SOURCE[0]}")/../lib/protocol_roots.sh"
#: role: internal

set -uo pipefail

VERIFY_LOCK_N=1

if [ -n "${CLAUDE_VERIFY_LOCK_DIR:-}" ]; then
    LOCK_DIR="$CLAUDE_VERIFY_LOCK_DIR/claude-verify-lock"
else
    REPO="$PROTOCOL_REPO_ROOT"
    # shellcheck source=./repo_lock_scope.sh
    source "$PROTOCOL_CORE_ROOT/tools/lib/repo_lock_scope.sh"
    LOCK_DIR="${XDG_RUNTIME_DIR:-/tmp}/claude-verify-lock-$(repo_scope_id "$REPO")"
fi
LOCK="$LOCK_DIR/verify.lock"
NOTICE_EVERY=15

[ "$#" -ge 1 ] || { printf '用法：%s <指令> [參數...]\n' "$0" >&2; exit 2; }

if [ -n "${CLAUDE_VERIFY_LOCK_HELD:-}" ]; then
    exec "$@"
fi

if ! mkdir -p "$LOCK_DIR" 2>/dev/null; then
    printf '[verify lock] 建不出鎖目錄 %s——不擋你，直接跑。\n' "$LOCK_DIR" >&2
    exec "$@"
fi

exec 9>>"$LOCK" || { printf '[verify lock] 開不了鎖檔 %s——不擋你，直接跑。\n' "$LOCK" >&2; exec "$@"; }

holder() {  # whoever is inside, for the waiting line
    local pid
    pid="$(cat "$LOCK" 2>/dev/null | head -1 | tr -cd '0-9')"
    [ -n "$pid" ] && printf 'pid %s' "$pid" || printf '未知'
}

record_verify_wait() {  # <seconds>
    [ -n "${CLAUDE_PUSH_RUN:-}" ] || return 0
    local dir slug
    if [ -n "${CLAUDE_PUSH_STATE_DIR:-}" ]; then
        dir="$CLAUDE_PUSH_STATE_DIR"
    else
        local repo
        repo="$PROTOCOL_REPO_ROOT"
        # shellcheck source=./repo_lock_scope.sh
        source "$PROTOCOL_CORE_ROOT/tools/lib/repo_lock_scope.sh"
        dir="${XDG_RUNTIME_DIR:-/tmp}/claude-push-one-$(repo_scope_id "$repo")"
    fi
    mkdir -p "$dir" 2>/dev/null || return 0
    slug="$(printf '%s' "$CLAUDE_PUSH_RUN" | tr '/.' '--')"
    printf '%s\n' "$1" >> "$dir/$slug.verifywait" 2>/dev/null || true
}

record_decider_verify() {  # record_decider_verify <exit code> <wall seconds>
    [ -z "${CLAUDE_PUSH_RUN:-}" ] || return 0
    local legs_tsv repo
    repo="$PROTOCOL_REPO_ROOT"
    if [ -n "${CLAUDE_PUSH_LEGS_FILE:-}" ]; then
        legs_tsv="$CLAUDE_PUSH_LEGS_FILE"
    else
        # shellcheck source=./repo_lock_scope.sh
        source "$PROTOCOL_CORE_ROOT/tools/lib/repo_lock_scope.sh"
        legs_tsv="${XDG_STATE_HOME:-$HOME/.local/state}/claude-push-one-$(repo_scope_id "$repo")/legs.tsv"
    fi
    mkdir -p "$(dirname "$legs_tsv")" 2>/dev/null || return 0
    printf '%s\t-\tverify\tfinished\trun=decider-%s\texit=%s\twall=%s\tverify_wait=%s\tagent=decider\t\treason=decider_verify\ttree=%s\n' \
        "$(date -Is)" "$$" "$1" "$2" "${WAITED:-0}" "$repo" \
        >> "$legs_tsv" 2>/dev/null || true
}

if ! flock -n 9; then
    STARTED=$(date +%s)
    printf '[verify lock] 有人正在跑 verify（%s），排隊等它——一次只跑一個（issues/77）。\n' \
        "$(holder)" >&2
    until flock -w "$NOTICE_EVERY" 9; do
        WAITED=$(( $(date +%s) - STARTED ))
        printf '[verify lock] 正在等 verify 鎖（已等 %s 分 %s 秒；持有者 %s）\n' \
            "$(( WAITED / 60 ))" "$(( WAITED % 60 ))" "$(holder)" >&2
    done
    WAITED=$(( $(date +%s) - STARTED ))
    printf '[verify lock] 拿到鎖，等了 %s 分 %s 秒。\n' \
        "$(( WAITED / 60 ))" "$(( WAITED % 60 ))" >&2
    record_verify_wait "$WAITED"
fi

printf '%s\n' "$$" >"$LOCK"
export CLAUDE_VERIFY_LOCK_HELD="$$"

STARTED_CMD=$(date +%s)
"$@" 9<&-
RC=$?
record_decider_verify "$RC" "$(( $(date +%s) - STARTED_CMD ))"
exit $RC
