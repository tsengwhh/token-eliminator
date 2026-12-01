#!/usr/bin/env python3
#: role: cli, lib
"""Block until a new ticket handback to the decider, then print it and exit."""
from __future__ import annotations

# Tool import bootstrap: independent of cwd and migration depth.
import sys
from pathlib import Path

_tools_dir = next(p for p in Path(__file__).resolve().parents if p.name == "tools")
for _tool_slot in (_tools_dir, _tools_dir / "lib", _tools_dir / "internal"):
    sys.path.insert(0, str(_tool_slot))
# End tool import bootstrap

import argparse
import fcntl
import os
import re
import subprocess
import time

import services_registry  # noqa: E402

HERE = Path(__file__).resolve().parent
HIT = re.compile(r'Status: (needs-triage|needs-review|needs-close)')


def lock_path() -> Path:
    lock = services_registry.lock_path('inbox_wait', HERE.parent)
    assert lock is not None
    return lock


def hits() -> list[str]:
    out = subprocess.run([sys.executable, str(HERE / 'internal' / 'inbox_scan.py'), 'decider'],
                         capture_output=True, text=True).stdout
    return [line for line in out.splitlines() if HIT.search(line)]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--interval', type=int, default=30)
    parser.add_argument('--for', type=int, dest='wait_for', default=28800)
    args = parser.parse_args()

    handle = open(lock_path(), 'w')
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print('已有另一個 inbox_wait.py 在等', file=sys.stderr)
        return 4
    deadline = time.monotonic() + args.wait_for
    baseline = set(hits())
    while True:
        current = hits()
        found = [line for line in current if line not in baseline]
        baseline.intersection_update(current)
        if found:
            print('\n'.join(found))
            return 0
        if time.monotonic() >= deadline:
            print(f'收件匣等滿 {args.wait_for} 秒，沒有交回的票')
            return 3
        time.sleep(max(0.0, min(args.interval, deadline - time.monotonic())))


if __name__ == '__main__':
    sys.exit(main())
