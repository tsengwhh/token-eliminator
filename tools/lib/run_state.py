#!/usr/bin/env python3
#: role: lib
"""Conservative in-flight PUSH run probe: Known/Unknown, Unknown -> conservative."""

from __future__ import annotations

# Tool import bootstrap: independent of cwd and migration depth.
import sys
from pathlib import Path

_tools_dir = next(p for p in Path(__file__).resolve().parents if p.name == "tools")
for _tool_slot in (_tools_dir, _tools_dir / "lib", _tools_dir / "internal"):
    sys.path.insert(0, str(_tool_slot))
# End tool import bootstrap

import argparse
from typing import TYPE_CHECKING, NamedTuple
import os
from datetime import datetime

if TYPE_CHECKING:
    from board_model import PushRecord, PushRun
from protocol_roots import repo_root  # noqa: E402

REPO = repo_root()


class InFlight(NamedTuple):
    known: bool
    runs: tuple[PushRun, ...]


def in_flight(repo: Path = REPO) -> InFlight:
    """Return in-flight PUSH runs, distinguishing 'none' from 'unreadable'."""
    import board_model

    target = Path(repo)
    if target == board_model.REPO:
        raw = board_model.push_runs()
    else:
        saved = board_model.REPO
        board_model.REPO = target
        try:
            raw = board_model.push_runs()
        finally:
            board_model.REPO = saved
    if raw is None:
        return InFlight(known=False, runs=())
    return InFlight(known=True, runs=tuple(r for r in raw if r.in_flight))


def any_in_flight(repo: Path = REPO) -> bool:
    """True when any PUSH run is in flight or state cannot be read (conservative)."""
    state = in_flight(repo)
    if not state.known:
        return True
    return bool(state.runs)


def push_records(state_dir: Path | None = None) -> dict[str, PushRecord]:
    """`started` lines by ticket-and-stage slug: the age, the run id, the path."""
    from board_model import PushRecord, push_state_dir

    directory = state_dir if state_dir is not None else push_state_dir()
    found: dict[str, PushRecord] = {}
    try:
        with os.scandir(directory) as entries:
            names = sorted(entry.name for entry in entries)
    except OSError:
        return found
    files = [directory / name for name in names if name.endswith('.record')]
    finished_runs: set[str] = set()
    finished_details: dict[str, dict[str, str | None]] = {}
    for path in files:
        try:
            lines = path.read_text(encoding='utf-8', errors='replace').splitlines()
        except OSError:
            continue
        for line in lines:
            fields = line.split('\t')
            if len(fields) < 4 or fields[3] != 'finished':
                continue
            run = next((f[4:] for f in fields if f.startswith('run=')), None)
            if not run:
                continue
            finished_runs.add(run)
            cost_field = next((f[len('total_cost_usd='):] for f in fields
                               if f.startswith('total_cost_usd=')), None)
            cost: float | None = None
            cost_unknown = False
            if cost_field == '?':
                cost_unknown = True
            elif cost_field is not None:
                try:
                    cost = float(cost_field)
                except ValueError:
                    cost = None
            wall_field = next((f[len('wall='):] for f in fields if f.startswith('wall=')), None)
            wall: int | None = None
            if wall_field is not None:
                try:
                    wall = int(wall_field)
                except ValueError:
                    wall = None
            reason_field = next((f[len('reason='):] for f in fields if f.startswith('reason=')), None)
            terminal_field = next((f[len('terminal_reason='):] for f in fields
                                   if f.startswith('terminal_reason=')), None)
            usage_field = next((f[len('model_usage='):] for f in fields
                                if f.startswith('model_usage=')), None)
            finished_details[run] = {
                'model_usage': usage_field,
                'cost': cost, 'cost_unknown': cost_unknown, 'wall': wall,
                'reason': reason_field, 'terminal_reason': terminal_field,
            }
    for path in files:
        try:
            lines = path.read_text(encoding='utf-8', errors='replace').splitlines()
        except OSError:
            continue
        for line in lines:
            fields = line.split('\t')
            if len(fields) < 4 or fields[3] != 'started':
                continue
            ticket, stage = fields[1], fields[2]
            slug = f'{ticket}-{stage}'.replace('/', '-').replace('.', '-')
            run_id = next((f[4:] for f in fields if f.startswith('run=')), None)
            agent = next((f[6:] for f in fields if f.startswith('agent=')), 'claude')
            model = next((f[6:] for f in fields if f.startswith('model=')), None)
            branch = next((f[len('branch='):] for f in fields if f.startswith('branch=')), None)
            session = next((f[len('session='):] for f in fields if f.startswith('session=')), None)
            try:
                stamp = datetime.fromisoformat(fields[0]).timestamp()
            except ValueError:
                stamp = None
            previous = found.get(slug)
            if previous is None or (stamp is not None and previous.started_at is not None
                                    and stamp >= previous.started_at) or previous.started_at is None:
                details = finished_details.get(run_id or '', {})
                found[slug] = PushRecord(started_at=stamp, run_id=run_id,
                                         ticket=ticket, stage=stage,
                                         agent=agent or 'claude',
                                         ended_cleanly=run_id in finished_runs,
                                         model=model,
                                         branch=branch,
                                         session=session or None,
                                         model_usage=details.get('model_usage') or None,
                                         cost=details.get('cost'),
                                         cost_unknown=bool(details.get('cost_unknown')),
                                         wall=details.get('wall'),
                                         reason=details.get('reason'),
                                         terminal_reason=details.get('terminal_reason'))
    return found



def in_flight_ticket_paths(runs: list[PushRun]) -> set[str]:
    """Repo-relative paths of tickets a `PushRun` is currently holding the lock for."""
    from board_model import ISSUES, REPO
    import unmerged_work

    def ticket_lock_slug(path: Path, stage: str) -> str:
        text, root = str(path), str(REPO)
        rel = text[len(root) + 1:] if text.startswith(root + '/') else path.relative_to(REPO).as_posix()
        return f'{rel}-{stage}'.replace('/', '-').replace('.', '-')

    paths: set[str] = set()
    for run in runs:
        if not run.in_flight:
            continue
        if run.record_found:
            paths.add(run.ticket)
            continue
        slug = run.lock.name[: -len('.lock')]
        for ticket in ISSUES:
            if any(ticket_lock_slug(ticket, stage) == slug
                   for stage in unmerged_work._LEG_STAGES):
                paths.add(ticket.relative_to(REPO).as_posix())
                break
    return paths



def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog='run_state.py',
        description='Conservative probe for in-flight PUSH legs.',
    )
    parser.add_argument(
        '--any',
        action='store_true',
        help='Exit 0 if any leg is in flight or state is unreadable; exit 1 if known empty.',
    )
    args = parser.parse_args(argv)
    if args.any:
        return 0 if any_in_flight() else 1
    parser.print_help(sys.stderr)
    return 2


if __name__ == '__main__':
    raise SystemExit(main())
