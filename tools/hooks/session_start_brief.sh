#!/usr/bin/env bash
source "$(dirname "${BASH_SOURCE[0]}")/../lib/protocol_roots.sh"
#: role: hook
# Printed into a starting session's context by the SessionStart hook.
#
# Why a hook and not a document: CLAUDE.md is auto-loaded, but acting on it is
# still the model's choice, and a compact can drop "I already mounted my inbox"
# while keeping everything else. 2026-08-07: a fresh session was compacted and
# did not know to mount anything, and nothing anywhere reported that it hadn't.
#
# Output goes back as JSON in `hookSpecificOutput.additionalContext`. Plain stdout
# would also work -- SessionStart is one of the three events whose stdout is added
# to context -- so this is a preference for saying it explicitly, not a
# requirement. (I first changed to JSON believing stdout was discarded; the docs
# say otherwise. The real reason a restarted session showed no sign of this brief
# is simpler and is not fixable here: **a hook does not create a turn.** The text
# is in context from the moment the session starts, and the session acts on it
# when the user first speaks. "No reaction on start" is the design, not a fault.)
#
# The firing log below stays regardless: it is what separated "never ran" from
# "ran and was not seen", and it caught the derived-name bug as a side effect.
#
# Keep it SHORT. It is spent on every session start, forever.
# Never fail: a broken brief must not block a session from starting.
set -uo pipefail
cd "$PROTOCOL_REPO_ROOT" || exit 0
PY=.venv/bin/python
[ -x "$PY" ] || PY=python3

# The hook payload arrives on stdin as JSON with a `source` field
# (startup / resume / clear / compact). Guarded by timeout because a brief that
# blocks on empty stdin would hang every session start.
PAYLOAD="$( { [ -t 0 ] || timeout 5 cat; } 2>/dev/null || true)"
SOURCE="$(printf '%s' "$PAYLOAD" | "$PY" -c \
    'import json,sys; print((json.load(sys.stdin) or {}).get("source",""))' 2>/dev/null)"

# Empty when this session has no panel name yet -- see --me. A brand-new session
# is registered before the rename lands in its transcript, so at `startup` the
# only name available is the directory-derived one. Mounting an inbox under that
# name would silently listen to a channel nobody addresses.
# `CLAUDE_SESSION_PANEL_NAME` used to be read right here, and only here -- which
# let this brief and `stop_gate.sh` reach different roles for one session with
# nothing reporting the split (issues/31). It now lives in `session_role.py`'s
# `panel_name()`, so every reader gets it; the call below picks it up through the
# same function that decides the role.
ME="$("$PY" -c '
import sys
sys.path.insert(0, __import__("os").environ["PROTOCOL_CORE_ROOT"] + "/tools/lib")
from session_role import panel_name
print(panel_name() or "")
' 2>/dev/null)"

printf '%s source=%s me=%s\n' "$(date -Is)" "${SOURCE:-?}" "${ME:-<unnamed>}" \
    >> /tmp/claude-session-start-hook.log 2>/dev/null || true

{
    echo "== 本 repo 的跨 session 協定（開場提示，由 SessionStart hook 注入）=="
    # No `resume`/`compact`/`clear` branch: it used to say the inbox watcher had
    # died with the previous session and to re-mount it. `inbox_watch.sh` went
    # with the watcher era -- `stop_gate.sh` reads the inbox itself now, so there
    # is nothing to re-mount and the instruction sent every resumed session
    # looking for a tool this repo does not have. The one channel that *is*
    # mounted by hand is `telegram_watch.sh`, and `stop_gate.sh` already asks for
    # it, gated on `.env.notify` so trees with no channel configured stay quiet.
    # `test_the_brief_does_not_tell_a_session_to_mount_a_deleted_watcher` pins it.
    # issues/11: the address is a slot, not the panel name. A panel name stops
    # being valid the moment the session restarts, which is how two tickets ended
    # up addressed to a session that no longer existed. The role decides which
    # slot family; the slot itself is claimed by `flock` when the watcher mounts.
    # One call, three answers. Two `session_role.py` invocations used to run here
    # and each spawned its own `--me` subprocess underneath -- four processes for
    # values one call already holds, on every session start. Passing `$ME` in also
    # means the name the brief prints and the name the role was decided from can
    # never be two different reads.
    #
    # issues/217, Decision 5: `--claim-decider` runs before the role is
    # computed, and this is the **only** place it runs -- the one write
    # `decider.pid` ever gets. A no-op when `CLAUDE_PUSH_TICKET` is set (a
    # PUSH leg's role is meaningless and must not perturb who holds the
    # singleton); otherwise it either records this session as the first-come
    # holder or, if a live one already exists, prints why this session did
    # not take it. Printed into the brief so the fact is visible on the one
    # turn it could matter, not buried in a log nobody reads on startup.
    # `issues/218`, Decision 4: stderr is merged into stdout here instead of
    # being thrown away, so a declaration failure prints into the brief on the
    # one turn it could matter -- same shape as `stop_gate.sh`'s sweep block
    # (`SWEEP_OUT="$(bash tools/internal/sweep_worktrees.sh 2>&1)"`), non-zero only
    # printed, never gating. A bare removal of `2>/dev/null` here would not be
    # enough: this whole `{ ... }` group's stderr is separately redirected to
    # `/dev/null` a few lines down, so only `2>&1` (folding stderr into the
    # command-substitution's captured stdout) actually reaches the brief.
    CLAIM_MSG="$("$PY" "$PROTOCOL_CORE_ROOT/tools/lib/session_role.py" --claim-decider 2>&1)"
    if [ -n "$CLAIM_MSG" ]; then
        printf '%s\n' "$CLAIM_MSG"
    fi
    ROLE_FACTS="$("$PY" -c '
import sys
sys.path.insert(0, __import__("os").environ["PROTOCOL_CORE_ROOT"] + "/tools/lib")
from session_role import resolve_role
decision = resolve_role(sys.argv[1] or None)
print(decision.role)
print(decision.source)
print(decision.describe())
' "$ME" 2>/dev/null)"
    ROLE="$(printf '%s\n' "$ROLE_FACTS" | sed -n 1p)"
    ROLE_SOURCE="$(printf '%s\n' "$ROLE_FACTS" | sed -n 2p)"
    ROLE_LINE="$(printf '%s\n' "$ROLE_FACTS" | sed -n 3p)"
    echo "你是：${ME:-<尚未命名>}（面板名字，給人看的，不是地址）"
    echo "角色：${ROLE_LINE:-implementer（依據：預設）}"
    if [ "$ROLE" = 'decider' ]; then
        # issues/20: the workflow role is not the domain role. Said here because
        # this is the one place every session reads on every start, and the whole
        # point of the rename is that the two stop being the same thing.
        # `issues/94`: the sentence names this repo's domain rulebook, and a
        # consumer's is called something else. Default is the line this repo
        # prints; the key is the protocol's word for it (the rulebook a session
        # reads when it needs domain rules), not `coach_file`.
        if ! DOMAIN_NOTE="$(python3 "$PROTOCOL_CORE_ROOT/tools/lib/protocol_config.py" get domain_doc_note 2>/dev/null)"; then
            echo 'protocol 設定檔無法讀取；本次開場提示改用內建安全預設值。'
            DOMAIN_NOTE=
        fi
        echo "${DOMAIN_NOTE:-decider 是工作流角色，不是領域角色。要出功率訓練的處方時才讀 COACH.md（它自己會說何時必須讀）。}"
        MINE="$("$PY" "$PROTOCOL_CORE_ROOT/tools/internal/inbox_scan.py" decider 2>/dev/null)"
        if [ -n "$MINE" ]; then
            echo "指名給 decider 的票："
            printf '%s\n' "$MINE"
        else
            echo "目前沒有指名給 decider 的票。"
        fi
    fi
    # session-workflow/issues/134: `needs_reinstall.sh` already answers whether
    # this tree is behind upstream, but nothing ever asked it -- "update" relied
    # on someone remembering to run it by hand. Silent on exit 0 (already
    # current) and exit 3 (can't tell -- no `.protocol-version` at all, which is
    # also this repo's own case since it has no upstream to fall behind, or the
    # upstream path is gone): `issues/24`, a check that still speaks when its
    # condition is satisfied gets learned as noise. Only exit 1 is worth
    # interrupting for, and it does not update anything -- it prints the one
    # line `install.sh` says to run.
    # `issues/266`: `auto_reinstall.sh` now does the asking and, when safe, the
    # installing; it prints the same "協定落後上游" lines itself (plus why it did
    # not install), and nothing at all on exit 0 / 3.
    "$PROTOCOL_CORE_ROOT/tools/auto_reinstall.sh" 2>&1
    # session-workflow/issues/138: CLAUDE.md is the one file `install.sh` never
    # touches, and the one file Claude Code auto-loads -- so a consumer's copy
    # of the daily-command table forks the day it is pasted in and nothing
    # brings it back. `rulebook_drift.py` compares each tool's own `#: usage:`
    # header against CLAUDE.md's text; same three design points as the
    # `needs_reinstall.sh` block above, same reasons: silent on exit 0 (clean)
    # and exit 3 (CLAUDE.md unreadable -- cannot happen in a real consumer, but
    # not this brief's job to say more than "can't tell" about it either), loud
    # only on exit 1, and it never edits CLAUDE.md -- that file is the
    # consumer's, same stance `install.sh` already takes.
    DRIFT_MSG="$("$PY" "$PROTOCOL_CORE_ROOT/tools/internal/rulebook_drift.py" 2>/dev/null)"
    DRIFT_STATUS=$?
    if [ "$DRIFT_STATUS" -eq 1 ]; then
        echo "規則書與工具用法不一致："
        printf '%s\n' "$DRIFT_MSG"
    fi
    # P4 (`push-lifecycle/issues/07`) removed everything that used to stand here:
    # the arming instruction, the three implementer slots, the `--prime` call, and
    # the guessed-role warning that told a decider which slot to take instead. There
    # are no slots to take and no watcher to arm -- the Stop gate reads `inbox_scan`
    # itself at the end of every turn, so a ticket reaches whoever is here without
    # anyone holding anything.
    #
    # The role branch above stays, because the *inbox* is still per role. What made
    # the warning unnecessary is that the fallback is now `decider` (gap 3 of that
    # ticket): an unnamed session resolves to the only address there is, so a guess
    # can no longer point at an inbox nobody reads.
    # issues/352: `decider_loop` running means `services.sh start` was run; when
    # it is absent this session is the interactive decider by default. Print
    # only, never start anything; any failure is "unknown" and stays silent.
    if [ -z "${CLAUDE_PUSH_TICKET:-}" ] && ! git show-ref --verify --quiet refs/heads/verified; then
        echo "trunk 驗證未啟用（沒有 verified）：先備好驗證環境，再跑 ./.protocol/tools/trunk_verify.sh --once 與 ./.protocol/tools/services.sh start"
    fi
    SVC_STATE=""
    if [ -z "${CLAUDE_PUSH_TICKET:-}" ] && [ -x "$PROTOCOL_CORE_ROOT/tools/services.sh" ]; then
        SVC_STATE="$("$PY" -c '
import sys
sys.path.insert(0, __import__("os").environ["PROTOCOL_CORE_ROOT"] + "/tools/lib")
from session_role import decider_loop_running
print("running" if decider_loop_running() else "stopped")
' 2>/dev/null || true)"
    fi
    if [ "$SVC_STATE" = "stopped" ]; then
        echo "常駐服務沒在跑（decider_loop 不在）：跑 ./.protocol/tools/services.sh start（已在跑的會跳過）"
    fi
    # issues/648: name the board while board_serve is alive. board.json is written by
    # board_serve (issues/647); one call reads it and checks the pid. Any failure is silent.
    if [ -z "${CLAUDE_PUSH_TICKET:-}" ]; then
        BOARD_URL="$("$PY" -c '
import json, os, sys
sys.path.insert(0, os.environ["PROTOCOL_CORE_ROOT"] + "/tools/lib")
from repo_scope import repo_scope_id
state = os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")
record = json.load(open(f"{state}/claude-services-{repo_scope_id(sys.argv[1])}/board.json"))
try:
    os.kill(int(record["pid"]), 0)
except PermissionError:
    pass
print(record["url"])
' "$PROTOCOL_REPO_ROOT" 2>/dev/null || true)"
        [ -z "$BOARD_URL" ] || echo "看板：$BOARD_URL"
    fi
    echo "現在在跑哪些 session（以及各自角色的依據）：./.protocol/tools/roster.py"
    echo "上工入口：.scratch/QUEUE.md 的「冷啟動接手」段（不需要讀對話紀錄）。"
    echo "收尾規則：兩段路由，而做完最後一筆改動的人不自己關票。"
    echo "  做完最後一筆改動 → Status: needs-review / Owner: decider（P4 之後只剩這一個位址）；"
    echo "  審過通過        → Status: needs-close  / Owner: decider（2026-08-09 起，關票一律由裁決端做）。"
    echo "  但 Resolution 有「只列不裁」那一節時改寫 needs-triage / Owner: decider。"
    STALE="$($PY "$PROTOCOL_CORE_ROOT/tools/push_driver.py" --list 2>/dev/null || true)"
    if [ -n "$STALE" ]; then
        echo "PUSH 擱著且尚未路由的票（只列出，不在 SessionStart 啟動）："
        printf '%s\n' "$STALE"
    else
        echo "PUSH 擱著且尚未路由的票：0（SessionStart 只掃描，不啟動）"
    fi
    # session-workflow/issues/151: a review bounce or a chain that hit
    # `MAX_CHAIN_LEGS` writes `Owner: push` with a routed `Stage:` and starts
    # nothing -- that ticket is not in the count above (its header *is*
    # routed), so a session reading "0" above could still be looking at a
    # ticket sitting idle. Same "only lists, does not start anything" stance.
    UNCLAIMED="$($PY "$PROTOCOL_CORE_ROOT/tools/push_driver.py" --list-unclaimed 2>/dev/null || true)"
    if [ -n "$UNCLAIMED" ]; then
        echo "PUSH 已路由但沒有人派下一棒（只列出，不在 SessionStart 啟動）："
        printf '%s\n' "$UNCLAIMED"
    else
        echo "PUSH 已路由但沒有人派下一棒：0"
    fi
} > /tmp/claude-session-brief.$$ 2>/dev/null

"$PY" - "/tmp/claude-session-brief.$$" <<'PYEOF' 2>/dev/null || true
import json, os, sys
path = sys.argv[1]
try:
    with open(path, encoding='utf-8') as handle:
        text = handle.read()
    os.unlink(path)
except OSError:
    sys.exit(0)
print(json.dumps({
    'hookSpecificOutput': {
        'hookEventName': 'SessionStart',
        'additionalContext': text,
    }
}, ensure_ascii=False))
PYEOF
exit 0
