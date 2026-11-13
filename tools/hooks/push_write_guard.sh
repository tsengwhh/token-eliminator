#!/usr/bin/env bash
source "$(dirname "${BASH_SOURCE[0]}")/../lib/protocol_roots.sh"
#: role: hook
# PreToolUse hook (matcher `Write|Edit|MultiEdit|NotebookEdit`): stop a PUSH leg
# from making its *first* repository write in the main tree, rather than
# catching it after the fact. `session-workflow/issues/114`.
#
# `push_stop_gate.sh` had this check, but it is a Stop hook -- it only fires
# when a turn ends, and a `Write`/`Edit` tool call never goes through `Bash`,
# so on 2026-08-17 a whole implement leg wrote straight into the main tree and
# committed to master before anything caught it. The check was right; the
# layer was wrong (`issues/98`'s Decision said the block point is "the first
# time it touches repo content", not "turn end", and the implementation had
# drifted from that). This hook is the fix: same predicate, earlier layer.
#
# The `CLAUDE_PUSH_TICKET` conjunction is kept exactly as `push_stop_gate.sh`
# has it (`push_stop_gate.sh:57`) -- no marker means this is a resident
# (decider) session, and those must keep editing the main tree freely. That is
# also why this is a *separate* PreToolUse entry rather than a rule folded into
# `kill_guard.sh`: this predicate is about which session is running, not about
# the content of the write, and mixing it into `kill_guard.sh` would make that
# file's docstring cover something it does not (same reasoning `pipeline_guard.sh`
# gives for being its own entry).
#
# Fails open: a broken guard must not stop the agent from editing files.
set -uo pipefail
# `$( cd … && pwd )`, **not a bare `cd`**, and that is the whole of
# `session-workflow/issues/122`. The hook is registered as
# `bash tools/hooks/push_write_guard.sh`, resolved against the session's project
# directory -- the main tree -- so a bare `cd` here moves this process into the
# main tree and the `git rev-parse --show-toplevel` below then answers "main
# tree" for **every** leg in **every** worktree. Measured 2026-08-18: every
# PUSH leg was denied. `push_stop_gate.sh:32` has always kept the `cd` inside
# the subshell; this is that one difference.
REPO="$(cd "$PROTOCOL_REPO_ROOT" 2>/dev/null && pwd -P)" || exit 0
[ -n "$REPO" ] || exit 0

# No marker, no check -- exit before touching stdin or forking anything, same
# order `push_stop_gate.sh` uses. This is the common case (every resident
# session, every non-PUSH tool call) and it must stay a plain env-var read.
if [ -z "${CLAUDE_PUSH_TICKET:-}" ]; then
    exit 0
fi

# Bounded read: a hook that blocks on stdin blocks every Write/Edit call this
# leg makes. The payload also carries `tool_input.file_path`
# (`session-workflow/issues/126`): cwd alone misses a leg whose cwd is a
# worktree but whose absolute `file_path` targets the main tree, so this is no
# longer "check is which tree, not what changed" -- the check now needs this.
if [ ! -t 0 ]; then
    IFS= read -r -d '' -t 2 _PAYLOAD || true
fi

source "$PROTOCOL_CORE_ROOT/tools/lib/main_tree_guard.sh"

PY_BIN="$REPO/.venv/bin/python"
[ -x "$PY_BIN" ] || PY_BIN=python3

# `NotebookEdit`'s field for the target path may not be `file_path` -- the
# lookup below is enumerated, not derived, same caveat as everywhere else in
# this repo that reads a specific JSON key. Missing/unparseable payload ->
# empty string -> `main_tree_guard_reason` falls back to the cwd check alone,
# which is fail-open, not fail-closed.
FILE_PATH=''
if [ -n "${_PAYLOAD:-}" ]; then
    FILE_PATH="$("$PY_BIN" -c '
import json, sys
try:
    data = json.loads(sys.argv[1])
except Exception:
    sys.exit(0)
fp = data.get("tool_input", {}).get("file_path", "")
if isinstance(fp, str):
    sys.stdout.write(fp)
' "$_PAYLOAD" 2>/dev/null || true)"
fi

if REASON="$(main_tree_guard_reason "$REPO" "$FILE_PATH")"; then
    "$PY_BIN" -c '
import json, sys
print(json.dumps({
    "hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": sys.argv[1],
    }
}, ensure_ascii=False))
' "$REASON"
    exit 0
fi
exit 0
