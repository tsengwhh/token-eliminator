#!/usr/bin/env python3
#: role: internal, lib
"""Print the open tickets addressed to one role, one per line."""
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
