#!/usr/bin/env python3
#: role: lib
"""issues/649: the board registry -- which per-repo `board_serve` instances are alive right now.

Each `board_serve` publishes `$STATE/board.json` = `{'repo', 'name', 'url', 'pid'}` under
`<state_root>/claude-services-<scope>/`. `discover_boards(state_root)` reads every such record
and keeps the ones that are well-formed and whose pid still exists. Readers
(`board_serve.py`'s switcher, `board_hub.py`'s entry page) share this one definition so a dead
or half-written record is judged the same way everywhere. Writing the record stays in
`board_serve.py`.
"""
from __future__ import annotations

import json
import os
from pathlib import Path


def discover_boards(state_root: Path) -> list[dict]:
    boards = []
    for path in state_root.glob('claude-services-*/board.json'):
        try:
            record = json.loads(path.read_text())
            if not isinstance(record, dict) or not all(isinstance(record.get(k), str) for k in ('repo', 'name', 'url')):
                continue
            pid = record.get('pid')
            if type(pid) is not int or pid <= 0:
                continue
            try:
                os.kill(pid, 0)
            except PermissionError:
                pass  # The process exists, but belongs to another user.
            boards.append(record)
        except (OSError, ValueError):
            continue
    return sorted(boards, key=lambda b: b['name'])
