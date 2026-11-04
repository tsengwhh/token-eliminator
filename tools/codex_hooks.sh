#!/usr/bin/env bash
#: role: lib
# Shared Codex hook registration for PUSH legs and decider turns.
CODEX_HOOKS_JSON="$(cat <<'EOF'
{"hooks":{"PreToolUse":[{"matcher":"^Bash$","hooks":[{"type":"command","command":"bash tools/kill_guard.sh","timeout":10},{"type":"command","command":"bash tools/pipeline_guard.sh","timeout":10}]}],"Stop":[{"hooks":[{"type":"command","command":"bash tools/codex_stop_dispatch.sh","timeout":15}]}]}}
EOF
)"

write_codex_hooks_json() {
    local dir="$REPO/.codex" file="$REPO/.codex/hooks.json" tmp
    local prefix='[decider-turn]' stop_gate='stop_gate.sh'
    if [ -n "${CLAUDE_PUSH_TICKET:-}" ]; then
        prefix='[push]'
        stop_gate='push_stop_gate.sh'
    fi
    tmp="$file.tmp.$$"
    if mkdir -p "$dir" 2>/dev/null &&
       printf '%s\n' "$CODEX_HOOKS_JSON" > "$tmp" 2>/dev/null &&
       mv "$tmp" "$file" 2>/dev/null; then
        # `session-workflow/issues/262`: a consumer's `.gitignore` does not
        # know this file (the protocol repo's own does), so untracked it is
        # `?? .codex/` -- the main-tree-dirty predicate of `push_stop_gate.sh`.
        # `info/exclude` is per-clone, so no consumer file changes.
        local exclude
        exclude="$(git -C "$REPO" rev-parse --git-path info/exclude 2>/dev/null)"
        case "$exclude" in /*) ;; ?*) exclude="$REPO/$exclude" ;; esac
        if [ -n "$exclude" ] && ! grep -qxF '.codex/' "$exclude" 2>/dev/null; then
            mkdir -p "$(dirname "$exclude")" 2>/dev/null &&
                printf '.codex/\n' >> "$exclude" 2>/dev/null || true
        fi
        printf '%s codex 閘門：已寫入 %s（PreToolUse: kill_guard.sh, pipeline_guard.sh；Stop: codex_stop_dispatch.sh → %s）\n' \
            "$prefix" "$file" "$stop_gate" >&2
        return 0
    fi
    rm -f "$tmp" 2>/dev/null || true
    printf '%s codex 閘門：無法寫入 %s，這一棒沒有閘門\n' "$prefix" "$file" >&2
    return 1
}
