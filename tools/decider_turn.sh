#!/usr/bin/env bash
source "$(dirname "${BASH_SOURCE[0]}")/lib/protocol_roots.sh"
#: usage: ./.protocol/tools/decider_turn.sh [--tree <worktree>] <agent> <event-file>
#: role: cli
set -euo pipefail

TREE=''
if [ "${1:-}" = --tree ]; then
    [ "$#" -ge 2 ] && [ -d "$2" ] || { printf -- '--tree 要接存在的目錄：%s\n' "${2:-}" >&2; exit 2; }
    TREE="$(cd "$2" && pwd -P)"
    shift 2
fi
[ "$#" -eq 2 ] || { printf '用法：%s [--tree <worktree>] <agent> <event-file>\n' "$0" >&2; exit 2; }
AGENT="$1"
[[ "$AGENT" = claude || "$AGENT" = codex || "$AGENT" = agy ]] || { printf '尚未支援的 agent：%s\n' "$1" >&2; exit 2; }
EVENT_FILE="$2"
EVENT="$(cat -- "$EVENT_FILE" && printf '.')"
EVENT="${EVENT%.}"
SCRIPT_REPO="$PROTOCOL_REPO_ROOT"
COMMON="$(git -C "$SCRIPT_REPO" rev-parse --path-format=absolute --git-common-dir)"
REPO="$(cd "$(dirname "$COMMON")" && pwd -P)"
COMPANION_ROOT="$(protocol_companion_root "$REPO")"
ROLE_CONTRACT="$COMPANION_ROOT/docs/agents/roles/decider.md"
if [ ! -f "$ROLE_CONTRACT" ] || [ ! -r "$ROLE_CONTRACT" ]; then
    printf '[decider-turn] 角色契約不存在或不可讀：%s\n' "$ROLE_CONTRACT" >&2
    exit 2
fi
source "$COMPANION_ROOT/tools/lib/repo_lock_scope.sh"
LEGS_FILE="${CLAUDE_PUSH_LEGS_FILE:-${XDG_STATE_HOME:-$HOME/.local/state}/claude-push-one-$(repo_scope_id "$REPO")/legs.tsv}"
mkdir -p "$(dirname "$LEGS_FILE")"

PROMPT="$(cat "$COMPANION_ROOT/tools/internal/decider_prompt_marker.txt")先讀並遵守角色契約（.protocol/docs/agents/roles/decider.md），再依事件類型套用對應 skill。狀態都在票裡，不需要對話紀錄。

事件檔原文：
$EVENT
"
WORK_DIR="${TREE:-$REPO}"
cd "$WORK_DIR"
START="$(date +%s)"
RUN_ID="decider-turn-$(date +%Y%m%dT%H%M%S)-$$"
export DECIDER_TURN_PID="${DECIDER_TURN_PID:-$$}"
RESULT=0
SESSION_UUID=''
PROMPT_FILE=''
RUNNER_OUT=''
MARKER_DIR="${XDG_RUNTIME_DIR:-/tmp}/claude-decider-loop-$(repo_scope_id "$REPO")/turns"
MARKER="$MARKER_DIR/$RUN_ID.running"
cleanup() { rm -f -- "$MARKER" ${PROMPT_FILE:+"$PROMPT_FILE"} ${RUNNER_OUT:+"$RUNNER_OUT"}; }
trap cleanup EXIT
MARKER_TICKET="$(sed -n '/^票：/{s/^票：[[:space:]]*//p;q;}' <<< "$EVENT")"
MARKER_TICKET="${MARKER_TICKET//[$'\t\r\n']/ }"
MARKER_EVENT="$(basename -- "$EVENT_FILE")"
case "$MARKER_EVENT" in
    close-*) MARKER_ACTION='關票' ;;
    skills-*) MARKER_ACTION='技能維護' ;;
    red-*) MARKER_ACTION='紅燈開票' ;;
    flake-*) MARKER_ACTION='flake 開票' ;;
    review-*) MARKER_ACTION='審核' ;;
    info-*) MARKER_ACTION='重查條件' ;;
    *) MARKER_ACTION='裁決' ;;
esac
default_model_name() {
    python3 - "$REPO" "$COMPANION_ROOT/tools/lib" "$1" <<'PYEOF' 2>/dev/null || true
import json
import os
from pathlib import Path
import sys

repo, lib, agent = sys.argv[1:]
name = ''
if agent == 'claude':
    name = os.environ.get('ANTHROPIC_MODEL', '')
    for path in (Path(repo) / '.claude/settings.local.json', Path(repo) / '.claude/settings.json',
                 Path.home() / '.claude/settings.json'):
        if name:
            break
        try:
            value = json.loads(path.read_text(encoding='utf-8')).get('model')
        except (OSError, ValueError, AttributeError):
            continue
        name = value if isinstance(value, str) else ''
else:
    sys.path.insert(0, lib)
    import codex_session
    name = codex_session.configured_model() or ''
print(name)
PYEOF
}
marker_default_model() {
    local name
    name="$(default_model_name "$1")"
    if [ -n "$name" ]; then printf '%s（預設）' "$name"; else printf 'cli-default'; fi
}
case "$AGENT" in
    agy) MARKER_MODEL="${DECIDER_AGY_MODEL:-gemini-4-neon-medium}" ;;
    claude) MARKER_MODEL="${DECIDER_CLAUDE_MODEL:-$(marker_default_model claude)}" ;;
    *) MARKER_MODEL="${DECIDER_CODEX_MODEL:-$(marker_default_model codex)}" ;;
esac
if mkdir -p "$MARKER_DIR" 2>/dev/null && { exec 8>"$MARKER"; } 2>/dev/null; then
    flock -n 8 || true
    printf 'started=%s\tagent=%s\taction=%s\tticket=%s\tevent=%s\tmodel=%s\n' \
        "$(date -Is)" "$AGENT" "$MARKER_ACTION" "$MARKER_TICKET" "$MARKER_EVENT" "$MARKER_MODEL" >&8
fi
PROMPT_FILE="$(mktemp)"
printf '%s' "$PROMPT" > "$PROMPT_FILE"
RUNNER_OUT="$(mktemp)"
RUNNER_ARGS=(
    run
    --agent "$AGENT"
    --cwd "$WORK_DIR"
    --prompt-file "$PROMPT_FILE"
    --wall "${DECIDER_TURN_WALL_SECONDS:-900}"
)
if [ "$AGENT" = claude ]; then
    SESSION_UUID="$(python3 -c 'import uuid; print(uuid.uuid4())')"
    RUNNER_ARGS+=(
        --session-id "$SESSION_UUID"
        --tools "${DECIDER_TURN_TOOLS:-Bash,Read,Edit,Write,Grep,Glob,Agent}"
        --budget "${DECIDER_TURN_BUDGET_USD:-6}"
    )
elif [ "$AGENT" = agy ]; then
    RUNNER_ARGS+=(--model "${DECIDER_AGY_MODEL:-gemini-4-neon-medium}")
fi
SESSION_ROLE=decider DECIDER_TURN=1 DECIDER_AGENT="$AGENT" \
    python3 "$COMPANION_ROOT/tools/lib/agent_runner.py" "${RUNNER_ARGS[@]}" \
    < /dev/null > "$RUNNER_OUT" || RESULT=$?

RESULT_LINE=''
if [ -s "$RUNNER_OUT" ]; then
    RESULT_LINE="$(tail -n 1 "$RUNNER_OUT")"
fi
if [[ "$RESULT_LINE" != 'RESULT '* ]]; then
    [ ! -s "$RUNNER_OUT" ] || cat -- "$RUNNER_OUT"
    exit "$RESULT"
fi

exec 3>&1
MEASUREMENTS="$(python3 - "$RUNNER_OUT" <<'PYEOF'
import json
import os
from pathlib import Path
import sys

names = ('input_tokens', 'cached_input_tokens', 'cache_write_input_tokens', 'output_tokens',
         'prefix_first_turn', 'ctx_last_turn', 'cache_read_per_turn',
         'tool_result_tokens_est', 'prefix_x_turns')
raw = Path(sys.argv[1]).read_bytes()
if raw.startswith(b'RESULT '):
    body = b''
    result_line = raw
else:
    idx = raw.rfind(b'\nRESULT ')
    body = raw[:idx + 1]
    result_line = raw[idx + 1:]
payload = json.loads(result_line[len(b'RESULT '):].decode('utf-8'))
if payload.get('stdout_padded_newline') and body.endswith(b'\n'):
    body = body[:-1]
if body:
    with os.fdopen(3, 'wb', closefd=False) as out:
        out.write(body)
        out.flush()
usage = payload.get('usage') or {}
cost = payload.get('cost_usd')
model_actual = usage.get('model_actual', '')
cost_source = usage.get('cost_source', 'estimate')
print('\t'.join([*(f"{name}={usage.get(name, '?')}" for name in names),
                  f"total_cost_usd={'?' if cost is None else cost}",
                  f'cost_source={cost_source}',
                  f'model_actual={model_actual}']))
PYEOF
)" || {
    printf '%s\n' '[decider-turn] 無法量測用量：python3 失敗' >&2
    MEASUREMENTS=$'input_tokens=?\tcached_input_tokens=?\tcache_write_input_tokens=?\toutput_tokens=?\tprefix_first_turn=?\tctx_last_turn=?\tcache_read_per_turn=?\ttool_result_tokens_est=?\tprefix_x_turns=?\ttotal_cost_usd=?\tcost_source=estimate\tmodel_actual='
}
exec 3>&-
TICKET="$(sed -n '/^票：/{s/^票：[[:space:]]*//p;q;}' <<< "$EVENT")"  # no pipe: nothing to SIGPIPE under pipefail (issues/336)
OUTCOME=''
if [ -n "$TICKET" ] && [ -r "$TICKET" ]; then
    IFS= read -r FIRST_LINE < "$TICKET" || true
    [[ "$FIRST_LINE" != Status:* ]] || OUTCOME="${FIRST_LINE#Status:}"
    OUTCOME="${OUTCOME# }"
fi
TICKET="${TICKET//$'\t'/ }"
TICKET="${TICKET//$'\r'/ }"
WALL=$(( $(date +%s) - START ))
REASON="${EVENT_FILE//$'\t'/ }"
REASON="${REASON//$'\n'/ }"
REASON="${REASON//$'\r'/ }"
RECORD_TARGET="$LEGS_FILE"
if [ "${DECIDER_TURN_DEFER_OUTCOME:-}" = 1 ] && [ -n "${DECIDER_TURN_RECORD_FILE:-}" ]; then
    mkdir -p "$(dirname "$DECIDER_TURN_RECORD_FILE")"
    RECORD_TARGET="$DECIDER_TURN_RECORD_FILE"
    OUTCOME=''
fi
printf '%s\t-\tdecider-turn\tfinished\trun=%s\texit=%s\twall=%s\tverify_wait=0\tagent=%s\t\treason=%s\tticket=%s\toutcome=%s\t%s\n' \
    "$(date -Is)" "$RUN_ID" "$RESULT" "$WALL" "$AGENT" "$REASON" "$TICKET" "$OUTCOME" "$MEASUREMENTS" >> "$RECORD_TARGET"
exit "$RESULT"
