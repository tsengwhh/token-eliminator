#!/usr/bin/env python3
#: role: lib
"""Whether a ticket needs a review leg: only L1 outside the exception list may skip it."""
from __future__ import annotations

# Tool import bootstrap: independent of cwd and migration depth.
import sys
from pathlib import Path

_tools_dir = next(p for p in Path(__file__).resolve().parents if p.name == "tools")
for _tool_slot in (_tools_dir, _tools_dir / "lib", _tools_dir / "internal"):
    sys.path.insert(0, str(_tool_slot))
# End tool import bootstrap


import touches

EXCEPTIONS = ('tools/push_one.sh', 'tools/push_driver.py', 'tools/decider_loop.py',
              'tools/integrate.sh', 'tools/trunk_verify.sh', 'tools/hooks/')


def _normalize(path: str) -> str:
    path = path.strip().removeprefix('./')
    return path.removeprefix('.protocol/')


def review_required(level: str, touches_paths: list[str]) -> bool:
    if (level or '').strip().upper() != 'L1':
        return True
    return any(touches.overlaps(_normalize(path), exempt)
               for path in touches_paths for exempt in EXCEPTIONS)
