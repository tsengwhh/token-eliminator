#!/usr/bin/env bash
#: role: lib
repo_scope_id() {
    local dir py
    dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
    py="$dir/../../.venv/bin/python"
    [ -x "$py" ] || py=python3
    "$py" -S "$dir/repo_scope.py" "$1"
}

integration_yield_lock() {
    printf '%s/claude-integration-yield-%s/yield.lock\n' \
        "${XDG_RUNTIME_DIR:-/tmp}" "$(repo_scope_id "$1")"
}

integration_queue_lock() {
    printf '%s/claude-integration-queue-%s/queue.lock\n' \
        "${XDG_RUNTIME_DIR:-/tmp}" "$(repo_scope_id "$1")"
}

push_run_record_path() {  # <state directory> <run (or legacy ticket-stage key)>
    printf '%s/%s.record\n' "$1" "$(printf '%s' "$2" | tr '/.' '--')"
}
