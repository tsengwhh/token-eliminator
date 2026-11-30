#: role: lib
"""Shared on-disk quota readings for the dashboard and decider selector."""
from __future__ import annotations

# Tool import bootstrap: independent of cwd and migration depth.
import sys
from pathlib import Path

_tools_dir = next(p for p in Path(__file__).resolve().parents if p.name == "tools")
for _tool_slot in (_tools_dir, _tools_dir / "lib", _tools_dir / "internal"):
    sys.path.insert(0, str(_tool_slot))
# End tool import bootstrap

import json
import os
import time
from typing import Any

from protocol_roots import repo_root
from repo_scope import repo_scope_id


def path() -> Path:
    if os.environ.get('DECIDER_QUOTA_CACHE'):
        return Path(os.environ['DECIDER_QUOTA_CACHE'])
    base = Path(os.environ.get('XDG_RUNTIME_DIR') or '/tmp')
    return base / f'claude-decider-select-{repo_scope_id(repo_root())}' / 'quota-cache.json'


def read_all() -> dict:
    try:
        data = json.loads(path().read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def store(agent: str, quota) -> None:
    """Atomically record a successful reading; a failed write only loses the cache."""
    target = path()
    data = read_all()
    data[agent] = {'fetched_at': time.time(), 'quota': quota}
    tmp = target.with_name(f'{target.name}.{os.getpid()}.tmp')
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(data))
        os.replace(tmp, target)
    except OSError:
        pass


def cached(agent: str, max_age: float) -> tuple[float, Any] | None:
    """Return (age_seconds, quota) for a reading within the TTL, else None."""
    entry = read_all().get(agent)
    if not isinstance(entry, dict) or not isinstance(entry.get('quota'), dict):
        return None
    fetched_at = entry.get('fetched_at')
    if not isinstance(fetched_at, (int, float)):
        return None
    age = time.time() - fetched_at
    return (age, entry['quota']) if age <= max_age else None


