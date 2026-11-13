#!/usr/bin/env bash
source "$(dirname "${BASH_SOURCE[0]}")/../lib/protocol_roots.sh"
#: role: internal
# One `make verify` at a time, and the lock reaches past it to the `--ff-only`.
# `session-workflow/issues/77`.
#
#   verify_lock.sh <command> [args...]
#
# Runs the command holding a named lock; waits, visibly, if somebody else has it.
#
# ## Why serialise, when the obvious cost is queueing
#
# Because integration is already serial: `--ff-only` lets exactly one branch
# through at a time, so **verify runs that overlap get invalidated by the merges
# that follow them**. Four implementers starting five seconds apart do not cost
# four verifies, they cost a rerun chain -- the user's arithmetic, and it is
# right:
#
#     serial (this lock)   4 verifies, ~204s each          ~816s
#     concurrent (before)  4 + 3 + 2 + 1 = up to 10 runs, and the reruns still
#                          wait for the merge ahead of them  ~840s and climbing
#
# So serialising wins on wall clock, on total compute, and on memory at once,
# which is rare enough to be worth writing down.
#
# **Contention is not the argument.** Measured: a solo `make verify` is 204s and
# one under contention (another pytest plus six live sessions) is 176s. The CPUs
# were never the problem; the rerun chain is, and that is insensitive to how well
# the machines share.
#
# ## The lock spans the merge, and that is the design
#
#     lock only verify   A verifies, releases, B starts verifying, *then* A merges
#                        -> B is already stale. The chain is back.
#     lock through merge B starts only after A's `--ff-only`, so B begins on a
#                        master nobody is about to move.
#
# Same reasoning `needs_reverify.sh --integrate` already carries one level down:
# it does the decision, the merge and the `--ff-only` in one run because the race
# was lost in the 30-60 seconds between reading an answer and typing the next
# command. This is that argument applied to the pair (verify, integrate).
#
# ## N is a constant and it is 1
#
# Not a counting semaphore: N=1 is a mutex and its correctness is obvious, while
# N=2 needs one lock file per slot plus "which one did I get" -- and it would
# halve the rerun chain rather than remove it (two concurrent verifies still make
# one of them stale). N=2 is not a compromise here, it is a smaller version of
# the bug.

set -uo pipefail

#: How many verifies may run at once. See the header: 2 is not a middle ground.
VERIFY_LOCK_N=1

# The default lock dir is scoped by repo root (`session-workflow/issues/135`,
# porting `issues/96`): without this, `${XDG_RUNTIME_DIR:-/tmp}/claude-verify-lock`
# was one path per *machine*, so a leg in this repo could queue behind an
# unrelated repo's `make verify` on the same machine. An explicit
# `CLAUDE_VERIFY_LOCK_DIR` is scoped by whoever set it and is used as-is,
# unchanged from before.
if [ -n "${CLAUDE_VERIFY_LOCK_DIR:-}" ]; then
    LOCK_DIR="$CLAUDE_VERIFY_LOCK_DIR/claude-verify-lock"
else
    REPO="$PROTOCOL_REPO_ROOT"
    # shellcheck source=./repo_lock_scope.sh
    source "$PROTOCOL_CORE_ROOT/tools/lib/repo_lock_scope.sh"
    LOCK_DIR="${XDG_RUNTIME_DIR:-/tmp}/claude-verify-lock-$(repo_scope_id "$REPO")"
fi
LOCK="$LOCK_DIR/verify.lock"
#: Seconds between "still waiting" lines. Short enough that a wait never looks
#: like a hang, long enough that a three-minute wait is not a wall of text.
NOTICE_EVERY=15

[ "$#" -ge 1 ] || { printf '用法：%s <指令> [參數...]\n' "$0" >&2; exit 2; }

# Re-entry passes straight through instead of waiting, or a `make verify` started
# from inside a verify would deadlock against itself. Nothing does that today --
# and "nothing does that today" is a fact about today, not a guarantee, which is
# why `test_a_nested_verify_does_not_deadlock` exists.
if [ -n "${CLAUDE_VERIFY_LOCK_HELD:-}" ]; then
    exec "$@"
fi

if ! mkdir -p "$LOCK_DIR" 2>/dev/null; then
    # The same failure `session-workflow/issues/75` is about: say which thing
    # broke rather than inventing a verdict. Refusing to run verify because a
    # lock directory is missing would be worse than the contention it prevents.
    printf '[verify lock] 建不出鎖目錄 %s——不擋你，直接跑。\n' "$LOCK_DIR" >&2
    exec "$@"
fi

# `>>`, not `>`: opening with `>` truncates immediately, so a waiter wiped the
# holder's pid *before* reading it and every queue message said
# `持有者 未知`. Seen in production the first time this lock queued anything
# (`push-lifecycle/issues/03`). Appending opens without truncating; the pid
# line below still overwrites, and by then we hold the lock.
exec 9>>"$LOCK" || { printf '[verify lock] 開不了鎖檔 %s——不擋你，直接跑。\n' "$LOCK" >&2; exec "$@"; }

holder() {  # whoever is inside, for the waiting line
    local pid
    pid="$(cat "$LOCK" 2>/dev/null | head -1 | tr -cd '0-9')"
    [ -n "$pid" ] && printf 'pid %s' "$pid" || printf '未知'
}

#: Diagnosis, not mechanism (`session-workflow/issues/91`, item four). It stops
#: nothing and gates nothing: it leaves behind how long this run stood in the
#: queue, so that "it died while queueing" and "it died while working" stop being
#: the same trace. `push_one.sh`'s `record_finished` sums this into the run's
#: `.record`; a session that is not a PUSH leg writes nothing at all.
#:
#: One line per wait rather than a running total, because a session can queue
#: more than once and adding is the reader's job, not a lock's.
record_verify_wait() {  # <seconds>
    [ -n "${CLAUDE_PUSH_RUN:-}" ] || return 0
    local dir slug
    if [ -n "${CLAUDE_PUSH_STATE_DIR:-}" ]; then
        dir="$CLAUDE_PUSH_STATE_DIR"
    else
        # Same repo-scoping as `push_one.sh`'s own default (`issues/135`,
        # porting `issues/96`); this branch only runs when a PUSH leg's env
        # did not carry `CLAUDE_PUSH_STATE_DIR` through to `make verify`,
        # which does not happen today but should still land in the same
        # directory if it did.
        local repo
        repo="$PROTOCOL_REPO_ROOT"
        # shellcheck source=./repo_lock_scope.sh
        source "$PROTOCOL_CORE_ROOT/tools/lib/repo_lock_scope.sh"
        dir="${XDG_RUNTIME_DIR:-/tmp}/claude-push-one-$(repo_scope_id "$repo")"
    fi
    mkdir -p "$dir" 2>/dev/null || return 0
    slug="$(printf '%s' "$CLAUDE_PUSH_RUN" | tr '/.' '--')"
    printf '%s\n' "$1" >> "$dir/$slug.verifywait" 2>/dev/null || true
}

#: The other half of `record_verify_wait`'s docstring ("a session that is not
#: a PUSH leg writes nothing at all") -- `session-workflow/issues/185`: a
#: decider running `make verify` by hand from the main tree or a worktree left
#: no trace anywhere, so `legs.tsv`'s `verify_wait` column could say how long
#: PUSH legs queued but never who else was holding the lock while they did.
#: `verify_lock.sh` is the one place both a PUSH leg's `make verify` and a
#: decider's own direct call are forced through, so this is where the second
#: half gets recorded -- not `push_one.sh`, which never runs for the decider
#: case at all.
#:
#: Guarded on `CLAUDE_PUSH_RUN` being *unset*, the mirror of
#: `record_verify_wait`'s guard: a PUSH leg's own `wall=`/`verify_wait=` already
#: reach `legs.tsv` via `push_one.sh`'s `record_finished` once the whole leg
#: ends, and a second `stage=verify` line for the same call here would double
#: whatever sums `legs.tsv` by `wall=` (`board.py`'s `verify_wait_pct()`).
#:
#: Written straight to the persistent file, not the tmpfs state dir
#: (`record_verify_wait`'s target): a decider session has no `.record` file to
#: fold this into (`session-workflow/issues/160`, `record_decider.py`'s same
#: reasoning), so there is nothing to sum it into later -- one line per call is
#: the whole record.
record_decider_verify() {  # record_decider_verify <exit code> <wall seconds>
    [ -z "${CLAUDE_PUSH_RUN:-}" ] || return 0
    local legs_tsv repo
    # `$REPO` is a *conditional* global (only the `CLAUDE_VERIFY_LOCK_DIR`-unset
    # branch above sets it, same fact `record_verify_wait` above already works
    # around with its own `local repo`) -- deriving it fresh here, rather than
    # reading the global, is what keeps this function correct regardless of
    # which branch of that `if` this call went through.
    repo="$PROTOCOL_REPO_ROOT"
    if [ -n "${CLAUDE_PUSH_LEGS_FILE:-}" ]; then
        legs_tsv="$CLAUDE_PUSH_LEGS_FILE"
    else
        # shellcheck source=./repo_lock_scope.sh
        source "$PROTOCOL_CORE_ROOT/tools/lib/repo_lock_scope.sh"
        legs_tsv="${XDG_STATE_HOME:-$HOME/.local/state}/claude-push-one-$(repo_scope_id "$repo")/legs.tsv"
    fi
    mkdir -p "$(dirname "$legs_tsv")" 2>/dev/null || return 0
    printf '%s\t-\tverify\tfinished\trun=decider-%s\texit=%s\twall=%s\tverify_wait=%s\tagent=decider\t\treason=decider_verify\ttree=%s\n' \
        "$(date -Is)" "$$" "$1" "$2" "${WAITED:-0}" "$repo" \
        >> "$legs_tsv" 2>/dev/null || true
}

if ! flock -n 9; then
    STARTED=$(date +%s)
    # A session waiting three and a half minutes in silence is indistinguishable
    # from one that has hung, and this repo has paid for that confusion more than
    # once. `flock` is not fair either, so the elapsed figure is the only way
    # somebody being repeatedly overtaken can see it happening.
    printf '[verify lock] 有人正在跑 verify（%s），排隊等它——一次只跑一個（issues/77）。\n' \
        "$(holder)" >&2
    until flock -w "$NOTICE_EVERY" 9; do
        WAITED=$(( $(date +%s) - STARTED ))
        printf '[verify lock] 正在等 verify 鎖（已等 %s 分 %s 秒；持有者 %s）\n' \
            "$(( WAITED / 60 ))" "$(( WAITED % 60 ))" "$(holder)" >&2
    done
    WAITED=$(( $(date +%s) - STARTED ))
    printf '[verify lock] 拿到鎖，等了 %s 分 %s 秒。\n' \
        "$(( WAITED / 60 ))" "$(( WAITED % 60 ))" >&2
    record_verify_wait "$WAITED"
fi

printf '%s\n' "$$" >"$LOCK"
export CLAUDE_VERIFY_LOCK_HELD="$$"

# `9<&-`: the child must not inherit the lock fd. `push_one.sh` shipped without
# it and `fuser` printed three pids holding one lock (`issues/70`, `issues/02`);
# `inbox_watch.sh:233` carries the same fix with the same reason. A lock whose
# holder count is wrong is a lock whose release time is wrong.
STARTED_CMD=$(date +%s)
"$@" 9<&-
RC=$?
record_decider_verify "$RC" "$(( $(date +%s) - STARTED_CMD ))"
exit $RC
