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
        "$PY" "$PROTOCOL_CORE_ROOT/tools/lib/ticket_header.py" get "$1" | tr '[:upper:]' '[:lower:]'
}

check_after() {
    [ -z "$(committed_field After)" ] ||
        "$PY" "$PROTOCOL_CORE_ROOT/tools/push_driver.py" --check-after "$TICKET"
}
check_after || exit 1

ticket_agent() {  # the header's `Agent:` as the next invocation will read it
    "$PY" "$PROTOCOL_CORE_ROOT/tools/lib/ticket_header.py" get Agent < "$REPO/$TICKET"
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
        | "$PY" "$PROTOCOL_CORE_ROOT/tools/lib/ticket_header.py" get Level)"
fi
if [ "$STAGE" = 'implement' ] && [ -z "$MODEL" ]; then
    if [ "$AGENT" = 'claude' ]; then
        case "$(printf '%s' "$LEVEL" | tr '[:lower:]' '[:upper:]')" in
            L0|L1) DEFAULT_MODEL=claude-haiku-5-5 ;;
        esac
    fi
    HEADER_MODEL="$(git -C "$REPO" show "master:$TICKET" 2>/dev/null \
        | "$PY" "$PROTOCOL_CORE_ROOT/tools/lib/ticket_header.py" get Model)"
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
sys.path.insert(0, sys.argv[-1] + '/lib')
import run_state
state = run_state.in_flight()
if not state.known:  # the directory is there and unreadable -- not an empty queue
    raise SystemExit(1)
caller_lock = Path(sys.argv[2]).resolve()
for run in state.runs:
    if run.lock.resolve() != caller_lock:
        print('\t'.join((run.ticket, run.stage, str(run.holder_pid))))
PYEOF
}

if [ "$MAX_CONCURRENT" -gt 0 ] && [ "$CHAIN_LEG" -le 1 ]; then
    if ! LEGS="$(in_flight_legs)"; then
        printf '[push] 數不出在跑的棒數（狀態目錄讀不到）——保守視為已達併發上限（上限 %s），不派這一棒。\n' \
            "$MAX_CONCURRENT" >&2
        printf '  退出碼 3。2 是「同一票同一階段已經有人在跑」，兩件事不一樣。\n' >&2
        exit 3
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

case "$STAGE" in
    implement)
        ROLE_CONTRACT="$PROTOCOL_CORE_ROOT/docs/agents/roles/push-implement.md"
        STAGE_NOTE='遇落差的通知指令：__REPO__/.protocol/tools/notify.sh "<票號> 需要裁決：<一句話>"' ;;
    review)
        ROLE_CONTRACT="$PROTOCOL_CORE_ROOT/docs/agents/skills/review-ticket/SKILL.md"
        STAGE_NOTE='交接用 `## Review（…）`，依 skill 的 `Bounces` 與 `needs-close` 入口路由。' ;;
    close)
        ROLE_CONTRACT="$PROTOCOL_CORE_ROOT/docs/agents/skills/close-ticket/SKILL.md"
        STAGE_NOTE='worktree 關票落地步驟（覆寫 skill 主樹步驟）：票上有審票棒的 `重現：` 行時，改跑 `./.protocol/tools/close_reproduced.py --replay-only --tree __WORKTREE_DIR__ __TICKET__` 重現全部突變（不直接跑不帶旗標的 `close_reproduced.py <票檔>`），將輸出寫入 `## 關票` 段落，跑 `./.protocol/tools/close_ticket.sh __TICKET__`，加 `Actor: __RUN__` 並 commit，最後走 `integrate.sh --post-merge` 併回 master；票上無 `重現：` 行時，自行下一發 `./.protocol/tools/mutate.sh` 突變並依同樣步驟寫 `## 關票`、`close_ticket.sh`、commit、`integrate.sh --post-merge`。' ;;
    triage)
        ROLE_CONTRACT="$PROTOCOL_CORE_ROOT/docs/agents/roles/push-triage.md"
        STAGE_NOTE='' ;;
esac
if [ ! -f "$ROLE_CONTRACT" ] || [ ! -r "$ROLE_CONTRACT" ]; then
    printf '[push] 角色契約不存在或不可讀：%s\n' "$ROLE_CONTRACT" >&2
    exit 2
fi

ROLE_CONTRACT_REF=".protocol/${ROLE_CONTRACT#"$PROTOCOL_CORE_ROOT/"}"

if [ "$STAGE" = 'close' ]; then
    CLOSE_AUTHORITY_NOTE='這一棒可以把這張票結案，但不可改產品碼；有只列不裁就路由 needs-triage / decider / close。'
else
    CLOSE_AUTHORITY_NOTE='你不可以把這張票結案；只走本階段契約的交接出口。'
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

先讀並遵守本階段角色契約（唯一真相來源）：`__ROLE_CONTRACT__`。
__STAGE_NOTE__

冷啟動入口照 .scratch/QUEUE.md 的「冷啟動接手」段走；票只讀 header、所有 `## Decision`、
所有 `## 已否證`（如果有）、最後一次 `## Resolution`／`## Review`，以及驗收條件與「明確不要做的」。
CLAUDE.md 照舊整份讀。`.protocol/docs/agents/cross-session-decisions.md` 只讀以下標題開頭的節：

__READING__

**沒有人會給你提示或答案。**

開 worktree 時用指定 branch：

    __BRANCH__

worktree 目錄（平的，不要巢狀）：

    __WORKTREE_DIR__
__PREVIOUS_BRANCH_NOTE__
不要等做完才 commit；一有最小成果就先在自己的 branch 上小步 commit（`session-workflow/issues/71`）。
交棒時只整合一次：`.protocol/tools/integrate.sh --post-merge <你的 worktree> -- <覆蓋測試指令>`。
不要跑 `make verify`、`make test` 或不帶測試路徑的 pytest；全套由背景驗證者跑。
整合細節照 `.protocol/docs/agents/integration.md`。

第一次 commit 時，在票檔 `Stage:` 行後新增：

    Actor: __RUN__

`Actor:` 是 append-only，既有行保留；沒有 commit 的 run 不留 Actor。

__CLOSE_AUTHORITY_NOTE__
EOF
)"
PROMPT="${PROMPT_TEMPLATE//__MARKER__/$PUSH_PROMPT_MARKER}"
PROMPT="${PROMPT//__STAGE_NOTE__/$STAGE_NOTE}"
PROMPT="${PROMPT//__TICKET__/$TICKET}"
PROMPT="${PROMPT//__STAGE__/$STAGE}"
PROMPT="${PROMPT//__RUN__/$RUN_ID}"
PROMPT="${PROMPT//__ROLE_CONTRACT__/$ROLE_CONTRACT_REF}"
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

CLAUDE_SESSION_ID=''
RUNNER_MODEL=''
if [ "$AGENT" = 'claude' ]; then
    CLAUDE_SESSION_ID="$("$PY" -c 'import uuid; print(uuid.uuid4())')"
    RUNNER_MODEL="$EFFECTIVE_MODEL"
elif [ "$AGENT" = 'agy' ]; then
    RUNNER_MODEL="$AGY_MODEL"
else
    RUNNER_MODEL="$CODEX_MODEL"
fi

record_started() {
    mkdir -p "$STATE_DIR" 2>/dev/null || return 0
    local tree
    tree="$(git rev-parse --show-toplevel 2>/dev/null || git -C "$REPO" rev-parse --show-toplevel 2>/dev/null || echo '?')"
    local session=''
    [ "$AGENT" = 'claude' ] && session="${CLAUDE_SESSION_ID:-}"
    printf '%s\t%s\t%s\tstarted\trun=%s\tbase=%s\tagent=%s\ttree=%s\tmodel=%s\tbranch=%s\tsession=%s\n' \
        "$(date -Is)" "$TICKET" "$STAGE" "$RUN_ID" "${BASE:0:7}" \
        "$AGENT" "$tree" "$RUNNER_MODEL" "$CLAUDE_PUSH_BRANCH" "$session" \
        >> "$(push_run_record_path "$STATE_DIR" "$RUN_ID")" 2>/dev/null || true
}

record_finished() {  # record_finished <exit> <wall seconds> <result json line> [terminal reason]
    mkdir -p "$STATE_DIR" 2>/dev/null || return 0
    local parsed
    parsed="$("$PY" - "$3" "$RUNNER_MODEL" "$AGENT" <<'PYEOF' 2>/dev/null || true
import json, sys

result_line, model_hint, agent = sys.argv[1:4]
payload = {}
if result_line.startswith('RESULT '):
    try:
        loaded = json.loads(result_line[len('RESULT '):])
        if isinstance(loaded, dict):
            payload = loaded
    except Exception:
        payload = {}

usage = payload.get('usage')
if not isinstance(usage, dict):
    usage = {}

cost_usd = payload.get('cost_usd')
cost_value = '?' if cost_usd is None else cost_usd
cost_source = usage.get('cost_source') or ('cli' if agent == 'claude' else 'estimate')
model = usage.get('model') or model_hint or 'cli-default'
model_actual = usage.get('model_actual', '')
model_usage = usage.get('model_usage', '')

fields = '\t'.join((
    f"model={model}",
    f"num_turns={usage.get('num_turns', '?')}",
    f"total_cost_usd={cost_value}",
    f"input_tokens={usage.get('input_tokens', '?')}",
    f"cached_input_tokens={usage.get('cached_input_tokens', '?')}",
    f"cache_write_input_tokens={usage.get('cache_write_input_tokens', '?')}",
    f"output_tokens={usage.get('output_tokens', '?')}",
    f"reasoning_output_tokens={usage.get('reasoning_output_tokens', '?')}",
    f"reason={usage.get('reason', 'unknown')}",
    f"model_actual={model_actual}",
    f"model_usage={model_usage}",
    f"resets_at={usage.get('resets_at', '')}",
))
ctx_keys = (
    'prefix_first_turn',
    'ctx_last_turn',
    'cache_read_per_turn',
    'tool_result_tokens_est',
    'prefix_x_turns',
)
ctx_fields = '\t'.join(f"{k}={usage.get(k, '?')}" for k in ctx_keys)
ctx_reason = usage.get('ctx_reason')
if ctx_reason is None:
    ctx_reason = 'agent 不是 claude' if agent != 'claude' else 'payload 沒有 session_id'
print(fields)
print(ctx_fields)
print(ctx_reason)
print(model_actual)
print(cost_source)
PYEOF
)"
    local fields='' ctx_fields='' ctx_reason='' actual_model='' cost_source=''
    {
        IFS= read -r fields
        IFS= read -r ctx_fields
        IFS= read -r ctx_reason
        IFS= read -r actual_model
        IFS= read -r cost_source
    } <<< "$parsed"
    if [ -z "$fields" ]; then
        fields="$(printf 'model=%s\tnum_turns=?\ttotal_cost_usd=?\tinput_tokens=?\tcached_input_tokens=?\tcache_write_input_tokens=?\toutput_tokens=?\treasoning_output_tokens=?\treason=unknown\tmodel_actual=\tmodel_usage=\tresets_at=' "${RUNNER_MODEL:-cli-default}")"
    fi
    if [ -z "$ctx_fields" ]; then
        ctx_fields="$(printf '%s\t%s\t%s\t%s\t%s' \
            'prefix_first_turn=?' 'ctx_last_turn=?' 'cache_read_per_turn=?' \
            'tool_result_tokens_est=?' 'prefix_x_turns=?')"
    fi
    if [ -n "$ctx_reason" ]; then
        printf '[push] 這一棒沒有 context profile：%s\n' "$ctx_reason" >&2
    fi
    if [ "$AGENT" = 'claude' ] && [ -n "$actual_model" ]; then
        case "$EFFECTIVE_MODEL" in
            claude-*) case "$actual_model" in "$EFFECTIVE_MODEL"*) ;; *) printf '[push] 要求 model=%s，實際跑的是 %s\n' "$EFFECTIVE_MODEL" "$actual_model" >&2 ;; esac ;;
            *) printf '[push] 要求 model=%s，實際跑的是 %s\n' "$EFFECTIVE_MODEL" "$actual_model" >&2 ;;
        esac
    fi
    if [ -z "$cost_source" ]; then
        cost_source='estimate'
        [ "$AGENT" != 'claude' ] || cost_source='cli'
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

RUNNER_ARGS=(
    run
    --agent "$AGENT"
    --cwd "$REPO"
    --wall "$AGENT_WALL_CLOCK_SECONDS"
    --no-probe
    --soft-hooks-write
)
[ -n "$RUNNER_MODEL" ] && RUNNER_ARGS+=(--model "$RUNNER_MODEL")
[ -n "$EFFORT" ] && RUNNER_ARGS+=(--effort "$EFFORT")
if [ "$AGENT" = 'claude' ]; then
    RUNNER_ARGS+=(
        --session-id "$CLAUDE_SESSION_ID"
        --budget "$BUDGET"
        --permission-mode bypassPermissions
        --settings "$SETTINGS"
        --output-format json
        --tools "${CLAUDE_PUSH_TOOLS:-Bash,Read,Edit,Write,Grep,Glob}"
    )
fi

if [ "$DRY_RUN" = 1 ]; then
    printf '票：%s\n階段：%s\nagent：%s\n界線：%s 秒（wall clock）\n預算：%s\nbase：%s\n鎖：%s\n' \
        "$TICKET" "$STAGE" "$AGENT" "$AGENT_WALL_CLOCK_SECONDS" "$BUDGET" "$BASE" "$LOCK"
    printf '選擇理由：%s\n' "$AGENT_REASON"
    printf 'PYTEST_ADDOPTS：%s\n' "${PYTEST_ADDOPTS:-}"
    CLAUDE_BIN=claude CODEX_BIN=codex "$PY" "$PROTOCOL_CORE_ROOT/tools/lib/agent_runner.py" \
        "${RUNNER_ARGS[@]}" --dry-run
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
PROMPT_FILE="$(mktemp)"
printf '%s' "$PROMPT" > "$PROMPT_FILE"
RUNNER_OUT="$(mktemp)"
RUNNER_ARGS+=(--prompt-file "$PROMPT_FILE")
JSON_OUT=''
if [ "$AGENT" = 'codex' ]; then
    JSON_OUT="$STATE_DIR/$(printf '%s' "$RUN_ID" | tr '/.' '--').jsonl"
    RUNNER_ARGS+=(--output-file "$JSON_OUT")
fi
if [ "$AGENT" = 'agy' ]; then
    CLAUDE_BIN=claude CODEX_BIN=codex "$PY" "$PROTOCOL_CORE_ROOT/tools/lib/agent_runner.py" \
        "${RUNNER_ARGS[@]}" < /dev/null 9<&- > "$RUNNER_OUT"
    RC=$?
else
    if [ "$AGENT" = 'codex' ]; then
        WATCH_ACTIVITY="$JSON_OUT"
    else
        WATCH_ACTIVITY=''
    fi
    CLAUDE_BIN=claude CODEX_BIN=codex "$PY" "$PROTOCOL_CORE_ROOT/tools/lib/agent_runner.py" \
        "${RUNNER_ARGS[@]}" < /dev/null 9<&- > "$RUNNER_OUT" &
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
fi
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
rm -f "$PROMPT_FILE" ${JSON_OUT:+"$JSON_OUT"}
RESULT_LINE=''
if [ -s "$RUNNER_OUT" ]; then
    RESULT_LINE="$(tail -n 1 "$RUNNER_OUT")"
fi
if [ "$RC" -eq 5 ] && [[ "$RESULT_LINE" != 'RESULT '* ]]; then
    [ ! -s "$RUNNER_OUT" ] || cat -- "$RUNNER_OUT"
    rm -f "$RUNNER_OUT"
    exit 1
fi
if [[ "$RESULT_LINE" == 'RESULT '* ]]; then
    "$PY" - "$RUNNER_OUT" <<'PYEOF'
import json, sys
from pathlib import Path

raw = Path(sys.argv[1]).read_bytes()
if raw.startswith(b'RESULT '):
    body = b''
    result_line = raw
else:
    idx = raw.rfind(b'\nRESULT ')
    body = raw[:idx + 1]
    result_line = raw[idx + 1:]
try:
    payload = json.loads(result_line[len(b'RESULT '):].decode('utf-8'))
    if payload.get('stdout_padded_newline') and body.endswith(b'\n'):
        body = body[:-1]
except Exception:
    pass
if body:
    sys.stdout.buffer.write(body)
    sys.stdout.buffer.flush()
PYEOF
else
    [ ! -s "$RUNNER_OUT" ] || cat -- "$RUNNER_OUT"
fi
rm -f "$RUNNER_OUT"
WALL=$(( $(date +%s) - STARTED ))
TERMINAL_REASON=''
[ "$RC" -eq 124 ] && TERMINAL_REASON='wall_clock'
[ "$AGENT" != 'agy' ] && [ -e "$RUN_MARKER.stalled" ] && TERMINAL_REASON='stalled'
[ "$AGENT" != 'agy' ] && [ -e "$RUN_MARKER.letgo_grace" ] && TERMINAL_REASON='letgo_grace'
record_finished "$RC" "$WALL" "$RESULT_LINE" "$TERMINAL_REASON"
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
