#!/usr/bin/env python3
#: role: lib
"""Who else is working in this repo right now."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

CLAUDE_HOME = Path.home() / '.claude'


def _transcripts() -> dict[str, Path]:
    """Session id -> transcript path, across every project directory."""
    return {path.stem: path for path in CLAUDE_HOME.glob('projects/*/*.jsonl')}


def _custom_title(path: Path) -> str | None:
    """The most recent panel rename, or None if the session was never renamed."""
    title = None
    with path.open(encoding='utf-8') as handle:
        for line in handle:
            if '"custom-title"' not in line:
                continue
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if record.get('type') == 'custom-title':
                title = record.get('customTitle') or title
    return title


def sessions() -> list[dict]:
    transcripts = _transcripts()
    out = []
    for path in sorted(CLAUDE_HOME.glob('sessions/*.json')):
        try:
            entry = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        session_id = str(entry.get('sessionId') or '')
        transcript = transcripts.get(session_id)
        title = _custom_title(transcript) if transcript else None
        out.append(
            {
                'name': title or f"{entry.get('name')} (derived)",
                'renamed': title is not None,
                'pid': int(entry.get('pid') or 0),
                'session_id': session_id,
                'cwd': str(entry.get('cwd') or ''),
                'alive': Path(f"/proc/{entry.get('pid')}").exists(),
            }
        )
    return out


def ancestor_pids(start: int | None = None) -> set[int]:
    """Every pid from `start` (default: this process) up to init, via /proc."""
    return set(ancestor_chain(start))


def ancestor_chain(start: int | None = None) -> list[int]:
    """The same walk, in order, nearest first."""
    chain: list[int] = []
    seen: set[int] = set()
    pid = os.getpid() if start is None else start
    while pid > 1 and pid not in seen:
        chain.append(pid)
        seen.add(pid)
        try:
            stat = Path(f'/proc/{pid}/stat').read_text()
        except OSError:
            break
        try:
            pid = int(stat[stat.rindex(')') + 1:].split()[1])
        except (ValueError, IndexError):
            break
    return chain


NO_SESSIONS = 'No Claude Code sessions registered.'
ANCESTRY_FAILURE = 'Could not identify this session from its process ancestry.'
NO_PANEL_NAME_PREFIX = 'This session has no panel name yet '


def main() -> int:
    rows = sessions()
    if not rows:
        print(NO_SESSIONS)
        return 0

    if '--me' in sys.argv[1:]:
        chain = ancestor_pids()
        mine = [row for row in rows if row['pid'] in chain]
        if not mine:
            print(ANCESTRY_FAILURE, file=sys.stderr)
            return 1
        if not mine[0]['renamed']:
            print(
                f"{NO_PANEL_NAME_PREFIX}(registry still reports the "
                f"derived name {mine[0]['name']!r}).",
                file=sys.stderr,
            )
            return 1
        print(mine[0]['name'])
        return 0

    width = max(len(row['name']) for row in rows)
    for row in rows:
        mark = '●' if row['alive'] else '○'
        print(f"{mark} {row['name']:<{width}}  pid={row['pid']:<7} {row['session_id'][:8]}  {row['cwd']}")
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
