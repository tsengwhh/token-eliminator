#!/usr/bin/env python3
#: role: internal
"""Resolve QUEUE.md merge-conflict hunks that contain only table rows
(`session-workflow/issues/243`).

Usage: queue_merge.py <QUEUE.md> <repo>

Every `<<<<<<<` / `=======` / `>>>>>>>` hunk is replaced by the union of the
rows on both sides: ours first, then theirs-only rows. Rows are keyed by the
first `` `.../issues/NN-....md` `` path. When both sides list the same ticket,
the row whose status column equals line 1 `Status:` of that ticket in <repo>
wins; if neither matches, ours wins. A hunk with any non-table line is not
touched: exit 1 and the file stays byte-identical. Exit 0 on success.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

KEY = re.compile(r'`([^`]*issues/[^`]*\.md)`')
STATE = re.compile(r'\|\s*\*{0,2}[^|]*?\|[^|]*\|\s*\*{0,2}`([a-z-]+)`')


CLOSED = {'resolved', 'wontfix'}


def _ticket_status(repo: Path, key: str) -> str | None:
    path = repo / '.scratch' / key
    try:
        first = path.read_text().split('\n', 1)[0]
    except OSError:
        return None
    return first.split(':', 1)[1].strip() if first.startswith('Status:') else None


def _row_status(row: str) -> str | None:
    m = STATE.match(row)
    return m.group(1) if m else None


def _row_key(row: str) -> str | None:
    m = KEY.search(row)
    return m.group(1) if m else None


def _union(ours: list[str], theirs: list[str], repo: Path) -> list[str] | None:
    if not all(r.startswith('|') for r in ours + theirs):
        return None
    out = list(ours)
    index = {}
    for i, row in enumerate(out):
        key = _row_key(row)
        if key is not None:
            index.setdefault(key, i)
    for row in theirs:
        key = _row_key(row)
        if key is None or key not in index:
            out.append(row)
            if key is not None:
                index[key] = len(out) - 1
            continue
        i = index[key]
        want = _ticket_status(repo, key)
        if want is not None and _row_status(out[i]) != want and _row_status(row) == want:
            out[i] = row
    # A union cannot express "one side deleted this row" -- closing a ticket
    # removes its row and moves it to the archive. Closed tickets never belong
    # in QUEUE.md, so drop them (issues/243, decider fix after 243's own
    # integration resurrected 242's row).
    return [row for row in out
            if (key := _row_key(row)) is None or _ticket_status(repo, key) not in CLOSED]


def resolve(text: str, repo: Path) -> tuple[str, int] | None:
    lines = text.split('\n')
    result: list[str] = []
    hunks = 0
    i = 0
    while i < len(lines):
        if not lines[i].startswith('<<<<<<<'):
            result.append(lines[i])
            i += 1
            continue
        ours: list[str] = []
        theirs: list[str] = []
        side = ours
        i += 1
        while i < len(lines) and not lines[i].startswith('>>>>>>>'):
            if lines[i].startswith('======='):
                side = theirs
            else:
                side.append(lines[i])
            i += 1
        if i >= len(lines):
            return None
        i += 1
        merged = _union(ours, theirs, repo)
        if merged is None:
            return None
        result.extend(merged)
        hunks += 1
    return '\n'.join(result), hunks


def main() -> int:
    if len(sys.argv) != 3:
        print(__doc__, file=sys.stderr)
        return 2
    queue, repo = Path(sys.argv[1]), Path(sys.argv[2])
    resolved = resolve(queue.read_text(), repo)
    if resolved is None:
        print('queue_merge: a conflict hunk is not table-rows only; left as is',
              file=sys.stderr)
        return 1
    text, hunks = resolved
    queue.write_text(text)
    print(f'queue_merge: resolved {hunks} hunk(s)')
    return 0


if __name__ == '__main__':
    sys.exit(main())
