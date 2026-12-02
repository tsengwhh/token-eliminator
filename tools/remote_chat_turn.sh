#!/usr/bin/env bash
source "$(dirname "${BASH_SOURCE[0]}")/lib/protocol_roots.sh"
#: usage: ./.protocol/tools/remote_chat_turn.sh <tree> <event-file> <session-id> new|resume
#: role: cli
set -euo pipefail

[ "$#" -eq 4 ] && [ -d "$1" ] && { [ "$4" = new ] || [ "$4" = resume ]; } \
    || { printf '用法：%s <tree> <event-file> <session-id> new|resume\n' "$0" >&2; exit 2; }
SESSION_ID="$3"
RESUME_ARGS=()
if [ "$4" = resume ]; then RESUME_ARGS=(--resume); fi
TREE="$(cd "$1" && pwd -P)"
ROLE_CONTRACT="$PROTOCOL_CORE_ROOT/docs/agents/roles/remote.md"
if [ ! -f "$ROLE_CONTRACT" ] || [ ! -r "$ROLE_CONTRACT" ]; then
    printf '[remote-chat-turn] 角色契約不存在或不可讀：%s\n' "$ROLE_CONTRACT" >&2
    exit 2
fi
EVENT="$(cat -- "$2" && printf '.')"
EVENT="${EVENT%.}"
cd "$TREE"
PROMPT="你是從手機 Telegram 進來的遠端對話 turn。先讀並遵守 .protocol/docs/agents/roles/remote.md；接續對話的確認意圖依目前 session 的對話紀錄。

事件檔原文：
$EVENT
"
PROMPT_FILE="$(mktemp)"
trap 'rm -f -- "$PROMPT_FILE"' EXIT
printf '%s' "$PROMPT" > "$PROMPT_FILE"
SESSION_ROLE=remote \
    python3 "$PROTOCOL_CORE_ROOT/tools/lib/agent_runner.py" run \
    --agent claude \
    --cwd "$TREE" \
    --prompt-file "$PROMPT_FILE" \
    --wall "${REMOTE_CHAT_WALL_SECONDS:-900}" \
    --budget "${REMOTE_CHAT_BUDGET_USD:-6}" \
    --tools Bash,Read,Edit,Write,Grep,Glob \
    --session-id "$SESSION_ID" "${RESUME_ARGS[@]}" < /dev/null
