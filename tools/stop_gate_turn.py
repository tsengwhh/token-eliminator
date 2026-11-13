#!/usr/bin/env python3
#: role: internal
"""Track which tickets this session has already reported in this turn.

The Stop payload tells us whether this is a continuation, but it does not give
us a stable cross-client turn identifier.  The session pid is the shared
identity derived by ``roster.py``; the state is deliberately kept in the
watcher's runtime directory rather than in the repository.
"""
from __future__ import annotations

# Tool import bootstrap: independent of cwd and migration depth.
import sys
from pathlib import Path

_tools_dir = next(p for p in Path(__file__).resolve().parents if p.name == "tools")
for _tool_slot in (_tools_dir, _tools_dir / "lib", _tools_dir / "internal"):
    sys.path.insert(0, str(_tool_slot))
# End tool import bootstrap


import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path


def _session_key() -> str:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import roster  # noqa: PLC0415

    pid = roster.session_pid()
    return str(pid) if pid is not None else 'unknown'


def _state_path(key: str) -> Path:
    runtime = Path(os.environ.get('XDG_RUNTIME_DIR') or '/tmp')
    state_dir = runtime / 'claude-inbox-watch'
    digest = hashlib.sha256(key.encode()).hexdigest()[:24]
    return state_dir / f'stop-gate-turn-{digest}.json'


def _read(path: Path) -> set[str]:
    try:
        raw = json.loads(path.read_text(encoding='utf-8'))
        return {str(item) for item in raw.get('seen', [])}
    except (OSError, ValueError, TypeError, AttributeError):
        return set()


def _write(path: Path, seen: set[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f'{path.name}.', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            json.dump({'seen': sorted(seen)}, handle)
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def main() -> int:
    active = '--active' in sys.argv[1:]
    rows = [line for line in sys.stdin.read().splitlines() if line]
    key = _session_key()
    path = _state_path(key)
    seen = _read(path) if active else set()
    fresh: list[str] = []
    for row in rows:
        ticket = row.split('\t', 1)[-1].split(' | ', 1)[0]
        if ticket not in seen:
            fresh.append(row)
            seen.add(ticket)
    _write(path, seen)
    sys.stdout.write('\n'.join(fresh))
    if fresh:
        sys.stdout.write('\n')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
