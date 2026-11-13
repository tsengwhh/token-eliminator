#!/usr/bin/env python3
#: role: internal, lib
"""Print the open tickets addressed to one role, one per line.

Routing lives entirely in a ticket's header: line 1 `Status:`, line 2 `Owner:`
(see `docs/agents/cross-session-decisions.md`). A ticket is *for* you when
`Owner:` names your role and `Status:` is not a closed one -- nothing else is
consulted, and in particular no body text is parsed.

That last part is the whole point. Earlier versions of the decider's watcher read
`Status:`/`Owner:` strings out of ticket *bodies* too, and fired on every
resolved ticket that happened to quote the protocol, and on `Owner: decider`
regardless of status. Every false positive came from looking somewhere other
than the header. The header rule exists so this file can be six lines of logic.

It reads the *committed* tickets, not the working tree (`issues/50`). The
decider edits tickets in the main tree, so globbing the filesystem meant saving
a file was publishing it -- while the implementer it woke opened a worktree off
the transport branch and read something else. Neither side could notice. There
is deliberately no fallback to the working copy: see `protocol_ref.py`.

Exit code 0 when something is waiting, 1 when nothing is, 2 when the repo cannot
say which branch carries the protocol. Read-only.
"""
from __future__ import annotations

# Tool import bootstrap: independent of cwd and migration depth.
import sys
from pathlib import Path

_tools_dir = next(p for p in Path(__file__).resolve().parents if p.name == "tools")
for _tool_slot in (_tools_dir, _tools_dir / "lib", _tools_dir / "internal"):
    sys.path.insert(0, str(_tool_slot))
# End tool import bootstrap


import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import ticket_header  # noqa: E402

from protocol_ref import (  # noqa: E402
    NoTransportBranch,
    ticket_paths,
    ticket_text,
    transport_branch,
)

from protocol_roots import repo_root  # noqa: E402
REPO = repo_root()
CLOSED = {'resolved', 'wontfix'}
#: Open, but never something an agent should be woken for. `ready-for-human`
#: means the next move is the user's; waking an agent for it would ask it to do
#: the one thing the label says not to do. `draft` (`issues/39`) is the same
#: sentence about time rather than about who: the file exists because
#: `new_issue.sh` has to create it to make the number atomic, and `inotifywait`
#: fires on creation -- so without this the decider is woken by a header and a
#: title, three times on 2026-08-09, once while the ticket about it was being
#: opened. It cannot act on that: nothing to rule, and editing the header would
#: collide with whoever is mid-write.
#:
#: `needs-info` (`session-workflow/issues/173`, Decision 二) joins for the same
#: reason: it is waiting on a fact that does not exist yet, and waking an agent
#: for it asks it to act without that fact -- the one thing the label says
#: cannot be done. The objection that the fact can itself be agent-produced
#: (`171` is waiting on "re-measure after 170 lands", which is dispatchable) is
#: right but answers a different question: whether a *ticket has fired* is
#: `board.py`'s question, not the inbox's, and `board.py` already answers it by
#: printing 171 as parked. Waking the decider for it anyway is exactly the
#: shape `issues/24` names: a check that still speaks once its condition holds
#: gets learned as noise.
#:
#: Kept separate from CLOSED because these tickets *are* still open --
#: `check_queue.py` must keep requiring a QUEUE row. For `draft` that is the
#: whole safety net: forgetting to promote one costs "nobody was woken", not
#: "nobody can find it", because QUEUE.md is the mechanism and watching is the
#: convenience.
NEVER_WAKES = {'ready-for-human', 'draft', 'needs-info'}


def header(text: str) -> tuple[str | None, str | None]:
    """`(status, owner)` from lines 1-2, lowercased; `None` where absent."""
    return ticket_header.status(text), ticket_header.owner(text)


def main() -> int:
    role = (sys.argv[1] if len(sys.argv) > 1 else 'decider').strip().lower()
    try:
        branch = transport_branch(REPO)
        paths = ticket_paths(REPO, branch)
    except NoTransportBranch as exc:
        # Loudly, and printing nothing: an inbox that cannot name its source
        # must not answer "no tickets", which reads identically to "you are free".
        print(f'inbox_scan: {exc}', file=sys.stderr)
        return 2
    found = False
    for path in paths:
        text = ticket_text(REPO, branch, path)
        if text is None:
            continue
        status, owner = header(text)
        if owner != role or status is None or status in CLOSED or status in NEVER_WAKES:
            continue
        found = True
        print(f'{path} | Status: {status} | Owner: {owner}')
    return 0 if found else 1


if __name__ == '__main__':
    raise SystemExit(main())
