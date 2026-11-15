#!/usr/bin/env bash
source "$(dirname "${BASH_SOURCE[0]}")/lib/protocol_roots.sh"
#: usage: ./.protocol/tools/remote_chat_turn.sh <tree> <event-file> <session-id> new|resume
#: role: cli
# Run one headless remote-chat turn (issues/485) inside <tree>; the caller owns the worktree and landing.
# Always claude, role `remote`: it takes no decider lease. No Agent tool, no MCP.
# Tests replace CLAUDE_BIN.
set -euo pipefail

[ "$#" -eq 4 ] && [ -d "$1" ] && { [ "$4" = new ] || [ "$4" = resume ]; } \
    || { printf '用法：%s <tree> <event-file> <session-id> new|resume\n' "$0" >&2; exit 2; }
SESSION_ID="$3"
if [ "$4" = resume ]; then SESSION_ARGS=(--resume "$SESSION_ID"); else SESSION_ARGS=(--session-id "$SESSION_ID"); fi
TREE="$(cd "$1" && pwd -P)"
# Read before changing directory, so a relative event path refers to the caller.
EVENT="$(cat -- "$2" && printf '.')"
EVENT="${EVENT%.}"
cd "$TREE"
PROMPT="你是從手機 Telegram 進來的遠端對話 turn。先讀並遵守 ./.protocol/docs/agents/skills/remote-chat/SKILL.md；接續對話的確認意圖依目前 session 的對話紀錄。

事件檔原文：
$EVENT
"
SESSION_ROLE=remote \
    timeout "${REMOTE_CHAT_WALL_SECONDS:-900}" \
    "${CLAUDE_BIN:-claude}" -p "$PROMPT" "${SESSION_ARGS[@]}" \
    --tools Bash,Read,Edit,Write,Grep,Glob \
    --strict-mcp-config --mcp-config '{"mcpServers":{}}' \
    --max-budget-usd "${REMOTE_CHAT_BUDGET_USD:-6}" < /dev/null
