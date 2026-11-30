#!/usr/bin/env python3
#: role: hook
"""Status line: rate-limit quota, context occupancy, session cost, armed state."""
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
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from protocol_roots import core_root, repo_root  # noqa: E402
REPO = repo_root()
CORE = core_root()
ARMED_TTL_SECONDS = 10
def _cache_path(session_id: str) -> Path:
    runtime = os.environ.get('XDG_RUNTIME_DIR') or '/tmp'
    safe = ''.join(c for c in session_id if c.isalnum() or c in '-_')[:64] or 'unknown'
    return Path(runtime) / f'claude-statusline-{safe}.armed'


def _armed(session_id: str) -> str:
    """`services.sh status telegram remote_chat`, cached; '' when there is nothing true to say."""
    if not (REPO / '.env.notify').is_file():
        return ''
    cache = _cache_path(session_id)
    try:
        if time.time() - cache.stat().st_mtime < ARMED_TTL_SECONDS:
            return cache.read_text().strip()
    except OSError:
        pass
    try:
        proc = subprocess.run(
            ['bash', str(CORE / 'tools' / 'services.sh'), 'status', 'telegram', 'remote_chat'],
            capture_output=True, text=True, timeout=3, cwd=REPO,
        )
    except (OSError, subprocess.SubprocessError):
        return ''
    rows = [line.split() for line in proc.stdout.splitlines() if len(line.split()) >= 2]
    down = [row[0] for row in rows if row[1] == '沒在跑']
    if any(row[1] == '停用' for row in rows):
        out = ''
    elif proc.returncode == 0:
        out = 'telegram ✓'
    elif proc.returncode == 1 and down:
        out = f"telegram ✗（{', '.join(down)} 沒在跑）"
    else:
        out = ''
    try:
        cache.write_text(out)
    except OSError:
        pass
    return out


def _until(resets_at: object) -> str:
    """Rough time until a rate-limit window resets, or '' when unknown."""
    if not isinstance(resets_at, (int, float)):
        return ''
    seconds = float(resets_at) - time.time()
    if seconds <= 0:
        return ''
    if seconds >= 86400:
        return f'{seconds / 86400:.0f}d'
    if seconds >= 3600:
        return f'{seconds / 3600:.0f}h'
    return f'{seconds / 60:.0f}m'


def _save_rate_limits(limits: dict) -> None:
    """Snapshot the quota for other processes (board_serve); silent on any failure."""
    if not limits:
        return
    try:
        snap = {key: {'used_percentage': (limits.get(key) or {}).get('used_percentage'),
                      'resets_at': (limits.get(key) or {}).get('resets_at')}
                for key in ('five_hour', 'seven_day')}
        snap['saved_at'] = time.time()
        path = Path(os.environ['XDG_RUNTIME_DIR']) / 'claude-rate-limits.json'
        tmp = path.with_name(path.name + f'.{os.getpid()}.tmp')
        tmp.write_text(json.dumps(snap))
        os.replace(tmp, path)
    except Exception:
        pass


def main() -> int:
    try:
        data = json.load(sys.stdin)
    except (json.JSONDecodeError, ValueError):
        return 0
    if not isinstance(data, dict):
        return 0

    parts: list[str] = []

    model = (data.get('model') or {}).get('display_name')
    if model:
        parts.append(str(model))

    window = data.get('context_window') or {}
    pct = window.get('used_percentage')
    if isinstance(pct, (int, float)):
        parts.append(f'ctx {float(pct):.0f}%')

    limits = data.get('rate_limits') or {}
    for key, label in (('five_hour', '5h'), ('seven_day', '7d')):
        win = limits.get(key) or {}
        used_pct = win.get('used_percentage')
        if not isinstance(used_pct, (int, float)):
            continue
        segment = f'{label} {float(used_pct):.0f}%'
        left = _until(win.get('resets_at'))
        if left:
            segment += f' ({left})'
        parts.append(segment)

    _save_rate_limits(limits)

    cost = (data.get('cost') or {}).get('total_cost_usd')
    if isinstance(cost, (int, float)):
        parts.append(f'${float(cost):.2f}')

    armed = _armed(str(data.get('session_id') or ''))
    if armed:
        parts.append(armed)

    print(' · '.join(parts))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
