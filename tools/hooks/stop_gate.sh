#!/usr/bin/env bash
source "$(dirname "${BASH_SOURCE[0]}")/../lib/protocol_roots.sh"
#: role: hook
# Stop hook: refuse to end the turn while someone's inbox holds live work --
# a ruling the decider owes, or a ticket an implementer is still holding.
#
# Why this exists rather than another line in a document: the rule "rule it in
# the same turn, do not report that you have not" was written on 2026-08-07 and
# broken twice within twenty minutes by the session that wrote it, both times
# caught by the user. A rule about one's own behaviour is the weakest form of
# enforcement in this repo -- weaker than a test, weaker than a lock, weaker than
# a boundary that makes the wrong thing impossible. This is the mechanical
# version: the turn does not end while something is waiting on a ruling.
#
# Deliberately narrow, because a Stop hook that blocks wrongly is worse than no
# hook. What "narrow" means changed on 2026-08-08 (session-workflow/issues/18):
# it used to mean "only the decider", it now means "only inboxes this session
# actually holds". Still narrow, but along a different axis -- read the second
# bullet before assuming this half only concerns the decider.
#   * `needs-triage` / `needs-review` / `needs-close` owned by the decider.
#     All three mean "someone is parked waiting for you", which is never a
#     legitimate way to end a turn.
#
#     `needs-close` joined them on 2026-08-09 (issues/55). It is what a reviewer
#     writes instead of closing the ticket themselves, and the whole reason the
#     user asked for it is that the decider was not learning when work finished
#     -- which is exactly what happens if their turn can end with the news still
#     sitting in the inbox. So of the four states this one is the least
#     optional, not a formality.
#   * `ready-for-agent`, but only when `Owner:` is a slot this session holds
#     (derived in roster.slots_held_here(); the `decider` slot is skipped here).
#
#     Until 2026-08-08 this was excluded outright, and the reason given was "an
#     implementer working across several turns is normal". That was true and is
#     kept here on purpose, because what matters is *why it stopped being
#     enough*: every legitimate way to stop already moves the header off this
#     state -- a gap to be ruled becomes needs-triage/decider, finished work
#     becomes needs-review/<the next slot>, a review that passed becomes
#     needs-close/decider, the user's call becomes ready-for-human. So
#     `ready-for-agent` still addressed to a slot you are holding means "this
#     work is mine and it is live", and the protocol has no name for ending a
#     turn there. The gate enforces a rule that already existed; it does not add
#     one.
#
#     The exclusion also made this whole half dead code for implementers: it
#     addressed inboxes by panel name, while tickets have been addressed to
#     `implementer-N` since issues/11, so nothing ever matched. The decider only
#     escaped because its panel name happens to equal the role string.
#   * `ready-for-human` is excluded by construction (inbox_scan never routes it),
#     which is exactly the escape hatch for "this one is the user's call".
#   * Blocks at most once per ticket per turn, read from `stop_hook_active` in
#     the payload. A ticket that genuinely cannot be resolved this turn cannot
#     trap the session in a loop, while a second different ticket still gets a
#     signal. The seen set is keyed by session and lives in the runtime state
#     directory (session-workflow/issues/59).
set -uo pipefail
cd "$PROTOCOL_REPO_ROOT" || exit 0
PY=.venv/bin/python
[ -x "$PY" ] || PY=python3

# `session-workflow/issues/206`: a leg that never reached `integrate.sh`
# (killed, review-bounced, chain-capped) left nothing to sweep its worktree
# -- the trigger both times was the user pointing at the pile. Runs before
# any inbox is read, unconditionally of role: disk cleanup has nothing to do
# with whose ticket is checked below, and `.claude/settings.json`'s Stop
# entry has no matcher, so this already fires for every session including a
# live PUSH leg's own.
#
# A non-zero exit here (git refused to remove something) is still worth a
# human's attention, so the output goes to stderr rather than nowhere -- but
# never into PENDING/MISSING/UNCOMMITTED, and never onto stdout, which is
# reserved for this hook's own JSON control response and is otherwise empty
# on a turn with nothing pending. `SWEEP_RC` is read only to decide whether
# there is anything to print; it must never gate the block decision below,
# because "sweep left something for a human to look at" and "this turn must
# not end" are different claims -- the ticket says as much: a cleanup tool
# that can block the turn is one turn away from being disabled outright.
if [ -f "$PROTOCOL_CORE_ROOT/tools/internal/sweep_worktrees.sh" ]; then
    SWEEP_OUT="$(bash "$PROTOCOL_CORE_ROOT/tools/internal/sweep_worktrees.sh" 2>&1)"
    SWEEP_RC=$?
    [ "$SWEEP_RC" -eq 0 ] || printf '%s\n' "$SWEEP_OUT" >&2
fi

# `session-workflow/issues/213`: spent PUSH-leg transcripts pile up in the
# panel (509 of 644 sessions measured 2026-08-30, 79%, 331 MB), deletable
# before this only one at a time by hand. Same shape as the sweep block
# above -- fire-and-forget, non-zero only printed to stderr, never gates the
# turn -- and the same `[ -f ... ]` guard so a minimal fixture tree without
# the tool is unaffected.
#
# Throttled to once a day via a stamp file rather than cron/systemd/a
# background process: the predicate is "decider is in a turn", not "a clock
# fired", and the stamp lives under `XDG_RUNTIME_DIR` on purpose -- a reboot
# clears it, which is fine, the next stop just runs it again.
PRUNE_STAMP="${XDG_RUNTIME_DIR:-/tmp}/claude-push-one/prune.stamp"
if [ -f "$PROTOCOL_CORE_ROOT/tools/prune_push_sessions.sh" ] \
   && ! find "$PRUNE_STAMP" -mmin -1440 2>/dev/null | grep -q .; then
    PRUNE_OUT="$(bash "$PROTOCOL_CORE_ROOT/tools/prune_push_sessions.sh" --apply --older-than 7 2>&1)"
    PRUNE_RC=$?
    [ "$PRUNE_RC" -eq 0 ] || printf '%s\n' "$PRUNE_OUT" >&2
    mkdir -p "$(dirname "$PRUNE_STAMP")" && touch "$PRUNE_STAMP"
fi

# `session-workflow/issues/266`: a consumer brings its own protocol up to date
# when that is safe (`auto_reinstall.sh` decides). Same fire-and-forget shape as
# the prune block above: its exit code never gates the turn, and the stamp
# throttles it to once per 30 minutes (hardcoded on purpose).
# `issues/572`: one stamp per repo. A machine-wide stamp let the protocol repo's own stops
# (frequent) silence every consumer's auto-reinstall for 30 minutes.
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
# issues/57. `stop_hook_active` is true exactly when this stop is the
# continuation of one this hook already blocked, which is the precise form of
# what the marker file was approximating. Measured 2026-08-09 rather than
# assumed -- the comment above used to assert the field was not promised, and
# that assertion was holding up the whole marker design. The Stop payload
# carries: session_id, transcript_path, cwd, prompt_id, permission_mode, effort,
# hook_event_name, stop_hook_active, last_assistant_message, background_tasks,
# session_crons.
#
# Absent reads as false, and false blocks. That is the ruling's "when you cannot
# tell, block": the two directions are not symmetric -- an extra block is noise,
# a silent pass is the failure this ticket exists for, and it went unnoticed for
# 18 minutes tonight while three tickets came back.
STOP_HOOK_ACTIVE="$(printf '%s' "$PAYLOAD" | "$PY" -c \
    'import json,sys; print("1" if (json.load(sys.stdin) or {}).get("stop_hook_active") else "0")' 2>/dev/null)"
[ "$STOP_HOOK_ACTIVE" = 1 ] || STOP_HOOK_ACTIVE=0

# Whose inbox to check: this session's own panel name, plus the decider role when
# this session *is* the decider.
#
# The first version keyed on holding the inbox lock, which was exactly backwards:
# the watcher exits when it fires, so the lock is free precisely when something is
# waiting -- the gate switched itself off at the only moment it mattered. Caught
# by testing it rather than by reading it, and it is the same defect shape as
# every guard fixed today: the boundary did not match the cause.
#
# Whether this session *is* the decider is asked of `session_role.py`, the one
# place that answers it (issues/22). This file used to answer it itself, with an
# equality test against the panel name, while the real resolution is
# env -> substring -> default: `裁決端`, `Decider-2` and `SESSION_ROLE=decider`
# all missed, and missing did not mean "no decider tickets" -- it switched off
# the ticket report below while the gate still exited 0. The fix is to delete the
# decision, not to correct it; a substring test here would just be a third copy
# of the same logic. (P4 deleted the watcher half of that sentence with the
# watcher; what remains is the report.)
# `session-workflow/issues/230`: re-run the first-come claim every stop, not
# only at session start. A `--resume` relaunch started two `claude` processes;
# the short-lived one claimed `decider.pid` and died, and nothing re-claimed it
# -- so the survivor was told it was an implementer, and a later session could
# have become a second decider. `claim_decider` already does the right thing
# (live other holder -> no write; dead or absent -> write self; PUSH leg or an
# explicit implementer -> no-op); this only stops running it just once.
"$PY" "$PROTOCOL_CORE_ROOT/tools/lib/session_role.py" --claim-decider >/dev/null 2>&1 || true
MY_ROLE="$("$PY" "$PROTOCOL_CORE_ROOT/tools/lib/session_role.py" --role-only 2>/dev/null)"
INBOXES=()
[ "$MY_ROLE" = "$ROLE" ] && INBOXES+=("$ROLE")

# P4 (`push-lifecycle/issues/07`) removed the other two sources this list used to
# have: the panel name (from `list_claude_sessions.py --me`) and the slots held
# here (from `roster.py --my-slots`). One address is left, so role resolution is
# the only question -- and its fallback is now `decider` for exactly this reason
# (gap 3 of that ticket): a session that resolved to anything else would take the
# pass-through below and never hear about a ticket addressed to `decider`, **with
# no signal at all**.
#
# So an empty list here means the session declared a role that is not an address
# -- a panel called `Implementer`, or `SESSION_ROLE=implementer`. That is inert
# rather than broken, and the gate has nothing to say about it.
if [ ${#INBOXES[@]} -eq 0 ]; then
    exit 0
fi

PENDING=""
for inbox in "${INBOXES[@]:-}"; do
    [ -n "$inbox" ] || continue
    hit="$("$PY" "$PROTOCOL_CORE_ROOT/tools/internal/inbox_scan.py" "$inbox" 2>/dev/null | grep -E 'Status: (needs-triage|needs-review|needs-close)' || true)"
    [ -n "$hit" ] && PENDING="${PENDING}${hit}"$'\n'
done

# Dedupe: when this session IS the decider, its panel name and the role string
# both match the same tickets.
PENDING="$(printf '%s' "$PENDING" | sed '/^$/d' | sort -u)"

# `session-workflow/issues/116`: a ticket whose PUSH stage is still writing does
# not belong in `PENDING` -- its next commit will route the header itself, and
# blocking on it here just repeats the same reminder while the run is mid-way
# through doing exactly what the reminder is asking for. `board.py
# --in-flight-tickets` asks the same lock `push_runs()` already asks
# (`session-workflow/issues/75`'s ruling against a second, divergent probe of
# the same state), never a second one written here.
#
# Filtered **before** `stop_gate_turn.py` sees the rows, and that order is the
# point, not an implementation detail: that helper marks every row it reads as
# `seen` for this turn (its own `_read`/`for row in rows` loop), so a row
# filtered out here can still be reported once the run ends and the ticket's
# header changes on the next turn. Filtered after, `seen` would already have
# swallowed it and no later turn would ever hear about it again.
#
# An empty `IN_FLIGHT` is deliberately ambiguous between "nothing is in flight"
# and "board.py could not tell" (`push_runs()` returns `None` on an unreadable
# state directory, and the CLI exits 2 with no stdout for exactly that reason)
# -- both take the same action here, which is to filter nothing. The direction
# for "cannot tell" is the same one this whole gate already picked: block.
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

# The Telegram poller's missing-watcher check **survives P4**, and the reason is
# the incident this block was written for: on 2026-08-08 the poller fired at 00:07
# and was never re-armed, so two questions asked from the road at 11:33 were not
# seen until 13:56 -- the channel failed at the one moment it was for.
#
# That has nothing to do with slots or inboxes. It guards a channel to the user,
# and P4's deletion list swept it up only because it shared a loop with
# `inbox_watch.sh $ROLE`. The inbox half is gone with the watcher; this half is
# not (`push-lifecycle/issues/07`, gap 10 -- found by the user asking whether P4
# touches Telegram, on their way out the door).
#
# `watcher_standdown.py` survives with it: a check with no way to declare it down
# on purpose is a check people learn to ignore (`session-workflow/issues/24`).
MISSING=""
# The predicate is **"is this channel configured in this tree"**, not "is a poller
# running on this machine". `.env.notify` is what `notify.sh` reads, so a tree
# without it has no channel to lose -- which is every fixture tree, and asking
# them about a poller made the gate block on trees whose subject is something
# else entirely (measured while writing this: four unrelated files went red).
if [ -f .env.notify ] \
   && ! "$PY" "$PROTOCOL_CORE_ROOT/tools/internal/watcher_standdown.py" --is-down telegram_watch.sh >/dev/null 2>&1; then
    TG_LOCK="${XDG_RUNTIME_DIR:-/tmp}/claude-telegram-watch.lock"
    # `flock -n … true` succeeds when it *can* take the lock, i.e. when nobody is
    # holding it. Asking the lock rather than `ps` is `session-workflow/issues/29`:
    # a process list matches the very command that is asking.
    if [ ! -e "$TG_LOCK" ] || flock -n "$TG_LOCK" true 2>/dev/null; then
        MISSING="  ./.protocol/tools/services.sh start    （telegram）"$'\n'
    fi
fi

# `session-workflow/issues/225`: the post-merge verifier, same shape as the
# Telegram check above. Once `integrate.sh --post-merge` is the default path
# (`issues/224`), `trunk_verify.sh --watch` is the only thing running the full
# suite, and it dies with its session or its `--for` cap -- nothing re-armed it.
# Predicate: this repo has a `verified` ref (the first `trunk_verify.sh` run
# creates it -- the opt-in, like `.env.notify`). Decider only, and that needs
# no check here: a non-decider already took the `exit 0` above (empty
# `INBOXES`). One verifier per repo; asking every implementer would only make
# them race for its lock.
# `issues/253`: only while `verified` lags master. A verifier that has caught up
# just polls, which on a remote console reads as a hung task (a user stopped one
# after 40 minutes) -- and re-asking for it made the next stop block again.
# `trunk_verify.sh` itself pins the trunk as `master`, so this does too.
if git rev-parse -q --verify refs/heads/verified >/dev/null 2>&1 \
   && [ "$(git rev-parse refs/heads/verified 2>/dev/null)" != "$(git rev-parse -q --verify refs/heads/master 2>/dev/null)" ] \
   && [ -f "$PROTOCOL_CORE_ROOT/tools/lib/repo_lock_scope.sh" ] \
   && ! "$PY" "$PROTOCOL_CORE_ROOT/tools/internal/watcher_standdown.py" --is-down trunk_verify.sh >/dev/null 2>&1; then
    # shellcheck source=./repo_lock_scope.sh
    source "$PROTOCOL_CORE_ROOT/tools/lib/repo_lock_scope.sh"
    TV_REPO="$(dirname "$(git rev-parse --path-format=absolute --git-common-dir 2>/dev/null)")"
    TV_LOCK="${XDG_RUNTIME_DIR:-/tmp}/claude-trunk-verify-$(repo_scope_id "$TV_REPO" 2>/dev/null)/trunk.lock"
    if [ ! -e "$TV_LOCK" ] || flock -n "$TV_LOCK" true 2>/dev/null; then
        MISSING="$MISSING  ./.protocol/tools/services.sh start    （trunk_verify：合併後驗證者：沒有它，全套測試沒有人跑）"$'\n'
    fi
fi

# `session-workflow/issues/234`: the auto-dispatcher check. Decider only, and that
# needs no check here: a non-decider already took the `exit 0` above (empty
# `INBOXES`). One dispatcher per repo; only the decider should launch it.
# Predicate: there is a ready-for-agent + Owner: push ticket, and the dispatcher
# lock is not held by anyone.
if [ "$MY_ROLE" = "decider" ] \
   && [ -f "$PROTOCOL_CORE_ROOT/tools/push_driver.py" ] \
   && ! "$PY" "$PROTOCOL_CORE_ROOT/tools/internal/watcher_standdown.py" --is-down push_driver.py >/dev/null 2>&1; then
    # exit 0 = a ready Owner: push ticket exists and nobody holds the lock
    if "$PY" "$PROTOCOL_CORE_ROOT/tools/push_driver.py" --needs-watcher >/dev/null 2>&1; then
        # There are ready tickets and no dispatcher is running
        MISSING="$MISSING  ./.protocol/tools/services.sh start    （push_driver：自動派工器：沒有它，ready 票沒人派）"$'\n'
    fi
fi

# `session-workflow/issues/269`: legs the dispatcher starts are not this session's
# background tasks, so nothing wakes the decider when one hands a ticket back.
# Ask for `inbox_wait.py` while legs are in flight (or the dispatcher is up) and
# nobody holds its lock. Anything but a clean "none in flight" (unreadable state
# dir, import failure) counts as in flight, the blocking direction.
# Headless turns handle one event and exit; decider_loop starts the next turn,
# so they do not need a watcher to wake this session.
if [ "$MY_ROLE" = "decider" ] \
   && [ -z "${DECIDER_TURN:-}" ] \
   && [ -f "$PROTOCOL_CORE_ROOT/tools/inbox_wait.py" ] \
   && ! "$PY" "$PROTOCOL_CORE_ROOT/tools/internal/watcher_standdown.py" --is-down inbox_wait.py >/dev/null 2>&1; then
    IW_FLYING=""
    # `--in-flight-tickets` hides a lock with no record yet; ask `push_runs()` directly.
    IW_OUT="$("$PY" -c 'import sys; sys.path.insert(0, __import__("os").environ["PROTOCOL_CORE_ROOT"] + "/tools/lib"); import board_model as b; r = b.push_runs(); sys.exit(2 if r is None else 0 if any(x.in_flight for x in r) else 1)' 2>/dev/null)" && IW_RC=0 || IW_RC=$?
    if [ "$IW_RC" -ne 1 ]; then
        IW_FLYING=1
    elif [ -f "$PROTOCOL_CORE_ROOT/tools/push_driver.py" ]; then
        PD_LOCK="$("$PY" -c 'import sys; sys.path.insert(0, __import__("os").environ["PROTOCOL_CORE_ROOT"] + "/tools"); import push_driver; print(push_driver.watcher_lock_path())' 2>/dev/null || true)"
        if [ -n "$PD_LOCK" ] && [ -e "$PD_LOCK" ] && ! flock -n "$PD_LOCK" true 2>/dev/null; then
            IW_FLYING=1
        fi
    fi
    IW_LOCK="${XDG_RUNTIME_DIR:-/tmp}/claude-inbox-wait.lock"
    if [ -n "$IW_FLYING" ] && { [ ! -e "$IW_LOCK" ] || flock -n "$IW_LOCK" true 2>/dev/null; }; then
        MISSING="$MISSING  ./.protocol/tools/inbox_wait.py    （收件匣喚醒：棒交回 decider 時叫醒這個 session）"$'\n'
    fi
fi

# `session-workflow/issues/229`: a red trunk reached the phone (`notify.sh`)
# and nothing else -- the consumer's decider closed two tickets and dispatched
# two legs on a red master for 25 minutes. The `red` file is what
# `trunk_verify.sh` writes and deletes on the next green; this only reads it.
# Blocks once per turn (see the continuation check below), not every stop:
# waiting for the fix's own verification can take a whole verify run.
TRUNK_RED=""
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
    fi
fi

# `stop_hook_active` marks a continuation, not a whole-turn ticket set. Keep
# the same loop guard for a ticket already reported, but let a different ticket
# through in the same continuation. `stop_gate_turn.py` derives the session key
# from `roster.session_pid()` so Claude and Codex use the same identity rule.
# One kind of row now: `mine` meant "addressed to a slot I hold and still live",
# and P4 deleted the slots. The prefix stays so `stop_gate_turn.py` keeps its
# format (it survives P4 -- it dedupes tickets per turn, which has nothing to do
# with watchers, and deleting it would reopen `session-workflow/issues/57`).
TICKET_ROWS="$(printf '%s\n' "$PENDING" | sed '/^$/d' | sed 's/^/pending\t/' | sed '/^$/d')"
TURN_ARGS=()
[ "$STOP_HOOK_ACTIVE" = 1 ] && TURN_ARGS+=(--active)
TURN_TRACKING=0
if [ -f "$PROTOCOL_CORE_ROOT/tools/internal/stop_gate_turn.py" ] \
    && NEW_TICKETS="$({ printf '%s\n' "$TICKET_ROWS"; } | \
        "$PY" "$PROTOCOL_CORE_ROOT/tools/internal/stop_gate_turn.py" "${TURN_ARGS[@]}" 2>/dev/null)"; then
    TURN_TRACKING=1
else
    # Two ways to get here, and they take the same exit for the same reason.
    #
    # Minimal fixture trees from older protocol tests predate this helper; and
    # the helper itself can fail -- its state directory is derived from the
    # environment, so an unwritable one raises and it exits non-zero with no
    # stdout at all. Without this fallback that empty stdout *is* the answer:
    # every ticket is dropped and the gate goes silent on a first turn, which is
    # the exact defect this ticket was opened for. The helper is the only thing
    # that can tell a new ticket from an already-reported one, so when it cannot
    # run we cannot tell -- and the direction for "cannot tell" is to block
    # (issues/57 third point, issues/59). Keeping the rows and clearing
    # `TURN_TRACKING` is the original one-shot behaviour: a first turn blocks,
    # and a continuation stays silent as it did before this helper existed.
    NEW_TICKETS="$TICKET_ROWS"
fi
PENDING="$(printf '%s\n' "$NEW_TICKETS" | sed -n 's/^pending\t//p')"

# issues/50, the writing end. `inbox_scan.py` now answers from the transport
# branch, so an edit that was saved and not committed reaches nobody -- correct,
# and precisely why something has to say so to the person who made it.
# `check_queue.py` prints that warning already and nothing runs it automatically;
# this is the automatic part. It asks git rather than re-deriving anything.
UNCOMMITTED="$("$PY" "$PROTOCOL_CORE_ROOT/tools/lib/protocol_ref.py" --uncommitted 2>/dev/null)"
UNCOMMITTED="$(printf '%s' "$UNCOMMITTED" | sed '/^$/d')"

[ -n "$PENDING" ] || [ -n "$MISSING" ] || [ -n "$UNCOMMITTED" ] || [ -n "$TRUNK_RED" ] || exit 0

if [ "$STOP_HOOK_ACTIVE" = 1 ] && {
    [ "$TURN_TRACKING" = 0 ] || { [ -z "$PENDING" ] && [ -z "$MISSING" ]; }
}; then
    # This stop is the continuation of one already blocked. Say nothing and let
    # the session stop; the ticket stays in QUEUE.md, which is the mechanism,
    # and this was only the reminder.
    #
    # It replaces a marker file at `/tmp/claude-stop-gate.<session_id>`
    # (issues/57). That file was keyed to the session rather than the turn and
    # was consumed by the *next* run that would have blocked -- a turn with
    # nothing to say exited above and never touched it -- so the gate alternated
    # between blocking and silence while the ticket sat unchanged. Nothing is
    # written to /tmp any more, and `session_id` is not read at all: payloads
    # without one used to share a single `unknown` marker, and
    # `.claude/settings.json` pipes a literal `{}` in on every stop, so that
    # sharing was continuous rather than rare.
    exit 0
fi

# Past the continuation check, so this only counts turns with a new ticket the
# gate actually blocked -- a continuation with only already-seen tickets falls
# through above and is not a firing (session-workflow/issues/13). Both codes can
# appear for the same block.
REASON=".protocol/tools/hooks/stop_gate.sh："
if [ -n "$TRUNK_RED" ]; then
    "$PY" "$PROTOCOL_CORE_ROOT/tools/lib/rule_hit.py" stop_gate.sh trunk-red 2>/dev/null || true
    REASON="$REASON
**trunk 紅了**（\`trunk_verify.sh\` 二分出的第一個紅 commit）：
$TRUNK_RED
先開票指名它、修好或 revert（.protocol/docs/agents/integration.md〈master 紅了〉）。
**綠之前不要關票、不要派棒**——那些都建立在一個沒驗過的 master 上。"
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
