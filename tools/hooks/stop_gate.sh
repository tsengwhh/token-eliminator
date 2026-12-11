#!/usr/bin/env bash
source "$(dirname "${BASH_SOURCE[0]}")/../lib/protocol_roots.sh"
#: role: hook
set -uo pipefail
cd "$PROTOCOL_REPO_ROOT" || exit 0
PY=.venv/bin/python
[ -x "$PY" ] || PY=python3

if [ -f "$PROTOCOL_CORE_ROOT/tools/internal/sweep_worktrees.sh" ]; then
    SWEEP_OUT="$(bash "$PROTOCOL_CORE_ROOT/tools/internal/sweep_worktrees.sh" 2>&1)"
    SWEEP_RC=$?
    [ "$SWEEP_RC" -eq 0 ] || printf '%s\n' "$SWEEP_OUT" >&2
fi

PRUNE_STAMP="${XDG_RUNTIME_DIR:-/tmp}/claude-push-one/prune.stamp"
if [ -f "$PROTOCOL_CORE_ROOT/tools/prune_push_sessions.sh" ] \
   && ! find "$PRUNE_STAMP" -mmin -1440 2>/dev/null | grep -q .; then
    PRUNE_OUT="$(bash "$PROTOCOL_CORE_ROOT/tools/prune_push_sessions.sh" --apply --older-than 7 2>&1)"
    PRUNE_RC=$?
    [ "$PRUNE_RC" -eq 0 ] || printf '%s\n' "$PRUNE_OUT" >&2
    mkdir -p "$(dirname "$PRUNE_STAMP")" && touch "$PRUNE_STAMP"
fi

REINSTALL_SCOPE=unscoped
if [ -f "$PROTOCOL_CORE_ROOT/tools/lib/repo_lock_scope.sh" ]; then
    # shellcheck source=../lib/repo_lock_scope.sh
    source "$PROTOCOL_CORE_ROOT/tools/lib/repo_lock_scope.sh"
    REINSTALL_SCOPE="$(repo_scope_id "$PROTOCOL_REPO_ROOT" 2>/dev/null)"
    REINSTALL_SCOPE="${REINSTALL_SCOPE:-unscoped}"
fi
REINSTALL_STAMP="${XDG_RUNTIME_DIR:-/tmp}/claude-push-one/reinstall-$REINSTALL_SCOPE.stamp"
if [ -f "$PROTOCOL_CORE_ROOT/tools/auto_reinstall.sh" ] \
   && ! find "$REINSTALL_STAMP" -mmin -30 2>/dev/null | grep -q .; then
    REINSTALL_OUT="$(bash "$PROTOCOL_CORE_ROOT/tools/auto_reinstall.sh" 2>&1)"
    REINSTALL_RC=$?
    [ -z "$REINSTALL_OUT" ] || printf '%s\n' "$REINSTALL_OUT" >&2
    mkdir -p "$(dirname "$REINSTALL_STAMP")" && touch "$REINSTALL_STAMP"
fi

ROLE=decider
PAYLOAD="$( { [ -t 0 ] || timeout 5 cat; } 2>/dev/null || true)"
STOP_HOOK_ACTIVE="$(printf '%s' "$PAYLOAD" | "$PY" -c \
    'import json,sys; print("1" if (json.load(sys.stdin) or {}).get("stop_hook_active") else "0")' 2>/dev/null)"
[ "$STOP_HOOK_ACTIVE" = 1 ] || STOP_HOOK_ACTIVE=0

"$PY" "$PROTOCOL_CORE_ROOT/tools/lib/session_role.py" --claim-decider >/dev/null 2>&1 || true
MY_ROLE="$("$PY" "$PROTOCOL_CORE_ROOT/tools/lib/session_role.py" --role-only 2>/dev/null)"
INBOXES=()
[ "$MY_ROLE" = "$ROLE" ] && INBOXES+=("$ROLE")

if [ ${#INBOXES[@]} -eq 0 ]; then
    exit 0
fi

PENDING=""
for inbox in "${INBOXES[@]:-}"; do
    [ -n "$inbox" ] || continue
    hit="$("$PY" "$PROTOCOL_CORE_ROOT/tools/internal/inbox_scan.py" "$inbox" 2>/dev/null | grep -E 'Status: (needs-triage|needs-review|needs-close)' || true)"
    [ -n "$hit" ] && PENDING="${PENDING}${hit}"$'\n'
done

PENDING="$(printf '%s' "$PENDING" | sed '/^$/d' | sort -u)"

IN_FLIGHT="$("$PY" "$PROTOCOL_CORE_ROOT/tools/board.py" --in-flight-tickets 2>/dev/null || true)"
if [ -n "$IN_FLIGHT" ]; then
    FILTERED=""
    while IFS= read -r row; do
        [ -n "$row" ] || continue
        ticket_path="${row%% | *}"
        if printf '%s\n' "$IN_FLIGHT" | grep -qxF "$ticket_path"; then
            continue
        fi
        FILTERED="${FILTERED}${row}"$'\n'
    done <<< "$PENDING"
    PENDING="$(printf '%s' "$FILTERED" | sed '/^$/d')"
fi

if [ -n "${DECIDER_CLAIMS_DIR:-}" ] && [ -d "$DECIDER_CLAIMS_DIR" ] && [ -n "$PENDING" ]; then
    FILTERED=""
    while IFS= read -r row; do
        [ -n "$row" ] || continue
        ticket_path="${row%% | *}"
        ticket_base="${ticket_path##*/}"
        if [[ "$ticket_base" =~ ^([0-9]+)- ]]; then
            lock_file="$DECIDER_CLAIMS_DIR/${BASH_REMATCH[1]}.lock"
            in_own_claims=0
            if [ -n "${DECIDER_CLAIMS_FILE:-}" ] && [ -f "$DECIDER_CLAIMS_FILE" ] \
               && grep -qxF "$ticket_path" "$DECIDER_CLAIMS_FILE"; then
                in_own_claims=1
            fi
            if [ "$in_own_claims" = 0 ] && [ -f "$lock_file" ] \
               && ! flock -n "$lock_file" true 2>/dev/null; then
                continue
            fi
        fi
        FILTERED="${FILTERED}${row}"$'\n'
    done <<< "$PENDING"
    PENDING="$(printf '%s' "$FILTERED" | sed '/^$/d')"
fi

MISSING=""
REGISTRY_REPO="$PROTOCOL_REPO_ROOT"
REGISTRY_OK=1
declare -A SERVICE_LOCKS=() SERVICE_ENABLED=() SERVICE_ALIVE=()
if REGISTRY_TSV="$("${SERVICES_REGISTRY_BIN:-$PROTOCOL_CORE_ROOT/tools/lib/services_registry.py}" --repo "$REGISTRY_REPO" --tsv 2>/dev/null)"; then
    ROW_PATTERN=$'^([a-z_]+)\t([^\t]+)\t([01])\t([01-])$'
    while IFS= read -r ROW; do
        if ! [[ "$ROW" =~ $ROW_PATTERN ]]; then REGISTRY_OK=0; break; fi
        SERVICE="${BASH_REMATCH[1]}"
        case " push_driver trunk_verify board_serve board_hub telegram remote_chat decider_loop import_issues inbox_wait " in
            *" $SERVICE "*) ;; *) REGISTRY_OK=0; break ;;
        esac
        if [ -n "${SERVICE_ENABLED[$SERVICE]:-}" ]; then REGISTRY_OK=0; break; fi
        SERVICE_LOCKS[$SERVICE]="${BASH_REMATCH[2]}"
        SERVICE_ENABLED[$SERVICE]="${BASH_REMATCH[3]}"
        SERVICE_ALIVE[$SERVICE]="${BASH_REMATCH[4]}"
        if [ "$SERVICE" = import_issues ]; then
            [ "${SERVICE_LOCKS[$SERVICE]}" = - ] && [ "${SERVICE_ALIVE[$SERVICE]}" = - ] || REGISTRY_OK=0
        else
            [ "${SERVICE_LOCKS[$SERVICE]}" != - ] && [ "${SERVICE_ALIVE[$SERVICE]}" != - ] || REGISTRY_OK=0
        fi
    done <<< "$REGISTRY_TSV"
    [ "${#SERVICE_ENABLED[@]}" -eq 9 ] || REGISTRY_OK=0
else
    REGISTRY_OK=0
fi
if [ "$REGISTRY_OK" = 0 ]; then
    echo 'services registry 讀不到，這回合不檢查背景服務' >&2
else
if [ -f .env.notify ] \
   && ! "$PY" "$PROTOCOL_CORE_ROOT/tools/internal/watcher_standdown.py" --is-down telegram_watch.sh >/dev/null 2>&1; then
    if [ "${SERVICE_ALIVE[telegram]}" = 0 ]; then
        MISSING="  ./.protocol/tools/services.sh start    （telegram）"$'\n'
    fi
fi

if git rev-parse -q --verify refs/heads/verified >/dev/null 2>&1 \
   && [ "$(git rev-parse refs/heads/verified 2>/dev/null)" != "$(git rev-parse -q --verify refs/heads/master 2>/dev/null)" ] \
   && [ -f "$PROTOCOL_CORE_ROOT/tools/lib/repo_lock_scope.sh" ] \
   && ! "$PY" "$PROTOCOL_CORE_ROOT/tools/internal/watcher_standdown.py" --is-down trunk_verify.sh >/dev/null 2>&1; then
    if [ "${SERVICE_ALIVE[trunk_verify]}" = 0 ]; then
        MISSING="$MISSING  ./.protocol/tools/services.sh start    （trunk_verify：合併後驗證者：沒有它，全套測試沒有人跑）"$'\n'
    fi
fi

if [ "$MY_ROLE" = "decider" ] \
   && [ -f "$PROTOCOL_CORE_ROOT/tools/push_driver.py" ] \
   && ! "$PY" "$PROTOCOL_CORE_ROOT/tools/internal/watcher_standdown.py" --is-down push_driver.py >/dev/null 2>&1; then
    if "$PY" "$PROTOCOL_CORE_ROOT/tools/push_driver.py" --needs-watcher >/dev/null 2>&1 && [ "${SERVICE_ALIVE[push_driver]}" = 0 ]; then
        MISSING="$MISSING  ./.protocol/tools/services.sh start    （push_driver：自動派工器：沒有它，ready 票沒人派）"$'\n'
    fi
fi

if [ "$MY_ROLE" = "decider" ] \
   && [ -z "${DECIDER_TURN:-}" ] \
   && [ -f "$PROTOCOL_CORE_ROOT/tools/inbox_wait.py" ] \
   && ! "$PY" "$PROTOCOL_CORE_ROOT/tools/internal/watcher_standdown.py" --is-down inbox_wait.py >/dev/null 2>&1; then
    IW_FLYING=""
    "$PY" "$PROTOCOL_CORE_ROOT/tools/lib/run_state.py" --any >/dev/null 2>&1 && IW_RC=0 || IW_RC=$?
    if [ "$IW_RC" -ne 1 ]; then
        IW_FLYING=1
    elif [ -f "$PROTOCOL_CORE_ROOT/tools/push_driver.py" ]; then
        if [ "${SERVICE_ALIVE[push_driver]}" = 1 ]; then
            IW_FLYING=1
        fi
    fi
    if [ -n "$IW_FLYING" ] && [ "${SERVICE_ALIVE[inbox_wait]}" = 0 ]; then
        MISSING="$MISSING  ./.protocol/tools/inbox_wait.py    （收件匣喚醒：棒交回 decider 時叫醒這個 session）"$'\n'
    fi
fi

fi

TRUNK_RED=""
TRUNK_RED_HANDLER=""
if [ -f "$PROTOCOL_CORE_ROOT/tools/lib/repo_lock_scope.sh" ] \
   && git rev-parse -q --verify refs/heads/verified >/dev/null 2>&1; then
    # shellcheck source=./repo_lock_scope.sh
    source "$PROTOCOL_CORE_ROOT/tools/lib/repo_lock_scope.sh"
    TR_REPO="$(dirname "$(git rev-parse --path-format=absolute --git-common-dir 2>/dev/null)")"
    TR_FILE="${XDG_STATE_HOME:-$HOME/.local/state}/claude-trunk-verify-$(repo_scope_id "$TR_REPO" 2>/dev/null)/red"
    if [ -s "$TR_FILE" ]; then
        TR_CULPRIT="$(cut -f1 "$TR_FILE" | head -1)"
        TR_NOTE="$(cut -f4 "$TR_FILE" | head -1)"
        TR_SUBJECT="$(git log -1 --format=%s "$TR_CULPRIT" 2>/dev/null || printf '?')"
        TRUNK_RED="  ${TR_CULPRIT:0:12} $TR_SUBJECT$TR_NOTE"
        TRUNK_RED_HANDLER="$("$PY" "$PROTOCOL_CORE_ROOT/tools/board.py" --red-handler "$TR_CULPRIT" 2>/dev/null)" || TRUNK_RED_HANDLER=""
    fi
fi

CLOSE_BLOCKED=""
[ "$(git rev-parse --path-format=absolute --git-dir 2>/dev/null)" = "$(git rev-parse --path-format=absolute --git-common-dir 2>/dev/null)" ] || CLOSE_BLOCKED="不在主樹"
[ -z "$TRUNK_RED" ] || CLOSE_BLOCKED="${CLOSE_BLOCKED:-trunk 紅}"
[ -z "$CLOSE_BLOCKED" ] || PENDING="$(printf '%s\n' "$PENDING" | grep -vF '| Status: needs-close |' || true)"

TICKET_ROWS="$(printf '%s\n' "$PENDING" | sed '/^$/d' | sed 's/^/pending\t/' | sed '/^$/d')"
TURN_ARGS=()
[ "$STOP_HOOK_ACTIVE" = 1 ] && TURN_ARGS+=(--active)
TURN_TRACKING=0
if [ -f "$PROTOCOL_CORE_ROOT/tools/internal/stop_gate_turn.py" ] \
    && NEW_TICKETS="$({ printf '%s\n' "$TICKET_ROWS"; } | \
        "$PY" "$PROTOCOL_CORE_ROOT/tools/internal/stop_gate_turn.py" "${TURN_ARGS[@]}" 2>/dev/null)"; then
    TURN_TRACKING=1
else
    NEW_TICKETS="$TICKET_ROWS"
fi
PENDING="$(printf '%s\n' "$NEW_TICKETS" | sed -n 's/^pending\t//p')"

UNCOMMITTED="$("$PY" "$PROTOCOL_CORE_ROOT/tools/lib/protocol_ref.py" --uncommitted 2>/dev/null)"
UNCOMMITTED="$(printf '%s' "$UNCOMMITTED" | sed '/^$/d')"

[ -n "$PENDING" ] || [ -n "$MISSING" ] || [ -n "$UNCOMMITTED" ] || { [ -n "$TRUNK_RED" ] && [ -z "$TRUNK_RED_HANDLER" ]; } || exit 0

if [ "$STOP_HOOK_ACTIVE" = 1 ] && {
    [ "$TURN_TRACKING" = 0 ] || [ -z "$PENDING" ]
}; then
    exit 0
fi

REASON=".protocol/tools/hooks/stop_gate.sh："
if [ -n "$TRUNK_RED" ]; then
    if [ -z "$TRUNK_RED_HANDLER" ]; then
        "$PY" "$PROTOCOL_CORE_ROOT/tools/lib/rule_hit.py" stop_gate.sh trunk-red 2>/dev/null || true
        REASON="$REASON
**trunk 紅了**（\`trunk_verify.sh\` 二分出的第一個紅 commit）：
$TRUNK_RED
先開票指名它、修好或 revert（.protocol/docs/agents/integration.md〈master 紅了〉）。
**綠之前不要關票、不要派棒**——那些都建立在一個沒驗過的 master 上。"
    else
        REASON="$REASON
**trunk 紅了**（\`trunk_verify.sh\` 二分出的第一個紅 commit）：
$TRUNK_RED
已有接手票：$TRUNK_RED_HANDLER。**綠之前不要關票、不要派棒**——那些都建立在一個沒驗過的 master 上。"
    fi
fi
if [ -n "$MISSING" ]; then
    "$PY" "$PROTOCOL_CORE_ROOT/tools/lib/rule_hit.py" stop_gate.sh watcher-missing 2>/dev/null || true
    REASON="$REASON
**背景監看沒掛上**，掛回去再結束（背景任務，不要用 shell 的 &）：
$MISSING
刻意不跑（例如預演、手動停機）：./.protocol/tools/services.sh stop（寫入停機標記，直到下一次 start 前閘門不再問）。
沒掛上的那條線不會壞掉、也不會有人通知——通知只是不會到、全套測試只是沒人跑，而它們正是為了你不在電腦前的時候存在的。"
fi
if [ -n "$PENDING" ]; then
    "$PY" "$PROTOCOL_CORE_ROOT/tools/lib/rule_hit.py" stop_gate.sh pending-ticket 2>/dev/null || true
    REASON="$REASON
收件匣有待裁決的票：
$PENDING
裁完再結束：讀票 → 寫 ## Decision → 改第 1–2 行 → commit。
真的需要使用者決定，就把它改成 ready-for-human（那個狀態不會再擋）。"
fi

if [ -n "$UNCOMMITTED" ]; then
    "$PY" "$PROTOCOL_CORE_ROOT/tools/lib/rule_hit.py" stop_gate.sh uncommitted-ticket 2>/dev/null || true
    REASON="$REASON
**這些票只有你這棵樹看得到**（改了但沒 commit）：
$UNCOMMITTED
收件匣讀的是 commit（issues/50），所以在你 commit 之前，這些改動對其他 session 不存在——
不是延遲送達，是沒有送達。commit 一次就好，不必推到任何地方。"
fi

"$PY" -c 'import json,sys; print(json.dumps({"decision":"block","reason":sys.argv[1]}, ensure_ascii=False))' "$REASON"
exit 0
