#!/usr/bin/env python3
#: usage: python tools/lib/fastlane_session.py record <worktree>
#: role: lib, cli
"""Remember which Claude session took a fast-lane ticket (`issues/563`).

The board shows the model for PUSH legs from the leg's session id. A fast-lane
ticket has no push record, so `take_ticket.sh` writes the taking session's id into
the worktree's own git dir (`.git/worktrees/fix-N/fastlane-session`): it goes away
with the worktree, and is in no ticket, commit or state directory.
"""
from __future__ import annotations

# Tool import bootstrap: independent of cwd and migration depth.
import sys
from pathlib import Path

_tools_dir = next(p for p in Path(__file__).resolve().parents if p.name == "tools")
for _tool_slot in (_tools_dir, _tools_dir / "lib", _tools_dir / "internal"):
    sys.path.insert(0, str(_tool_slot))
# End tool import bootstrap


import json
import subprocess

import roster  # noqa: E402

FILE_NAME = 'fastlane-session'


def session_file(worktree: Path) -> Path | None:
    """The `fastlane-session` path inside `worktree`'s git dir, or None."""
    try:
        out = subprocess.check_output(
            ['git', '-C', str(worktree), 'rev-parse', '--git-path', FILE_NAME],
            text=True, stderr=subprocess.DEVNULL, timeout=5).strip()
    except (OSError, subprocess.SubprocessError):
        return None
    if not out:
        return None
    path = Path(out)
    return path if path.is_absolute() else Path(worktree) / path


def read(worktree: Path) -> str | None:
    path = session_file(worktree)
    try:
        value = path.read_text(encoding='utf-8').strip() if path else ''
    except OSError:
        return None
    return value or None


def record(worktree: Path, start_pid: int | None = None) -> str | None:
    """Write the calling Claude session's id for `worktree`; None if not found."""
    pid = roster.session_pid(start_pid)
    if pid is None:
        return None
    try:
        entry = json.loads((Path.home() / '.claude' / 'sessions' / f'{pid}.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    session = entry.get('sessionId') if isinstance(entry, dict) else None
    if not isinstance(session, str) or not session:
        return None
    path = session_file(worktree)
    if path is None:
        return None
    try:
        path.write_text(session + '\n', encoding='utf-8')
    except OSError:
        return None
    return session


def main(argv: list[str]) -> int:
    if len(argv) != 3 or argv[1] != 'record':
        print('usage: fastlane_session.py record <worktree>', file=sys.stderr)
        return 2
    session = record(Path(argv[2]))
    print(f'已記錄 session {session}' if session else '找不到 Claude session，看板不會顯示模型')
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
