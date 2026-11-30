#!/usr/bin/env bash
#: role: lib

main_tree_guard_reason() {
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
