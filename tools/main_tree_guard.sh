#!/usr/bin/env bash
#: role: lib
# Shared check: is a PUSH leg about to write into the main tree?
# (`session-workflow/issues/114`)
#
# Meant to be **sourced**, not executed. Two callers need the identical
# question answered -- `push_stop_gate.sh` (Stop, sees it only after a Write/Edit
# already landed) and `push_write_guard.sh` (PreToolUse on Write|Edit|MultiEdit|
# NotebookEdit, sees it before) -- and `issues/114` is itself a case of the same
# check living in prose in two places and drifting. One function, sourced by
# both, so there is only one place to get the tree comparison wrong.
#
# `git status` cannot answer "am I in the main tree": a clean main tree and an
# untouched worktree look identical. `git rev-parse --show-toplevel` can --
# compare it against the directory holding the common git dir, which is the
# main tree even when this file is reached through an absolute path from
# another worktree.
#
# The `CLAUDE_PUSH_TICKET` conjunction lives in the caller, not here: a
# resident (decider) session has no marker and must edit the main tree freely,
# and that decision belongs next to the marker check push_stop_gate.sh already
# had (`push_stop_gate.sh:57`), not duplicated inside this file.
#
# `session-workflow/issues/126`: cwd is not the only way a write lands in the
# main tree. A leg whose cwd is a worktree can still target the main tree with
# an *absolute* `file_path` (the PreToolUse payload carries one) -- cwd alone
# never sees that. The two checks are a **disjunction**, not a replacement:
# cwd-in-main-tree still blocks on its own (`issues/114`'s already-proven
# path), and file_path-resolves-into-main-tree is a second, independent way to
# block. `.worktrees/<leg>/...` is carved out of the file_path check --
# without it every normal write from every leg lives under the main tree by
# path and the guard denies everything (`issues/122` measured exactly that
# shape once already). `file_path` is resolved with `readlink -m` before the
# comparison: `new_worktree.sh` makes a worktree's `.venv` a symlink back into
# the main tree's, and a relative `..` (`$main/../$main-basename/x`) reaches
# the same place textually-unresolved paths would miss. `-m`, not `-f`
# (`issues/126`'s review): `-f` requires every path segment but the last to
# already exist, so a `Write` into a main-tree subdirectory that does not yet
# exist -- exactly the shape this check exists to catch -- resolved to an
# empty string and fell back to the cwd-only check alone. `-m` canonicalizes
# `..` and symlinks without requiring anything on disk (GNU coreutils only;
# not available on BSD/macOS `readlink`).

main_tree_guard_reason() {
    # Prints the block reason on stdout and returns 0 when the current process
    # is sitting in the main tree, or when `file_path` (if given) resolves
    # into the main tree outside `.worktrees/`; prints nothing and returns 1
    # otherwise (including "can't tell" -- fail open, same as every other
    # guard here).
    local repo="$1" file_path="${2:-}"
    local current_tree common_dir main_tree run_name trigger

    current_tree="$(git rev-parse --show-toplevel 2>/dev/null || true)"
    common_dir="$(git rev-parse --path-format=absolute --git-common-dir 2>/dev/null || true)"
    main_tree=''
    if [ -n "$common_dir" ]; then
        main_tree="$(cd "$(dirname "$common_dir")" 2>/dev/null && pwd -P || true)"
    fi
    [ -n "$main_tree" ] || return 1

    trigger=''
    if [ -n "$current_tree" ]; then
        current_tree="$(cd "$current_tree" 2>/dev/null && pwd -P || true)"
        if [ "$current_tree" = "$main_tree" ]; then
            trigger="目前在主樹：$current_tree"
        fi
    fi

    if [ -z "$trigger" ] && [ -n "$file_path" ]; then
        local resolved
        resolved="$(readlink -m -- "$file_path" 2>/dev/null || true)"
        if [ -n "$resolved" ]; then
            case "$resolved" in
                "$main_tree"/.worktrees/*) : ;;
                "$main_tree"/*|"$main_tree") trigger="即將寫進主樹：$resolved" ;;
            esac
        fi
    fi

    [ -n "$trigger" ] || return 1

    run_name="${CLAUDE_PUSH_RUN:-push-leg}"
    run_name="$(printf '%s' "$run_name" | tr '/.' '--')"
    cat <<EOF
這是 PUSH 的 ${CLAUDE_PUSH_TICKET:-?} / ${CLAUDE_PUSH_STAGE:-implement} 棒，但${trigger}

PUSH 棒不能在主樹寫入；請先照下面做，然後在新樹裡繼續：
  1. $repo/tools/new_worktree.sh $run_name --branch $run_name
     （它會建立 .venv -> $repo/.venv 與 frontend/node_modules -> $repo/frontend/node_modules）
  2. cd $repo/.worktrees/$run_name
  3. 確認 git rev-parse --show-toplevel 輸出含 .worktrees/$run_name，再開始寫。
EOF
    return 0
}
