#!/usr/bin/env bash
source "$(dirname "${BASH_SOURCE[0]}")/lib/protocol_roots.sh"
#: usage: ./.protocol/tools/link_skills.sh [<repo>]
#: role: cli
# Link every skill in docs/agents/skills/<name>/ into each agent's skill directory
# (issues/323). The skill body lives once; each agent dir gets a relative symlink.
# Only creates: an existing path that is not the right link is reported, never touched.
# exit 0 ok, 2 bad arguments, 3 at least one conflict was skipped.
set -u

# The one table of agent skill directories (relative to the repo).
AGENT_DIRS=(
    ".claude/skills"   # Claude Code
    ".agents/skills"   # codex, agy
)

[ "$#" -le 1 ] || { echo "usage: link_skills.sh [<repo>]" >&2; exit 2; }
REPO="${1:-$PROTOCOL_REPO_ROOT}"
# An explicit <repo> carries its own skills; with no argument they come from the core.
SKILLS_SRC="${1:+$REPO/.protocol}"; SKILLS_SRC="${SKILLS_SRC:-$PROTOCOL_CORE_ROOT}"
[ -d "$REPO" ] || { echo "repo 不存在：$REPO" >&2; exit 2; }

CONFLICT=0
for skill_md in "$SKILLS_SRC"/docs/agents/skills/*/SKILL.md; do
    [ -f "$skill_md" ] || continue
    name="$(basename "$(dirname "$skill_md")")"
    for dir in "${AGENT_DIRS[@]}"; do
        link="$REPO/$dir/$name"
        # ../ per path component of $dir, then docs/agents/skills/<name>
        up=""
        IFS=/ read -ra parts <<< "$dir"
        for _ in "${parts[@]}"; do up="../$up"; done
        target="${up}.protocol/docs/agents/skills/$name"
        if [ -L "$link" ] && [ "$(readlink "$link")" = "$target" ]; then
            continue
        elif [ -L "$link" ] && [ "$(readlink "$link")" = "${up}docs/agents/skills/$name" ]; then
            ln -sfn "$target" "$link" || exit 1
            printf '更新 %s/%s\n' "$dir" "$name"
        elif [ -e "$link" ] || [ -L "$link" ]; then
            printf '略過 %s/%s：已存在，不是指向 .protocol/docs/agents/skills/%s 的連結\n' "$dir" "$name" "$name"
            CONFLICT=1
        else
            mkdir -p "$REPO/$dir" && ln -s "$target" "$link" || exit 1
            printf '建立 %s/%s\n' "$dir" "$name"
        fi
    done
done
[ "$CONFLICT" -eq 0 ] || exit 3
exit 0
