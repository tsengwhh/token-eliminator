#!/usr/bin/env bash
source "$(dirname "${BASH_SOURCE[0]}")/lib/protocol_roots.sh"
#: usage: ./.protocol/tools/decider_turn.sh [--tree <worktree>] <agent> <event-file>
#: role: cli
# Run one headless decider turn; event selection and leases belong to the caller.
# --tree runs the agent inside that worktree (issues/494); locks and markers stay keyed to the main tree.
# Tests replace CLAUDE_BIN and CODEX_BIN; Codex requires Stop hook evidence.
# claude gets only the tools it uses and no MCP (issues/342); Agent stays for subagent review.
set -euo pipefail

TREE=''
if [ "${1:-}" = --tree ]; then
    [ "$#" -ge 2 ] && [ -d "$2" ] || { printf '--tree 要接存在的目錄：%s\n' "${2:-}" >&2; exit 2; }
    TREE="$(cd "$2" && pwd -P)"
    shift 2
fi
[ "$#" -eq 2 ] || { printf '用法：%s [--tree <worktree>] <agent> <event-file>\n' "$0" >&2; exit 2; }
AGENT="$1"
[[ "$AGENT" = claude || "$AGENT" = codex || "$AGENT" = agy ]] || { printf '尚未支援的 agent：%s\n' "$1" >&2; exit 2; }
EVENT_FILE="$2"
# Read before changing directory, so relative event paths refer to the caller.
EVENT="$(cat -- "$EVENT_FILE" && printf '.')"
EVENT="${EVENT%.}"
SCRIPT_REPO="$PROTOCOL_REPO_ROOT"
COMMON="$(git -C "$SCRIPT_REPO" rev-parse --path-format=absolute --git-common-dir)"
REPO="$(cd "$(dirname "$COMMON")" && pwd -P)"
COMPANION_ROOT="$(protocol_companion_root "$REPO")"
source "$COMPANION_ROOT/tools/lib/repo_lock_scope.sh"
LEGS_FILE="${CLAUDE_PUSH_LEGS_FILE:-${XDG_STATE_HOME:-$HOME/.local/state}/claude-push-one-$(repo_scope_id "$REPO")/legs.tsv}"
mkdir -p "$(dirname "$LEGS_FILE")"

PROMPT="$(cat "$COMPANION_ROOT/tools/internal/decider_prompt_marker.txt")要裁決時照 skill \`decide\`（.protocol/docs/agents/skills/decide/SKILL.md）。狀態都在票裡，不需要對話紀錄。

事件檔原文：
$EVENT
"
WORK_DIR="${TREE:-$REPO}"
cd "$WORK_DIR"
START="$(date +%s)"
RUN_ID="decider-turn-$(date +%Y%m%dT%H%M%S)-$$"
# Claims made by this turn end with this pid (issues/509).
export DECIDER_TURN_PID="${DECIDER_TURN_PID:-$$}"
RESULT=0
SESSION_UUID=''
OUTPUT=''
PROBE=''
# In-flight marker (issues/461): the flock on fd 8 is what the board trusts, so a SIGKILLed turn leaves no ghost.
MARKER_DIR="${XDG_RUNTIME_DIR:-/tmp}/claude-decider-loop-$(repo_scope_id "$REPO")/turns"
MARKER="$MARKER_DIR/$RUN_ID.running"
cleanup() { rm -f -- "$MARKER" ${PROBE:+"$PROBE"} ${OUTPUT:+"$OUTPUT"}; }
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
# issues/652: with no model pinned, name the one the CLI will pick, marked as a default; unknown -> cli-default.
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
if [ "$AGENT" = claude ]; then
    SESSION_UUID="$(python3 -c 'import uuid; print(uuid.uuid4())')"
    SESSION_ROLE=decider DECIDER_TURN=1 DECIDER_AGENT=claude \
        timeout "${DECIDER_TURN_WALL_SECONDS:-900}" \
        "${CLAUDE_BIN:-claude}" -p "$PROMPT" --session-id "$SESSION_UUID" \
        --tools "${DECIDER_TURN_TOOLS:-Bash,Read,Edit,Write,Grep,Glob,Agent}" \
        --strict-mcp-config --mcp-config '{"mcpServers":{}}' \
        --max-budget-usd "${DECIDER_TURN_BUDGET_USD:-6}" < /dev/null || RESULT=$?
elif [ "$AGENT" = agy ]; then
    HOOK_DIR="$WORK_DIR/.agents"
    HOOK_FILE="$HOOK_DIR/hooks.json"
    ADAPTER="python3 $COMPANION_ROOT/tools/hooks/agy_hook_adapter.py"
    if ! { mkdir -p "$HOOK_DIR" &&
        printf '{"protocol-guards":{"PreToolUse":[{"matcher":"run_command","hooks":[{"type":"command","command":"%s pre","timeout":15}]}],"Stop":[{"hooks":[{"type":"command","command":"%s stop","timeout":15}]}]}}\n' \
            "$ADAPTER" "$ADAPTER" > "$HOOK_FILE" &&
        EXCLUDE="$(git -C "$WORK_DIR" rev-parse --path-format=absolute --git-path info/exclude)" &&
        mkdir -p "$(dirname "$EXCLUDE")" &&
        { grep -qxF '.agents/' "$EXCLUDE" 2>/dev/null || printf '.agents/\n' >> "$EXCLUDE"; }
    }; then
        printf '%s\n' '[decider-turn] agy 閘門：無法寫入 hooks 或 exclude，這一 turn 沒有閘門' >&2
        exit 5
    fi
    PROBE="$(mktemp)"
    rm -f "$PROBE"
    OUTPUT="$(mktemp)"
    SESSION_ROLE=decider DECIDER_TURN=1 DECIDER_AGENT=agy DECIDER_TURN_PROBE="$PROBE" \
        timeout "${DECIDER_TURN_WALL_SECONDS:-900}" \
        "${AGY_BIN:-agy}" --dangerously-skip-permissions --output-format json \
        --model "${DECIDER_AGY_MODEL:-gemini-4-neon-medium}" -p="$PROMPT" < /dev/null > "$OUTPUT" || RESULT=$?
    cat -- "$OUTPUT"
    if [ ! -e "$PROBE" ]; then
        printf '%s\n' 'agy 的 Stop hook 沒有觸發，這一 turn 沒有閘門' >&2
        if [ "$RESULT" -eq 0 ]; then RESULT=5; fi
    fi

else
    source "$COMPANION_ROOT/tools/lib/codex_hooks.sh"
    write_codex_hooks_json || exit 5
    if [ "$WORK_DIR" != "$REPO" ]; then
        if ! { [ -d "$WORK_DIR/.codex" ] || mkdir -p "$WORK_DIR/.codex"; }; then
            printf '[decider-turn] codex 閘門：無法建立 %s，這一 turn 沒有閘門\n' "$WORK_DIR/.codex" >&2
            exit 5
        fi
    fi
    PROBE="$(mktemp)"
    rm -f "$PROBE"
    OUTPUT="$(mktemp)"
    SESSION_ROLE=decider DECIDER_TURN=1 DECIDER_AGENT=codex DECIDER_TURN_PROBE="$PROBE" \
        timeout "${DECIDER_TURN_WALL_SECONDS:-900}" \
        "${CODEX_BIN:-codex}" exec --json -C "$WORK_DIR" \
        --dangerously-bypass-approvals-and-sandbox \
        --dangerously-bypass-hook-trust --disable plugins "$PROMPT" < /dev/null > "$OUTPUT" || RESULT=$?
    cat -- "$OUTPUT"
    if [ ! -e "$PROBE" ]; then
        printf '%s\n' 'codex 的 Stop hook 沒有觸發，這一 turn 沒有閘門（issues/274）' >&2
        [ "$RESULT" -ne 0 ] || RESULT=5
    fi
fi
# Measurement is best-effort and must never replace the agent's exit status.
MEASUREMENTS="$(python3 - "$COMPANION_ROOT/tools" "$AGENT" "$SESSION_UUID" "$OUTPUT" <<'PYEOF'
import json
from pathlib import Path
import subprocess
import sys

names = ('input_tokens', 'cached_input_tokens', 'cache_write_input_tokens', 'output_tokens',
         'prefix_first_turn', 'ctx_last_turn', 'cache_read_per_turn',
         'tool_result_tokens_est', 'prefix_x_turns')
fields = dict.fromkeys(names, '?')
# `issues/583`: appended after the measurements, row tail; `?` (never 0) when unpriceable.
cost = None
model_actual = ''  # issues/652: the model that really ran; empty when unmeasurable, never cli-default
try:
    tools, agent, session_id, output = sys.argv[1:]
    if agent == 'claude':
        transcript = next((Path.home() / '.claude/projects').glob(f'*/{session_id}.jsonl'), None)
        if transcript is None:
            raise ValueError(f'找不到 transcript（session_id={session_id}）')
        summary = subprocess.run(
            [sys.executable, str(Path(tools) / 'context_profile.py'), '--summary', str(transcript)],
            capture_output=True, text=True)
        if summary.returncode or not summary.stdout.strip():
            raise ValueError('context_profile.py --summary 失敗或沒有輸出')
        context_fields = dict(field.split('=', 1) for field in summary.stdout.strip().split('\t'))
        sys.path.insert(0, str(Path(tools) / 'lib'))
        from record_decider import sum_usage
        usage = sum_usage(transcript)
        model_actual = usage['model'] or ''
        fields.update({
            'input_tokens': usage['input_tokens'],
            'cached_input_tokens': usage['cache_read_input_tokens'],
            'cache_write_input_tokens': usage['cache_creation_input_tokens'],
            'output_tokens': usage['output_tokens'],
        })
        fields.update(context_fields)
        from token_prices import estimate_usd
        cost = estimate_usd(
            usage['model'], input_tokens=usage['input_tokens'],
            cached_input_tokens=usage['cache_read_input_tokens'],
            cache_write_input_tokens=usage['cache_write_5m'],
            cache_write_1h_input_tokens=usage['cache_write_1h'],
            output_tokens=usage['output_tokens'], input_includes_cached=False)
    elif agent == 'agy':
        import os
        payload = json.loads(Path(output).read_text())
        usage = payload['usage']
        cached = usage.get('cache_read_input_tokens', usage.get('cached_input_tokens', usage.get('cache_read_tokens', 0)))
        fields.update(input_tokens=max(0, usage['input_tokens'] - cached),
                      cached_input_tokens=cached, cache_write_input_tokens=0,
                      output_tokens=usage['output_tokens'])
        sys.path.insert(0, str(Path(tools) / 'lib'))
        from token_prices import estimate_usd
        model_actual = payload.get('model') or os.environ.get('DECIDER_AGY_MODEL', 'gemini-4-neon-medium')
        cost = estimate_usd(
            model_actual,
            input_tokens=fields['input_tokens'], cached_input_tokens=cached,
            cache_write_input_tokens=0, output_tokens=fields['output_tokens'],
            input_includes_cached=False)
    else:
        usage = None
        with Path(output).open(encoding='utf-8', errors='replace') as handle:
            for line in handle:
                try:
                    doc = json.loads(line)
                except ValueError:
                    continue
                if (isinstance(doc, dict) and doc.get('type') == 'turn.completed'
                        and isinstance(doc.get('usage'), dict)):
                    usage = doc['usage']
        if usage is None:
            raise ValueError('找不到帶 usage 的 turn.completed')
        for name in names[:4]:
            fields[name] = usage.get(name, '?')
        sys.path.insert(0, str(Path(tools) / 'lib'))
        import codex_session
        from token_prices import estimate_usd
        thread = codex_session.thread_id(Path(output))
        model = (codex_session.rollout_model(thread) if thread else None) or codex_session.configured_model()
        model_actual = model or ''
        cost = estimate_usd(
            model, input_tokens=fields['input_tokens'],
            cached_input_tokens=fields['cached_input_tokens'],
            cache_write_input_tokens=fields['cache_write_input_tokens'],
            output_tokens=fields['output_tokens'], input_includes_cached=True)
except Exception as exc:
    reason = ' '.join(str(exc).splitlines())
    print(f'[decider-turn] 無法量測用量：{reason}', file=sys.stderr)
print('\t'.join([*(f'{name}={fields[name]}' for name in names),
                  f"total_cost_usd={'?' if cost is None else cost}", 'cost_source=estimate',
                  f'model_actual={model_actual}']))
PYEOF
)" || {
    printf '%s\n' '[decider-turn] 無法量測用量：python3 失敗' >&2
    MEASUREMENTS=$'input_tokens=?\tcached_input_tokens=?\tcache_write_input_tokens=?\toutput_tokens=?\tprefix_first_turn=?\tctx_last_turn=?\tcache_read_per_turn=?\ttool_result_tokens_est=?\tprefix_x_turns=?\ttotal_cost_usd=?\tcost_source=estimate\tmodel_actual='
}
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
# Keep each record on one TSV line even when the filename contains whitespace.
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
