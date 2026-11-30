#!/usr/bin/env python3
#: role: lib
"""issues/649: the board registry -- which per-repo `board_serve` instances are alive right now."""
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
                pass
            boards.append(record)
        except (OSError, ValueError):
            continue
    return sorted(boards, key=lambda b: b['name'])
