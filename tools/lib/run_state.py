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
from typing import NamedTuple

import board_model  # noqa: E402
from board_model import PushRun  # noqa: E402
from protocol_roots import repo_root  # noqa: E402

REPO = repo_root()


class InFlight(NamedTuple):
    known: bool
    runs: tuple[PushRun, ...]


def in_flight(repo: Path = REPO) -> InFlight:
    """Return in-flight PUSH runs, distinguishing 'none' from 'unreadable'."""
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
