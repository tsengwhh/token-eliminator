#!/usr/bin/env bash
source "$(dirname "${BASH_SOURCE[0]}")/lib/protocol_roots.sh"
#: role: cli
set -uo pipefail

TEXT="${1:-}"
if ! [ -n "${TEXT//[[:space:]]/}" ]; then
    echo "notify.sh: empty or whitespace-only message" >&2
    exit 2
fi

cd "$PROTOCOL_REPO_ROOT" || exit 0

NOTIFY_DIR="$PROTOCOL_REPO_ROOT"
SEARCHED="$PROTOCOL_REPO_ROOT"
if [ ! -f .env.notify ]; then
    COMMON_DIR="$(git -C "$PROTOCOL_REPO_ROOT" rev-parse --path-format=absolute --git-common-dir 2>/dev/null)"
    if [ "$(basename "$COMMON_DIR")" = .git ]; then
        NOTIFY_DIR="$(dirname "$COMMON_DIR")"
        SEARCHED="$PROTOCOL_REPO_ROOT or $NOTIFY_DIR"
    fi
fi
cd "$NOTIFY_DIR" || exit 0

# shellcheck disable=SC2046
TOKEN="$(grep -m1 "^TELEGRAM_BOT_TOKEN=" .env.notify 2>/dev/null | cut -d= -f2-)"
CHAT="$(grep -m1 "^TELEGRAM_CHAT_ID=" .env.notify 2>/dev/null | cut -d= -f2-)"
LOG="${NOTIFY_LOG:-/tmp/claude-notify.log}"

if [ -z "$TOKEN" ] || [ -z "$CHAT" ]; then
    printf '%s SKIP (no token/chat in %s) :: %s\n' "$(date -Is)" "$SEARCHED" "${TEXT:0:80}" >> "$LOG" 2>/dev/null
    exit 0
fi

CODE="$(timeout 10 curl -s -o /dev/null -w '%{http_code}' \
    -X POST "https://api.telegram.org/bot${TOKEN}/sendMessage" \
    --data-urlencode "chat_id=${CHAT}" \
    --data-urlencode "text=${TEXT}" \
    --data-urlencode "disable_notification=false" 2>/dev/null || echo 000)"

FLAT="$(printf '%s' "${TEXT:0:120}" | tr '\n' ' ')"
printf '%s HTTP %s :: %s\n' "$(date -Is)" "$CODE" "$FLAT" >> "$LOG" 2>/dev/null
exit 0
