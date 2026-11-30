#!/usr/bin/env bash
source "$(dirname "${BASH_SOURCE[0]}")/lib/protocol_roots.sh"
#: usage: ./.protocol/tools/push_one.sh <票> <階段> [--model M]
#: role: cli

main() {
set -uo pipefail

REPO="$PROTOCOL_REPO_ROOT"
PY="$REPO/.venv/bin/python"
[ -x "$PY" ] || PY=python3

die() { printf '%s\n' "$*" >&2; exit 1; }

# shellcheck source=./repo_lock_scope.sh
source "$PROTOCOL_CORE_ROOT/tools/lib/repo_lock_scope.sh"
if [ -n "${CLAUDE_PUSH_STATE_DIR:-}" ]; then
    STATE_DIR="$CLAUDE_PUSH_STATE_DIR"
else
    STATE_DIR="${XDG_RUNTIME_DIR:-/tmp}/claude-push-one-$(repo_scope_id "$REPO")"
fi
LEGS_DIR="${XDG_STATE_HOME:-$HOME/.local/state}/claude-push-one-$(repo_scope_id "$REPO")"
DEFAULT_BUDGET='6.00'

MAX_CHAIN_LEGS=5
CHAIN_LEG="${CLAUDE_PUSH_CHAIN_LEG:-1}"
WALL_CLOCK_TIMEOUT_SECONDS="${CLAUDE_PUSH_WALL_CLOCK_TIMEOUT_SECONDS:-900}"

if [ -n "${CLAUDE_PUSH_MAX_CONCURRENT:-}" ]; then
    MAX_CONCURRENT="$CLAUDE_PUSH_MAX_CONCURRENT"
else
    MAX_CONCURRENT=3
    if [ -f "$PROTOCOL_CORE_ROOT/tools/lib/protocol_config.py" ]; then
        if ! CONFIGURED_MAX_CONCURRENT="$("$PY" "$PROTOCOL_CORE_ROOT/tools/lib/protocol_config.py" get max_concurrent)"; then
            die 'protocol 設定檔無法讀取；不能安全決定並行上限。'
        fi
        [ -n "$CONFIGURED_MAX_CONCURRENT" ] && MAX_CONCURRENT="$CONFIGURED_MAX_CONCURRENT"
    fi
fi

if [ -n "${CLAUDE_PUSH_MAX_CONCURRENT:-}" ] && [ "$CHAIN_LEG" -le 1 ]; then
    BASELINE_MAX_CONCURRENT=3
    if [ -f "$PROTOCOL_CORE_ROOT/tools/lib/protocol_config.py" ]; then
        if CONFIGURED_BASELINE="$("$PY" "$PROTOCOL_CORE_ROOT/tools/lib/protocol_config.py" get max_concurrent 2>/dev/null)" \
           && [ -n "$CONFIGURED_BASELINE" ]; then
            BASELINE_MAX_CONCURRENT="$CONFIGURED_BASELINE"
        fi
    fi
    if [ "$MAX_CONCURRENT" -gt "$BASELINE_MAX_CONCURRENT" ] 2>/dev/null; then
        printf '[push] CLAUDE_PUSH_MAX_CONCURRENT=%s 把上限從 %s 調高了——issues/171 的放行條件：\n' \
            "$MAX_CONCURRENT" "$BASELINE_MAX_CONCURRENT" >&2
        printf '  ① 併發 %s 的時間佔比 ≥ 30%%\n' "$BASELINE_MAX_CONCURRENT" >&2
        printf '  ② verify_wait 佔比仍 < 5%%\n' >&2
        printf '  兩個都成立才調，而且一次調一格再重量。當下量到的值：\n' >&2
        "$PY" - "$REPO" "$BASELINE_MAX_CONCURRENT" "$PROTOCOL_CORE_ROOT/tools" <<'PYEOF' >&2
import sys, time
sys.path.insert(0, sys.argv[-1] + '/internal')
sys.path.insert(0, sys.argv[-1] + '/lib')
sys.path.insert(0, sys.argv[-1])
import board_model
cap = int(sys.argv[2])
sat_pct, sat_n = board_model.cap_saturation_pct(cap, now=time.time())
wait_pct, wait_n = board_model.verify_wait_pct()

def fmt(pct, n):
    return f'{pct:.1f}%（{n} 筆）' if pct is not None else f'資料不足（{n} 筆）'

print(f'    ① {fmt(sat_pct, sat_n)}')
print(f'    ② {fmt(wait_pct, wait_n)}')
PYEOF
        printf '  這不是擋下來——覆寫照跑，只是把這兩個數字印出來。\n' >&2
    fi
fi

[ $# -ge 2 ] || die "用法：$0 <票檔> <階段> [--agent claude|codex|agy] [--override-agent] [--budget N] [--model M] [--effort E] [--dry-run] [--foreground] [--override-hits] [--override-touches] [--premise-unchecked <理由>]
  階段：implement / review / close"

ORIG_ARGS=("$@")
TICKET="$1"; STAGE="$2"; shift 2
BUDGET="$DEFAULT_BUDGET"
MODEL=''
EFFORT=''
AGENT='claude'
AGENT_GIVEN=0
OVERRIDE_AGENT=0
DRY_RUN=0
FOREGROUND=0
OVERRIDE_HITS=0
OVERRIDE_TOUCHES=0
PREMISE_UNCHECKED_GIVEN=0
PREMISE_UNCHECKED_REASON=''
while [ $# -gt 0 ]; do
    case "$1" in
        --agent)  AGENT="${2:-}"; AGENT_GIVEN=1; shift 2 ;;
        --override-agent) OVERRIDE_AGENT=1; shift ;;
        --budget) BUDGET="${2:-}"; shift 2 ;;
        --model)  MODEL="${2:-}"; shift 2 ;;
        --effort) EFFORT="${2:-}"; shift 2 ;;
        --dry-run) DRY_RUN=1; shift ;;
        --foreground) FOREGROUND=1; shift ;;
        --override-hits) OVERRIDE_HITS=1; shift ;;
        --override-touches) OVERRIDE_TOUCHES=1; shift ;;
        --premise-unchecked)
            PREMISE_UNCHECKED_GIVEN=1
            PREMISE_UNCHECKED_REASON="${2:-}"
            shift 2 ;;
        *) die "不認得的參數：$1" ;;
    esac
done
if [ -n "${CLAUDE_PUSH_HANDOFF:-}" ]; then
    trap 'rc=$?; printf "%s\n" "exit $rc" > "$CLAUDE_PUSH_HANDOFF.tmp" && mv "$CLAUDE_PUSH_HANDOFF.tmp" "$CLAUDE_PUSH_HANDOFF"' EXIT
fi
if [ "${CLAUDE_PUSH_DETACHED:-0}" != 1 ] && [ "$CHAIN_LEG" -le 1 ] && [ "$DRY_RUN" -eq 0 ] \
        && { [ "${CLAUDE_PUSH_DRIVER_CHILD:-0}" = 1 ] || [ "$FOREGROUND" -eq 1 ]; }; then
    _cur_nice="$(ps -o ni= -p $$ 2>/dev/null | tr -d ' ')"
    case "$_cur_nice" in ''|*[!0-9-]*) _cur_nice=0 ;; esac
    _new_nice=$(( _cur_nice + 10 )); [ "$_new_nice" -gt 19 ] && _new_nice=19
    renice -n "$_new_nice" -p $$ >/dev/null 2>&1 || true
fi
if [ "${CLAUDE_PUSH_DETACHED:-0}" != 1 ] && [ "${CLAUDE_PUSH_DRIVER_CHILD:-0}" != 1 ] \
        && [ "$CHAIN_LEG" -le 1 ] && [ "$DRY_RUN" -eq 0 ] && [ "$FOREGROUND" -eq 0 ]; then
    mkdir -p "$STATE_DIR" || die "開不了狀態目錄：$STATE_DIR"
    SHELL_RUN_ID="push-$(date +%Y%m%dT%H%M%S)-$$"
    RUN_KEY="$(printf '%s' "$SHELL_RUN_ID" | tr '/.' '--')"
    RUN_LOG="$STATE_DIR/$RUN_KEY.out"
    HANDOFF="$STATE_DIR/$RUN_KEY.handoff"
    rm -f "$HANDOFF"
    setsid -f nice -n 10 env CLAUDE_PUSH_DETACHED=1 CLAUDE_PUSH_HANDOFF="$HANDOFF" \
        CLAUDE_PUSH_DETACHED_RUN_ID="$SHELL_RUN_ID" "$0" "${ORIG_ARGS[@]}" </dev/null >"$RUN_LOG" 2>&1 \
        || die "setsid 起不了脫離的本體"
    WAITED=0
    WAIT_LIMIT="${CLAUDE_PUSH_HANDOFF_TIMEOUT:-300}"
    while [ ! -s "$HANDOFF" ]; do
        if [ "$WAITED" -ge "$(( WAIT_LIMIT * 20 ))" ]; then
            printf '[push] %s 秒內沒等到交接：本體仍在跑閘門（不殺）。log：%s\n' "$WAIT_LIMIT" "$RUN_LOG" >&2
            exit 1
        fi
        sleep 0.05; WAITED=$(( WAITED + 1 ))
    done
    read -r KIND REST < "$HANDOFF"
    if [ "$KIND" = started ]; then
        printf '[push] 已脫離，棒在背景獨立執行：run=%s\n  log：%s\n' "$SHELL_RUN_ID" "$RUN_LOG"
        exit 0
    fi
    cat "$RUN_LOG" >&2
    exit "$REST"
fi

if [ "$PREMISE_UNCHECKED_GIVEN" -eq 1 ] && [ -z "$PREMISE_UNCHECKED_REASON" ]; then
    die '--premise-unchecked 需要一個理由；空字串等於沒查證卻假裝有。'
fi

case "$TICKET" in
    "$REPO"/*) TICKET="${TICKET#"$REPO"/}" ;;
esac
[ -f "$REPO/$TICKET" ] || die "找不到票檔：$TICKET"
TICKET="$(realpath -e --relative-to="$REPO" -- "$REPO/$TICKET")" || die '無法解析票檔路徑'
case "$TICKET" in
    ../*) die "票檔必須在 repo 內：$TICKET" ;;
esac

committed_field() {  # <name> -- from master, not the working tree
    git -C "$REPO" show "master:$TICKET" 2>/dev/null |
        sed -n "s/^$1:[[:space:]]*//p" | head -1 | tr -d '\r' | tr '[:upper:]' '[:lower:]'
}

check_after() {
    [ -z "$(committed_field After)" ] ||
        "$PY" "$PROTOCOL_CORE_ROOT/tools/push_driver.py" --check-after "$TICKET"
}
check_after || exit 1

ticket_agent() {  # the header's `Agent:` as the next invocation will read it
    awk 'NR >= 4 { if ($0 ~ /^[[:space:]]*$/) exit; if ($0 ~ /^Agent:/) { sub(/^Agent:[[:space:]]*/, ""); sub(/[[:space:]]*$/, ""); print; exit } }' "$REPO/$TICKET"
}
TICKET_AGENT="$(ticket_agent)"
AGENT_REASON='明給 --agent'
if [ "$AGENT_GIVEN" -eq 0 ]; then
    if [ -n "$TICKET_AGENT" ]; then
        AGENT="$TICKET_AGENT"
        AGENT_REASON='票頭 Agent:'
    else
        PICK_JSON="$("$PY" "$PROTOCOL_CORE_ROOT/tools/agent_pick.py" --json)"
        PICK_STATUS=$?
        if [ "$PICK_STATUS" -ne 0 ]; then
            "$PY" -c 'import json, sys; [print(reason, file=sys.stderr) for reason in json.loads(sys.argv[1])["reasons"]]' "$PICK_JSON"
            printf '沒有可用的 agent；明說要指定：--agent claude|codex（退出碼 10）\n' >&2
            exit 10
        fi
        AGENT="$("$PY" -c 'import json, sys; print(json.loads(sys.argv[1])["agent"])' "$PICK_JSON")"
        AGENT_REASON="push_agent_weights（agent_pick.py 依權重、最近紀錄與額度選擇）：$PICK_JSON"
    fi
elif [ -n "$TICKET_AGENT" ] && [ "$AGENT" != "$TICKET_AGENT" ] && [ "$OVERRIDE_AGENT" -eq 0 ]; then
    printf 'refused: --agent %s 與票頭 Agent: %s 不符；明說要覆寫：--override-agent（退出碼 9）\n' "$AGENT" "$TICKET_AGENT" >&2
    exit 9
fi

case "$AGENT" in
    claude|codex|agy) ;;
    *) die "agent 只能是 claude、codex 或 agy，收到：$AGENT" ;;
esac

case "$STAGE" in
    implement|review|close|triage) ;;
    *) die "階段只能是 implement、review、close 或 triage，收到：$STAGE" ;;
esac

if [ "$STAGE" = 'implement' ] && ! "$PY" "$PROTOCOL_CORE_ROOT/tools/premise_gate.py" "$REPO/$TICKET" 2>/dev/null; then
    if [ "$PREMISE_UNCHECKED_GIVEN" -eq 1 ]; then
        if [ "$DRY_RUN" -eq 1 ]; then
            printf '[push] --dry-run：--premise-unchecked 的理由不會被寫入或 commit：%s\n' "$TICKET" >&2
        else
            printf '\n## 前提查證（%s，--premise-unchecked）\n\n%s\n' \
                "$(date -Is)" "$PREMISE_UNCHECKED_REASON" >> "$REPO/$TICKET"
            git -C "$REPO" add -- "$TICKET" ||
                die "寫不進 --premise-unchecked 的理由：git add 失敗"
            git -C "$REPO" commit -q -m "docs($TICKET): record --premise-unchecked reason" -- "$TICKET" ||
                die "寫不進 --premise-unchecked 的理由：git commit 失敗"
            printf '[push] --premise-unchecked：理由已寫入並 commit：%s\n' "$TICKET" >&2
        fi
    else
        printf 'refused: %s 沒有 `## 前提查證` 那一節。\n' "$(basename "$TICKET")" >&2
        printf '  這張票主張「某個東西不存在／沒有人做這件事」時，那個主張要有人跟著呼叫鏈走過一遍。\n' >&2
        printf '  `session-workflow/issues/188`：兩棒 $8.8 做了一個已經存在的東西，\n' >&2
        printf '  而它的證據是一個 19 行 wrapper 的 grep。\n' >&2
        printf '  查證完把過程寫進那一節；真的不需要查證就寫一行說為什麼。\n' >&2
        if [ "$DRY_RUN" -eq 1 ]; then
            printf '  明說要跳過：--premise-unchecked <理由>（--dry-run 之下這個理由不會被寫入或 commit）\n' >&2
        else
            printf '  明說要跳過：--premise-unchecked <理由>（理由會逐字寫進票）\n' >&2
        fi
        printf '  退出碼 5。4 是停損閘門、3 是併發上限、2 是同一票同一階段已經有人在跑，9 是 --agent 與票頭不符，五件事不一樣。\n' >&2
        exit 5
    fi
fi

case "$STAGE" in
    implement) DEFAULT_MODEL=sonnet ;;
    review|close|triage) DEFAULT_MODEL=opus ;;
esac
HEADER_MODEL=''
LEVEL=''
if [ "$AGENT" = 'claude' ] && [ -z "$MODEL" ] && { [ "$STAGE" = 'implement' ] || [ "$STAGE" = 'review' ]; }; then
    LEVEL="$(git -C "$REPO" show "master:$TICKET" 2>/dev/null \
        | sed -n '/^[[:space:]]*$/q; s/^Level:[[:space:]]*//p' | head -1 \
        | tr -d '\r' | sed 's/[[:space:]]*$//')"
fi
if [ "$STAGE" = 'implement' ] && [ -z "$MODEL" ]; then
    if [ "$AGENT" = 'claude' ]; then
        case "$(printf '%s' "$LEVEL" | tr '[:lower:]' '[:upper:]')" in
            L0|L1) DEFAULT_MODEL=claude-haiku-5-5 ;;
        esac
    fi
    HEADER_MODEL="$(git -C "$REPO" show "master:$TICKET" 2>/dev/null \
        | sed -n '/^[[:space:]]*$/q; s/^Model:[[:space:]]*//p' | head -1 | tr -d '\r')"
    if [ -n "$HEADER_MODEL" ] && [ "$AGENT" = 'agy' ]; then
        case "$HEADER_MODEL" in
            gemini-*|gpt-oss-*|claude-opus-5-5-low|claude-opus-5-5-medium|claude-opus-5-5-high|claude-sonnet-5-5-low|claude-sonnet-5-5-medium|claude-sonnet-5-5-high) ;;
            *) die "票頭 Model: 不是 agy 的模型，收到：$HEADER_MODEL（--agent agy 接受 gemini-*、gpt-oss-*、claude-opus-5-5-*、claude-sonnet-5-5-*）" ;;
        esac
    elif [ -n "$HEADER_MODEL" ]; then
        case "$HEADER_MODEL" in
            claude-*) ;;
            sonnet|opus|haiku|fable) die "票頭 Model: 只接受完整名稱，收到別名：$HEADER_MODEL。別名會隨 CLI 版本漂移（haiku 目前是 4-5），請寫完整名稱，例如 claude-haiku-5-5（session-workflow/issues/238）" ;;
            *) die "票頭 Model: 不認得，收到：$HEADER_MODEL（票頭只接受 claude- 開頭的完整模型名稱，例如 claude-haiku-5-5）" ;;
        esac
    fi
    if [ "$AGENT" = 'claude' ] && [ -z "$HEADER_MODEL" ]; then
        if ! CONFIGURED_CLAUDE_IMPLEMENT_MODEL="$("$PY" "$PROTOCOL_CORE_ROOT/tools/lib/protocol_config.py" get claude_implement_model "$LEVEL")"; then
            die 'protocol 設定檔無法讀取 claude_implement_model。'
        fi
        if [ -n "$CONFIGURED_CLAUDE_IMPLEMENT_MODEL" ]; then
            case "$CONFIGURED_CLAUDE_IMPLEMENT_MODEL" in
                sonnet|opus|haiku|fable|claude-*) ;;
                *) die "不認得的 claude_implement_model 值，收到：$CONFIGURED_CLAUDE_IMPLEMENT_MODEL（認得的別名是 sonnet／opus／haiku／fable，或 claude- 開頭的完整模型名稱）" ;;
            esac
            DEFAULT_MODEL="$CONFIGURED_CLAUDE_IMPLEMENT_MODEL"
        fi
    fi
fi
if [ "$STAGE" = 'review' ] && [ -z "$MODEL" ] && [ "$AGENT" = 'claude' ]; then
    if ! CONFIGURED_CLAUDE_REVIEW_MODEL="$("$PY" "$PROTOCOL_CORE_ROOT/tools/lib/protocol_config.py" get claude_review_model "$LEVEL")"; then
        die 'protocol 設定檔無法讀取 claude_review_model。'
    fi
    if [ -n "$CONFIGURED_CLAUDE_REVIEW_MODEL" ]; then
        case "$CONFIGURED_CLAUDE_REVIEW_MODEL" in
            sonnet|opus|haiku|fable|claude-*) ;;
            *) die "不認得的 claude_review_model 值，收到：$CONFIGURED_CLAUDE_REVIEW_MODEL（認得的別名是 sonnet／opus／haiku／fable，或 claude- 開頭的完整模型名稱）" ;;
        esac
        DEFAULT_MODEL="$CONFIGURED_CLAUDE_REVIEW_MODEL"
    fi
fi
CODEX_MODEL=''
if [ -n "$EFFORT" ]; then
    [ "$AGENT" = 'codex' ] || [ "$AGENT" = 'agy' ] || die "--effort 只給 codex 或 agy 用；claude 沒有這個旗標，收到：--effort $EFFORT"
fi
AGY_MODEL=''
if [ "$AGENT" = 'agy' ]; then
    case "$MODEL" in
        claude-opus-5-5-low|claude-opus-5-5-medium|claude-opus-5-5-high|claude-sonnet-5-5-low|claude-sonnet-5-5-medium|claude-sonnet-5-5-high) ;;
        sonnet|opus|haiku|fable|claude-*) die "--agent agy 不能用 claude 的模型：$MODEL（agy 請給 gemini-*／gpt-oss-*，或 claude-opus-5-5-*／claude-sonnet-5-5-*）" ;;
    esac
    AGY_MODEL="${MODEL:-${HEADER_MODEL:-gemini-4-neon-medium}}"
    EFFECTIVE_MODEL="$AGY_MODEL"
elif [ "$AGENT" = 'codex' ]; then
    case "$MODEL" in
        sonnet|opus|haiku|fable|claude-*) die "--agent codex 不能用 claude 的模型：$MODEL（這是 claude 的模型；codex 請給 codex 的模型名稱，或不給而交給 ~/.codex/config.toml）" ;;
    esac
    if [ -n "$MODEL" ] || [ -n "$EFFORT" ]; then
        python3 "$PROTOCOL_CORE_ROOT/tools/internal/codex_catalog.py" "$MODEL" "$EFFORT" || die 'codex 派工參數預檢未通過'
    fi
    CODEX_MODEL="$MODEL"
    EFFECTIVE_MODEL="$DEFAULT_MODEL"
elif [ -n "$MODEL" ]; then
    case "$MODEL" in
        sonnet|opus|haiku|fable|claude-*) ;;
        *) die "不認得的 --model 值，收到：$MODEL（認得的別名是 sonnet／opus／haiku／fable，或 claude- 開頭的完整模型名稱）" ;;
    esac
    EFFECTIVE_MODEL="$MODEL"
elif [ -n "$HEADER_MODEL" ]; then
    EFFECTIVE_MODEL="$HEADER_MODEL"
else
    EFFECTIVE_MODEL="$DEFAULT_MODEL"
fi

SLUG="$(printf '%s' "$TICKET-$STAGE" | tr '/.' '--')"
mkdir -p "$STATE_DIR" || die "建不出狀態目錄：$STATE_DIR"
LOCK="$STATE_DIR/$SLUG.lock"

refuse_if_self_locked() {
    if ! flock -n 9; then
        printf '這張票的這個階段已經有一個 session 在跑：%s（%s）\n' "$TICKET" "$STAGE" >&2
        printf '  鎖：%s\n' "$LOCK" >&2
        printf '  兩個 session 做同一個階段會各自 commit，而第二個的 merge 是它變成不可回復的地方。\n' >&2
        printf '  要看誰在跑：fuser -v %s\n' "$LOCK" >&2
        exit 2
    fi
}

SELF_LOCKED=0
if [ -e "$LOCK" ]; then
    exec 9>"$LOCK" || die "開不了鎖檔：$LOCK"
    refuse_if_self_locked
    SELF_LOCKED=1
fi

in_flight_legs() {  # -> "<ticket>\t<stage>\t<pid>" per held lock, ours excluded
    CLAUDE_PUSH_STATE_DIR="$STATE_DIR" "$PY" - "$REPO" "$LOCK" "$PROTOCOL_CORE_ROOT/tools" <<'PYEOF'
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[-1] + '/internal')
sys.path.insert(0, sys.argv[-1] + '/lib')
sys.path.insert(0, sys.argv[-1])
import board_model
runs = board_model.push_runs()
if runs is None:  # the directory is there and unreadable -- not an empty queue
    raise SystemExit(1)
caller_lock = Path(sys.argv[2]).resolve()
for run in runs:
    if run.in_flight and run.lock.resolve() != caller_lock:
        print('\t'.join((run.ticket, run.stage, str(run.holder_pid))))
PYEOF
}

if [ "$MAX_CONCURRENT" -gt 0 ] && [ "$CHAIN_LEG" -le 1 ]; then
    if ! LEGS="$(in_flight_legs)"; then
        printf '[push] 數不出在跑的棒數（探針失敗）——這一棒不套用併發上限。\n' >&2
    else
        RUNNING=0
        while IFS= read -r line; do
            [ -n "$line" ] && RUNNING=$(( RUNNING + 1 ))
        done <<< "$LEGS"
        if [ "$RUNNING" -ge "$MAX_CONCURRENT" ]; then
            printf '[push] 併發上限到了：已經有 %s 棒在跑（上限 %s）——不派這一棒。\n' \
                "$RUNNING" "$MAX_CONCURRENT" >&2
            printf '  在跑的是：\n' >&2
            while IFS=$'\t' read -r running_ticket running_stage running_pid; do
                [ -n "$running_ticket" ] || continue
                printf '    %s / %s（pid %s）\n' \
                    "$running_ticket" "$running_stage" "$running_pid" >&2
            done <<< "$LEGS"
            printf '  等一棒結束再跑，或 CLAUDE_PUSH_MAX_CONCURRENT=<N> 覆寫（0 = 不限）。\n' >&2
            printf '  退出碼 3。2 是「同一票同一階段已經有人在跑」，兩件事不一樣。\n' >&2
            exit 3
        fi
    fi
fi

touches_report() {  # $TLEGS: in-flight legs -> "clear" or "overlap\t<ticket>\t<mine>\t<theirs>"
    TOUCHES_LEGS="$TLEGS" "$PY" - "$REPO" "$TICKET" "$PROTOCOL_CORE_ROOT/tools" <<'PYEOF'
import os
import sys
from pathlib import Path

repo, mine_ticket = Path(sys.argv[1]), sys.argv[2]
sys.path.insert(0, sys.argv[-1] + '/lib')
from touches import declared as _declared, overlaps  # noqa: E402


def declared(rel):
    return _declared(repo, rel)


mine = declared(mine_ticket)
for line in os.environ.get('TOUCHES_LEGS', '').splitlines():
    other = line.split('\t')[0]
    if not other or other == mine_ticket:
        continue
    theirs = declared(other)
    if not mine or not theirs:
        continue
    for a in mine:
        for b in theirs:
            if overlaps(a, b):
                print('\t'.join(('overlap', other, a, b)))
                raise SystemExit(0)
print('clear')
PYEOF
}

if [ "$CHAIN_LEG" -le 1 ]; then
    if ! TLEGS="$(in_flight_legs)"; then
        printf '[push] 數不出在跑的棒（探針失敗）——這一棒不套用 Touches 比對。\n' >&2
    elif ! TOUCHES_REPORT="$(touches_report)"; then
        printf '[push] Touches 比對失敗（探針失敗）——這一棒不套用 Touches 比對。\n' >&2
    else
        IFS=$'\t' read -r TOUCHES_STATE TOUCHES_OTHER TOUCHES_MINE TOUCHES_THEIRS <<< "$TOUCHES_REPORT"
        if [ "$TOUCHES_STATE" = 'overlap' ]; then
            if [ "$OVERRIDE_TOUCHES" -eq 1 ]; then
                printf '[push] --override-touches：與在飛的 %s 有 Touches 重疊（%s ~ %s），仍強制派工：%s / %s\n' \
                    "$TOUCHES_OTHER" "$TOUCHES_MINE" "$TOUCHES_THEIRS" "$TICKET" "$STAGE" >&2
            else
                printf '[push] Touches 重疊：%s 的 %s 與在飛的 %s 的 %s 撞到——不派這一棒：%s / %s\n' \
                    "$TICKET" "$TOUCHES_MINE" "$TOUCHES_OTHER" "$TOUCHES_THEIRS" "$TICKET" "$STAGE" >&2
                printf '  等那一棒結束，或改票的 Touches:；要硬派：加 --override-touches。\n' >&2
                printf '  退出碼 6。5 是缺前提查證、4 是撞牆停損、3 是併發上限、2 是同一票同一階段已經有人在跑，五件事不一樣。\n' >&2
                exit 6
            fi
        fi
    fi
fi

leg_hit_report() {  # -> "reached\t<hits>\t<max>" or "clear\t<hits>\t<max>"
    CLAUDE_PUSH_STATE_DIR="$STATE_DIR" "$PY" - "$REPO" "$TICKET" "$STAGE" "$PROTOCOL_CORE_ROOT/tools" <<'PYEOF'
import sys
sys.path.insert(0, sys.argv[-1])
import push_driver
ticket, stage = sys.argv[2], sys.argv[3]
header = push_driver._header(ticket)
if 'Hits' in header:
    hits = push_driver._hits(header)
else:
    hits = push_driver.board_model.leg_hit_streak(ticket, stage)
reached = push_driver._leg_hit_limit_reached(ticket, stage, header)
print('\t'.join(('reached' if reached else 'clear', str(hits),
                  str(push_driver.board_model.MAX_LEG_HITS))))
PYEOF
}

if [ "$CHAIN_LEG" -le 1 ]; then
    if ! LEG_HIT_REPORT="$(leg_hit_report)"; then
        printf '[push] 判斷不出撞牆次數（探針失敗）——這一棒不套用停損閘門。\n' >&2
    else
        IFS=$'\t' read -r LEG_HIT_STATE LEG_HITS LEG_HIT_MAX <<< "$LEG_HIT_REPORT"
        if [ "$LEG_HIT_STATE" = 'reached' ]; then
            if [ "$OVERRIDE_HITS" -eq 1 ]; then
                printf '[push] --override-hits：Hits: %s（上限 %s）已達停損，仍強制派工：%s / %s\n' \
                    "$LEG_HITS" "$LEG_HIT_MAX" "$TICKET" "$STAGE" >&2
                "$PY" "$PROTOCOL_CORE_ROOT/tools/lib/rule_hit.py" push_one.sh leg-hit-cap:overridden 2>/dev/null || true
            else
                printf '[push] 停損：這張票這個階段已經連續撞牆 %s 次（上限 %s）——不派這一棒：%s / %s\n' \
                    "$LEG_HITS" "$LEG_HIT_MAX" "$TICKET" "$STAGE" >&2
                printf '  要放行：先確認範圍已經改變，把票的 header 改成 Hits: 0 再派（同 issues/168 的 _REARM_NOTE）；\n' >&2
                printf '  或明說要硬派：加 --override-hits。\n' >&2
                printf '  退出碼 4。3 是併發上限、2 是同一票同一階段已經有人在跑，三件事不一樣。\n' >&2
                "$PY" "$PROTOCOL_CORE_ROOT/tools/lib/rule_hit.py" push_one.sh leg-hit-cap 2>/dev/null || true
                exit 4
            fi
        fi
    fi
fi

if [ "$SELF_LOCKED" -eq 0 ]; then
    exec 9>"$LOCK" || die "開不了鎖檔：$LOCK"
    refuse_if_self_locked
fi

if [ "${CLAUDE_PUSH_DRIVER_CHILD:-0}" = 1 ] && [ "$CHAIN_LEG" -le 1 ] && [ "$STAGE" = implement ]; then
    (
        flock -x 8
        if [ "$(committed_field Owner)" != push ]; then
            printf '%s\n' '票已被互動 session 領走（退出碼 11）' >&2
            exit 11
        fi
    ) 8>"$STATE_DIR/$SLUG.take" || exit $?
fi

BASE="$(git -C "$REPO" rev-parse master)"

RUN_ID="${CLAUDE_PUSH_DETACHED_RUN_ID:-push-$(date +%Y%m%dT%H%M%S)-$$}"
unset CLAUDE_PUSH_DETACHED_RUN_ID

CLAUDE_PUSH_BRANCH="push/$SLUG/$RUN_ID"

CLAUDE_PUSH_WORKTREE_DIR=".worktrees/${CLAUDE_PUSH_BRANCH##*/}"

PREVIOUS_BRANCH_NOTE=''
if [ -n "${CLAUDE_PUSH_PREVIOUS_BRANCH:-}" ]; then
    PREVIOUS_BRANCH_NOTE="$(printf '\n**前一棒在「%s」上留了未完成的進度，讀它的 log 然後接著做，不要從頭開始。**\n' \
        "$CLAUDE_PUSH_PREVIOUS_BRANCH")"
fi

if [ "$STAGE" = 'close' ]; then
    CLOSE_AUTHORITY_NOTE="$(cat <<'EOF'
**這一棒可以把這張票結案** —— 這正是 close 這個 PUSH 階段存在的理由。
`push_stop_gate.sh` 放行的判準是「你在被派來之前不是這張票的 Actor」，不是
「PUSH 不能關」；你若真的獨立複驗過且票上沒有「只列不裁」，讓
`close_ticket.sh` 把 `Status:` 改成 `resolved`／`wontfix` 就是正確的結束方式，
不需要再路由給任何人。
EOF
)"
else
    CLOSE_AUTHORITY_NOTE="$(cat <<'EOF'
**你不可以把這張票結案。** PUSH 的 implement／review／triage 棒都沒有那個權限：
`Stage: closed`／`Status: resolved`／`Status: wontfix` 都不是你的出口，
而閘門會擋下來。**做實作的人不能宣告自己做完了**——在 PULL 那是一條規則，
在這裡它是事實：審那一棒開始的時候，你已經不存在了。
EOF
)"
fi

if [ "$STAGE" = 'implement' ]; then
    ROUTING_INSTRUCTIONS="$(cat <<'EOF'
**票上「明確不要做的」那一節是硬邊界**（`CLAUDE.md`〈驗收條件要含一節「明確不要做的」〉)。
它列的每一件都是實作端會順手做的事,而具名說了不要做。**順手做了就是沒做到票要求的,
那是退回的第一種理由。** 覺得其中一條擋住了必要的改動,就寫進 `## Resolution`
說明為什麼——**那是路由給裁決端的落差,不是自己放行的理由。**

**交接證據寫在 `## Resolution（…）` 這個標題底下**，不是 `## Implement（…）`
或其他你自己取的名字。`check_queue.py` 的 `handoffs_with_no_record` 只認
`## Resolution` 或 `## Review` 這兩個標題（`issues/140`：票 `137` 那一棒寫了
完整證據卻掛在 `## Implement（…）` 底下，閘門擋下，裁決端得手改別人寫的標題）。

路由的寫法：照 `.protocol/docs/agents/integration.md` 併回 master，把票檔的 header 改成

    Status: needs-review
    Owner: push
    Stage: review

`Owner: push` 是刻意的：**這張票的下一棒也由 PUSH 跑**，而 `push` 不是任何常駐 session
持有的槽，所以沒有人會被叫醒去搶它。**那是正常的鏈；被閘門擋下的異常出口用 `decider`，
見 `push_stop_gate.sh`。** 需要裁決而不是實作 →
Status: needs-triage / Owner: decider / Stage: close。**兩種都要 commit。**

**碰到需要裁決的落差、或判斷這張票一棒做不完時，當下就通知，不要等收尾**：

    __REPO__/tools/notify.sh "<票號> 需要裁決：<一句話>"

然後照舊繼續做不受影響的部分（不要停下來等人）。**判斷一棒做不完 → 不要先做一半，
直接路由 `needs-triage / decider / close` 並結束。** 路徑一律用上面那個主樹的絕對路徑：
`notify.sh` 會 `cd` 到自己所在的 repo 讀 `.env.notify`，worktree 裡沒有那個檔，
用相對路徑會靜默地什麼都不送。
EOF
)"
elif [ "$STAGE" = 'review' ]; then
    ROUTING_INSTRUCTIONS="$(cat <<'EOF'
**審票的下限,而它不是「讀一遍」**（`.protocol/docs/agents/cross-session-decisions.md` §②）:

  1. **自己重跑覆蓋那段碼的測試檔**,並確認**驗證前後 HEAD 相同**
     （全套由 `trunk_verify.sh` 在合併後跑,不要跑 `make verify`；整合用 `integrate.sh --post-merge`）。
  2. **自己重算對方報的關鍵數字**（測試數、覆蓋範圍、`grep` 的結果）。
  3. **對它新加的守衛做一次突變**（`./.protocol/tools/mutate.sh`):把它該擋的東西塞回去,
     確認會紅,再還原。

**做不到這三件就不是審票。** 而要貼實際輸出,不是結論——「突變過了」不算,
要有那幾行 `FAILED`。理由:這三件的價值全在於**它們無法靠讀報告偽造**。

每一發突變在 Review 段另寫一行，以 `重現：` 開頭，後面是可以原樣貼進 shell 的 `./.protocol/tools/mutate.sh …` 指令（含 `--expect-red`、`--` 與測試指令）。

**審票的上限,而它是列舉的**（`CLAUDE.md`〈退回的判準是列舉的〉):
**退回只有三種理由**——

  1. 改動沒做到票要求的事。
  2. 它新加的守衛擋不住它該擋的東西（突變沒被殺)。
  3. 它弄壞了既有的東西。

**其餘一律寫進一節「只列不擋」,然後照結論路由**:散文、命名、
判準比需要的寬但那件事已經有覆蓋、以及票沒有要求的檔案裡的發現。
**`Bounces:` 已經是 1 之後,只有上面第 1 種可以再退回。**

**「只列不擋」不是放水**:那一節仍然要貼實際輸出,而它會變成下一張票的驗收條件。

**交接證據寫在 `## Review（…）` 這個標題底下**，不是別的標題。同一個閘門、
同一個判準（`issues/140`；`check_queue.py` 的 `handoffs_with_no_record` 只認
`## Resolution` 或 `## Review`）。

路由的寫法：照 `.protocol/docs/agents/integration.md` 併回 master，依審查結果把票檔的 header 路由到下一個階段：

    審過通過：
    Status: needs-close
    Owner: decider
    Stage: close

    審出要改的東西 → 先看 `Stage:` 那一行後面有沒有 `Bounces:`（沒有這一行等於 0）：

    這是第一次退回（原本沒有 Bounces，或 Bounces: 0）：
    Status: ready-for-agent
    Owner: push
    Stage: implement
    Bounces: 1

    這已經是第二次退回（原本就是 Bounces: 1）→ **不要再退回實作**，這代表票問錯了
    問題（`session-workflow/issues/147`），改成：
    Status: needs-triage
    Owner: decider
    Stage: close
    Bounces: 2

`Bounces:` 只在退回實作，或退回已經到第二次時寫／改；審過通過就不用動它。
需要裁決而不是實作（跟退回次數無關的那種）→ Status: needs-triage / Owner: decider / Stage: close。
**所有路由都要 commit。**
EOF
)"
elif [ "$STAGE" = 'close' ]; then
    ROUTING_INSTRUCTIONS="$(cat <<'EOF'
你這一棒要做的事，依序：

  1. **獨立複驗**：自己下一發反向突變（`./.protocol/tools/mutate.sh`），不要重跑票上任何
     一發已經貼過的突變——那是別人的量測，不是你的。
  2. 在票檔寫 `## 關票` 段落（貼上你自己這發突變的紅綠輸出）。
  3. 跑 `./.protocol/tools/close_ticket.sh <這張票>`。

**票上仍有「只列不裁」時不可以關**（`.protocol/docs/agents/cross-session-decisions.md`
〈審票通過 ≠ 可以關〉那張表已經裁過）：把票檔的 header 改成

    Status: needs-triage
    Owner: decider
    Stage: close

而不是關掉它。

`close_ticket.sh` 只改票檔、`QUEUE.md`、`QUEUE-archive.md` 這三個檔案——它不會
自己 commit。**發現要改程式才能收尾 → 路由回 needs-triage，不要自己動程式**
（`session-workflow/issues/170`〈明確不要做的〉：close 棒沒有改程式的權限）。

真的關成功時，`close_ticket.sh` 已經把 `Status:` 改成 `resolved`（或 `--wontfix`
時的 `wontfix`）——那一份改動連同 `## 關票` 段落一次 commit。
**所有路由（包含關掉）都要 commit。**
EOF
)"
elif [ "$STAGE" = 'triage' ]; then
    ROUTING_INSTRUCTIONS="$(cat <<'EOF'
**前一棒的結論是主張，不是事實**——把它讀成「有人這樣宣稱」，逐條回 repo 查證
（grep、讀那個檔案、跑那個指令）之後才能採信或推翻，不要照抄。

查證完，把查證過程寫進 `## Decision`，然後路由：

    查證後這張票該繼續實作 → Status: ready-for-agent / Owner: push    / Stage: implement
    查證後這張票該重新審查 → Status: needs-review    / Owner: push    / Stage: review
    查證後可以直接關      → Status: needs-close     / Owner: decider / Stage: close

這一棒能裁這張票，但**不能單方面擴大範圍**：這次裁決如果長出了新工作（開票、
改門檻、宣告「這個不做」以外的新決定），開一張新票，新票一律
Status: needs-triage / Owner: decider——這張票本身仍照上面三條之一路由，
不要把新範圍的裁決寫進這張票的 header。

真的裁不出來（查證完仍然沒有答案）→ 維持這張票
Status: needs-triage / Owner: decider，不要自己再判一次「escalate」——
那正是這一棒要打破的循環。

**你不可以關票**（見下面「你不可以把這張票結案」），**也不可以加任何放行旗標**
——這一棒沒有 `--override-hits` 的授權。

**所有路由都要 commit。**
EOF
)"
fi

PUSH_PROMPT_MARKER="$(cat "$PROTOCOL_CORE_ROOT/tools/internal/push_prompt_marker.txt")"

case "$STAGE" in
    implement) READING_ITEMS=(
        '### ① 路由'
        '### 「驗證的 commit」與「改動的 commit」要分開寫'
        '### Resolution 不可以承諾未來的驗證') ;;
    review) READING_ITEMS=(
        '### ① 路由'
        '### ② 審票的最低動作'
        '### 「驗證的 commit」與「改動的 commit」要分開寫'
        '### 審票者可以改「純註解、零行為變更」的一行'
        '### 審票通過 ≠ 可以關'
        '### ③ 分流'
        '## 審票者自己改了東西的時候') ;;
    close) READING_ITEMS=(
        '### 裁決端關票時要做的三件事'
        '### 審票通過 ≠ 可以關'
        '### ③ 分流') ;;
    triage) READING_ITEMS=(
        '### ① 路由'
        '### ③ 分流') ;;
esac
READING=""
for item in "${READING_ITEMS[@]}"; do
    READING+="${READING:+$'\n'}  - $item"
done

PROMPT_TEMPLATE="$(cat <<'EOF'
__MARKER__

  票：__TICKET__
  階段：__STAGE__

冷啟動入口照 .scratch/QUEUE.md 的「冷啟動接手」段走，但那張票本身不要整張讀
（`session-workflow/issues/150`：票會被前面幾棒的散文養大，讀成本比 CLAUDE.md 貴）——
只讀 header、所有 `## Decision`、所有 `## 已否證`（如果有）、最後一次 `## Resolution`／`## Review`。
CLAUDE.md 照舊整份讀。`.protocol/docs/agents/cross-session-decisions.md` **只讀下面這幾節**（以標題開頭比對），
其餘是背景，這一棒不必讀：

__READING__

**沒有人會給你提示或答案。**

**這一棒要開 worktree 時用這個 branch 名字，不是自己取**：

    __BRANCH__

**worktree 要建在這個目錄，平的，不要巢狀成 `.worktrees/push/<slug>/...`**
（`git worktree remove` 不會清掉巢狀那層父目錄，砍完會留下空殼）：

    __WORKTREE_DIR__

理由：一棒被砍在半路留下的東西要能被找到，而推導出來的名字才可被找到
（`session-workflow/issues/146`）——自己取的名字，砍了之後沒有東西可以去找。
__PREVIOUS_BRANCH_NOTE__
**順序很重要，而它不是「做完才 commit」**：在自己的 branch 上小步 commit 是秒級、
不需要跑 `make verify`，一旦手上有一個能站得住的最小成果就先 commit。
**整合留在你真的要交棒的那一刻，整棒只做一次**：
`.protocol/tools/integrate.sh --post-merge <你的 worktree> -- <覆蓋你那段碼的測試指令>`
（merge master、跑那幾個測試、`--ff-only`，輸了自動重試）。**不要跑 `make verify`**（不帶路徑的 `pytest`、`make test` 一樣，`push_suite_guard.sh` 會擋）——
全套由背景的 `trunk_verify.sh` 在合併後對 master 跑（`.protocol/docs/agents/integration.md`）。
不要為了搶在被砍之前而提前重複做它。
理由是可量測的：這個 session 有預算上限，撞到就當場停，
而「在自己的 branch 上連 commit 都沒有」正是這套協定要避免的半完成狀態
（`session-workflow/issues/71`：拒絕了但寫了一半，比什麼都沒做更糟）。
**小步 commit 之後再繼續改，預算切斷留下的是一個有進度、下一棒接得上的 branch。**

**第一次 commit 的時候，在票檔的 `Stage:` 那一行後面加一行**：

    Actor: __RUN__

那是這次執行的身分（一次性 session 沒有槽位，run id 是它唯一的名字），而它**只在
你真的 commit 了東西時才該出現在票裡**——一個什麼都沒做的 run 不該在票上留下痕跡。
`Actor:` 是 append-only：**已經在那裡的別動，加你自己那一行。**

__ROUTING__

__CLOSE_AUTHORITY_NOTE__

**兩件明白告知你不要做的事**：

1. **不要跑 ./.protocol/tools/inbox_watch.sh，不要認領任何槽位。** 線上有四個常駐 session
   持有那些槽，你認領會偷走其中一個，而被偷的那一個不會收到任何訊號。
2. **不要跑 ./.protocol/tools/roster.py --record-claim。** 它目前沒有 already-owned 檢查
   （那正是 session-workflow/issues/74 這張票在講的事），呼叫它會直接覆寫別人的槽。

你沒有槽位，也不需要槽位——你的工作是這張票的這個階段，做完就結束。
EOF
)"
PROMPT="${PROMPT_TEMPLATE//__MARKER__/$PUSH_PROMPT_MARKER}"
PROMPT="${PROMPT//__TICKET__/$TICKET}"
PROMPT="${PROMPT//__STAGE__/$STAGE}"
PROMPT="${PROMPT//__RUN__/$RUN_ID}"
PROMPT="${PROMPT//__ROUTING__/$ROUTING_INSTRUCTIONS}"
PROMPT="${PROMPT//__READING__/$READING}"
PROMPT="${PROMPT//__REPO__/$REPO}"
PROMPT="${PROMPT//__BRANCH__/$CLAUDE_PUSH_BRANCH}"
PROMPT="${PROMPT//__WORKTREE_DIR__/$CLAUDE_PUSH_WORKTREE_DIR}"
PROMPT="${PROMPT//__PREVIOUS_BRANCH_NOTE__/$PREVIOUS_BRANCH_NOTE}"
PROMPT="${PROMPT//__CLOSE_AUTHORITY_NOTE__/$CLOSE_AUTHORITY_NOTE}"

SETTINGS="$(cat <<'EOF'
{"hooks":{"Stop":[{"hooks":[{"type":"command","command":"bash .protocol/tools/hooks/push_stop_gate.sh","timeout":15}]}]}}
EOF
)"

source "$PROTOCOL_CORE_ROOT/tools/lib/codex_hooks.sh"

if [ "$AGENT" = 'claude' ]; then
    CLAUDE_SESSION_ID="$("$PY" -c 'import uuid; print(uuid.uuid4())')"
    CMD=(claude -p --session-id "$CLAUDE_SESSION_ID"
         --max-budget-usd "$BUDGET"
         --permission-mode bypassPermissions
         --settings "$SETTINGS"
         --output-format json
         --tools "${CLAUDE_PUSH_TOOLS:-Bash,Read,Edit,Write,Grep,Glob}"
         --strict-mcp-config --mcp-config '{"mcpServers":{}}'
         --model "$EFFECTIVE_MODEL")
elif [ "$AGENT" = 'agy' ]; then
    CMD=("${AGY_BIN:-agy}" --dangerously-skip-permissions --output-format json
         --model "$AGY_MODEL")
    [ -n "$EFFORT" ] && CMD+=(--effort "$EFFORT")
else
    CMD=(codex exec --json
         -C "$REPO"
         --dangerously-bypass-approvals-and-sandbox
         --dangerously-bypass-hook-trust --disable plugins)
    [ -n "$CODEX_MODEL" ] && CMD+=(-m "$CODEX_MODEL")
    [ -n "$EFFORT" ] && CMD+=(-c "model_reasoning_effort=$EFFORT")
fi


write_agy_hooks_json() {
    local dir="$REPO/.agents" file="$REPO/.agents/hooks.json" tmp adapter
    adapter="python3 $PROTOCOL_CORE_ROOT/tools/hooks/agy_hook_adapter.py"
    tmp="$file.tmp.$$"
    if mkdir -p "$dir" 2>/dev/null &&
       printf '{"protocol-guards":{"PreToolUse":[{"matcher":"run_command","hooks":[{"type":"command","command":"%s pre","timeout":15}]}],"Stop":[{"hooks":[{"type":"command","command":"%s stop","timeout":15}]}]}}\n' \
           "$adapter" "$adapter" > "$tmp" 2>/dev/null &&
       mv "$tmp" "$file" 2>/dev/null; then
        local exclude
        exclude="$(git -C "$REPO" rev-parse --git-path info/exclude 2>/dev/null)"
        case "$exclude" in /*) ;; ?*) exclude="$REPO/$exclude" ;; esac
        if [ -n "$exclude" ] && ! grep -qxF '.agents/' "$exclude" 2>/dev/null; then
            mkdir -p "$(dirname "$exclude")" 2>/dev/null &&
                printf '.agents/\n' >> "$exclude" 2>/dev/null || true
        fi
        printf '[push] agy 閘門：已寫入 %s（PreToolUse/Stop → agy_hook_adapter.py）\n' "$file" >&2
        return 0
    fi
    rm -f "$tmp" 2>/dev/null || true
    printf '[push] agy 閘門：無法寫入 %s，這一棒沒有閘門\n' "$file" >&2
    return 1
}

record_started() {
    mkdir -p "$STATE_DIR" 2>/dev/null || return 0
    local tree
    tree="$(git rev-parse --show-toplevel 2>/dev/null || git -C "$REPO" rev-parse --show-toplevel 2>/dev/null || echo '?')"
    local model=''
    [ "$AGENT" = 'claude' ] && model="$EFFECTIVE_MODEL"
    [ "$AGENT" = 'codex' ] && model="$CODEX_MODEL"
    [ "$AGENT" = 'agy' ] && model="$AGY_MODEL"
    local session=''
    [ "$AGENT" = 'claude' ] && session="${CLAUDE_SESSION_ID:-}"
    printf '%s\t%s\t%s\tstarted\trun=%s\tbase=%s\tagent=%s\ttree=%s\tmodel=%s\tbranch=%s\tsession=%s\n' \
        "$(date -Is)" "$TICKET" "$STAGE" "$RUN_ID" "${BASE:0:7}" \
        "$AGENT" "$tree" "$model" "$CLAUDE_PUSH_BRANCH" "$session" \
        >> "$(push_run_record_path "$STATE_DIR" "$RUN_ID")" 2>/dev/null || true
}

record_finished() {  # record_finished <exit> <wall seconds> <json file> [terminal reason]
    mkdir -p "$STATE_DIR" 2>/dev/null || return 0
    local model_hint=''
    [ "$AGENT" = 'claude' ] && model_hint="$EFFECTIVE_MODEL"
    [ "$AGENT" = 'codex' ] && model_hint="$CODEX_MODEL"
    [ "$AGENT" = 'agy' ] && model_hint="$AGY_MODEL"
    local session_id_file
    session_id_file="$(mktemp 2>/dev/null || printf '%s' "$STATE_DIR/.sid.$$")"
    local fields
    fields="$("$PY" - "$3" "$model_hint" "$session_id_file" "$AGENT" "$1" "$PROTOCOL_CORE_ROOT/tools" <<'PYEOF' 2>/dev/null || true
import json, sys
payload = {}
try:
    with open(sys.argv[1], encoding='utf-8', errors='replace') as handle:
        documents = [json.loads(line) for line in handle if line.strip()]
    if documents and isinstance(documents[-1], dict):
        payload = documents[-1]
    usage = next((item.get('usage') for item in reversed(documents)
                  if isinstance(item, dict) and isinstance(item.get('usage'), dict)), None)
    if usage:
        payload['usage'] = usage
except Exception:
    try:
        with open(sys.argv[1], encoding='utf-8', errors='replace') as handle:
            payload = json.load(handle)
    except Exception:
        payload = {}
if not isinstance(payload, dict):
    payload = {}
try:
    with open(sys.argv[3], 'w', encoding='utf-8') as sid_handle:
        sid_handle.write(str(payload.get('session_id') or ''))
except OSError:
    pass
model = payload.get('model') or (sys.argv[2] if len(sys.argv) > 2 and sys.argv[2] else '') or 'cli-default'
usage = payload.get('usage', {})
if not isinstance(usage, dict):
    usage = {}
output_details = usage.get('output_tokens_details', {})
if not isinstance(output_details, dict):
    output_details = {}
token_fields = (
    ('input_tokens', usage.get('input_tokens', '?')),
    ('cached_input_tokens',
     usage.get('cache_read_input_tokens',
               usage.get('cached_input_tokens', usage.get('cache_read_tokens', '?')))),
    ('cache_write_input_tokens',
     usage.get('cache_creation_input_tokens', usage.get('cache_write_input_tokens', '?'))),
    ('output_tokens', usage.get('output_tokens', '?')),
    ('reasoning_output_tokens',
     output_details.get('thinking_tokens',
                        usage.get('reasoning_output_tokens', usage.get('thinking_tokens', '?')))),
)
model_usage = payload.get('modelUsage')
model_actual = ''
if len(sys.argv) > 4 and sys.argv[4] == 'claude' and isinstance(model_usage, dict):
    model_actual = ','.join(str(key) for key in model_usage)
model_usage_field = ''
cost_value = payload.get('total_cost_usd', '?')
if sys.argv[4] == 'codex':
    from pathlib import Path
    sys.path.insert(0, sys.argv[-1] + '/lib')
    from codex_session import thread_id, rollout_model
    session = thread_id(Path(sys.argv[1]))
    actual = rollout_model(session) if session else None
    if actual:
        model_usage_field = f'{actual}:?'
        model_actual = actual  # issues/652: the same rollout name; unknown stays empty
    from token_prices import estimate_usd
    fields_by_name = dict(token_fields)
    estimate = estimate_usd(
        actual, input_tokens=fields_by_name['input_tokens'],
        cached_input_tokens=fields_by_name['cached_input_tokens'],
        cache_write_input_tokens=fields_by_name['cache_write_input_tokens'],
        output_tokens=fields_by_name['output_tokens'], input_includes_cached=True)
    if estimate is not None:
        cost_value = estimate
elif sys.argv[4] == 'agy':
    sys.path.insert(0, sys.argv[-1] + '/lib')
    from token_prices import estimate_usd
    fields_by_name = dict(token_fields)
    estimate = estimate_usd(
        model, input_tokens=fields_by_name['input_tokens'],
        cached_input_tokens=fields_by_name['cached_input_tokens'],
        cache_write_input_tokens=0,
        output_tokens=fields_by_name['output_tokens'], input_includes_cached=False)
    if estimate is not None:
        cost_value = estimate
if len(sys.argv) > 4 and sys.argv[4] == 'claude' and isinstance(model_usage, dict):
    def _cost(entry):
        value = entry.get('costUSD') if isinstance(entry, dict) else None
        return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None
    ranked = sorted(((str(key), _cost(value)) for key, value in model_usage.items()),
                    key=lambda pair: -(pair[1] if pair[1] is not None else -1.0))
    model_usage_field = ','.join(f"{key}:{'?' if cost is None else cost}" for key, cost in ranked)
import re
try:
    exit_code = int(sys.argv[5]) if len(sys.argv) > 5 else 0
except ValueError:
    exit_code = 0
agy_error = sys.argv[4] == 'agy' and payload.get('status') == 'ERROR'
failed = exit_code != 0 or payload.get('is_error') is True or agy_error
error_value = payload.get('error')
if isinstance(error_value, dict):
    error_value = error_value.get('message')
error_text = ' '.join(str(value or '') for value in (payload.get('result'), error_value)).lower()
subtype = payload.get('subtype', 'unknown')
if sys.argv[4] == 'codex' and 'subtype' not in payload and payload.get('type') == 'turn.completed' \
        and exit_code == 0:
    subtype = 'success'
if sys.argv[4] == 'agy' and payload.get('status') == 'SUCCESS' and exit_code == 0:
    subtype = 'success'
resets_at = ''
if payload.get('api_error_status') == 429 or (
        failed and any(word in error_text for word in (
            'rate_limit', 'rate limit', 'spend limit', 'usage limit', 'out of credits', 'quota exceeded'))):
    reason = 'rate_limit'
    found = re.search(r'resets\s+(\d{1,2}(?::\d{2})?\s*[ap]m\s*\([^)]+\))',
                      ' '.join(str(payload.get(key) or '') for key in ('result', 'error')),
                      re.IGNORECASE)
    resets_at = found.group(1) if found else ''
elif subtype != 'error_max_budget_usd' and (
        (exit_code != 0 and usage.get('output_tokens') == 0) or payload.get('is_error') is True
        or agy_error):
    reason = 'api_error'
elif subtype == 'error_max_budget_usd':
    reason = 'budget_exhausted'
else:
    reason = subtype
print('\t'.join((
    f"model={model}",
    f"num_turns={payload.get('num_turns', '?')}",
    f"total_cost_usd={cost_value}",
    *[f"{key}={value}" for key, value in token_fields],
    f"reason={reason}",
    f"model_actual={model_actual}",
    f"model_usage={model_usage_field}",
    f"resets_at={resets_at}",
)))
PYEOF
)"
    local actual_model
    actual_model="$(printf '%s' "$fields" | tr '\t' '\n' | sed -n 's/^model_actual=//p' | head -1)"
    if [ "$AGENT" = 'claude' ] && [ -n "$actual_model" ]; then
        case "$EFFECTIVE_MODEL" in
            claude-*) case "$actual_model" in "$EFFECTIVE_MODEL"*) ;; *) printf '[push] 要求 model=%s，實際跑的是 %s\n' "$EFFECTIVE_MODEL" "$actual_model" >&2 ;; esac ;;
            *) printf '[push] 要求 model=%s，實際跑的是 %s\n' "$EFFECTIVE_MODEL" "$actual_model" >&2 ;;
        esac
    fi
    local session_id_from_payload=''
    [ "$AGENT" = 'claude' ] && session_id_from_payload="$(cat "$session_id_file" 2>/dev/null)"
    rm -f "$session_id_file" 2>/dev/null
    local ctx_fields='' ctx_reason=''
    if [ "$AGENT" != 'claude' ]; then
        ctx_reason='agent 不是 claude'
    elif [ -z "$session_id_from_payload" ]; then
        ctx_reason='payload 沒有 session_id'
    else
        local transcript
        transcript="$(compgen -G "$HOME/.claude/projects/*/$session_id_from_payload.jsonl" 2>/dev/null | head -n 1)"
        if [ -z "$transcript" ]; then
            ctx_reason="找不到 transcript（session_id=$session_id_from_payload）"
        elif ! ctx_fields="$("$PY" "$PROTOCOL_CORE_ROOT/tools/context_profile.py" --summary "$transcript" 2>/dev/null)" \
             || [ -z "$ctx_fields" ]; then
            ctx_reason='context_profile.py --summary 沒有輸出'
            ctx_fields=''
        fi
    fi
    if [ -z "$ctx_fields" ]; then
        ctx_fields="$(printf '%s\t%s\t%s\t%s\t%s' \
            'prefix_first_turn=?' 'ctx_last_turn=?' 'cache_read_per_turn=?' \
            'tool_result_tokens_est=?' 'prefix_x_turns=?')"
        printf '[push] 這一棒沒有 context profile：%s\n' "$ctx_reason" >&2
    fi
    terminal_reason="${4:+terminal_reason=$4}"
    local verdict_field=''
    if [ "$STAGE" = 'review' ]; then
        case "$(committed_field Status)" in
            needs-close)     verdict_field='verdict=pass' ;;
            ready-for-agent) verdict_field='verdict=bounce' ;;
            needs-triage)    verdict_field='verdict=escalate' ;;
            *)               verdict_field='verdict=unknown' ;;
        esac
    fi
    local waitfile verify_wait
    waitfile="$STATE_DIR/$(printf '%s' "$RUN_ID" | tr '/.' '--').verifywait"
    verify_wait=0
    if [ -f "$waitfile" ]; then
        verify_wait="$(awk '{ total += $1 } END { printf "%d", total + 0 }' \
            "$waitfile" 2>/dev/null)" || verify_wait=0
    fi
    local cost_source='estimate'
    [ "$AGENT" != 'claude' ] || cost_source='cli'
    local line
    line="$(printf '%s\t%s\t%s\tfinished\trun=%s\texit=%s\twall=%s\tverify_wait=%s\tagent=%s\t%s\t%s\t%s\t%s\tcost_source=%s' \
        "$(date -Is)" "$TICKET" "$STAGE" "$RUN_ID" "$1" "$2" "$verify_wait" "$AGENT" \
        "$terminal_reason" "$fields" "$verdict_field" "$ctx_fields" "$cost_source")"
    printf '%s\n' "$line" \
        >> "$(push_run_record_path "$STATE_DIR" "$RUN_ID")" 2>/dev/null || true
    if ! mkdir -p "$LEGS_DIR" 2>/dev/null; then
        printf '[push] 無法建立持久成本記錄目錄 %s，這一棒的樣本不會被存起來\n' \
            "$LEGS_DIR" >&2
    elif ! printf '%s\n' "$line" >> "$LEGS_DIR/legs.tsv" 2>/dev/null; then
        printf '[push] 無法寫入持久成本記錄 %s，這一棒的樣本不會被存起來\n' \
            "$LEGS_DIR/legs.tsv" >&2
    fi
}

export CLAUDE_PUSH_RUN="$RUN_ID"
export CLAUDE_PUSH_TICKET="$TICKET"
export CLAUDE_PUSH_STAGE="$STAGE"
export CLAUDE_PUSH_BASE="$BASE"
export CLAUDE_PUSH_STATE_DIR="$STATE_DIR"
export CLAUDE_PUSH_BRANCH
export CLAUDE_PUSH_WORKTREE_DIR
export SESSION_ROLE=implementer

source "$PROTOCOL_CORE_ROOT/tools/lib/pytest_par.sh"
PYTEST_PAR="$(pytest_par "$PY" "$PROTOCOL_CORE_ROOT")" \
    || die 'protocol 設定檔無法讀取（push_pytest_addopts）。'
if [ -n "$PYTEST_PAR" ] && "$PY" -c 'import xdist' >/dev/null 2>&1; then
    export PYTEST_ADDOPTS="${PYTEST_ADDOPTS:+$PYTEST_ADDOPTS }$PYTEST_PAR"
fi

case "$AGENT" in
    claude) AGENT_WALL_CLOCK_SECONDS="${CLAUDE_PUSH_CLAUDE_WALL_CLOCK_TIMEOUT_SECONDS:-1800}" ;;
    codex)  AGENT_WALL_CLOCK_SECONDS="${CLAUDE_PUSH_CODEX_WALL_CLOCK_TIMEOUT_SECONDS:-1800}" ;;
    *)      AGENT_WALL_CLOCK_SECONDS="$WALL_CLOCK_TIMEOUT_SECONDS" ;;
esac

if [ "$DRY_RUN" = 1 ]; then
    printf '票：%s\n階段：%s\nagent：%s\n界線：%s 秒（wall clock）\n預算：%s\nbase：%s\n鎖：%s\n' \
        "$TICKET" "$STAGE" "$AGENT" "$AGENT_WALL_CLOCK_SECONDS" "$BUDGET" "$BASE" "$LOCK"
    printf '選擇理由：%s\n' "$AGENT_REASON"
    printf 'PYTEST_ADDOPTS：%s\n' "${PYTEST_ADDOPTS:-}"
    printf '指令：%s <prompt> < /dev/null\n' "${CMD[*]}"
    if [ "$AGENT" = 'agy' ]; then
        printf '閘門：%s/.agents/hooks.json（真跑時現生，dry-run 不寫檔）——PreToolUse/Stop → agy_hook_adapter.py\n' "$REPO"
    fi
    if [ "$AGENT" = 'codex' ]; then
        printf '閘門：%s/.codex/hooks.json（真跑時現生，dry-run 不寫檔）——PreToolUse: kill_guard.sh, pipeline_guard.sh, push_suite_guard.sh；Stop: codex_stop_dispatch.sh → push_stop_gate.sh\n' "$REPO"
    fi
    printf -- '--- 提示 ---\n%s\n--- 提示結束 ---\n' "$PROMPT"
    rm -f "$LOCK"
    exit 0
fi

if [ -n "${CLAUDE_PUSH_HANDOFF:-}" ]; then
    trap - EXIT
    printf 'started run=%s log=%s\n' "$RUN_ID" "$STATE_DIR/$(printf '%s' "$RUN_ID" | tr '/.' '--').out" \
        > "$CLAUDE_PUSH_HANDOFF.tmp" && mv "$CLAUDE_PUSH_HANDOFF.tmp" "$CLAUDE_PUSH_HANDOFF"
    unset CLAUDE_PUSH_HANDOFF
fi
record_started
printf '[push] %s / %s，預算上限 $%s，base %s\n' "$TICKET" "$STAGE" "$BUDGET" "${BASE:0:7}" >&2
STARTED=$(date +%s)
cd "$REPO" || die "cd 不進 $REPO"
if [ "$AGENT" = 'codex' ]; then
    write_codex_hooks_json
    HOOKS_RC=$?
    [ "$HOOKS_RC" -ne 2 ] || die '消費者追蹤的 hooks.json 缺少 codex_stop_dispatch.sh，拒跑 codex 棒'
fi
[ "$AGENT" = 'agy' ] && write_agy_hooks_json
if [ "$AGENT" = codex ]; then
    JSON_OUT="$STATE_DIR/$(printf '%s' "$RUN_ID" | tr '/.' '--').jsonl"
else
    JSON_OUT="$(mktemp)"
fi
if [ "$AGENT" = 'agy' ]; then
    timeout --signal=TERM --kill-after=5 "$WALL_CLOCK_TIMEOUT_SECONDS" \
        "${CMD[@]}" "-p=$PROMPT" < /dev/null 9<&- > "$JSON_OUT"
else
    if [ "$AGENT" = 'codex' ]; then
        WATCH_ACTIVITY="$JSON_OUT"
    else
        WATCH_ACTIVITY=''
    fi
    timeout --signal=TERM --kill-after=5 "$AGENT_WALL_CLOCK_SECONDS" \
        "${CMD[@]}" "$PROMPT" < /dev/null 9<&- > "$JSON_OUT" &
    CLAUDE_PID=$!
    RUN_MARKER="$STATE_DIR/$(printf '%s' "$RUN_ID" | tr '/.' '--')"
    "$PY" - "$CLAUDE_PID" "$REPO" "${CLAUDE_SESSION_ID:-}" "$RUN_MARKER" "$TICKET" "$RUN_ID" "$PROTOCOL_CORE_ROOT/tools/notify.sh" "$WATCH_ACTIVITY" "$(push_run_record_path "$STATE_DIR" "$RUN_ID")" 9<&- <<'WATCHER' &
import os, re, signal, subprocess, sys, time
from pathlib import Path
from datetime import datetime
pid = int(sys.argv[1])
repo, session, marker, ticket, run, core_notify, activity_file, gate_record = sys.argv[2:]
started = time.time()
poll = float(os.environ.get('CLAUDE_PUSH_STALL_POLL_SECONDS', '60'))
stall = float(os.environ.get('CLAUDE_PUSH_STALL_SECONDS', '660'))
letgo_poll = float(os.environ.get('CLAUDE_PUSH_LETGO_POLL_SECONDS', '5'))
letgo_grace = float(os.environ.get('CLAUDE_PUSH_LETGO_GRACE_SECONDS', '30'))
first_letgo = None
next_stall_check = started + poll
no_commit = float(os.environ.get('CLAUDE_PUSH_NO_COMMIT_SECONDS', '1200'))
project = re.sub(r'[^a-zA-Z0-9]', '-', repo)
transcript = Path(activity_file) if activity_file else Path(os.environ.get('CLAUDE_CONFIG_DIR', str(Path.home() / '.claude'))) / 'projects' / project / (session + '.jsonl')
stalled = Path(marker + '.stalled')
warning = Path(marker + '.no-commit')
notify = os.environ.get('CLAUDE_PUSH_NOTIFY_BIN', core_notify)
last_commit = None

def alive():
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False

def tell(message):
    try:
        subprocess.run([notify, message], timeout=15, check=False)
    except (OSError, subprocess.TimeoutExpired):
        pass

def terminate(reason):
    Path(marker + '.' + reason).touch()
    try:
        os.kill(pid, signal.SIGTERM)
        deadline = time.monotonic() + 5
        while alive() and time.monotonic() < deadline:
            time.sleep(.1)
        if alive():
            os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass

while alive():
    time.sleep(min(poll, letgo_poll))
    if not alive():
        break
    now = time.time()
    if first_letgo is None:
        try:
            for line in Path(gate_record).read_text().splitlines():
                fields = line.split('\t')
                if (len(fields) >= 4 and fields[1] == ticket
                        and fields[2] == os.environ['CLAUDE_PUSH_STAGE']
                        and fields[3].startswith('let-go:')):
                    first_letgo = datetime.fromisoformat(fields[0]).timestamp()
                    break
        except (OSError, ValueError):
            pass
    if first_letgo is not None and now - first_letgo >= letgo_grace:
        terminate('letgo_grace')
        break
    if now < next_stall_check:
        continue
    next_stall_check = now + poll
    try:
        activity = max(started, transcript.stat().st_mtime)
    except FileNotFoundError:
        activity = started
    if now - activity > stall:
        terminate('stalled')
        tell(f'{ticket} PUSH 棒 {run} 已 {int((now - activity) / 60)} 分鐘沒有動靜（輸出／transcript 沒長），已收掉')
        break
    baseline = started
    try:
        result = subprocess.run(['git', '-C', repo, 'log', '-1', '--format=%H %ct',
                                 'master..' + os.environ['CLAUDE_PUSH_BRANCH']],
                                capture_output=True, text=True, timeout=5)
        fields = result.stdout.split()
        commit = fields[0] if fields else None
        if commit != last_commit:
            warning.unlink(missing_ok=True)
            last_commit = commit
        if fields:
            baseline = max(started, float(fields[1]))
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    if now - baseline > no_commit and not warning.exists():
        warning.write_text(str(baseline))
        tell(f'{ticket} PUSH 棒 {run} 已 {int((now - baseline) / 60)} 分鐘沒有 commit')
WATCHER
    WATCHER_PID=$!
    printf '%s\n' "$WATCHER_PID" > "$RUN_MARKER.watcher.pid"
    wait "$CLAUDE_PID"
    RC=$?
    if [ ! -e "$RUN_MARKER.stalled" ] && [ ! -e "$RUN_MARKER.letgo_grace" ]; then
        kill "$WATCHER_PID" 2>/dev/null || true
    fi
    wait "$WATCHER_PID" 2>/dev/null || true
    CLAUDE_RC=$RC
fi
RC=${CLAUDE_RC:-$?}
reap_leg_processes() {
    local -A spare=()
    local p=$$ k v pp
    while [ -n "$p" ] && [ "$p" -gt 1 ] 2>/dev/null; do
        spare[$p]=1
        pp=''
        while read -r k v; do
            [ "$k" = 'PPid:' ] && { pp="$v"; break; }
        done < "/proc/$p/status" 2>/dev/null
        p="$pp"
    done
    local -a victims=() names=()
    local d comm
    for d in /proc/[0-9]*; do
        p="${d#/proc/}"
        [ -n "${spare[$p]:-}" ] && continue
        grep -qaz "^CLAUDE_PUSH_RUN=$RUN_ID\$" "$d/environ" 2>/dev/null || continue
        comm=''
        read -r comm < "$d/comm" 2>/dev/null
        victims+=("$p")
        names+=("$p/$comm")
    done
    [ "${#victims[@]}" -eq 0 ] && return 0
    printf '[push] 收掉這一棒留下的 %s 個行程：%s\n' "${#victims[@]}" "${names[*]}" >&2
    kill -TERM "${victims[@]}" 2>/dev/null
    local i
    for i in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20 21 22 23 24 25; do
        local live=0
        for p in "${victims[@]}"; do
            [ -d "/proc/$p" ] && ! grep -q '^State:[[:space:]]*Z' "/proc/$p/status" 2>/dev/null && live=1
        done
        [ "$live" = 0 ] && return 0
        sleep 0.2
    done
    kill -KILL "${victims[@]}" 2>/dev/null
    return 0
}
reap_leg_processes
cat "$JSON_OUT"
WALL=$(( $(date +%s) - STARTED ))
TERMINAL_REASON=''
[ "$RC" -eq 124 ] && TERMINAL_REASON='wall_clock'
[ "$AGENT" != 'agy' ] && [ -e "$RUN_MARKER.stalled" ] && TERMINAL_REASON='stalled'
[ "$AGENT" != 'agy' ] && [ -e "$RUN_MARKER.letgo_grace" ] && TERMINAL_REASON='letgo_grace'
record_finished "$RC" "$WALL" "$JSON_OUT" "$TERMINAL_REASON"
rm -f "$JSON_OUT"
printf '[push] 結束，exit=%s，牆鐘 %s 秒\n' "$RC" "$WALL" >&2
AGENT_FAILED_EXIT=12
case "$RC" in
    2|3|4|5|6|9|10|11)
        printf '[push] agent 子行程 exit %s 與 push_one 保留碼撞號，改以 exit %s 回報\n' \
            "$RC" "$AGENT_FAILED_EXIT" >&2
        RC=$AGENT_FAILED_EXIT
        ;;
esac


committed_bounces() {
    local raw
    raw="$(committed_field Bounces)"
    case "$raw" in
        ''|*[!0-9]*) printf '0' ;;
        *) printf '%s' "$raw" ;;
    esac
}

NEXT_OWNER="$(committed_field Owner)"
NEXT_STAGE="$(committed_field Stage)"

if [ "$NEXT_OWNER" = 'push' ] && [ "$NEXT_STAGE" = "$STAGE" ]; then
    UNMERGED="$(git -C "$REPO" rev-list --count "master..$CLAUDE_PUSH_BRANCH" 2>/dev/null || true)"
    case "$UNMERGED" in ''|*[!0-9]*) UNMERGED=0 ;; esac
    if [ "$UNMERGED" -gt 0 ]; then
        printf '[push] 這一棒的改動沒有併回 master（%s 領先 %s 個 commit）——不從頭再跑，交給派工器帶著這個 branch 接續。\n' \
            "$CLAUDE_PUSH_BRANCH" "$UNMERGED" >&2
        if [ "${CLAUDE_PUSH_DRIVER_CHILD:-0}" != 1 ]; then
            exec 9>&-
            "$PY" "$PROTOCOL_CORE_ROOT/tools/push_driver.py" --run-one || true
        fi
        exit "$RC"
    fi
fi

if [ "$NEXT_OWNER" != 'push' ]; then
    [ -n "$NEXT_OWNER" ] && printf '[push] 鏈到此為止：下一棒是 %s（不是 push），不接。\n' \
        "$NEXT_OWNER" >&2
    if [ "${CLAUDE_PUSH_DRIVER_CHILD:-0}" != 1 ]; then
        exec 9>&-
        "$PY" "$PROTOCOL_CORE_ROOT/tools/push_driver.py" --run-one || true
    fi
    exit "$RC"
fi

if [ "$NEXT_STAGE" = 'implement' ]; then
    BOUNCES="$(committed_bounces)"
    if [ "$BOUNCES" -ge 2 ]; then
        printf '[push] 鏈到此為止：這個階段已經退回 %s 次（上限 1）——這代表票問錯了問題，不接下一棒，需要裁決。\n' \
            "$BOUNCES" >&2
        if [ "${CLAUDE_PUSH_DRIVER_CHILD:-0}" != 1 ]; then
            exec 9>&-
            "$PY" "$PROTOCOL_CORE_ROOT/tools/push_driver.py" --run-one || true
        fi
        exit "$RC"
    fi
elif [ "$NEXT_STAGE" != 'review' ]; then
    printf '[push] 鏈到此為止：Stage 現在是 %s，沒有對應的下一棒。\n' "${NEXT_STAGE:-（讀不到）}" >&2
    if [ "${CLAUDE_PUSH_DRIVER_CHILD:-0}" != 1 ]; then
        exec 9>&-
        "$PY" "$PROTOCOL_CORE_ROOT/tools/push_driver.py" --run-one || true
    fi
    exit "$RC"
fi
if [ "$CHAIN_LEG" -ge "$MAX_CHAIN_LEGS" ]; then
    printf '[push] 鏈的上限到了（%s 棒，MAX_CHAIN_LEGS=%s）——停在這裡，不接下一棒。\n' \
        "$CHAIN_LEG" "$MAX_CHAIN_LEGS" >&2
    printf '  票現在是 Owner: %s / Stage: %s，要接就手動跑：\n' "$NEXT_OWNER" "$NEXT_STAGE" >&2
    printf '  %s %s %s\n' "$0" "$TICKET" "$NEXT_STAGE" >&2
    if [ "${CLAUDE_PUSH_DRIVER_CHILD:-0}" != 1 ]; then
        "$PY" "$PROTOCOL_CORE_ROOT/tools/push_driver.py" --run-one || true
    fi
    exit "$RC"
fi

check_after || exit "$RC"

printf '[push] 交棒：%s → 第 %s 棒\n' "$NEXT_STAGE" "$(( CHAIN_LEG + 1 ))" >&2
NEXT_AGENT="$AGENT"
NEXT_TICKET_AGENT="$(ticket_agent)"
if [ -n "$NEXT_TICKET_AGENT" ] && [ "$OVERRIDE_AGENT" -eq 0 ]; then
    NEXT_AGENT="$NEXT_TICKET_AGENT"
elif [ "$NEXT_STAGE" = 'review' ] && [ -z "$NEXT_TICKET_AGENT" ]; then
    if NEXT_PICK_JSON="$("$PY" "$PROTOCOL_CORE_ROOT/tools/agent_pick.py" --stage review --exclude "$AGENT" --json 2>/dev/null)"; then
        PICKED_AGENT="$("$PY" -c 'import json, sys; print(json.loads(sys.argv[1]).get("agent") or "")' "$NEXT_PICK_JSON" 2>/dev/null || true)"
        [ -n "$PICKED_AGENT" ] && NEXT_AGENT="$PICKED_AGENT"
    fi
fi
if [ "$NEXT_STAGE" = 'implement' ]; then
    FAILING="$("$PY" "$PROTOCOL_CORE_ROOT/tools/push_driver.py" --fast-fail-agent "$TICKET" 2>/dev/null || true)"
    if [ -n "$FAILING" ] && [ "$FAILING" = "$NEXT_AGENT" ]; then
        printf '[push] 鏈到此為止：%s 在這張票連續速敗（0 token），不再沿用，交給派工器重選。\n' \
            "$FAILING" >&2
        if [ "${CLAUDE_PUSH_DRIVER_CHILD:-0}" != 1 ]; then
            exec 9>&-
            "$PY" "$PROTOCOL_CORE_ROOT/tools/push_driver.py" --run-one || true
        fi
        exit "$RC"
    fi
fi
if [ "$NEXT_AGENT" != "$AGENT" ]; then
    MODEL=''
    EFFORT=''
fi
AGENT_OVERRIDE_ARGS=()
[ "$OVERRIDE_AGENT" -eq 1 ] && AGENT_OVERRIDE_ARGS=(--override-agent)
exec env "CLAUDE_PUSH_CHAIN_LEG=$(( CHAIN_LEG + 1 ))" \
    bash "$0" "$TICKET" "$NEXT_STAGE" --agent "$NEXT_AGENT" "${AGENT_OVERRIDE_ARGS[@]}" --budget "$BUDGET" ${MODEL:+--model "$MODEL"} ${EFFORT:+--effort "$EFFORT"}
}

main "$@"
