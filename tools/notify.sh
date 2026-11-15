#!/usr/bin/env bash
source "$(dirname "${BASH_SOURCE[0]}")/lib/protocol_roots.sh"
#: role: cli
# Send one short line to the user's phone. Usage: tools/notify.sh "text"
#
# The transport lives here and nowhere else. Callers pass text; if the platform
# changes (Telegram -> Google Chat -> ntfy), only this file and `.env` change.
# That was a deliberate choice on 2026-08-07: the user's requirement is "one
# place, no friction", and the platform that satisfies it may not be the one that
# satisfies it in a month.
#
# What may be sent, as the user set the line on 2026-08-08: training content is
# fine -- prescriptions, watts, what a session did. What must never go out is
# credentials (anything from .env / .env.notify), keys, and personal information.
#
# My earlier version of this comment forbade prescription numbers too, and the
# user overruled it: those are the whole point of the channel, and refusing to
# send them makes it useless while protecting nothing. The rule that matters is
# the one about secrets, because a line that has left this machine is on someone
# else's server and cannot be recalled.
#
# Never fails the caller: a broken notifier must not break the thing it reports
# on. Every path exits 0.
set -uo pipefail
cd "$PROTOCOL_REPO_ROOT" || exit 0

# A caller in a worktree (a decider turn, a PUSH棒) has no .env.notify of its own:
# it is gitignored and deliberately not in worktree_links. Fall back to the main
# worktree's copy so the credential does not have to be copied into every tree.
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

TEXT="${1:-}"
[ -n "$TEXT" ] || exit 0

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

# Newlines flattened: a log line that spans lines breaks `tail -1` and every
# other one-line-per-event reader, which is how a successful send looked
# like a truncated one on 2026-08-08.
FLAT="$(printf '%s' "${TEXT:0:120}" | tr '\n' ' ')"
printf '%s HTTP %s :: %s\n' "$(date -Is)" "$CODE" "$FLAT" >> "$LOG" 2>/dev/null
exit 0
