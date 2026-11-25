#: role: lib
"""Shared reader and persistent path for leg records."""
from __future__ import annotations

# Tool import bootstrap: independent of cwd and migration depth.
import sys
from pathlib import Path

_tools_dir = next(p for p in Path(__file__).resolve().parents if p.name == "tools")
for _tool_slot in (_tools_dir, _tools_dir / "lib", _tools_dir / "internal"):
    sys.path.insert(0, str(_tool_slot))
# End tool import bootstrap

import os
from dataclasses import dataclass

from repo_scope import repo_scope_id


def legs_path(repo: Path) -> Path:
    override = os.environ.get('CLAUDE_PUSH_LEGS_FILE')
    if override:
        return Path(override)
    base = os.environ.get('XDG_STATE_HOME') or str(Path.home() / '.local' / 'state')
    return Path(base.rstrip('/')) / f'claude-push-one-{repo_scope_id(repo)}' / 'legs.tsv'


@dataclass(frozen=True)
class Row:
    ts: str
    run: str
    stage: str
    event: str
    kv: dict[str, str]

    def get(self, key: str, default=None):
        return self.kv.get(key, default)


def rows(path: Path, *, first: bool = False) -> list[Row]:
    """Read rows; first=True retains legacy first-value-wins consumers."""
    try:
        lines = Path(path).read_text(encoding='utf-8', errors='replace').splitlines()
    except OSError:
        return []
    result = []
    for line in lines:
        fields = line.split('\t')
        if len(fields) < 4:
            continue
        values = fields[4:]
        if first:
            values = reversed(values)
        kv = dict(field.split('=', 1) for field in values if '=' in field)
        result.append(Row(*fields[:4], kv))
    return result
