#!/usr/bin/env python3
#: role: lib
"""Detect commits touching a ticket's Touches paths after its premise-check sha."""
from __future__ import annotations

# Tool import bootstrap: independent of cwd and migration depth.
import sys
from pathlib import Path

_tools_dir = next(p for p in Path(__file__).resolve().parents if p.name == "tools")
for _tool_slot in (_tools_dir, _tools_dir / "lib", _tools_dir / "internal"):
    sys.path.insert(0, str(_tool_slot))
# End tool import bootstrap


import re
import subprocess

_SHA_RE = re.compile(r'\b[0-9a-f]{7,40}\b')


def _premise_sha(text: str) -> str | None:
    for line in text.splitlines():
        if line.startswith('## 前提查證'):
            match = _SHA_RE.search(line)
            return match.group(0) if match else None
    return None


def drift(root: Path, text: str, paths: list[str]) -> tuple[str | None, int, list[str]]:
    sha = _premise_sha(text)
    if sha is None:
        return (None, 0, [])
    if not paths:
        return (sha, 0, [])
    rev_range = f'{sha}..HEAD'
    count_res = subprocess.run(
        ['git', '-C', str(root), 'rev-list', '--count', rev_range, '--', *paths],
        capture_output=True,
        text=True,
        check=False,
    )
    if count_res.returncode != 0:
        return (sha, -1, [])
    log_res = subprocess.run(
        ['git', '-C', str(root), 'log', '--oneline', '-5', rev_range, '--', *paths],
        capture_output=True,
        text=True,
        check=False,
    )
    if log_res.returncode != 0:
        return (sha, -1, [])
    commits = [line for line in log_res.stdout.splitlines() if line]
    return (sha, int(count_res.stdout.strip() or '0'), commits)
