#!/usr/bin/env bash
#: role: lib
# One namespacing rule, shared by `verify_lock.sh`'s `LOCK_DIR` and
# `push_one.sh`'s `STATE_DIR`. `session-workflow/issues/135` ports
# `session-workflow/issues/96` (upstream `~/20260223-FTP-trainning`, `f1ea50e`)
# across the 2026-08-16 carve-out: both defaults used to live under
# `${XDG_RUNTIME_DIR:-/tmp}` with no repo in the name, so a leg in this repo
# queued behind a `make verify` in an unrelated repo on the same machine, and
# two repos with a same-named ticket path (`.scratch/<feature>/issues/NN-*.md`)
# could collide on one `push_one.sh` lock.
#
# Only used when the caller has **not** set an override
# (`CLAUDE_VERIFY_LOCK_DIR` / `CLAUDE_PUSH_STATE_DIR`); an explicit override is
# already scoped by whoever set it and is used as-is.
#
#   repo_scope_id <repo root>   -> twelve hex characters
#
# `session-workflow/issues/172`: this used to be a second, hand-written copy of
# the same sha256-of-`--git-common-dir`'s-parent formula `tools/lib/repo_scope.py`
# also computes, and the two drifted once already (`issues/167` fixed the
# anchor here and in `board.py` but left a third Python copy, in
# `record_decider.py`, on the old formula). `repo_scope.py` is now the only
# place the hash is computed; this just shells into it, the same pattern
# `push_one.sh`'s `record_finished` and `in_flight_legs` already use for
# heavier calls. `${BASH_SOURCE[0]}` here resolves to *this* file regardless of
# which `$REPO` sourced it, so it finds `repo_scope.py` beside itself even when
# `$1` names a different tree (a worktree calling into the main tree's
# `repo_lock_scope.sh`, as the tests do).
repo_scope_id() {
    local dir py
    dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
    py="$dir/../../.venv/bin/python"
    [ -x "$py" ] || py=python3
    "$py" "$dir/repo_scope.py" "$1"
}

# `session-workflow/issues/413`: the one address of the lock integration and the
# trunk verifier yield to each other through (integration holds it shared, the
# verifier exclusive). Both sides call this; neither spells the path itself.
#
#   integration_yield_lock <repo root>   -> path of yield.lock (dir not created)
integration_yield_lock() {
    printf '%s/claude-integration-yield-%s/yield.lock\n' \
        "${XDG_RUNTIME_DIR:-/tmp}" "$(repo_scope_id "$1")"
}

# `issues/417`: integrations queue before taking the shared yield lock.
#   integration_queue_lock <repo root> -> path of queue.lock (dir not created)
integration_queue_lock() {
    printf '%s/claude-integration-queue-%s/queue.lock\n' \
        "${XDG_RUNTIME_DIR:-/tmp}" "$(repo_scope_id "$1")"
}

# The gate and its watcher read the same run-scoped append-only record.
push_run_record_path() {  # <state directory> <run (or legacy ticket-stage key)>
    printf '%s/%s.record\n' "$1" "$(printf '%s' "$2" | tr '/.' '--')"
}
