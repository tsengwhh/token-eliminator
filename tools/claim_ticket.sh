#!/usr/bin/env bash
source "$(dirname "${BASH_SOURCE[0]}")/lib/protocol_roots.sh"
#: usage: ./tools/claim_ticket.sh <票檔> | --release <claims 檔>
#: role: cli
# Claim a ticket other than the turn's subject before editing it (issues/494).
# decider_loop pre-claims the subject and exports DECIDER_CLAIMS_FILE (this turn's
# claims) and DECIDER_TURN_OWNER; a ticket is held by at most one owner at a time.
# exit 0 claimed (or already ours)  1 held by someone else (holder printed)  2 usage.
# DECIDER_CLAIMS_DIR overrides the claims directory (decider_loop passes its own).
# --release drops every claim listed in the file that this owner holds; the loop calls it
# when the turn ends, and at startup it clears the whole claims directory.
set -euo pipefail

die() { printf '%s\n' "$1" >&2; exit 2; }
[ "$#" -ge 1 ] || die "用法：$0 <票檔> | --release <claims 檔>"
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
        file="$DIR/$(key_of "$ticket").owner"
        [ ! -f "$file" ] || [ "$(cat "$file")" != "$OWNER" ] || rm -f -- "$file"
    done < "$2"
    exit 0
fi

OWNER="${DECIDER_TURN_OWNER:-}"
CLAIMS="${DECIDER_CLAIMS_FILE:-}"
[ -n "$OWNER" ] && [ -n "$CLAIMS" ] || die "不在裁決 turn 裡（沒有 DECIDER_TURN_OWNER／DECIDER_CLAIMS_FILE）"
TICKET="$1"
FILE="$DIR/$(key_of "$TICKET").owner"
if [ -f "$FILE" ] && [ "$(cat "$FILE")" != "$OWNER" ]; then
    printf '票 %s 已被 %s 認領\n' "$TICKET" "$(cat "$FILE")"
    exit 1
fi
printf '%s' "$OWNER" > "$FILE"
grep -qxF -- "$TICKET" "$CLAIMS" 2>/dev/null || printf '%s\n' "$TICKET" >> "$CLAIMS"
# land.sh (iv): remember the header as master has it now, so a later change to it discards the turn.
if [ -n "${DECIDER_SNAPSHOT_FILE:-}" ] && ! grep -qF -- "$TICKET"$'\t' "$DECIDER_SNAPSHOT_FILE" 2>/dev/null; then
    SUM="$(git -C "$REPO" show "HEAD:$TICKET" 2>/dev/null | head -n 3 | sha1sum | cut -d' ' -f1)" || true
    [ -z "$SUM" ] || printf '%s\t%s\n' "$TICKET" "$SUM" >> "$DECIDER_SNAPSHOT_FILE"
fi
