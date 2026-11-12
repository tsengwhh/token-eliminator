#!/usr/bin/env python3
#: role: lib
"""`Touches:` header parsing and overlap -- the single source for
`push_one.sh` (exit-6 gate, `session-workflow/issues/231`) and `board.py`
(`現在可以派`, `issues/233`).

`declared(repo, ticket_rel)`: the comma-separated `Touches:` of a ticket,
read from the header block (line 4 up to the first blank line).
`overlaps(a, b)`: fnmatch both ways, plus directory-prefix containment.
"""
from __future__ import annotations

import fnmatch
from pathlib import Path

import ticket_header


def declared(repo: Path, rel: str) -> list[str]:
    try:
        text = (Path(repo) / rel).read_text(encoding='utf-8', errors='replace')
    except OSError:
        return []
    value = ticket_header.field('\n'.join(ticket_header.block(text)[3:]), 'Touches')
    return [p.strip() for p in value.split(',') if p.strip()] if value else []


def overlaps(a: str, b: str) -> bool:
    if a == b or fnmatch.fnmatch(a, b) or fnmatch.fnmatch(b, a):
        return True
    return a.rstrip('/') + '/' != '/' and (
        b.startswith(a.rstrip('/') + '/') or a.startswith(b.rstrip('/') + '/'))
