#: role: lib
"""Locate the per-run state shared by PUSH tools."""

# Tool import bootstrap: independent of cwd and migration depth.
import sys
from pathlib import Path

_tools_dir = next(p for p in Path(__file__).resolve().parents if p.name == "tools")
for _tool_slot in (_tools_dir, _tools_dir / "lib", _tools_dir / "internal"):
    sys.path.insert(0, str(_tool_slot))
# End tool import bootstrap

import os
from datetime import datetime
from types import SimpleNamespace

from repo_scope import repo_scope_id


def push_state_dir(repo: Path) -> Path:
    override = os.environ.get('CLAUDE_PUSH_STATE_DIR')
    if override:
        return Path(override)
    runtime = os.environ.get('XDG_RUNTIME_DIR') or '/tmp'
    return Path(runtime.rstrip('/')) / f'claude-push-one-{repo_scope_id(repo)}'


def leg_history(ticket: str, directory: Path) -> list[SimpleNamespace]:
    """Every implement leg of `ticket` in `.record` files."""
    started: dict[str, SimpleNamespace] = {}
    finished: dict[str, dict[str, str]] = {}
    for path in directory.glob('*.record'):
        try:
            lines = path.read_text(encoding='utf-8', errors='replace').splitlines()
        except OSError:
            continue
        for line in lines:
            fields = line.split('\t')
            if len(fields) < 4 or fields[1] != ticket or fields[2] != 'implement':
                continue
            attrs = dict(f.split('=', 1) for f in fields[4:] if '=' in f)
            run = attrs.get('run')
            if not run:
                continue
            if fields[3] == 'finished':
                finished[run] = attrs
            elif fields[3] == 'started':
                try:
                    at = datetime.fromisoformat(fields[0]).timestamp()
                except ValueError:
                    at = None
                started[run] = SimpleNamespace(run_id=run, ticket=ticket, stage='implement',
                                               agent=attrs.get('agent', 'claude'), started_at=at)
    legs = []
    for run, leg in started.items():
        done = finished.get(run, {})
        try:
            leg.wall = int(done['wall'])
        except (KeyError, ValueError):
            leg.wall = None
        leg.reason = done.get('reason')
        legs.append(leg)
    return legs


def hit_wall_legs(ticket: str, directory: Path) -> list[SimpleNamespace]:
    """Every leg (all stages) of `ticket` in `.record` files, sorted by started time."""
    started: dict[str, SimpleNamespace] = {}
    finished: dict[str, dict[str, str]] = {}
    for path in directory.glob('*.record'):
        try:
            lines = path.read_text(encoding='utf-8', errors='replace').splitlines()
        except OSError:
            continue
        for line in lines:
            fields = line.split('\t')
            if len(fields) < 4 or fields[1] != ticket:
                continue
            attrs = dict(f.split('=', 1) for f in fields[4:] if '=' in f)
            run = attrs.get('run')
            if not run:
                continue
            if fields[3] == 'finished':
                finished[run] = attrs
            elif fields[3] == 'started':
                try:
                    at = datetime.fromisoformat(fields[0]).timestamp()
                except ValueError:
                    at = None
                started[run] = SimpleNamespace(
                    run_id=run, started=fields[0], started_at=at,
                    stage=fields[2], agent=attrs.get('agent') or '?',
                )
    legs = []
    for run, leg in started.items():
        done = finished.get(run, {})
        leg.wall = done.get('wall') or '?'
        leg.cost = done.get('total_cost_usd') or '?'
        leg.ended = done.get('terminal_reason') or done.get('reason') or '?'
        legs.append(leg)
    legs.sort(key=lambda leg: (
        leg.started_at if leg.started_at is not None else float('inf'),
        leg.started, leg.run_id,
    ))
    return legs


def format_hit_wall_lines(ticket: str, directory: Path) -> list[str]:
    legs = hit_wall_legs(ticket, directory)
    if not legs:
        return ['- （沒有 legs 紀錄）']
    return [
        f'- {leg.started} {leg.stage} {leg.agent} 牆鐘={leg.wall} 成本={leg.cost} 結束={leg.ended}'
        for leg in legs
    ]
