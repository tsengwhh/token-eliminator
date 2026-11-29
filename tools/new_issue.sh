#!/usr/bin/env bash
source "$(dirname "${BASH_SOURCE[0]}")/lib/protocol_roots.sh"
#: usage: ./.protocol/tools/new_issue.sh <feature> <slug> [decider|push]
#: role: cli
# Allocate the next ticket number and create the file, atomically.
#
# `session-workflow/issues/32`: numbers were handed out by `ls`-ing for the
# highest one and adding one. Four sessions ran in parallel on 2026-08-09 and
# collided five times -- because between the `ls` and the write, somebody else
# lands. `check_queue.py` catches the duplicate, so the collision is loud; what
# is silent is the *repair*, because renumbering leaves cross-references in other
# tickets pointing at somebody else's ticket, and a `## Decision` citing the
# wrong number reads exactly like one citing the right one.
#
# Same defect and same remedy as slot claiming in `inbox_watch.sh`: the scan and
# the create are one critical section, because `flock` tests and takes in a
# single syscall. Everything else in this file is around that one property.
#
# Deliberately not the only way to open a ticket. Writing the file by hand still
# works, because it cannot be prevented (an agent can just `Write` a file) and
# pretending otherwise would have the next person believe in a guarantee that is
# not there. `check_queue.py`'s duplicate check stays as the safety net.
#
#   usage: tools/new_issue.sh <feature> <slug> [owner]
#   prints: the path it created, for the caller to write the body into
set -uo pipefail
cd "$PROTOCOL_REPO_ROOT" || exit 1

FEATURE="${1:-}"
SLUG="${2:-}"
OWNER="${3:-decider}"
PYTHON_BIN=.venv/bin/python
[ -x "$PYTHON_BIN" ] || PYTHON_BIN=python3
if [ -z "$FEATURE" ] || [ -z "$SLUG" ]; then
    OWNER_VALUES="$($PYTHON_BIN "$PROTOCOL_CORE_ROOT/tools/lib/session_role.py" --owner-values 2>/dev/null || true)"
    echo "usage: .protocol/tools/new_issue.sh <feature> <slug> [owner]" >&2
    echo "  e.g. .protocol/tools/new_issue.sh session-workflow the-gate-answers-itself" >&2
    echo "  owner: ${OWNER_VALUES:-decider push} (default: decider)" >&2
    exit 2
fi

if [ -f "$PROTOCOL_CORE_ROOT/MANIFEST" ] && [ ! -f .scratch/QUEUE.md ]; then
    echo "這是協定的 release clone（有 MANIFEST、沒有 .scratch/QUEUE.md），在這裡開的票永遠不會被拉回去。" >&2
    echo "要回報協定的問題，請在消費者 repo 說「回報上游GITHUB」，或跑 ./.protocol/tools/report_upstream.sh <草稿檔>。" >&2
    exit 2
fi

# Keep the shell entry point and Python validators on one source of truth. The
# command is deliberately run before the lock: this is validation, not ticket
# allocation, and a missing Python environment should fail closed.
OWNER_VALUES="$($PYTHON_BIN "$PROTOCOL_CORE_ROOT/tools/lib/session_role.py" --owner-values 2>/dev/null)" || {
    echo "cannot read legal owners from .protocol/tools/lib/session_role.py" >&2
    exit 2
}

# The owner is the address; it is validated here so a panel name is refused
# before the file exists, rather than after somebody commits it (`issues/11` with
# one step removed). `PROMOTE_TO` is only advice printed on stderr -- see below.
case " $OWNER_VALUES " in
    *" $OWNER "*) ;;
    *) echo "owner must be one of: $OWNER_VALUES, got: $OWNER" >&2; exit 2 ;;
esac
case "$OWNER" in
    decider) PROMOTE_TO='needs-triage' ;;
    *)       PROMOTE_TO='ready-for-agent' ;;
esac

# Every ticket is born `draft`, whatever it is addressed to (`issues/39`).
#
# The number's atomicity comes from the file existing, so creation cannot be
# deferred -- and `inbox_watch.sh` blocks on `inotifywait`, which fires on
# creation. Between "created" and "written" the ticket is visible and routable,
# and the decider woken into that gap can do nothing with it: there is nothing to
# rule on, and editing the header would collide with whoever is still typing. It
# happened three times on 2026-08-09, the third while opening the ticket about it.
#
# Deriving the status from the owner (`issues/32`) does not close this: that bug
# fired with the owner correctly set to `decider`. The two are orthogonal --
# owner is the address, `draft` is the timing.
STATUS='draft'
# `draft` maps to `open` in session_role.STATUS_TO_STAGE. Hardcoded rather than
# read from python: this script's whole point is that it forks nothing between the
# scan and the write (`issues/32`), and the pair only changes if `new_issue.sh`
# stops creating drafts -- which `test_a_new_ticket_is_born_with_a_stage` catches.
STAGE='open'

# The caller composes the slug from a sentence, so it is untrusted text on a
# path. A `/` in it would write outside the issues directory -- and the point of
# this script is that it is the thing everyone calls.
case "$FEATURE$SLUG" in
    */*|*..*) echo "feature/slug must not contain '/' or '..': $FEATURE $SLUG" >&2; exit 2 ;;
esac

# git quotes non-ASCII paths by default, which silently breaks every tool that
# matches on a path prefix (`issues/264`). Keep names ASCII at the source.
NAME_RE='^[a-z0-9]+(-[a-z0-9]+)*$'
for NAME in "$FEATURE" "$SLUG"; do
    if ! printf '%s' "$NAME" | LC_ALL=C grep -qE "$NAME_RE"; then
        echo "feature/slug must match $NAME_RE (lowercase ASCII, digits, single '-'), e.g. my-feature: '$NAME'" >&2
        exit 2
    fi
done

DIR=".scratch/$FEATURE/issues"
mkdir -p "$DIR" || exit 1
ABS="$(cd "$DIR" && pwd -P)" || exit 1

# The lock lives outside the repo: one that gets committed is the next ticket.
#
# Keyed on the *shared* git directory plus the feature, not on this tree's issues
# path (`issues/42`). Every worktree has its own `.scratch/<feature>/issues/`, so
# keying on that gave each of them a different lock and two of them picked 39 on
# 2026-08-09 with `flock` working perfectly throughout. `issues/32` chose the
# per-directory key so worktrees would not serialise against each other -- true,
# and it was protecting the wrong thing: `.scratch/` is committed and merges back
# into one master, so the *number space* is shared even though the directories
# are not. Same family as `issues/29`.
#
# `git rev-parse --git-common-dir` answers with the main tree's `.git` from
# inside any worktree, which is exactly the scope the number space has. Outside a
# repo (the tests' fake trees) fall back to this tree's own path, so unrelated
# trees still do not serialise.
STATE_DIR="${XDG_RUNTIME_DIR:-/tmp}"
STATE_DIR="${STATE_DIR%/}/claude-new-issue"
mkdir -p "$STATE_DIR" || exit 1
COMMON_GIT="$(git rev-parse --git-common-dir 2>/dev/null)" || COMMON_GIT=''
if [ -n "$COMMON_GIT" ] && [ -d "$COMMON_GIT" ]; then
    COMMON_GIT="$(cd "$COMMON_GIT" && pwd -P)"
    KEY="$(printf '%s\n%s' "$COMMON_GIT" "$FEATURE" | sha1sum | cut -c1-12)"
else
    KEY="$(printf '%s' "$ABS" | sha1sum | cut -c1-12)"
fi
LOCK="$STATE_DIR/$KEY.lock"

exec 9>"$LOCK" || exit 1
# Blocking, not `flock -n`: a caller that gave up here would fall back to doing
# it by hand, which is the race this exists to remove. The critical section is
# two file operations, so waiting is measured in milliseconds.
flock 9 || exit 1

# --- critical section: the scan and the create, together --------------------
MAX=0
for existing in "$DIR"/*.md; do
    [ -e "$existing" ] || continue          # no matches: the glob stays literal
    name="${existing##*/}"
    number="${name%%-*}"
    case "$number" in ''|*[!0-9]*) continue ;; esac
    # 10# on purpose: `08` and `09` are invalid octal, and bash arithmetic would
    # fail on them -- returning 1 and colliding with the feature's oldest ticket.
    number=$((10#$number))
    [ "$number" -gt "$MAX" ] && MAX="$number"
done

# Numbers sitting in *other worktrees* right now, committed or not.
#
# `issues/42` ruled a shared lock key, and measuring it showed the lock alone
# cannot do the job: serialising two trees does not let either of them see the
# other's file, because each scans its own `.scratch/` and an uncommitted ticket
# is in no object store. Measured 2026-08-09 with the shared key already in
# place -- main took 02/03/04 and side took 02/03/04, cleanly serialised and
# fully collided. The lock supplies "not at the same time"; this supplies "and
# they can see each other". Neither half works alone.
#
# `git worktree list --porcelain` is the enumeration, and it is cheap: a handful
# of lines from a file git maintains.
while IFS= read -r other; do
    [ -n "$other" ] || continue
    for existing in "$other/.scratch/$FEATURE/issues"/*.md; do
        [ -e "$existing" ] || continue
        name="${existing##*/}"
        number="${name%%-*}"
        case "$number" in ''|*[!0-9]*) continue ;; esac
        number=$((10#$number))
        [ "$number" -gt "$MAX" ] && MAX="$number"
    done
done <<EOF
$(git worktree list --porcelain 2>/dev/null | sed -n 's/^worktree //p')
EOF

# Numbers other trees have already committed, which the directory above cannot
# see. `issues/32`, second round: every one of the five collisions on 2026-08-09
# was cross-tree -- a worktree's `.scratch/` is a different checkout, so the lock
# protects "scanning at the same time" while the thing being scanned is short a
# ticket. Enlarging the lock cannot fix that; the object store can, because
# worktrees share `.git/objects` and refs with the main tree.
#
# Failure here is silent on purpose: outside a git repo (the tests' fake trees)
# there is nothing to add, and a tool that refused to open a ticket because git
# was unavailable would be worse than one that occasionally collides -- the
# collision is still caught loudly by `check_queue.py`.
while IFS= read -r path; do
    [ -n "$path" ] || continue
    name="${path##*/}"
    number="${name%%-*}"
    case "$number" in ''|*[!0-9]*) continue ;; esac
    number=$((10#$number))
    [ "$number" -gt "$MAX" ] && MAX="$number"
done <<EOF
$(git log --all --name-only --format='' -- "$DIR" 2>/dev/null | sort -u)
EOF

# Highest plus one, never filling a gap: the number is the only time order
# `QUEUE-archive.md` has, and reusing one would file a new ticket in the middle
# of history. Same reasoning that ruled out per-role number ranges.
NEXT="$((MAX + 1))"
TICKET="$DIR/$(printf '%02d' "$NEXT")-$SLUG.md"

# `Status:`/`Owner:` on the first two lines and nowhere else -- the mechanism
# reads only those, so a file that gets them wrong is invisible to routing while
# looking fine to a human.
#
# `Priority:` is left for a person to fill in, and what belongs there is **one
# sentence saying why this ticket is worth doing** -- not a rank. Nothing reads
# it (`rg Priority tools/` finds only this line). `board.py` renders the open
# tickets from their headers; no single `Priority:` line says "do this next".
# The name suggests otherwise, and it is kept anyway (`issues/72`): renaming the
# field would touch 160 existing tickets to buy nothing, since the only thing
# that was ever wrong is what a reader expects -- which a sentence can fix.
{
    echo "Status: $STATUS"
    echo "Owner: $OWNER"
    # `Stage:` must be born with the ticket: `check_queue.py` compares it against
    # `Status:` since `push-lifecycle/issues/02`, so a ticket created without one
    # is red the moment it exists. `draft` maps to `open`.
    echo "Stage: $STAGE"
    echo 'Priority:'
    echo 'Touches:'
    echo 'Agent:'
    # `issues/653`: check_queue demands L0-L3 once the ticket is ready-for-agent.
    echo 'Level:'
    echo
    echo "# ${SLUG//-/ }"
} > "$TICKET" || exit 1
flock -u 9
# --- end critical section ---------------------------------------------------

echo "$TICKET"
# stderr, so the caller can keep reading stdout as just the path.
echo "建好了，內容寫完再把 Status: draft 改成 $PROMOTE_TO（issues/39：draft 不會叫醒任何人）" >&2
