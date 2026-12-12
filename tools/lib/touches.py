#!/usr/bin/env python3
#: role: lib
"""`Touches:` header parsing and overlap -- the single source for
`push_one.sh` (exit-6 gate, `session-workflow/issues/231`) and `board.py`
(`現在可以派`, `issues/233`)."""
from __future__ import annotations

# Tool import bootstrap: independent of cwd and migration depth.
import sys
from pathlib import Path

_tools_dir = next(p for p in Path(__file__).resolve().parents if p.name == "tools")
for _tool_slot in (_tools_dir, _tools_dir / "lib", _tools_dir / "internal"):
    sys.path.insert(0, str(_tool_slot))
# End tool import bootstrap


import fnmatch
from pathlib import Path

import ticket_header


def declared(repo: Path, rel: str) -> list[str]:
    try:
        text = (Path(repo) / rel).read_text(encoding='utf-8', errors='replace')
    except OSError:
        return []
    value = ticket_header.field('\n'.join(ticket_header.block(text)[2:]), 'Touches')
    return [p.strip() for p in value.split(',') if p.strip()] if value else []


def overlaps(a: str, b: str) -> bool:
    if a == b or fnmatch.fnmatch(a, b) or fnmatch.fnmatch(b, a):
        return True
    return a.rstrip('/') + '/' != '/' and (
        b.startswith(a.rstrip('/') + '/') or a.startswith(b.rstrip('/') + '/'))


def overlap_violation(mine: list[str], active: list[tuple[str, list[str]]],
                      limit: int) -> tuple[str, str, str] | None:
    if limit <= 0 or not mine:
        return None
    for a in mine:
        hits = []
        for ticket, paths in active:
            for b in paths:
                if overlaps(a, b):
                    hits.append((ticket, b))
                    break
        if len(hits) >= limit:
            ticket, b = hits[0]
            return ticket, a, b
    for other_ticket, paths in active:
        for b in paths:
            for a in mine:
                if overlaps(a, b):
                    if sum(1 for _, other in active
                           if any(overlaps(b, c) for c in other)) >= limit:
                        return other_ticket, a, b
                    break
    return None


def within_overlap_cap(mine: list[str], active_legs: list[list[str]], cap: int) -> bool:
    return overlap_violation(mine, [(str(idx), paths) for idx, paths in enumerate(active_legs)], cap) is None
