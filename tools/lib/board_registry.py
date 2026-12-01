#!/usr/bin/env python3
#: role: lib
"""issues/649: the board registry -- which per-repo `board_serve` instances are alive right now."""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path


def read_board(state_root: Path, scope: str) -> dict | None:
    """Read a complete, live board record for one repository scope."""
    try:
        record = json.loads((state_root / f'claude-services-{scope}' / 'board.json').read_text())
        if not isinstance(record, dict) or not all(isinstance(record.get(k), str) for k in ('repo', 'name', 'url')):
            return None
        pid = record.get('pid')
        if type(pid) is not int or pid <= 0:
            return None
        try:
            os.kill(pid, 0)
        except PermissionError:
            pass
        return record
    except (OSError, ValueError):
        return None


def discover_boards(state_root: Path) -> list[dict]:
    boards = []
    for path in state_root.glob('claude-services-*/board.json'):
        record = read_board(state_root, path.parent.name.removeprefix('claude-services-'))
        if record is not None:
            boards.append(record)
    return sorted(boards, key=lambda b: b['name'])


def register_board(state_dir: Path, record: dict) -> None:
    """Publish only a complete record; readers never see a partial JSON file."""
    state_dir.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', dir=state_dir, delete=False) as out:
            temporary = Path(out.name)
            json.dump(record, out)
        temporary.replace(state_dir / 'board.json')
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def unregister_board(state_dir: Path) -> None:
    try:
        path = state_dir / 'board.json'
        if json.loads(path.read_text()).get('pid') == os.getpid():
            path.unlink()
    except (OSError, ValueError, AttributeError):
        pass
