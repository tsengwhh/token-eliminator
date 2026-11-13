#!/usr/bin/env python3
#: role: cli, lib
"""Block until a new ticket handback to the decider, then print it and exit.

`session-workflow/issues/269`: legs started by `push_driver.py --watch` are not
the decider's background tasks, so nothing wakes the decider when one routes a
ticket back. Run this as a background task: when it exits, the harness notifies
the session. It holds `claude-inbox-wait.lock` while waiting, so `stop_gate.sh`
can tell whether it is already armed.

The test for "something is waiting" is `stop_gate.sh`'s, applied to the output
of the same `inbox_scan.py` -- no second copy of the rule. No slots, no
presence check (the deleted `inbox_watch.sh`'s cost); this only wakes.

Existing hits form a startup baseline (`issues/277`). Only new lines wake the
waiter; a status change counts as new. Drop baseline hits when they disappear
so a ticket handed back again can wake it too.

Exit: 0 a new handback is waiting (printed), 3 `--for` ran out, 4 another waiter holds
the lock.
"""
from __future__ import annotations

import argparse
import fcntl
import os
import re
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
HIT = re.compile(r'Status: (needs-triage|needs-review|needs-close)')


def lock_path() -> Path:
    return Path(os.environ.get('XDG_RUNTIME_DIR') or '/tmp') / 'claude-inbox-wait.lock'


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
