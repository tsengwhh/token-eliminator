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
DEFAULT_BUDGET='6.00'

MAX_CHAIN_LEGS=5
CHAIN_LEG="${CLAUDE_PUSH_CHAIN_LEG:-1}"
WALL_CLOCK_TIMEOUT_SECONDS="${CLAUDE_PUSH_WALL_CLOCK_TIMEOUT_SECONDS:-900}"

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
    if [ -n "${CLAUDE_PUSH_STATE_DIR:-}" ]; then
        STATE_DIR="$CLAUDE_PUSH_STATE_DIR"
    else
        STATE_DIR="${XDG_RUNTIME_DIR:-/tmp}/claude-push-one-$(repo_scope_id "$REPO")"
    fi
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

case "$STAGE" in
    implement|review|close|triage) ;;
    *) die "階段只能是 implement、review、close 或 triage，收到：$STAGE" ;;
esac
case "$AGENT" in
    claude|codex|agy) ;;
    *) die "agent 只能是 claude、codex 或 agy，收到：$AGENT" ;;
esac

PREFLIGHT_ENV="$("$PY" -S "$PROTOCOL_CORE_ROOT/tools/lib/push_one_ops.py" preflight \
    --repo "$REPO" \
    --ticket "$TICKET" \
    --stage "$STAGE" \
    --agent "$AGENT" \
    --agent-given "$AGENT_GIVEN" \
    --override-agent "$OVERRIDE_AGENT" \
    --model "$MODEL" \
    --effort "$EFFORT" \
    --dry-run "$DRY_RUN" \
    --override-hits "$OVERRIDE_HITS" \
    --override-touches "$OVERRIDE_TOUCHES" \
    --premise-unchecked-given "$PREMISE_UNCHECKED_GIVEN" \
    --chain-leg "$CHAIN_LEG" \
    --state-dir "${CLAUDE_PUSH_STATE_DIR:-}")" || exit $?
eval "$PREFLIGHT_ENV"

if [ "$PREMISE_NEEDS_RECORD" -eq 1 ]; then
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
fi

refuse_if_self_locked() {
    if ! flock -n 9; then
        printf '這張票的這個階段已經有一個 session 在跑：%s（%s）\n' "$TICKET" "$STAGE" >&2
        printf '  鎖：%s\n' "$LOCK" >&2
        printf '  兩個 session 做同一個階段會各自 commit，而第二個的 merge 是它變成不可回復的地方。\n' >&2
        printf '  要看誰在跑：fuser -v %s\n' "$LOCK" >&2
        exit 2
    fi
}

exec 9>"$LOCK" || die "開不了鎖檔：$LOCK"
refuse_if_self_locked

committed_field() {  # <name> -- from master, not the working tree
    git -C "$REPO" show "master:$TICKET" 2>/dev/null |
        "$PY" -S "$PROTOCOL_CORE_ROOT/tools/lib/ticket_header.py" get "$1" | tr '[:upper:]' '[:lower:]'
}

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

ROLE_CONTRACT="$PROTOCOL_CORE_ROOT/docs/agents/roles/${STAGE}.md"
STAGE_NOTE=''
case "$STAGE" in
    implement)
        STAGE_NOTE='遇落差的通知指令：__REPO__/.protocol/tools/notify.sh "<票號> 需要裁決：<一句話>"' ;;
    review)
        STAGE_NOTE='交接用 `## Review（…）`，依 skill 的 `Bounces` 與 `needs-close` 入口路由。' ;;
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

export CLAUDE_PUSH_RUN="$RUN_ID"
export CLAUDE_PUSH_TICKET="$TICKET"
export CLAUDE_PUSH_STAGE="$STAGE"
export CLAUDE_PUSH_BASE="$BASE"
export CLAUDE_PUSH_STATE_DIR="$STATE_DIR"
export CLAUDE_PUSH_BRANCH
export CLAUDE_PUSH_WORKTREE_DIR
export SESSION_ROLE=implementer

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
    CLAUDE_BIN=claude CODEX_BIN=codex "$PY" -S "$PROTOCOL_CORE_ROOT/tools/lib/agent_runner.py" \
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
    CLAUDE_BIN=claude CODEX_BIN=codex "$PY" -S "$PROTOCOL_CORE_ROOT/tools/lib/agent_runner.py" \
        "${RUNNER_ARGS[@]}" < /dev/null 9<&- > "$RUNNER_OUT"
    RC=$?
else
    if [ "$AGENT" = 'codex' ]; then
        WATCH_ACTIVITY="$JSON_OUT"
    else
        WATCH_ACTIVITY=''
    fi
    CLAUDE_BIN=claude CODEX_BIN=codex "$PY" -S "$PROTOCOL_CORE_ROOT/tools/lib/agent_runner.py" \
        "${RUNNER_ARGS[@]}" < /dev/null 9<&- > "$RUNNER_OUT" &
    CLAUDE_PID=$!
    RUN_MARKER="$STATE_DIR/$(printf '%s' "$RUN_ID" | tr '/.' '--')"
    "$PY" - "$CLAUDE_PID" "$REPO" "${CLAUDE_SESSION_ID:-}" "$RUN_MARKER" "$TICKET" "$RUN_ID" "$PROTOCOL_CORE_ROOT/tools/notify.sh" "$WATCH_ACTIVITY" "$(push_run_record_path "$STATE_DIR" "$RUN_ID")" 9<&- <<'WATCHER' &
import os, re, signal, subprocess, sys, time
from pathlib import Path
from datetime import datetime
pid = int(sys.argv[1])
repo, session, marker, ticket, run, core_notify, activity_file, gate_record = sys.argv[2:]
clock = time.monotonic
started = clock()
started_wall = time.time()
activity = started
poll = float(os.environ.get('CLAUDE_PUSH_STALL_POLL_SECONDS', '60'))
stall = float(os.environ.get('CLAUDE_PUSH_STALL_SECONDS', '660'))
letgo_poll = float(os.environ.get('CLAUDE_PUSH_LETGO_POLL_SECONDS', '5'))
letgo_grace = float(os.environ.get('CLAUDE_PUSH_LETGO_GRACE_SECONDS', '30'))
first_letgo = None
next_stall_check = started + poll
no_commit = float(os.environ.get('CLAUDE_PUSH_NO_COMMIT_SECONDS', '1200'))
project = re.sub(r'[^a-zA-Z0-9]', '-', repo)
transcript = Path(activity_file) if activity_file else Path(os.environ.get('CLAUDE_CONFIG_DIR', str(Path.home() / '.claude'))) / 'projects' / project / (session + '.jsonl')
try:
    _st = transcript.stat()
    last_sig = (_st.st_mtime_ns, _st.st_size)
except FileNotFoundError:
    last_sig = None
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
    now = clock()
    now_wall = time.time()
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
    if first_letgo is not None and now_wall - first_letgo >= letgo_grace:
        terminate('letgo_grace')
        break
    if now < next_stall_check:
        continue
    next_stall_check = now + poll
    try:
        st = transcript.stat()
        sig = (st.st_mtime_ns, st.st_size)
    except FileNotFoundError:
        sig = None
    if sig is not None and sig != last_sig:
        if last_sig is not None or sig[1] > 0:
            activity = now
        last_sig = sig
    if now - activity > stall:
        terminate('stalled')
        tell(f'{ticket} PUSH 棒 {run} 已 {int((now - activity) / 60)} 分鐘沒有動靜（輸出／transcript 沒長），已收掉')
        break
    baseline = started_wall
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
            baseline = max(started_wall, float(fields[1]))
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    if now_wall - baseline > no_commit and not warning.exists():
        warning.write_text(str(baseline))
        tell(f'{ticket} PUSH 棒 {run} 已 {int((now_wall - baseline) / 60)} 分鐘沒有 commit')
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

WALL=$(( $(date +%s) - STARTED ))
TERMINAL_REASON=''
[ "$RC" -eq 124 ] && TERMINAL_REASON='wall_clock'
[ "$AGENT" != 'agy' ] && [ -e "$RUN_MARKER.stalled" ] && TERMINAL_REASON='stalled'
[ "$AGENT" != 'agy' ] && [ -e "$RUN_MARKER.letgo_grace" ] && TERMINAL_REASON='letgo_grace'

POSTFLIGHT_ENV_FILE="$(mktemp)"
"$PY" -S "$PROTOCOL_CORE_ROOT/tools/lib/push_one_ops.py" postflight \
    --repo "$REPO" \
    --ticket "$TICKET" \
    --stage "$STAGE" \
    --agent "$AGENT" \
    --run-id "$RUN_ID" \
    --state-dir "$STATE_DIR" \
    --runner-out "$RUNNER_OUT" \
    --rc "$RC" \
    --wall "$WALL" \
    --terminal-reason "$TERMINAL_REASON" \
    --runner-model "$RUNNER_MODEL" \
    --effective-model "$EFFECTIVE_MODEL" \
    --branch "$CLAUDE_PUSH_BRANCH" \
    --chain-leg "$CHAIN_LEG" \
    --max-chain-legs "$MAX_CHAIN_LEGS" \
    --parent-pid "$$" \
    --self-script "$0" \
    --out-env "$POSTFLIGHT_ENV_FILE"
rm -f "$PROMPT_FILE" ${JSON_OUT:+"$JSON_OUT"} "$RUNNER_OUT"
# shellcheck disable=SC1090
source "$POSTFLIGHT_ENV_FILE"
rm -f "$POSTFLIGHT_ENV_FILE"

if [ "${POSTFLIGHT_EARLY_EXIT:-0}" -eq 1 ]; then
    exit 1
fi

if [ "${SHOULD_RUN_DRIVER:-0}" -eq 1 ]; then
    if [ "${CLAUDE_PUSH_DRIVER_CHILD:-0}" != 1 ]; then
        [ "${RELEASE_LOCK_FOR_DRIVER:-1}" -eq 1 ] && exec 9>&-
        "$PY" -S "$PROTOCOL_CORE_ROOT/tools/push_driver.py" --run-one || true
    fi
    exit "$RC"
fi

if [ "${SHOULD_CHAIN:-0}" -ne 1 ]; then
    exit "$RC"
fi

if [ "$NEXT_AGENT" != "$AGENT" ]; then
    MODEL=''
    EFFORT=''
fi
AGENT_OVERRIDE_ARGS=()
: # Manual override authority ends with the current stage.
exec 9>&-
exec env "PROTOCOL_PUSH_AGENT_SOURCE=$NEXT_AGENT_SOURCE" "CLAUDE_PUSH_CHAIN_LEG=$(( CHAIN_LEG + 1 ))" \
    bash "$0" "$TICKET" "$NEXT_STAGE" --agent "$NEXT_AGENT" "${AGENT_OVERRIDE_ARGS[@]}" --budget "$BUDGET" ${MODEL:+--model "$MODEL"} ${EFFORT:+--effort "$EFFORT"}
}

main "$@"
