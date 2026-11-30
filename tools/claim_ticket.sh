#!/usr/bin/env bash
source "$(dirname "${BASH_SOURCE[0]}")/lib/protocol_roots.sh"
#: usage: ./.protocol/tools/claim_ticket.sh <票檔> | --release <claims 檔> | --rebind <票檔> <pid>
#: role: cli
set -euo pipefail

die() { printf '%s\n' "$1" >&2; exit 2; }
[ "$#" -ge 1 ] || die "用法：$0 <票檔> | --release <claims 檔> | --rebind <票檔> <pid>"
COMMON="$(git -C "$PROTOCOL_REPO_ROOT" rev-parse --path-format=absolute --git-common-dir)"
REPO="$(cd "$(dirname "$COMMON")" && pwd -P)"
source "$PROTOCOL_CORE_ROOT/tools/lib/repo_lock_scope.sh"
DIR="${DECIDER_CLAIMS_DIR:-${XDG_RUNTIME_DIR:-/tmp}/claude-decider-loop-$(repo_scope_id "$REPO")/claims}"
mkdir -p "$DIR"
exec 9>"$DIR/.mutex"
flock -x 9

key_of() {
    local base; base="$(basename -- "$1")"
    [[ "$base" =~ ^([0-9]+)- ]] || die "不是票檔（檔名要以票號開頭）：$1"
    printf '%s' "${BASH_REMATCH[1]}"
}

if [ "$1" = --release ]; then
    [ "$#" -eq 2 ] && [ -f "$2" ] || die "用法：$0 --release <claims 檔>"
    OWNER="${DECIDER_TURN_OWNER:-}"
    [ -n "$OWNER" ] || die "--release 需要 DECIDER_TURN_OWNER"
    while IFS= read -r ticket; do
        [ -n "$ticket" ] || continue
        base="$DIR/$(key_of "$ticket")"
        [ -f "$base.owner" ] && [ "$(cat "$base.owner")" = "$OWNER" ] || continue
        holder="$(cat "$base.holder" 2>/dev/null || true)"
        if [[ "$holder" =~ ^[0-9]+$ ]]; then
            kill "$holder" 2>/dev/null || true
            for _ in $(seq 60); do kill -0 "$holder" 2>/dev/null || break; sleep 0.05; done
        fi
        rm -f -- "$base.owner" "$base.holder" "$base.pid"
    done < "$2"
    exit 0
fi

OWNER="${DECIDER_TURN_OWNER:-}"
[ -n "$OWNER" ] || die "不在裁決 turn 裡（沒有 DECIDER_TURN_OWNER）"

if [ "$1" = --rebind ]; then
    [ "$#" -eq 3 ] && [[ "$3" =~ ^[0-9]+$ ]] || die "用法：$0 --rebind <票檔> <pid>"
    base="$DIR/$(key_of "$2")"
    [ -f "$base.owner" ] && [ "$(cat "$base.owner")" = "$OWNER" ] || exit 1
    printf '%s' "$3" > "$base.pid"
    exit 0
fi

CLAIMS="${DECIDER_CLAIMS_FILE:-}"
[ -n "$CLAIMS" ] || die "不在裁決 turn 裡（沒有 DECIDER_CLAIMS_FILE）"
TICKET="$1"
BASE="$DIR/$(key_of "$TICKET")"
if ! grep -qxF -- "$TICKET" "$CLAIMS" 2>/dev/null; then
    exec 7>"$BASE.lock"
    if ! flock -n 7; then
        if [ -f "$BASE.owner" ] && [ "$(cat "$BASE.owner")" = "$OWNER" ]; then
            exec 7>&-
        else
            printf '票 %s 已被 %s 認領\n' "$TICKET" "$(cat "$BASE.owner" 2>/dev/null || echo 未知)"
            exit 1
        fi
    else
        printf '%s' "$OWNER" > "$BASE.owner"
        printf '%s' "${DECIDER_TURN_PID:-$PPID}" > "$BASE.pid"
        (
            exec 9>&-
            while kill -0 "$(cat "$BASE.pid" 2>/dev/null)" 2>/dev/null; do sleep 1 7>&-; done
        ) > /dev/null 2>&1 < /dev/null &
        printf '%s' "$!" > "$BASE.holder"
        exec 7>&-
    fi
fi
grep -qxF -- "$TICKET" "$CLAIMS" 2>/dev/null || printf '%s\n' "$TICKET" >> "$CLAIMS"
if [ -n "${DECIDER_SNAPSHOT_FILE:-}" ] && ! grep -qF -- "$TICKET"$'\t' "$DECIDER_SNAPSHOT_FILE" 2>/dev/null; then
    SUM="$(git -C "$REPO" show "HEAD:$TICKET" 2>/dev/null | head -n 3 | sha1sum | cut -d' ' -f1)" || true
    [ -z "$SUM" ] || printf '%s\t%s\n' "$TICKET" "$SUM" >> "$DECIDER_SNAPSHOT_FILE"
fi
